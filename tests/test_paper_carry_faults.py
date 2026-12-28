"""paper_safety@2 / @3 (2026-12-22): four carry states, user acceptance through a verified review report, the single
`paper acknowledge` action (review, durable acknowledgement, marker deletion), CARRY_OVER clearing, offline paper
CLI. SYNTHETIC feeds, fake clock, no network, Mode A only."""
import dataclasses
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from nse_trader import __main__ as CLI
from nse_trader.live import candles as CB
from nse_trader.live import carry as CY
from nse_trader.live import checkpoint as CK
from nse_trader.live import fault_ack as FA
from nse_trader.live import faults as FT
from nse_trader.live import journal as J
from nse_trader.live import replay as RP
from nse_trader.live import session as SS
from nse_trader.marketdata.models import FeedTick
from nse_trader.simulator.signals import ScriptedSignals
from tests import paper_test_config as PT
from tests.test_paper_safety import D2, FA_OK, SAFETY, at2
from tests.test_paper_session import K, K2, at, candle, ev, quote, scenario, trade

MARKER = "CRITICAL_FAULT"
OK_CHECKS = {c: True for c in SAFETY["s11_reset"]["required_checks"]}


def boom(*a, **k):
    raise RuntimeError("injected exit failure")


class CarryBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    # ---- day 1 variants
    def day1_normal(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:06"))
        return d, d.s.end(at("15:31"))

    def day1_emergency_in_flight(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:02", 10.5))
        d.s.prot.on_quote = boom
        d.play(until=at("10:02", 12))
        assert d.s.emergency["class"] == "F2"
        return d, d.s.end(at("15:31"))

    def day1_emergency_no_exit(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:01"))
        d.s.fault("F3", "test: integrity fault with no exit in flight", at("10:01"))
        return d, d.s.end(at("15:31"))

    def load(self, carry, report=None):
        return SS.load_carry(Path(carry["checkpoint"]), Path(carry["journal"]), acceptance_report=report)

    def prep(self, d, lc, day=D2):
        return SS.prepare_session(lc, OK_CHECKS, policy=SAFETY, day=day,
                                  faults=FA.ack_status(d.runtime, marker=MARKER, journals=[lc["journal"]]))

    def day2(self, d, lc, prep=None, name="day2", paper=None, day=D2):
        t2 = self.root / name
        t2.mkdir()
        kw = dict(d.kw, day=day, journal_path=t2 / "journal.jsonl", run_id=f"p5-{name}")
        if paper is not None:
            kw["paper_folder"] = paper
        return SS.PaperSession(source=ScriptedSignals([]), start=at2("09:00").replace(day=day.day), carry=lc,
                               preparation=self.prep(d, lc, day) if prep is None else prep, **kw)

    @staticmethod
    def bars_and_quote(s, bid=990.0, base=None):
        base = base or at2("09:15")
        for i in range(6):
            for k in (K, K2):
                c = candle(base + timedelta(minutes=i), o=bid)
                s.feed(FeedTick(key=k, mode="full", t_recv=c.start + timedelta(seconds=0.5), i1=c.__class__(
                    c.start, c.open, c.high, c.low, c.close, c.volume, 0.0, 1, False)), c.start + timedelta(seconds=0.5))
        s.feed(quote(K, base + timedelta(minutes=5, seconds=30), bids=((bid, 400),)),
               base + timedelta(minutes=5, seconds=30))

    def user_acknowledges(self, d, lc=None, accept=(), now=None, **kw):
        """`paper acknowledge`: review, durable acknowledgement and marker deletion (confirmed)."""
        return FA.review_and_acknowledge(d.runtime, marker=MARKER, now=now or at2("08:30"),
                                         operator_initiated=kw.pop("operator_initiated", True),
                                         session_running=False, confirm=lambda r: True,
                                         journal=Path(lc["journal"]) if lc else None,
                                         checkpoint=Path(lc["checkpoint"]) if lc else None, accept=accept,
                                         operator="tester", **kw)


# ====================================================================== four carry states

class CarryStateTests(CarryBase):
    def test_exit_outstanding_from_emergency_session_is_never_exited_or_discarded(self):
        d, carry = self.day1_emergency_in_flight()
        lc = self.load(carry)
        st = lc["states"][K]
        self.assertEqual(st["state"], CY.EXIT_OUTSTANDING)
        self.assertTrue(any("still working" in r for r in st["reasons"]), st["reasons"])
        self.assertTrue(lc["ok"])                                               # records agree; not INCONSISTENT
        self.assertFalse(lc["checks"]["no_unresolved_positions"]["ok"])
        prep = self.prep(d, lc)
        self.assertEqual(prep["entry_block"], ["CARRY_BLOCKED", "FAULTS_UNACKNOWLEDGED"])   # S11 was not active
        s = self.day2(d, lc, prep)
        self.assertTrue({"CARRY_BLOCKED", "FAULTS_UNACKNOWLEDGED"} <= set(s.entry_blocks()))
        self.assertEqual(s.prot.exits, {})                                      # no fresh exit replaces it
        self.assertEqual(s.book["positions"][K]["qty"], 100)                    # never discarded
        blk = ev(s, "carry_position_blocked", K)[0]["data"]
        self.assertEqual((blk["state"], blk["replaces_order_id"]), (CY.EXIT_OUTSTANDING, st["replaces_order_id"]))
        s.feed(trade(K, at2("09:30"), 900.0), at2("09:30"))
        s.feed(quote(K, at2("09:30", 1), bids=((899.0, 400),)), at2("09:30", 1))
        (d.runtime / "FLATTEN").write_text("user")
        s.advance(at2("09:31"))
        self.assertEqual((ev(s, "exit_triggered"), ev(s, "order_created")), ([], []))
        self.assertTrue(ev(s, "flatten_skipped", K))
        self.assertEqual(s.book["positions"][K]["qty"], 100)
        carry2 = s.end(at2("15:31"))
        lc3 = self.load(carry2)
        self.assertEqual(lc3["states"][K]["state"], CY.EXIT_OUTSTANDING)        # inherited, never laundered
        self.assertTrue(any("inherited" in r for r in lc3["states"][K]["reasons"]))

    def test_uncertain_from_emergency_without_in_flight_exit(self):
        d, carry = self.day1_emergency_no_exit()
        lc = self.load(carry)
        self.assertEqual(lc["states"][K]["state"], CY.UNCERTAIN)
        self.assertTrue(lc["checks"]["no_unresolved_positions"]["ok"])
        self.assertFalse(lc["checks"]["no_uncertain_position_records"]["ok"])
        s = self.day2(d, lc)
        self.assertIn("CARRY_BLOCKED", s.entry_blocks())
        self.assertEqual(s.prot.exits, {})

    def test_uncertain_without_session_end(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:01", 30))
        d.s._checkpoint(at("10:01", 30))                                        # the process dies here; no end
        lc = SS.load_carry(d.s.ck_path, d.s.journal_path)
        self.assertEqual(lc["states"][K]["state"], CY.UNCERTAIN)
        self.assertIn("no session-end checkpoint", lc["states"][K]["reasons"][0])

    def test_valuation_status_does_not_decide_integrity(self):
        d, carry = self.day1_normal()
        self.assertEqual(carry["valuation_at_end"][K], "UNVALUED")
        self.assertEqual(self.load(carry)["states"][K]["state"], CY.RECONCILED)

    def test_inconsistent_variants_and_their_session(self):
        d, carry = self.day1_normal()
        ck, jp = Path(carry["checkpoint"]), Path(carry["journal"])
        good_ck, good_j = ck.read_bytes(), jp.read_bytes()
        body = CK.read(ck)["body"]
        cases = []
        b = json.loads(json.dumps(body))
        b["book"]["positions"][K]["qty"] = 40
        cases.append(("re-signed checkpoint with another quantity", lambda: CK.write(ck, b), "qty/avg"))
        b2 = dict(json.loads(json.dumps(body)), run_id="other-run")
        cases.append(("foreign checkpoint", lambda: CK.write(ck, b2), "another run"))
        cases.append(("truncated checkpoint", lambda: ck.write_bytes(good_ck[:-30]), "checkpoint"))
        cases.append(("journal edited", lambda: jp.write_bytes(good_j.replace(b'"qty":50', b'"qty":51', 1)),
                      "journal"))

        def append_after():
            J.Journal(jp, run_id=body["run_id"], label="SYNTHETIC").append("kill_seen", {"file": "KILL"},
                                                                          at=at("15:40"))
        cases.append(("journal records after the final checkpoint", append_after, "not on the journal"))
        for name, mutate, hint in cases:
            with self.subTest(name):
                ck.write_bytes(good_ck)
                jp.write_bytes(good_j)
                mutate()
                lc = self.load(carry)
                self.assertEqual(lc["states"][K]["state"], CY.INCONSISTENT, name)
                self.assertFalse(lc["ok"])
                self.assertTrue(any(hint in r for r in lc["states"][K]["reasons"]), (name, lc["states"][K]))
                self.assertFalse(lc["checks"]["no_unresolved_positions"]["ok"])
        ck.write_bytes(good_ck)
        jp.write_bytes(good_j)
        CK.write(ck, b)
        lc = self.load(carry)
        s = self.day2(d, lc)
        self.assertEqual(s.emergency["class"], "F3")
        self.assertTrue({"CARRY_UNVERIFIED", "CARRY_BLOCKED"} <= set(s.entry_blocks()))
        self.assertEqual(s.prot.exits, {})
        loaded = ev(s, "carry_loaded")[0]["data"]
        self.assertEqual(loaded["states"][K]["state"], CY.INCONSISTENT)
        self.assertEqual(loaded["positions_from_journal"], [K])

    def test_replay_detects_duplicate_orders_intents_and_fills(self):
        jp = self.root / "dup.jsonl"
        j = J.Journal(jp, run_id="dup", label="SYNTHETIC")
        t = at("10:00")
        base = {"kind": "entry", "key": K, "requested_qty": 10, "intent_id": "i1"}
        j.append("order_created", dict(base, order_id="o1"), at=t, key=K)
        j.append("order_created", dict(base, order_id="o1"), at=t, key=K)
        j.append("order_created", dict(base, order_id="o2"), at=t, key=K)
        fill = {"order_id": "o1", "qty": 5, "price": 100.0, "charges_increment": 1.0, "intent_id": "i1", "fill_no": 1}
        j.append("fill_partial", fill, at=t, key=K)
        j.append("fill_partial", fill, at=t, key=K)
        j.append("fill", dict(fill, qty=6, fill_no=3), at=t, key=K)
        u = RP.reconstruct(jp)["uniqueness"]
        self.assertTrue(any("created twice" in x for x in u))
        self.assertTrue(any("two entry orders" in x for x in u))
        self.assertTrue(any("out of sequence or duplicated" in x for x in u))
        self.assertTrue(any("exceeds the order" in x for x in u))


# ====================================================================== user acceptance

class AcceptanceTests(CarryBase):
    def test_accepted_outstanding_exit_becomes_reconciled_and_exits(self):
        d, carry = self.day1_emergency_in_flight()
        lc0 = self.load(carry)
        old = lc0["states"][K]["replaces_order_id"]
        r = self.user_acknowledges(d, lc0, accept=[K])
        self.assertEqual(r["accepted"][K]["qty"], 100)
        self.assertTrue(r["marker_deleted"])
        lc = self.load(carry, report=Path(r["report"]))
        st = lc["states"][K]
        self.assertEqual((st["state"], st["user_accepted"]), (CY.RECONCILED, True))
        self.assertEqual(lc["acceptance_problems"], [])
        prep = self.prep(d, lc)
        self.assertEqual(prep["entry_block"], [])
        s = self.day2(d, lc, prep)
        self.assertEqual((s.carry_pending[K]["replaces_order_id"], s.carry_pending[K]["user_accepted"]), (old, True))
        self.bars_and_quote(s)
        o = s.prot.closed_exits[-1]
        self.assertEqual((o.label["replaces_order_id"], o.label["user_accepted"]), (old, True))
        self.assertNotIn(K, s.book["positions"])
        self.assertNotIn("CARRY_OVER", s.entry_blocks())

    def test_acceptance_refusals(self):
        d, carry = self.day1_emergency_in_flight()
        lc0 = self.load(carry)
        with self.assertRaises(FA.AckError):
            self.user_acknowledges(d, lc0, accept=[K], operator_initiated=False)
        with self.assertRaises(FA.AckError):
            self.user_acknowledges(d, lc0, accept=[K2])
        self.assertTrue((d.runtime / MARKER).exists())                          # refusals keep the marker
        r = self.user_acknowledges(d, lc0, accept=[K], now=at2("08:01"))
        rp = Path(r["report"])
        r["report"] = FA.read_report(rp)["report"]
        good = rp.read_bytes()
        rp.write_bytes(good.replace(b'"qty":100', b'"qty":90', 1))              # tampered report
        lc = self.load(carry, report=rp)
        self.assertEqual(lc["states"][K]["state"], CY.EXIT_OUTSTANDING)
        self.assertIn("fails verification", lc["acceptance_problems"][0])
        rep = json.loads(json.dumps(r["report"]))
        rep["checkpoint"]["sha256"] = "0" * 64                                   # re-signed, bound elsewhere
        CK.write(rp, rep, kind=FA.REPORT_KIND)
        self.assertIn("not bound", self.load(carry, report=rp)["acceptance_problems"][0])
        rep = json.loads(json.dumps(r["report"]))
        rep["accepted"][K]["qty"] = 90                                          # re-signed with other values
        CK.write(rp, rep, kind=FA.REPORT_KIND)
        lc = self.load(carry, report=rp)
        self.assertEqual(lc["states"][K]["state"], CY.EXIT_OUTSTANDING)
        self.assertIn("differ from the journal replay", lc["acceptance_problems"][0])
        ck = Path(carry["checkpoint"])
        ck.write_bytes(ck.read_bytes()[:-20])                                   # INCONSISTENT: never acceptable
        with self.assertRaises(FA.AckError):
            self.user_acknowledges(d, lc0, accept=[K], now=at2("08:02"))
        self.assertTrue(lc0["states"][K]["state"] in CY.ACCEPTABLE)


# ====================================================================== CARRY_OVER until flat and reconciled

class CarryOverClearTests(CarryBase):
    def test_clears_when_flat_and_reconciled_without_any_monitor(self):
        d, carry = self.day1_normal()
        s = self.day2(d, self.load(carry))
        self.assertIn("CARRY_OVER", s.entry_blocks())
        self.bars_and_quote(s)
        self.assertNotIn(K, s.book["positions"])
        self.assertNotIn("CARRY_OVER", s.entry_blocks())
        self.assertTrue(any(r["data"]["rule"] == "CARRY_OVER" for r in ev(s, "entry_block_cleared")))

    def test_reconciliation_failure_at_clear_is_f3(self):
        d, carry = self.day1_normal()
        s = self.day2(d, self.load(carry))
        s.book["costs_paid"] += 1.0                                             # state no longer matches the journal
        self.bars_and_quote(s)
        self.assertEqual(s.emergency["class"], "F3")
        self.assertIn("CARRY_OVER", s.entry_blocks())

    def test_real_config_has_no_configuration_entry_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            dd = scenario(tmp)
            self.assertEqual(dd.s.entry_blocks(), [])


# ====================================================================== B6: scheduled carry exit, protective stop

class CarryExitScheduleTests(CarryBase):
    """paper_safety@4 (B6, 2026-12-22): stop active from 09:15; scheduled exit on participation evidence or 09:25."""

    def start(self):
        d, carry = self.day1_normal()
        lc = self.load(carry)
        self.stop = lc["body"]["book"]["positions"][K]["stop"]
        s = self.day2(d, lc)
        self.kw = dict(d.kw, day=D2, journal_path=self.root / "day2" / "journal.jsonl", run_id="p5-day2")
        return d, s

    @staticmethod
    def bars(s, first, n, v=10_000, px=990.0):
        for i in range(n):
            for k in (K, K2):
                c = candle(first + timedelta(minutes=i), o=px, v=v)
                s.feed(FeedTick(key=k, mode="full", t_recv=c.start + timedelta(seconds=0.5), i1=c.__class__(
                    c.start, c.open, c.high, c.low, c.close, c.volume, 0.0, 1, False)), c.start + timedelta(seconds=0.5))

    @staticmethod
    def exit_orders(s):
        return [r for r in ev(s, "order_created", K) if r["data"]["kind"] == "exit"]

    def restart(self, now):
        return SS.PaperSession(source=ScriptedSignals([]), start=now, resume={
            "checkpoint": self.root / "day2" / "checkpoint.json", "operator_initiated": True}, **self.kw)

    def test_stop_active_from_0915_and_pre_open_prints_ignored(self):
        d, s = self.start()
        self.assertEqual(s.prot.exits, {})
        self.assertIsNone(s.prot.positions[K].frozen)
        s.feed(trade(K, at2("09:08"), self.stop - 5), at2("09:08"))             # pre-open auction print
        self.assertEqual(s.prot.exits, {})
        s.feed(trade(K, at2("09:16"), self.stop + 1), at2("09:16"))             # above the stop
        self.assertEqual(s.prot.exits, {})
        self.assertIn(K, s.carry_pending)

    def test_stop_trigger_starts_protective_exit_and_supersedes_the_schedule(self):
        d, s = self.start()
        s.feed(trade(K, at2("09:16"), self.stop - 0.5), at2("09:16"))
        o = s.prot.exits[K]                                                     # immediately, ordinary exit
        self.assertEqual((o.reason, o.t_order), ("stop", at2("09:16")))
        self.assertEqual((o.label["kind"], o.label["trigger"], o.label["from_day"]), ("CARRY_OVER", "stop",
                                                                                     "2026-12-21"))
        self.assertEqual(s.carry_pending, {})
        self.assertEqual(ev(s, "carry_exit_superseded", K)[0]["data"]["by_order"], o.id)
        s.advance(at2("09:16", 16))                                             # no quote: ordinary S11 counting
        self.assertEqual([r["data"]["consecutive_expired"] for r in ev(s, "order_expired", K)], [1, 2, 3])
        self.assertTrue(ev(s, "exit_alert", K))
        self.assertIn("S11", s.entry_blocks())
        self.bars(s, at2("09:17"), 6)                                           # evidence, then the deadline
        s.advance(at2("09:26"))
        self.assertEqual(len(self.exit_orders(s)), 1)                           # never a second exit
        self.assertEqual(ev(s, "carry_exit_started"), [])

    def test_scheduled_exit_starts_on_the_fifth_final_bar(self):
        d, s = self.start()
        self.bars(s, at2("09:15"), 5)                                           # 09:15-09:18 final at 09:19:00.5
        self.assertEqual(s.prot.exits, {})
        self.bars(s, at2("09:20"), 1)                                           # 09:19 final: five bars
        o = s.prot.exits[K]
        self.assertEqual((o.reason, o.t_order, o.label["trigger"]),
                         ("CARRY_OVER_EXIT", at2("09:20", 0.5), "participation_evidence"))
        st = ev(s, "carry_exit_started", K)[0]["data"]
        self.assertEqual(st["participation_cap"], 1000)                         # 10 % of 10,000
        self.assertEqual(ev(s, "order_expired", K), [])                         # counting starts at the order

    def test_deadline_start_without_evidence_no_fabricated_fill_then_s11(self):
        d, s = self.start()
        s.advance(at2("09:24", 59))
        self.assertEqual(s.prot.exits, {})
        s.advance(at2("09:25"))
        o = s.prot.exits[K]
        self.assertEqual((o.t_order, o.label["trigger"]), (at2("09:25"), "deadline"))
        self.assertIsNone(ev(s, "carry_exit_started", K)[0]["data"]["participation_cap"])
        s.feed(quote(K, at2("09:25", 1), bids=((990.0, 4000),)), at2("09:25", 1))   # deep quote, no evidence
        self.assertEqual((s.book["positions"][K]["qty"], o.filled), (50, 0))
        s.advance(at2("09:25", 16))
        self.assertEqual(max(r["data"]["consecutive_expired"] for r in ev(s, "order_expired", K)), 3)
        self.assertIn("S11", s.entry_blocks())
        self.assertEqual(ev(s, "fill") + ev(s, "fill_partial"), [])

    def test_capacity_limits_still_apply(self):
        d, s = self.start()
        self.bars(s, at2("09:15"), 6, v=0)                                      # evidence, but zero volume
        o = s.prot.exits[K]
        self.assertEqual(ev(s, "carry_exit_started", K)[0]["data"]["participation_cap"], 0)
        s.feed(quote(K, at2("09:20", 1), bids=((990.0, 4000),)), at2("09:20", 1))
        self.assertEqual(o.filled, 0)
        with tempfile.TemporaryDirectory() as tmp:                              # evidence with a small cap
            self.root = Path(tmp)
            d2, s2 = self.start_in(tmp)
            self.bars(s2, at2("09:15"), 6, v=200)                               # cap = 20 shares per minute
            s2.feed(quote(K, at2("09:20", 1), bids=((990.0, 4000),)), at2("09:20", 1))
            self.assertEqual(s2.prot.exits[K].filled, 20)
            self.assertEqual(s2.book["positions"][K]["qty"], 30)

    def start_in(self, tmp):
        d = scenario(tmp)
        d.play(until=at("10:06"))
        carry = d.s.end(at("15:31"))
        lc = self.load(carry)
        return d, self.day2(d, lc)

    def test_flatten_while_waiting_gives_one_exit(self):
        d, s = self.start()
        (d.runtime / "FLATTEN").write_text("user")
        s.advance(at2("09:16"))
        o = s.prot.exits[K]
        self.assertEqual(o.label["kind"], "CARRY_OVER")
        self.assertEqual(s.carry_pending, {})
        s.feed(trade(K, at2("09:16", 30), self.stop - 1), at2("09:16", 30))
        self.bars(s, at2("09:17"), 6)
        s.advance(at2("09:26"))
        self.assertEqual(len(self.exit_orders(s)), 1)
        self.assertEqual(sum(1 for x in s.orders.values() if x.kind == "exit" and x.key == K and x.open), 1)

    def test_restart_restores_waiting_carry_and_protects_on_first_trade(self):
        d, s = self.start()
        s.advance(at2("09:17"))
        s2 = self.restart(at2("09:17", 30))
        self.assertIsNone(s2.emergency)
        self.assertIn("RESTART_D17", s2.entry_blocks())
        self.assertIn(K, s2.carry_pending)
        self.assertEqual(s2.prot.exits, {})
        self.assertIsNone(s2.prot.positions[K].frozen)
        s2.feed(trade(K, at2("09:18"), self.stop - 2), at2("09:18"))           # already beyond: no crossing needed
        self.assertEqual(s2.prot.exits[K].reason, "stop")
        self.assertEqual(s2.carry_pending, {})

    def test_restart_waiting_then_deadline_never_backdated(self):
        d, s = self.start()
        s.advance(at2("09:24"))
        s2 = self.restart(at2("09:26"))                                         # down across the deadline
        self.assertEqual(s2.prot.exits, {})
        s2.advance(at2("09:26", 1))
        self.assertEqual(s2.prot.exits[K].t_order, at2("09:26", 1))
        self.assertEqual(ev(s2, "order_expired", K), [])

    def test_restart_restores_started_exits_without_duplicates(self):
        for how in ("scheduled", "protective"):
            with self.subTest(how):
                self.tearDown()
                self.setUp()
                d, s = self.start()
                if how == "scheduled":
                    s.advance(at2("09:25"))
                else:
                    s.feed(trade(K, at2("09:16"), self.stop - 0.5), at2("09:16"))
                    s.advance(at2("09:17"))
                oid = s.prot.exits[K].id
                s2 = self.restart(s.cycle_minute + timedelta(seconds=30))
                self.assertIsNone(s2.emergency, ev(s2, "restart_recovery"))
                self.assertEqual((s2.prot.exits[K].id, s2.carry_pending), (oid, {}))
                self.assertEqual(s2.prot.exits[K].attempt_start, s.cycle_minute + timedelta(seconds=30))
                s2.advance(at2("09:27"))
                self.assertEqual(len([o for o in s2.orders.values() if o.kind == "exit" and o.key == K]), 1)

    def test_checkpoint_with_both_states_fails_closed(self):
        d, s = self.start()
        s.advance(at2("09:25"))
        ck = self.root / "day2" / "checkpoint.json"
        body = CK.read(ck)["body"]
        body["carry_pending"] = {K: {"kind": "CARRY_OVER"}}
        CK.write(ck, body)
        s2 = self.restart(at2("09:25", 30))
        self.assertEqual(s2.emergency["class"], "F3")


# ====================================================================== restart: stale and out-of-order feed records

class RestartFeedTests(CarryBase):
    """After a restart, records stamped before recovery never update candles, triggers, fills or valuation."""
    start, restart = CarryExitScheduleTests.start, CarryExitScheduleTests.restart
    bars = staticmethod(CarryExitScheduleTests.bars)

    @staticmethod
    def late_trade(px, ltt, recv):
        return FeedTick(key=K, mode="full", t_recv=recv, ltp=px, ltt=ltt, ltq=10)

    def test_delayed_pre_recovery_trade_cannot_trigger_the_stop(self):
        d, s = self.start()
        s.advance(at2("09:17"))
        s2 = self.restart(at2("09:17", 30))
        self.assertEqual(s2.recovered_at, at2("09:17", 30))
        self.assertTrue(ev(s2, "restart_recovery")[-1]["data"]["feed_cutoff"].startswith("2026-12-22T09:17:30.000"))
        s2.feed(self.late_trade(self.stop - 2, at2("09:17", 20), at2("09:17", 31)), at2("09:17", 31))
        s2.feed(self.late_trade(self.stop - 2, at2("09:17", 25), at2("09:17", 29)), at2("09:17", 32))
        self.assertEqual(s2.prot.exits, {})
        self.assertIsNone(s2.prot.positions[K].frozen)
        self.assertEqual([r["data"]["parts"] for r in ev(s2, "stale_feed_ignored", K)],
                         [["trade"], ["trade", "depth", "i1"]])
        self.assertIn(K, s2.carry_pending)
        s2.feed(trade(K, at2("09:17", 33), self.stop + 1), at2("09:17", 33))   # valid, above the stop
        self.assertEqual(s2.prot.exits, {})
        s2.feed(trade(K, at2("09:17", 34), self.stop - 2), at2("09:17", 34))   # valid, beyond: protects
        self.assertEqual(s2.prot.exits[K].reason, "stop")
        self.assertIn("RESTART_D17", s2.entry_blocks())

    def test_pre_recovery_bars_and_ticks_never_update_candles(self):
        d, s = self.start()
        s.advance(at2("09:17"))
        s2 = self.restart(at2("09:17", 10))
        st = s2.builder.k[K]
        self.assertEqual([s2.builder.status(K, at2(m)) for m in ("09:16", "09:17")], [CB.UNAVAILABLE] * 2)
        gap = [r["data"]["minute"][11:16] for r in ev(s2, "candle_unavailable", K)
               if "restart" in r["data"]["detail"]]
        self.assertEqual(gap, ["09:16", "09:17"])

        def bar(m, recv, o=990.0, v=10_000):
            c = candle(at2(m), o=o, v=v)
            s2.feed(FeedTick(key=K, mode="full", t_recv=recv, i1=c.__class__(
                c.start, c.open, c.high, c.low, c.close, c.volume, 0.0, 1, False)), recv)

        bar("09:16", at2("09:17", 11))                                         # ended before recovery
        bar("09:17", at2("09:17", 40))                                         # covers recovery: discarded too
        bar("09:17", at2("09:18", 0.5))
        s2.feed(FeedTick(key=K, mode="full", t_recv=at2("09:17", 12), ltp=990.0, ltt=at2("09:17", 5), ltq=10,
                         vtt=1000), at2("09:17", 12))                              # delayed trade
        s2.feed(FeedTick(key=K, mode="full", t_recv=at2("09:17", 13), ltp=990.0, ltt=at2("09:17", 12.5), ltq=10,
                         vtt=1010), at2("09:17", 13))                              # valid, in the recovery minute
        self.assertNotIn(at2("09:17"), st.i1)
        self.assertEqual(st.ticks.get(at2("09:17"), []), [])                    # never reconstructed
        self.assertEqual([r["data"]["parts"] for r in ev(s2, "stale_feed_ignored", K)],
                         [["i1"], ["i1"], ["i1"], ["trade"]])
        self.assertEqual(ev(s2, "candle_late", K), [])
        bar("09:18", at2("09:18", 30))                                         # next complete minute: normal
        bar("09:19", at2("09:19", 0.5))
        s2.advance(at2("09:19", 30))
        self.assertEqual(s2.builder.status(K, at2("09:18")), CB.FINAL)
        self.assertEqual([c.start for c in s2.final[K] if c.start >= at2("09:16")], [at2("09:18")])
        self.assertIsNone(s2._cap(K, at2("09:19", 30)))                         # no evidence from the gap

    def exit_after_restart(self):
        d, s = self.start()
        self.bars(s, at2("09:15"), 6)                                            # scheduled exit at 09:20:00.5
        oid = s.prot.exits[K].id
        s2 = self.restart(at2("09:20", 10))
        self.assertEqual(s2.prot.exits[K].id, oid)
        return s2

    def test_stale_quote_cannot_fill_or_value(self):
        s2 = self.exit_after_restart()
        s2.feed(quote(K, at2("09:20", 10.3), bids=((990.0, 400),), ltt=at2("09:20", 9.9)), at2("09:20", 10.3))
        self.assertEqual((s2.prot.exits[K].filled, s2.book["positions"][K]["qty"]), (0, 50))
        self.assertNotIn("bid", s2.val.get(K, {}))
        self.assertEqual(ev(s2, "stale_feed_ignored", K)[-1]["data"]["parts"], ["trade", "depth"])
        s2.feed(quote(K, at2("09:20", 11), bids=((990.0, 400),)), at2("09:20", 11))
        self.assertNotIn(K, s2.book["positions"])

    def test_duplicate_and_out_of_order_records_after_restart(self):
        s2 = self.exit_after_restart()
        t1 = at2("09:20", 11)
        q = quote(K, t1, bids=((990.0, 30),), ltt=t1 - timedelta(milliseconds=200))
        s2.feed(q, t1)
        left = s2.book["positions"][K]["qty"]
        self.assertTrue(0 < left < 50)                                          # partial: displayed depth limit
        s2.feed(dataclasses.replace(q, t_recv=t1 + timedelta(milliseconds=100)), t1 + timedelta(milliseconds=100))
        self.assertEqual(s2.book["positions"][K]["qty"], left)                    # duplicate: depth not reused
        s2.feed(quote(K, at2("09:20", 11.5), bids=((990.0, 400),), ltt=t1 - timedelta(seconds=1)),
                at2("09:20", 11.5))                                             # older than the last used quote
        self.assertEqual(s2.book["positions"][K]["qty"], left)
        self.assertEqual(ev(s2, "stale_feed_ignored", K)[-1]["data"]["rule"], "quote out of order")
        for _ in range(2):                                                      # duplicate trade: one exit only
            s2.feed(trade(K, at2("09:20", 12), self.stop - 5), at2("09:20", 12))
        s2.feed(quote(K, at2("09:20", 13), bids=((990.0, 400),)), at2("09:20", 13))
        self.assertNotIn(K, s2.book["positions"])
        self.assertEqual(len([o for o in s2.orders.values() if o.kind == "exit" and o.key == K]), 1)


# ====================================================================== fault acknowledgement and the marker

class FaultAckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.rt = Path(self.tmp.name) / "runtime"
        self.rt.mkdir()
        self.rec = FT.FaultRecorder(self.rt, sinks=[])

    def tearDown(self):
        self.tmp.cleanup()

    def st(self, journals=()):
        return FA.ack_status(self.rt, marker=MARKER, journals=journals)

    def fault(self, cls="F2", t=None):
        return self.rec.record({"class": cls, "condition": "test"}, t or at("10:00"))

    def ack(self, t=None, journal=None, confirm=True, **kw):
        return FA.review_and_acknowledge(self.rt, marker=MARKER, now=t or at("16:00"),
                                         operator_initiated=kw.pop("operator_initiated", True),
                                         session_running=kw.pop("session_running", False),
                                         confirm=lambda r: confirm, journal=journal, operator="tester", **kw)

    def files(self):
        return sorted(p.name for d in (FA.REPORTS, FA.ACKS) for p in (self.rt / d).glob("*.json")
                      if (self.rt / d).is_dir())

    def test_full_cycle_writes_ack_before_deleting_marker(self):
        self.assertTrue(self.st()["ok"])
        self.fault()
        s = self.st()
        self.assertFalse(s["ok"])
        self.assertEqual(len(s["unacknowledged"]), 1)
        seen = {}

        def confirm(report):
            seen["to_ack"] = report["to_acknowledge"]["fault_records"]
            seen["marker_at_confirm"] = (self.rt / MARKER).exists()
            return True
        a = FA.review_and_acknowledge(self.rt, marker=MARKER, now=at("16:00"), operator_initiated=True,
                                      session_running=False, confirm=confirm, operator="tester")
        self.assertEqual(len(seen["to_ack"]), 1)
        self.assertTrue(seen["marker_at_confirm"])
        self.assertTrue(a["marker_deleted"])
        self.assertFalse((self.rt / MARKER).exists())
        body = CK.read(Path(a["acknowledgement"]), kind=FA.ACK_KIND)["body"]
        self.assertEqual((body["operator"], body["acknowledged_at"][:16]), ("tester", "2026-12-21T16:00"))
        self.assertIn("F2", body["marker_before"])
        self.assertEqual(body["report"]["sha256"], a["report_sha256"])
        self.assertTrue(self.st()["ok"])
        self.fault("F1", at("11:00"))                                           # a newly recorded fault
        s = self.st()
        self.assertFalse(s["ok"])
        self.assertTrue((self.rt / MARKER).exists())
        self.assertEqual(len(s["unacknowledged"]), 1)

    def test_refusals_write_nothing_and_keep_the_marker(self):
        with self.assertRaises(FA.AckError):
            self.ack()                                                          # nothing to acknowledge
        self.fault()
        for kw in ({"confirm": False}, {"operator_initiated": False}, {"session_running": True}):
            with self.subTest(kw), self.assertRaises(FA.AckError):
                self.ack(**kw)
            self.assertTrue((self.rt / MARKER).exists())
            self.assertEqual(self.files(), [])
        self.assertFalse(self.st()["ok"])

    def test_write_or_deletion_failure_keeps_entries_blocked(self):
        self.fault()
        real = FA._signed_write

        def no_ack(path, kind, body):
            if kind == FA.ACK_KIND:
                raise FA.AckError("disk full")
            return real(path, kind, body)
        with mock.patch.object(FA, "_signed_write", no_ack), self.assertRaises(FA.AckError):
            self.ack()
        self.assertTrue((self.rt / MARKER).exists())
        self.assertFalse(self.st()["ok"])
        with mock.patch.object(FA.os, "remove", side_effect=OSError("locked")), self.assertRaises(FA.AckError):
            self.ack(t=at("16:01"))
        self.assertTrue((self.rt / MARKER).exists())
        s = self.st()
        self.assertEqual(len(s["problems"]), 1)
        self.assertIn("marker is still present", s["problems"][0])
        a = self.ack(t=at("16:02"))                                             # run again: only the deletion is left
        self.assertIsNone(a["acknowledgement"])
        self.assertTrue(a["marker_deleted"])
        self.assertTrue(self.st()["ok"])

    def test_missing_corrupted_and_inconsistent_markers(self):
        self.fault()
        good = (self.rt / MARKER).read_bytes()
        (self.rt / MARKER).unlink()
        self.assertTrue(any("marker missing" in p for p in self.st()["problems"]))
        (self.rt / MARKER).write_bytes(b"\xff\xfe garbage")
        self.assertTrue(any("corrupted" in p for p in self.st()["problems"]))
        with self.assertRaises(FA.AckError):
            self.ack()
        self.assertTrue((self.rt / MARKER).exists())
        (self.rt / MARKER).write_text("2026-12-21T10:00:00+05:30 F2 20261221T100000000000-F9.json\n")
        self.assertTrue(any("not a fault record (inconsistent)" in p for p in self.st()["problems"]))
        with self.assertRaises(FA.AckError):
            self.ack()
        (self.rt / MARKER).write_bytes(good)
        self.ack()
        (self.rt / MARKER).write_text("garbage")
        self.assertFalse(self.st()["ok"])
        with tempfile.TemporaryDirectory() as t2:
            (Path(t2) / MARKER).write_text("2026-12-21T10:00:00+05:30 F2 x.json\n")
            s = FA.ack_status(Path(t2), marker=MARKER)
            self.assertTrue(any("without any fault record" in p for p in s["problems"]))

    def test_report_and_acknowledgement_tampering(self):
        self.fault()
        a = self.ack()
        self.assertTrue(self.st()["ok"])
        rp, ap = Path(a["report"]), Path(a["acknowledgement"])
        good_r, good_a = rp.read_bytes(), ap.read_bytes()
        rp.write_bytes(good_r.replace(b"F2", b"F5"))                            # edited report
        self.assertTrue(any("fails verification" in p for p in self.st()["problems"]))
        with self.assertRaises(FA.AckError):
            self.ack(t=at("16:05"))                                             # earlier acknowledgements verified
        rep = json.loads(good_r.decode("utf-8"))["body"]
        rep["note"] = "rewritten"
        CK.write(rp, rep, kind=FA.REPORT_KIND)                                  # re-signed report: SHA changed
        self.assertTrue(any("report changed after acknowledgement" in p for p in self.st()["problems"]))
        rp.write_bytes(good_r)
        ap.write_bytes(good_a.replace(b"acknowledged_at", b"acknowledged_by"))  # edited acknowledgement
        self.assertFalse(self.st()["ok"])
        body = json.loads(good_a.decode("utf-8"))["body"]
        body["fault_records"].append({"name": "other.json", "file_sha256": "0" * 64})
        CK.write(ap, body, kind=FA.ACK_KIND)                                    # covers a fault its report lacks
        self.assertTrue(any("does not list" in p for p in self.st()["problems"]))
        ap.write_bytes(good_a)
        self.assertTrue(self.st()["ok"])

    def test_unverifiable_fault_record_is_never_acknowledged(self):
        self.fault()
        f = next((self.rt / FA.RECORDS).glob("*.json"))
        f.write_bytes(f.read_bytes().replace(b'"F2"', b'"F5"'))
        self.assertFalse(self.st()["records"][0]["verified"])
        with self.assertRaises(FA.AckError) as e:
            self.ack()
        self.assertIn("never acknowledged blindly", str(e.exception))
        self.assertTrue((self.rt / MARKER).exists())
        self.assertEqual(self.files(), [])
        self.assertFalse(self.st()["ok"])

    def test_journal_fault_without_durable_record_and_broken_journal(self):
        jp = Path(self.tmp.name) / "j.jsonl"
        J.Journal(jp, run_id="r1", label="SYNTHETIC").append(
            "fault_record_failed", {"class": "F5", "path": None, "problem": "disk full"}, at=at("10:00"))
        s = self.st([jp])
        self.assertFalse(s["ok"])
        self.assertEqual(s["unacknowledged"], ["r1:1"])
        good = jp.read_bytes()
        jp.write_bytes(good.replace(b"disk full", b"disk fine"))
        with self.assertRaises(FA.AckError):
            self.ack(journal=jp)
        jp.write_bytes(good)
        a = self.ack(journal=jp)
        self.assertFalse(a["marker_deleted"])                                   # there was no marker
        self.assertTrue(self.st([jp])["ok"])

    def test_session_start_blocks_entries_on_unacknowledged_faults(self):
        with tempfile.TemporaryDirectory() as tmp:
            FT.FaultRecorder(Path(tmp) / "runtime", sinks=[]).record({"class": "F2", "condition": "earlier"},
                                                                     at("09:00"))
            d = scenario(tmp)
            self.assertIn("FAULTS_UNACKNOWLEDGED", d.s.entry_blocks())
            self.assertTrue(d.s.blocks["FAULTS_UNACKNOWLEDGED"]["session_long"])
            st = ev(d.s, "fault_acknowledgement_status")[0]["data"]
            self.assertFalse(st["ok"])
            d.play(until=at("10:01"))
            self.assertEqual(ev(d.s, "order_created"), [])


# ====================================================================== offline CLI

class PaperCliTests(unittest.TestCase):
    def run_cli(self, *argv, tty=False, answer=""):
        out = io.StringIO()
        with mock.patch.object(CLI, "_interactive", return_value=tty), \
                mock.patch("builtins.input", return_value=answer), redirect_stdout(out):
            code = CLI.main(list(argv) + ["--now", "2026-12-22 16:00"])
        return code, json.loads(out.getvalue())

    def test_status_and_single_acknowledge(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = Path(tmp)
            code, env = self.run_cli("paper", "status", "--runtime", tmp)
            self.assertEqual((code, env["data"]["faults_acknowledged"]), (0, True))
            FT.FaultRecorder(rt, sinks=[]).record({"class": "F2", "condition": "x"}, at("10:00"))
            code, env = self.run_cli("paper", "status", "--runtime", tmp)
            self.assertEqual((code, env["ok"]), (1, True))
            code, env = self.run_cli("paper", "acknowledge", "--runtime", tmp)
            self.assertEqual(code, 2)
            self.assertIn("interactive terminal", env["errors"][0])
            with mock.patch("sys.stderr", io.StringIO()):
                code, env = self.run_cli("paper", "acknowledge", "--runtime", tmp, tty=True, answer="no")
            self.assertEqual(code, 2)
            self.assertTrue((rt / MARKER).exists())
            with mock.patch("sys.stderr", io.StringIO()) as shown:
                code, env = self.run_cli("paper", "acknowledge", "--runtime", tmp, tty=True,
                                         answer="I HAVE REVIEWED THE REPORT")
            self.assertEqual(code, 0, env)
            self.assertIn("to_acknowledge", shown.getvalue())                   # the report was shown first
            self.assertTrue(env["data"]["marker_deleted"])
            self.assertFalse((rt / MARKER).exists())
            self.assertEqual(self.run_cli("paper", "status", "--runtime", tmp)[0], 0)
            with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
                self.run_cli("paper", "review", "--runtime", tmp)              # merged into acknowledge


if __name__ == "__main__":
    unittest.main()
