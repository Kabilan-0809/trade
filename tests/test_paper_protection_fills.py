"""U5 (paper protective stops) and Q7 (depth-aware partial fills), approved 2026-12-20. SYNTHETIC quotes and
candles, fake times, no network. Specs: execution@5, lsrr@4, paper_protection@1."""
import copy
import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest import mock

from nse_trader.clock import IST
from nse_trader.execution import costs as CO
from nse_trader.execution import depth_fills as DF
from nse_trader.live import paper_orders as PO
from nse_trader.live import protection as PR
from nse_trader.live import run_record as RR
from nse_trader.live import thresholds as T
from nse_trader.marketdata.models import Candle, DepthLevel, FeedTick
from nse_trader.simulator import engine as E
from nse_trader.simulator.signals import ScriptedSignals
from nse_trader.strategy import lsrr as L
from nse_trader.strategy import spec as S
from tests.sim_fixtures import BASE, DAY, REAL, flat
from tests.test_lsrr_simulator import lsig

PAPER = REAL.parent.parent / "config" / "paper"
POLICY = T.load(PAPER, "paper_protection", 1)["doc"]
S3 = T.load(PAPER, "paper_thresholds", 1)["doc"]["safety"]["S3"]
E5 = BASE["execution@5"]
SPEC = BASE["lsrr@4"]["doc"]
PORT = BASE["portfolio@2"]["doc"]
D = date(2026, 12, 21)
K = "NSE_EQ|SYNTHAAA"


def at(hhmm: str, sec: float = 0.0) -> datetime:
    return datetime.combine(D, time(int(hhmm[:2]), int(hhmm[3:])), IST) + timedelta(seconds=sec)


def bar(hhmm, h, l=None, v=1000, o=None):
    lo = l if l is not None else h - 1.0
    op = o if o is not None else lo
    return Candle(at(hhmm), op, h, lo, op, v, 0.0, 1, True)


def trade(ltp, ltt, recv=None):
    return FeedTick(key=K, mode="full", t_recv=recv or ltt + timedelta(milliseconds=100), ltp=ltp, ltt=ltt, ltq=1)


def quote(recv, bids=((100.0, 100),), asks=((100.05, 100),), ltt=None):
    n = max(len(bids), len(asks))
    bids, asks = list(bids) + [(None, 0)] * (n - len(bids)), list(asks) + [(None, 0)] * (n - len(asks))
    depth = tuple(DepthLevel(b[0], b[1], a[0], a[1]) for b, a in zip(bids, asks))
    return FeedTick(key=K, mode="full", t_recv=recv, ltp=bids[0][0], ltt=ltt or recv - timedelta(milliseconds=200),
                    depth=depth)


def tstop(fill_t=None, entry=1000.0, stop=995.0, target=1020.0):
    dec = lsig(K, at("10:00"))
    return PR.TrailingStop(key=K, side="long", entry_price=entry, entry_fill_time=fill_t or at("10:00", 30),
                           stop=stop, target=target, decision=dec, spec=SPEC, policy=POLICY)


def order(kind, qty, t0, **kw):
    extra = {"deadline": t0 + timedelta(seconds=60)} if kind == PO.ENTRY else {"alert_after": 3}
    extra.update(kw)
    return PO.ParentOrder(order_id=f"{kind}-1", kind=kind, key=K, qty=qty, t_order=t0, execution=E5["doc"],
                          ex_ref="execution@5", ex_sha=E5["sha256"], s3=S3, tick_size=0.05, day=D, **extra)


def events(recs, name):
    return [r for r in recs if r["event"] == name]


# ====================================================================== U5

class TrailingStopTests(unittest.TestCase):
    def test_entry_minute_excluded_unconditionally(self):
        for fill_t in (at("10:00", 30), at("10:00", 0)):
            ts = tstop(fill_t)
            self.assertIsNone(ts.on_final_bar(bar("10:00", 1010.0), at("10:01", 2)))      # +100 bp ignored
            self.assertEqual(ts.latest_stop, 995.0)
            r = ts.on_final_bar(bar("10:01", 1003.0), at("10:02", 2))                     # +30 bp
            self.assertEqual(r["stop_to"], 998.0)

    def test_same_calculation_as_lsrr_update_stop(self):
        ts = tstop()
        bars = [bar("10:01", 1003.0), bar("10:02", 1007.4), bar("10:03", 1005.0)]
        for i, b in enumerate(bars):
            ts.on_final_bar(b, b.start + timedelta(seconds=65))
        want = L.update_stop(side="long", entry_price=1000.0, current_stop=995.0, target=1020.0, bars_1m=bars,
                             decision=lsig(K, at("10:00")), spec=SPEC)
        self.assertEqual(ts.latest_stop, want)

    def test_activation_only_after_finalisation(self):
        ts = tstop()
        r = ts.on_final_bar(bar("10:01", 1003.0), at("10:02", 12))
        self.assertEqual(r["t_active"], at("10:02", 12).isoformat(timespec="milliseconds"))
        self.assertEqual(ts.stop_at(at("10:02", 11.999)), 995.0)
        self.assertEqual(ts.stop_at(at("10:02", 12)), 998.0)

    def test_never_retroactive(self):
        ts = tstop()
        ts.on_final_bar(bar("10:01", 1003.0), at("10:02", 12))
        # traded at 997 at 10:02:05 (before activation), received after activation: checked against 995 only
        self.assertIsNone(ts.on_trade(trade(997.0, at("10:02", 5), recv=at("10:02", 13)), healthy=True))
        r = ts.on_trade(trade(997.9, at("10:02", 14)), healthy=True)
        self.assertEqual((r["trigger"], r["level"]), ("stop", 998.0))
        self.assertIsNone(ts.on_final_bar(bar("10:03", 1009.0), at("10:04", 2)))          # frozen after trigger

    def test_zero_volume_bars_never_update(self):
        ts = tstop()
        self.assertIsNone(ts.on_final_bar(bar("10:01", 1010.0, v=0), at("10:02", 2)))
        self.assertEqual(ts.latest_stop, 995.0)
        r = ts.on_final_bar(bar("10:02", 1001.0), at("10:03", 2))                         # 10:01's high unused
        self.assertEqual(r["stop_to"], 996.0)

    def test_target_trade_through_and_unhealthy_ignored(self):
        ts = tstop()
        self.assertIsNone(ts.on_trade(trade(1020.0, at("10:03")), healthy=True))          # touch is not through
        self.assertIsNone(ts.on_trade(trade(1021.0, at("10:03", 1)), healthy=False))
        self.assertEqual(ts.on_trade(trade(1020.05, at("10:03", 2)), healthy=True)["trigger"], "target")

    def test_trades_before_the_entry_fill_ignored(self):
        ts = tstop()
        self.assertIsNone(ts.on_trade(trade(990.0, at("10:00", 10), recv=at("10:00", 31)), healthy=True))


# ====================================================================== Q7

class DepthFillTests(unittest.TestCase):
    def test_entry_best_ask_only_50pct_with_1bp(self):
        o = order(PO.ENTRY, 500, at("10:05"))
        r = o.on_quote(quote(at("10:05", 0.5), asks=((100.05, 100), (100.10, 1000))), at("10:05", 0.5),
                       cap=10_000, ledger=PO.ParticipationLedger(), depth=DF.DepthLedger())
        f = events(r, "fill_partial")[0]
        self.assertEqual((f["qty"], [x["level"] for x in f["levels"]]), (50, [1]))
        self.assertAlmostEqual(f["price"], 100.05 * 1.0001)
        self.assertAlmostEqual(f["spread_cost"], 0.025 * 50)
        self.assertAlmostEqual(f["additional_slippage"], 100.05 * 1e-4 * 50)
        self.assertEqual(o.remaining, 450)

    def test_exit_walks_bid_levels_and_stops_at_invalid_level(self):
        o = order(PO.EXIT, 1000, at("10:05"))
        q = quote(at("10:05", 0.5), bids=((100.0, 100), (99.95, 100), (99.90, 40), (99.95, 500), (99.80, 500)),
                  asks=((100.05, 10),))
        f = events(o.on_quote(q, at("10:05", 0.5), cap=10_000, ledger=PO.ParticipationLedger(), depth=DF.DepthLedger()), "fill_partial")[0]
        self.assertEqual([(x["level"], x["taken_qty"]) for x in f["levels"]], [(1, 50), (2, 50), (3, 20)])
        self.assertIn("level 4 invalid", f["walk_stop"])
        want = (100.0 * 50 + 99.95 * 50 + 99.90 * 20) * 0.9999 / 120
        self.assertAlmostEqual(f["price"], want)
        self.assertAlmostEqual(f["depth_walk_cost"], 0.05 * 50 + 0.10 * 20)

    def test_partial_fills_across_quotes_and_risk_recheck(self):
        o = order(PO.ENTRY, 120, at("10:05"))
        led, dep, calls = PO.ParticipationLedger(), DF.DepthLedger(), []

        def risk(order_):
            calls.append(order_.filled)
            return {"accepted": True, "qty": 1000, "binding": None, "reasons": []}

        o.on_quote(quote(at("10:05", 0.5)), at("10:05", 0.5), cap=10_000, ledger=led, depth=dep, risk_check=risk)
        self.assertEqual(calls, [])                                      # first fill: entry risk already checked
        o.on_quote(quote(at("10:05", 1.0), asks=((100.10, 60),)), at("10:05", 1.0), cap=10_000, ledger=led, depth=dep,
                   risk_check=risk)
        r = o.on_quote(quote(at("10:05", 1.5), asks=((100.05, 200),)), at("10:05", 1.5), cap=10_000, ledger=led, depth=dep,
                       risk_check=risk)
        self.assertEqual(calls, [50, 80])                                # re-checked after every partial fill
        self.assertEqual((o.filled, o.state), (120, "filled"))
        self.assertEqual(events(r, "fill")[0]["binding"], "remaining")
        self.assertAlmostEqual(o.avg_price, (100.05 * 50 + 100.10 * 30 + 100.05 * 40) * 1.0001 / 120)

    def test_risk_refusal_cancels_liquidity_cap_waits(self):
        for binding, state in (("liquidity_cap", "partial"), ("open_risk", "cancelled")):
            o = order(PO.ENTRY, 120, at("10:05"))
            led, dep = PO.ParticipationLedger(), DF.DepthLedger()
            o.on_quote(quote(at("10:05", 0.5)), at("10:05", 0.5), cap=10_000, ledger=led, depth=dep)
            o.on_quote(quote(at("10:05", 1.0), asks=((100.10, 60),)), at("10:05", 1.0), cap=10_000, ledger=led, depth=dep,
                       risk_check=lambda _: {"accepted": False, "qty": 0, "binding": binding, "reasons": [binding]})
            self.assertEqual((o.state, o.filled), (state, 50))

    def test_snapshot_never_consumed_twice(self):
        o = order(PO.ENTRY, 500, at("10:05"))
        led, dep, q = PO.ParticipationLedger(), DF.DepthLedger(), quote(at("10:05", 0.5), ltt=at("10:05", 0.3))
        o.on_quote(q, at("10:05", 0.5), cap=10_000, ledger=led, depth=dep)
        again = FeedTick(**{**q.__dict__, "t_recv": at("10:05", 0.9)})                    # same snapshot re-sent
        self.assertEqual(DF.snapshot_id(again), DF.snapshot_id(q))
        r = o.on_quote(again, at("10:05", 0.9), cap=10_000, ledger=led, depth=dep, risk_check=lambda _: {
            "accepted": True, "qty": 1000, "binding": None, "reasons": []})
        self.assertIn("snapshot already consumed by this order", events(r, "fill_rejected")[0]["reasons"])
        self.assertEqual(o.filled, 50)

    def test_participation_cap_cumulative_per_stock_per_minute(self):
        led, dep = PO.ParticipationLedger(), DF.DepthLedger()
        ex = order(PO.EXIT, 1000, at("10:05"))
        ex.on_quote(quote(at("10:05", 0.5)), at("10:05", 0.5), cap=60, ledger=led, depth=dep)             # 50
        other = PO.ParentOrder(order_id="exit-2", kind=PO.EXIT, key=K, qty=1000, t_order=at("10:05", 0.6),
                               execution=E5["doc"], ex_ref="execution@5", ex_sha=E5["sha256"], s3=S3, tick_size=0.05,
                               day=D, alert_after=3)
        f = events(other.on_quote(quote(at("10:05", 1.0)), at("10:05", 1.0), cap=60, ledger=led, depth=dep), "fill_partial")[0]
        self.assertEqual((f["qty"], f["binding"]), (10, "participation"))                     # shared per stock
        r = other.on_quote(quote(at("10:05", 2.0), bids=((99.95, 100),)), at("10:05", 2.0), cap=60, ledger=led, depth=dep)
        self.assertIn("depth or capacity zero", events(r, "fill_rejected")[0]["reasons"])
        r = other.on_quote(quote(at("10:06", 0.5), bids=((99.95, 100),)), at("10:06", 0.5), cap=60, ledger=led, depth=dep)
        self.assertEqual(events(r, "fill_partial")[0]["qty"], 50)                              # new minute
        r = other.on_quote(quote(at("10:07", 0.5), bids=((99.90, 100),)), at("10:07", 0.5), cap=None, ledger=led, depth=dep)
        self.assertIn("no participation evidence", events(r, "fill_rejected")[0]["reasons"][0])

    def test_partial_entry_expiry(self):
        o = order(PO.ENTRY, 500, at("10:05"))
        led, dep = PO.ParticipationLedger(), DF.DepthLedger()
        o.on_quote(quote(at("10:05", 0.5)), at("10:05", 0.5), cap=10_000, ledger=led, depth=dep)
        q = quote(at("10:05", 40))                                                           # S3 windows roll
        r = o.on_quote(q, at("10:05", 40), cap=10_000, ledger=led, depth=dep,
                       risk_check=lambda _: {"accepted": True, "qty": 1000, "binding": None, "reasons": []})
        self.assertEqual(len(events(r, "fill_partial")), 1)
        r = o.advance(at("10:06"))
        self.assertEqual((events(r, "order_cancelled")[0]["unfilled_qty"], o.state), (400, "cancelled"))
        self.assertEqual(o.on_quote(quote(at("10:06", 1)), at("10:06", 1), cap=10_000, ledger=led, depth=dep), [])

    def test_stale_or_invalid_quotes_never_fill(self):
        o = order(PO.EXIT, 100, at("10:05"))
        led, dep = PO.ParticipationLedger(), DF.DepthLedger()
        for q in (quote(at("10:05", 1), ltt=at("10:04", 58)),                       # 3 s old
                  quote(at("10:05", 2), bids=((100.10, 100),), asks=((100.05, 100),)),  # crossed
                  FeedTick(key=K, mode="ltpc", t_recv=at("10:05", 3), ltp=100.0, ltt=at("10:05", 2.9))):
            r = o.on_quote(q, q.t_recv, cap=10_000, ledger=led, depth=dep)
            self.assertEqual(len(events(r, "fill_rejected")), 1)
        self.assertEqual((o.filled, o.fills), (0, []))

    def test_persistent_partial_exit_and_unresolved_session_end(self):
        o = order(PO.EXIT, 300, at("15:20"))
        led, dep = PO.ParticipationLedger(), DF.DepthLedger()
        o.on_quote(quote(at("15:20", 1)), at("15:20", 1), cap=10_000, ledger=led, depth=dep)
        o.advance(at("15:25"))
        self.assertTrue(o.open)                                                  # never abandoned
        r = o.session_end(at("15:30"))
        self.assertEqual((r[0]["event"], r[0]["unresolved_qty"], o.state), ("unresolved", 250, "unresolved"))


class ExitAttemptAlertTests(unittest.TestCase):
    def setUp(self):
        self.p = PR.Protection(policy=POLICY, execution=E5["doc"], ex_ref="execution@5", ex_sha=E5["sha256"], s3=S3,
                               day=D, portfolio=PORT, mode="C")
        self.p.add_position(tstop(entry=100.0, stop=99.5, target=102.0), 200)
        self.trig = self.p.on_trade(trade(99.5, at("10:05")), healthy=True, now=at("10:05", 0.1), tick_size=0.05)

    def test_trigger_creates_exit_order(self):
        self.assertEqual([r["event"] for r in self.trig], ["exit_triggered", "order_created"])
        self.assertTrue(self.p.can_enter())

    def test_three_expired_attempts_alert_block_and_exits_continue(self):
        r = self.p.advance(at("10:05", 10.2))
        self.assertEqual(len(events(r, "order_expired")), 2)
        self.assertTrue(self.p.can_enter())
        r = self.p.advance(at("10:05", 15.2))
        self.assertEqual([x["consecutive_expired"] for x in events(r, "order_expired")], [3])
        self.assertEqual(len(events(r, "exit_alert")), 1)
        self.assertEqual(len(events(r, "entry_block_raised")), 1)
        self.assertFalse(self.p.can_enter())
        self.assertFalse(any(x["event"] in ("flatten_exit", "fill") for x in r))          # no flatten, no fill
        r = self.p.on_quote(quote(at("10:05", 16), bids=((99.45, 1000),), asks=((99.50, 10),)), at("10:05", 16),
                            cap=10_000)
        self.assertEqual(events(r, "fill")[0]["qty"], 200)                                 # protective exit works
        self.assertFalse(self.p.can_enter())                                               # block stays
        self.assertEqual(self.p.exits[K].consecutive_expired, 0)

    def test_mode_b_records_triggers_without_orders(self):
        p = PR.Protection(policy=POLICY, execution=E5["doc"], ex_ref="execution@5", ex_sha=E5["sha256"], s3=S3,
                          day=D, portfolio=PORT, mode="B")
        p.add_position(tstop(entry=100.0, stop=99.5, target=102.0), 200)
        r = p.on_trade(trade(99.5, at("10:05")), healthy=True, now=at("10:05", 0.1), tick_size=0.05)
        self.assertEqual([x["event"] for x in r], ["exit_triggered"])
        self.assertEqual(p.exits, {})


class ParentOrderChargeTests(unittest.TestCase):
    def test_charges_aggregate_per_parent_order(self):
        o = order(PO.EXIT, 500, at("10:05"))
        led, dep = PO.ParticipationLedger(), DF.DepthLedger()
        o.on_quote(quote(at("10:05", 0.5), bids=((1000.0, 500),), asks=((1000.05, 10),)), at("10:05", 0.5),
                   cap=10_000, ledger=led, depth=dep)
        o.on_quote(quote(at("10:05", 1.0), bids=((999.95, 500),), asks=((1000.0, 10),)), at("10:05", 1.0),
                   cap=10_000, ledger=led, depth=dep)
        self.assertEqual(o.filled, 500)
        total = o.parent_charges()
        want = CO.order_charges("sell", 500, o.turnover / 500, D, E5["doc"], "execution@5", E5["sha256"])
        self.assertAlmostEqual(total["total"], want["total"])
        self.assertAlmostEqual(sum(f["charges_increment"] for f in o.fills), total["total"])
        self.assertAlmostEqual(total["charges"]["brokerage"], 20.0)                      # minimum once
        separate = sum(CO.order_charges("sell", f["qty"], f["price"], D, E5["doc"], "execution@5",
                                        E5["sha256"])["total"] for f in o.fills)
        self.assertAlmostEqual(separate - total["total"], 20.0 * 1.18)                  # what double counting adds
        self.assertAlmostEqual(o.turnover, sum(f["turnover"] for f in o.fills))


# ====================================================================== specs and run identity

class SpecVersionTests(unittest.TestCase):
    def test_previous_paper_specs_byte_identical(self):
        self.assertEqual(BASE["execution@4"]["sha256"],
                         "71a1a9ed9b15673db7b5e5281512123fa1307b0a9ed8370c240d3847711d2279")
        self.assertEqual(BASE["lsrr@3"]["sha256"], "84e04c7728da3bd8e47032b03e6590a041b1b1dd10a3c7355add3ff40bbbb02f")

    def test_lsrr4_keeps_every_signal_rule(self):
        v2, v4 = BASE["lsrr@2"]["doc"], BASE["lsrr@4"]["doc"]
        self.assertEqual({k for k in set(v2) | set(v4) if v2.get(k) != v4.get(k)},
                         {"version", "description", "requires_execution"})
        self.assertEqual(v4["requires_execution"], "execution@5")

    def test_execution5_values(self):
        d = E5["doc"]
        self.assertEqual(d["depth_model"]["max_displayed_participation"], 0.5)
        self.assertEqual((d["depth_model"]["entry_levels"], d["depth_model"]["exit_levels"]), (1, 5))
        self.assertEqual(d["additional_slippage"]["bps_per_side"], 1.0)
        self.assertEqual(d["charges"]["basis"], "parent_order")
        self.assertEqual(d["protective_stop_policy"], "paper_protection@1")
        bad = copy.deepcopy(d); bad["depth_model"]["entry_levels"] = 2
        with self.assertRaises(S.SpecError):
            S.validate_execution(bad)
        bad = copy.deepcopy(d); bad["depth_model"]["max_displayed_participation"] = 0.75
        S.validate_execution(bad)                                                # configurable value

    def test_historical_runs_unchanged_and_refuse_execution5(self):
        refs = S.run_refs(REAL, BASE, ["lsrr"])
        self.assertEqual((refs["lsrr"], refs["execution"]), ("lsrr@2", "execution@3"))
        data = E.SessionData(day=DAY, bars_1m={"NSE_EQ|A": flat()}, symbols={"NSE_EQ|A": "A"},
                             dataset_id="synthetic-fixture-v1", history_5m={})
        with self.assertRaises(E.SimulatorError):
            E.Simulator(data=data, baselines=BASE, refs=dict(refs, lsrr="lsrr@4", execution="execution@5"),
                        source=ScriptedSignals([]), kill_switch=lambda x: False, run_id="x", mode="synthetic",
                        slippage_scenario="base", circuit_scenario="exploratory", strategies=["lsrr"])
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "s"
            shutil.copytree(REAL, f)
            lock = json.loads((f / S.LOCK_FILE).read_text(encoding="utf-8"))
            lock["current"]["lsrr"] = 4
            (f / S.LOCK_FILE).write_text(json.dumps(lock), encoding="utf-8")
            with self.assertRaises(S.SpecError):
                S.run_refs(f, S.load_baselines(f), ["lsrr"])

    def test_paper_orders_refuse_execution4(self):
        with self.assertRaises(PO.PaperOrderError):
            PO.ParentOrder(order_id="x", kind=PO.EXIT, key=K, qty=1, t_order=at("10:05"),
                           execution=BASE["execution@4"]["doc"], ex_ref="execution@4", ex_sha="x", s3=S3,
                           tick_size=0.05, day=D, alert_after=3)

    def test_protection_policy_locked_and_not_configurable_away(self):
        self.assertEqual(POLICY["S11"]["consecutive_expired_exit_attempts"], 3)
        self.assertIn("D8", POLICY["relation_to_D8"])
        for path, v in ((("S11", "auto_flatten"), True), (("trailing_stop", "retroactive_trigger_check"), True),
                        (("trailing_stop", "entry_minute"), "included"), (("S11", "consecutive_expired_exit_attempts"), 0)):
            d = copy.deepcopy(POLICY); d[path[0]][path[1]] = v
            with self.assertRaises(T.PaperConfigError):
                T.validate_protection(d)


class RunRecordTests(unittest.TestCase):
    def test_mode_b_records_exact_versions(self):
        r = RR.identity(mode="B", strategy_ref="lsrr@2", strategy_folder=REAL, paper_folder=PAPER)
        self.assertEqual(r["protective_stop_policy"]["ref"], "paper_protection@1")
        self.assertEqual(r["protective_stop_policy"]["sha256"], T.load(PAPER, "paper_protection", 1)["sha256"])
        self.assertEqual(r["strategy"], {"ref": "lsrr@2", "sha256": BASE["lsrr@2"]["sha256"]})
        self.assertEqual(r["execution"], "none (Mode B: no fills)")

    def test_mode_c_refused_for_lsrr_u4(self):
        with self.assertRaisesRegex(RR.RunRecordError, "U4"):
            RR.identity(mode="C", strategy_ref="lsrr@4", strategy_folder=REAL, paper_folder=PAPER)

    def test_mode_c_needs_depth_execution_matching_policy(self):
        with mock.patch.dict(RR.NO_MODE_C, clear=True):
            r = RR.identity(mode="C", strategy_ref="lsrr@4", strategy_folder=REAL, paper_folder=PAPER)
            self.assertEqual(r["execution"], {"ref": "execution@5", "sha256": E5["sha256"]})
            with self.assertRaises(RR.RunRecordError):
                RR.identity(mode="C", strategy_ref="lsrr@3", strategy_folder=REAL, paper_folder=PAPER)


if __name__ == "__main__":
    unittest.main()
