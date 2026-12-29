"""AI desk (D19): Claude's decisions on the paper safety core. SYNTHETIC feed, fake clock, no network."""
import tempfile
import unittest
from datetime import timedelta

from nse_trader.desk.session import DeskSession
from nse_trader.live import journal as J
from nse_trader.live import replay as RP
from nse_trader.live.session import SessionError
from nse_trader.marketdata.models import FeedTick
from tests.desk_fixtures import D, K, K2, S1, S2, Desk, at, enter, simple
from tests.test_paper_session import candle

SEC = timedelta(seconds=1)


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.tmp = t.name

    def refused(self, r, text):
        self.assertFalse(r["accepted"], r)
        self.assertIn(text, " | ".join(r["reasons"]))


class EntryTests(Base):
    def test_now_entry_is_sized_by_python_and_filled_from_a_live_quote(self):
        d = Desk(self.tmp)
        now = d.minutes("10:00", "10:05")
        r = d.s.request("D1", enter(), now)
        self.assertTrue(r["accepted"], r)
        self.assertNotIn(K, d.s.book["positions"])                 # accepted is not filled
        q = r["sizing"]["quantity"]
        cap = d.s.port["initial_capital"] * d.s.port["limits"]["risk_per_trade_pct"] / 100
        self.assertLessEqual(q * (1001.0 - 990.0), cap)            # portfolio@2 limits price risk; costs are shown too
        self.assertGreater(r["sizing"]["loss_at_stop_with_costs"], q * 11.0)
        d.quote(now + SEC)
        p = d.s.book["positions"][K]
        self.assertEqual((p["qty"], p["stop"], p["target"]), (q, 990.0, 1020.0))
        self.assertEqual(p["strategy"], "claude_intraday")
        self.assertGreater(p["entry_price"], 1000.05)              # the ask plus modelled slippage

    def test_no_fill_above_max_price_and_the_order_expires(self):
        d = Desk(self.tmp)
        now = d.minutes("10:00", "10:05")
        d.s.request("D1", enter(), now)
        d.quote(now + SEC, bid=1001.0, ask=1001.5)
        self.assertNotIn(K, d.s.book["positions"])
        d.s.advance(now + timedelta(seconds=61))
        d.quote(now + timedelta(seconds=62))
        self.assertNotIn(K, d.s.book["positions"])

    def test_breakout_waits_for_the_trade_and_pullback_for_the_dip(self):
        d = Desk(self.tmp)
        now = d.minutes("10:00", "10:05")
        self.assertTrue(d.s.request("D1", enter(kind="breakout", level=1003.0, max_price=1004.0), now)["accepted"])
        self.assertTrue(d.s.request("D2", enter(S2, kind="pullback", level=998.0, max_price=999.0), now)["accepted"])
        d.quote(now + SEC)
        d.trade(now + 2 * SEC, 1002.9)
        d.trade(now + 2 * SEC, 998.5, K2)
        self.assertEqual([p["state"] for p in d.s.plans.values()], ["waiting", "waiting"])
        d.trade(now + 3 * SEC, 1003.0)
        d.trade(now + 3 * SEC, 998.0, K2)
        self.assertEqual([p["state"] for p in d.s.plans.values()], ["triggered", "triggered"])
        d.quote(now + 4 * SEC, 1003.0, 1003.05)
        self.assertIn(K, d.s.book["positions"])

    def test_plan_is_dropped_when_the_stop_trades_first_or_it_expires(self):
        d = Desk(self.tmp)
        now = d.minutes("10:00", "10:05")
        d.s.request("D1", enter(kind="breakout", level=1003.0, max_price=1004.0), now)
        d.s.request("D2", enter(S2, kind="breakout", level=1003.0, max_price=1004.0, expires="10:10"), now)
        d.trade(now + SEC, 990.0)
        self.assertEqual(d.s.plans["D1"]["outcome"], "invalidated")
        d.s.advance(at("10:10"))
        self.assertEqual(d.s.plans["D2"]["outcome"], "expired")

    def test_trigger_repeats_every_check(self):
        d = Desk(self.tmp)
        now = d.minutes("10:00", "10:05")
        d.s.request("D1", enter(kind="breakout", level=1003.0, max_price=1004.0), now)
        (d.tmp / "runtime" / "KILL").write_text("x")
        d.trade(now + SEC, 1003.0)
        self.assertEqual(d.s.plans["D1"]["outcome"], "refused_at_trigger")
        self.assertEqual(d.s.orders, {})

    def test_refusals(self):
        d = Desk(self.tmp)
        now = d.minutes("10:00", "10:05")
        n = iter(range(100))

        def ask(doc, t=now):
            return d.s.request(f"R{next(n)}", doc, t)
        self.refused(ask(enter(qty=100)), "calculated by Python")
        self.refused(ask(enter(book="swing")), "swing book")
        self.refused(ask(enter("NOPE")), "not a tradable stock")
        self.refused(ask(enter(stop=1000.5)), "already at or below the stop")
        self.refused(ask(enter(stop=1002.0)), "must be below the entry")
        self.refused(ask(enter(expires="12:30")), "not later than 11:06")
        self.refused(ask(enter(expires="09:30")), "after now")
        self.refused(ask(simple("wait")), "recorded only")
        for bad in (None, [], "x", {}, {"action": ["enter"]}, enter(["x"]), enter(entry=[]), enter(thesis="x")):
            self.assertFalse(ask(bad)["accepted"])
            self.assertFalse(d.s.preview(bad, now)["accepted"])
        self.assertIsNone(d.s.emergency)
        self.assertEqual((d.s.plans, d.s.orders), ({}, {}))

    def test_time_window(self):
        d = Desk(self.tmp)
        now = d.minutes("09:15", "09:18")
        self.refused(d.s.request("A", enter(expires="09:40"), now), "entries only from 09:20 to 14:30")
        now = d.minutes("14:26", "14:31")
        self.refused(d.s.request("B", enter(expires="14:40"), now), "")

    def test_needs_five_live_minutes_for_the_stock(self):
        d = Desk(self.tmp)
        now = d.minutes("10:03", "10:05")
        self.refused(d.s.request("A", enter(), now), "not all received live")

    def test_ineligible_and_failing_closed(self):
        d = Desk(self.tmp, elig=lambda s, p, n: {"eligible": False, "failures": ["surveillance UNKNOWN"]})
        now = d.minutes("10:00", "10:05")
        self.refused(d.s.request("A", enter(), now), "surveillance UNKNOWN")
        d.s.eligibility = lambda s, p, n: {}
        self.refused(d.s.request("B", enter(), now), "no eligibility evidence")

    def test_same_id_is_executed_once_and_one_plan_per_stock(self):
        d = Desk(self.tmp)
        now = d.minutes("10:00", "10:05")
        a = d.s.request("D1", enter(), now)
        b = d.s.request("D1", enter(), now + SEC)
        self.assertTrue(b["repeated"])
        self.assertEqual(a["sizing"], b["sizing"])
        self.assertEqual(len(d.s.orders), 1)
        self.refused(d.s.request("D2", enter(), now + SEC), "already exists")
        d.s.request("D3", enter(S2, kind="breakout", level=1003.0, max_price=1004.0), now)
        self.refused(d.s.request("D4", enter(S2), now), "waiting plan")

    def test_entry_counts(self):
        d = Desk(self.tmp)
        d.s.rules = dict(d.s.rules, max_entries_per_day=1)
        now = d.minutes("10:00", "10:05")
        d.s.request("D1", enter(), now)
        self.refused(d.s.request("D2", enter(S2), now), "the limit is 1")

    def test_preview_changes_nothing(self):
        d = Desk(self.tmp)
        now = d.minutes("10:00", "10:05")
        n = len(d.s.records)
        r = d.s.preview(enter(), now)
        self.assertTrue(r["accepted"], r)
        self.assertGreater(r["reward_to_risk_after_costs"], 0)
        self.assertEqual((len(d.s.records), d.s.plans, d.s.orders), (n, {}, {}))


class PositionTests(Base):
    def test_exit_and_trade_result(self):
        d = Desk(self.tmp)
        t = d.filled()
        d.trade(t + SEC, 1008.0)
        d.trade(t + 2 * SEC, 997.0)
        self.assertTrue(d.s.request("X", simple("exit"), t + 3 * SEC)["accepted"])
        self.refused(d.s.request("X2", simple("exit"), t + 3 * SEC), "already working")
        d.quote(t + 4 * SEC, 1005.0, 1005.05)
        self.assertEqual(d.s.book["positions"], {})
        r = d.s.closed_trades[0]
        self.assertEqual((r["id"], r["exit_reasons"]), ("D1", ["CLAUDE_EXIT"]))
        self.assertAlmostEqual(r["net_pnl"], r["gross_pnl"] - r["costs"], 2)
        self.assertAlmostEqual(r["r_multiple"], r["net_pnl"] / ((r["avg_entry"] - 990.0) * r["quantity"]), 6)
        self.assertAlmostEqual(r["max_favourable"], 1008.0 - r["avg_entry"], 6)
        self.assertAlmostEqual(r["max_adverse"], r["avg_entry"] - 997.0, 6)

    def test_stop_only_tightens_and_is_enforced_without_claude(self):
        d = Desk(self.tmp)
        t = d.filled()
        d.trade(t + SEC, 1006.0)
        self.refused(d.s.request("M1", simple("modify", stop=985.0), t + 2 * SEC), "never loosened")
        self.refused(d.s.request("M2", simple("modify", stop=1007.0), t + 2 * SEC), "use exit")
        self.refused(d.s.request("M3", simple("modify", target=1001.0), t + 2 * SEC), "use exit")
        self.assertTrue(d.s.request("M4", simple("modify", stop=1001.0), t + 2 * SEC)["accepted"])
        self.assertEqual(d.s.book["positions"][K]["stop"], 1001.0)
        d.trade(t + 3 * SEC, 1000.9)
        d.quote(t + 4 * SEC, 1000.8, 1000.85)
        self.assertEqual(d.s.closed_trades[0]["final_stop"], 1001.0)
        self.assertNotEqual(d.s.closed_trades[0]["exit_reasons"], ["CLAUDE_EXIT"])

    def test_target_needs_a_trade_through(self):
        d = Desk(self.tmp)
        t = d.filled()
        d.trade(t + SEC, 1020.0)                                   # touching is not enough: it must trade through
        self.assertEqual(d.s.prot.exits, {})
        d.trade(t + SEC, 1020.05)
        d.quote(t + 2 * SEC, 1020.0, 1020.05)
        self.assertEqual(d.s.book["positions"], {})
        self.assertGreater(d.s.closed_trades[0]["net_pnl"], 0)

    def test_square_off_time(self):
        d = Desk(self.tmp)
        d.filled()
        d.s.advance(at("15:09", 59))
        self.assertEqual(d.s.prot.exits, {})
        d.s.advance(at("15:10"))
        self.assertEqual(d.s.prot.exits[K].reason, "SQUARE_OFF")
        d.quote(at("15:10", 1))
        self.assertEqual(d.s.book["positions"], {})

    def test_flatten_and_kill(self):
        d = Desk(self.tmp)
        t = d.filled()
        (d.tmp / "runtime" / "KILL").write_text("x")
        self.refused(d.s.request("K", enter(S2), t + SEC), "KILL")
        self.assertIn(K, d.s.book["positions"])                    # KILL blocks entries, it does not exit
        (d.tmp / "runtime" / "FLATTEN").write_text("x")
        d.s.advance(t + 2 * SEC)
        d.quote(t + 3 * SEC)
        self.assertEqual(d.s.book["positions"], {})

    def test_cancel(self):
        d = Desk(self.tmp)
        now = d.minutes("10:00", "10:05")
        d.s.request("D1", enter(kind="breakout", level=1003.0, max_price=1004.0), now)
        self.refused(d.s.request("C0", simple("cancel", plan_id="zz"), now), "no plan")
        self.assertTrue(d.s.request("C1", simple("cancel", plan_id="D1"), now)["accepted"])
        d.trade(now + SEC, 1003.0)
        self.assertEqual(d.s.orders, {})
        d.s.request("D2", enter(S2), now)
        self.assertTrue(d.s.request("C2", simple("cancel", S2, plan_id="D2"), now)["accepted"])
        d.quote(now + SEC, key=K2)
        self.assertEqual(d.s.book["positions"], {})


class FailureTests(Base):
    def test_disconnect_blocks_until_healthy_and_the_window_is_live_again(self):
        d = Desk(self.tmp)
        now = d.minutes("10:00", "10:05")
        d.s.connection(False, now)
        self.refused(d.s.request("A", enter(), now), "entries blocked")
        d.s.connection(True, now + SEC)
        t = d.minutes("10:07", "10:09")
        self.refused(d.s.request("B", enter(), t), "not all received live")
        t = d.minutes("10:10", "10:12")
        self.assertTrue(d.s.request("C", enter(), t)["accepted"])

    def test_restart_needs_recovery_protects_and_blocks_entries(self):
        d = Desk(self.tmp)
        t = d.filled()
        d.s.request("P", enter(S2, kind="breakout", level=1003.0, max_price=1004.0), t)
        with self.assertRaises(SessionError):
            Desk(self.tmp, start=t + 5 * SEC)
        e = Desk(self.tmp, start=t + 5 * SEC, resume={"checkpoint": d.tmp / "checkpoint.json", "operator_initiated": True})
        self.assertIn(K, e.s.book["positions"])
        self.assertEqual(e.s.plans["P"]["outcome"], "cancelled")
        self.assertTrue(e.s.request("P", enter(S2), t + 6 * SEC)["repeated"])       # answers survive the restart
        now = e.minutes("10:08", "10:14")
        self.refused(e.s.request("N", enter(S2), now), "entries blocked")
        e.trade(now + SEC, 989.0)
        e.quote(now + 2 * SEC, 988.9, 988.95)
        self.assertEqual(e.s.book["positions"], {})
        self.assertLess(e.s.closed_trades[0]["net_pnl"], 0)
        self.assertAlmostEqual(e.s.closed_trades[0]["initial_stop"], 990.0)

    def test_outdated_messages_after_a_restart_are_ignored_and_journalled_only_for_a_position(self):
        d = Desk(self.tmp)
        t = d.filled()
        now = t + 5 * SEC
        e = Desk(self.tmp, start=now, resume={"checkpoint": d.tmp / "checkpoint.json", "operator_initiated": True})
        before = {k: len(e.s.final[k]) for k in (K, K2)}
        for n in range(1, 21):
            for k in (K, K2):                                    # the feed keeps repeating the recovery minute
                e.s.feed(FeedTick(key=k, mode="full", t_recv=now + n * SEC / 10, ltp=1000.0, ltt=t - 60 * SEC,
                                  i1=candle(t.replace(second=0, microsecond=0) - 60 * SEC)), now + n * SEC / 10)
        got = [r["key"] for r in J.read(e.s.journal_path, events={"stale_feed_ignored"})["records"]]
        self.assertEqual((set(got), len(got)), ({K}, 20))        # K is held: every record; K2: only counted
        self.assertEqual(e.s.stale_ignored, 20)
        self.assertEqual({k: len(e.s.final[k]) for k in (K, K2)}, before)

    def test_systemic_gap_blocks_and_clears(self):
        keys = tuple(f"NSE_EQ|S{i}" for i in range(6)) + (K,)
        d = Desk(self.tmp, keys=keys)
        d.minutes("10:00", "10:05")
        now = d.minutes("10:06", "10:06", keys=(K,))
        d.s.advance(at("10:08", 5))
        self.assertIn("S8", d.s.blocks)
        self.refused(d.s.request("A", enter(), now), "S8")
        d.minutes("10:08", "10:14")
        self.assertNotIn("S8", d.s.blocks)

    def test_journal_rebuilds_the_same_book(self):
        d = Desk(self.tmp)
        t = d.filled()
        d.trade(t + SEC, 1006.0)
        d.s.request("M", simple("modify", stop=1001.0, target=1010.0), t + 2 * SEC)
        d.trade(t + 3 * SEC, 1010.5)
        d.quote(t + 4 * SEC, 1010.0, 1010.05)
        d.s.end(at("15:31"))
        r = RP.reconstruct(d.tmp / "journal.jsonl")
        self.assertEqual((r["positions"], r["uniqueness"]), ({}, []))
        self.assertAlmostEqual(r["closed"][0]["net_pnl"], d.s.book["closed"][0]["net_pnl"], 6)

    def test_journal_keeps_a_modified_stop_and_target(self):
        d = Desk(self.tmp)
        t = d.filled()
        d.trade(t + SEC, 1006.0)
        d.s.request("M", simple("modify", stop=1001.0, target=1010.0), t + 2 * SEC)
        r = RP.reconstruct(d.tmp / "journal.jsonl")["positions"][K]
        self.assertEqual((r["stop"], r["target"]), (1001.0, 1010.0))

    def test_only_watched_stocks_are_journalled(self):
        d = Desk(self.tmp)
        d.minutes("10:00", "10:05")
        self.assertEqual(d.events("candle_final"), [])
        self.assertTrue(d.s.candle_records)

    def test_modes(self):
        with self.assertRaises((SessionError, ValueError)):
            Desk(self.tmp, mode="LIVE")
        self.assertEqual(DeskSession.MODES, ("A", "C"))


if __name__ == "__main__":
    unittest.main()
