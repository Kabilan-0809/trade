"""P5 offline: session safety and recovery (paper_safety@4). SYNTHETIC feeds, fake clock, no network, Mode A only."""
import json
import os
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path

from nse_trader.clock import IST
from nse_trader.live import candles as CB
from nse_trader.live import checkpoint as CK
from nse_trader.live import fault_ack as FA
from nse_trader.live import faults as FT
from nse_trader.live import journal as J
from nse_trader.live import replay as RP
from nse_trader.live import run_record as RR
from nse_trader.live import session as SS
from nse_trader.live import session_report as SR
from nse_trader.live import thresholds as T
from nse_trader.live import valuation as V
from nse_trader.marketdata.models import FeedTick
from nse_trader.simulator.signals import STRATEGY_MODULES, ScriptedSignals
from tests import paper_test_config as PT
from tests.sim_fixtures import BASE, REAL
from tests.test_lsrr_simulator import lsig
from tests.test_paper_session import (D, K, K2, PAPER, Driver, at, candle, ev, quote, scenario, trade)

SAFETY = T.load(PAPER, "paper_safety", 4)["doc"]
FA_OK = {"ok": True, "problems": [], "unacknowledged": []}
S3 = T.load(PAPER, "paper_thresholds", 1)["doc"]["safety"]["S3"]
D2 = date(2026, 12, 22)
LIVE = Path(__file__).resolve().parent.parent / "nse_trader" / "live"


def at2(hhmm: str, sec: float = 0.0) -> datetime:
    return datetime.combine(D2, time(int(hhmm[:2]), int(hhmm[3:])), IST) + timedelta(seconds=sec)


def jrecs(path, name=None, key=None):
    return [r for r in J.read(Path(path))["records"] if (name is None or r["event"] == name) and
            (key is None or r.get("key") == key)]


def restart(d: Driver, now: datetime, *, checkpoint=None, operator=True) -> SS.PaperSession:
    kw = dict(d.kw)
    return SS.PaperSession(source=ScriptedSignals(d.signals), start=now, resume={
        "checkpoint": checkpoint or Path(d.tmp) / "checkpoint.json", "operator_initiated": operator}, **kw)


def play_into(d: Driver, s: SS.PaperSession, until: datetime) -> None:
    rest = []
    for when, t in sorted(d.events, key=lambda x: x[0]):
        if when > until:
            rest.append((when, t))
        else:
            s.feed(t, when)
    d.events = rest
    s.advance(until)


# ====================================================================== configuration

class SafetyConfigTests(unittest.TestCase):
    def test_real_config_v3_simplified_and_locked(self):
        for v in (1, 2, 3):
            self.assertFalse((PAPER / f"paper_safety.v{v}.json").exists())    # superseded, never used by a run
        r = T.load(PAPER, "paper_safety", 4)
        self.assertEqual(r["ref"], "paper_safety@4")
        self.assertEqual(r["sha256"], "cb49111645bd6c128f856698d6a747acfc0d61652b5d96e5e6362b3b1f5e6b56")
        doc = r["doc"]
        self.assertEqual(set(doc["faults"]["classes"]), {"F1", "F2", "F3", "F4", "F5"})
        self.assertTrue(all(c["group"] == "emergency" for c in doc["faults"]["classes"].values()))
        for gone in ("thresholds", "contained_requires", "supervisor_mechanism"):
            self.assertNotIn(gone, doc["faults"])
        self.assertFalse(doc["faults"]["health"]["hung_process_detection"])
        self.assertEqual(doc["valuation"]["states"], ["VALUED", "UNVALUED"])
        self.assertEqual(doc["valuation"]["fallbacks"], "none")
        self.assertNotIn("monitoring_chain_current", doc["restart"]["requires"])
        self.assertNotIn("clear_requires_protection_status", doc["carry_over"])
        self.assertEqual(doc["restart"]["policy"], "D17_strict")
        self.assertFalse(doc["s11_reset"]["same_session_reset"])
        self.assertFalse(doc["controls"]["broker_routes"])
        self.assertFalse(hasattr(T, "unresolved"))
        ident = RR.identity(mode="A", strategy_ref="lsrr@4", strategy_folder=REAL, paper_folder=PAPER)
        self.assertEqual(ident["paper_safety"], {"ref": "paper_safety@4", "sha256": r["sha256"]})

    def test_validator_checks_shape_lock_checks_content(self):
        for path in T.SAFETY_REQUIRED:
            doc = json.loads(json.dumps(SAFETY))
            del doc[path[0]][path[1]]
            with self.assertRaises(T.PaperConfigError, msg=str(path)):
                T.validate_safety(doc)
        doc = json.loads(json.dumps(SAFETY))
        doc["faults"]["classes"]["F5"]["group"] = "contained"
        with self.assertRaises(T.PaperConfigError):
            T.validate_safety(doc)
        with tempfile.TemporaryDirectory() as tmp:                            # any edit fails the lock
            folder = PT.make_folder(Path(tmp))
            f = folder / "paper_safety.v4.json"
            doc = json.loads(f.read_text(encoding="utf-8"))
            doc["s11_reset"]["same_session_reset"] = True
            f.write_text(json.dumps(doc), encoding="utf-8")
            with self.assertRaises(T.PaperConfigError):
                T.load(folder, "paper_safety", 4)

    def test_real_config_allows_entries_and_health_is_in_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = scenario(tmp)
            self.assertEqual(d.s.health()["state"], SS.HEALTHY)
            self.assertNotIn("unresolved_values", ev(d.s, "session_started")[0]["data"])
            d.play(until=at("10:00", 5))
            self.assertTrue(ev(d.s, "order_created", K))                      # nothing config-blocks entries
            self.assertEqual(d.s.health()["state"], SS.DEGRADED)               # VALUATION / DAILY_LOSS_UNKNOWN
            self.assertEqual(d.s.summary()["health"], SS.DEGRADED)
            d.s.fault("F4", "injected", at("10:00", 6))
            self.assertEqual(d.s.health()["state"], SS.EMERGENCY)
            with self.assertRaises(SS.SessionError):
                d.s.fault("F6", "no such class", at("10:00", 7))


# ====================================================================== S11 reset

def fake_carry(s11=True, day="2026-12-21", **bad):
    checks = {n: {"ok": True, "reason": "test"} for n in ("checkpoint_verified", "journal_verified",
                                                          "journal_reconciled", "no_unresolved_positions",
                                                          "no_uncertain_position_records")}
    for n, why in bad.items():
        checks[n] = {"ok": False, "reason": why}
    return {"day": day, "s11_active": s11, "checks": checks, "states": {}}


class S11ResetTests(unittest.TestCase):
    CHECKS = SAFETY["s11_reset"]["required_checks"]
    DERIVED = SAFETY["s11_reset"]["derived_from_previous_session"]

    def ok(self):
        return {c: {"ok": True, "reason": f"{c} verified"} for c in self.CHECKS}

    def test_every_failed_prerequisite_keeps_s11_with_its_reason(self):
        self.assertEqual(SS.prepare_session(fake_carry(), self.ok(), policy=SAFETY, day=D2, faults=FA_OK)
                         ["entry_block"], [])
        extra = {"no_unresolved_positions": ["CARRY_BLOCKED"], "no_uncertain_position_records": ["CARRY_BLOCKED"],
                 "faults_acknowledged": ["FAULTS_UNACKNOWLEDGED"]}
        for c in self.CHECKS:
            carry, fa, chk = fake_carry(), FA_OK, self.ok()
            if c == "faults_acknowledged":
                fa = {"ok": False, "problems": [f"{c} failed in test"], "unacknowledged": ["x"]}
            elif c in self.DERIVED:
                carry = fake_carry(**{c: f"{c} failed in test"})
            else:
                chk[c] = {"ok": False, "reason": f"{c} failed in test"}
            p = SS.prepare_session(carry, chk, policy=SAFETY, day=D2, faults=fa)
            self.assertEqual((p["entry_block"], p["failed_checks"]), (["S11"] + extra.get(c, []), [c]), c)
            self.assertIn(f"{c} failed in test", p["checks"][c]["reason"])
            self.assertIn(c, p["records"][0]["reason"])
            self.assertTrue(all(p["checks"][x]["ok"] for x in self.CHECKS if x != c))
        missing = dict(self.ok())
        missing.pop("clock_offset_ok")
        self.assertEqual(SS.prepare_session(fake_carry(), missing, policy=SAFETY, day=D2, faults=FA_OK)
                         ["failed_checks"], ["clock_offset_ok"])
        self.assertEqual(SS.prepare_session(fake_carry(), self.ok(), policy=SAFETY, day=D2, faults=None)
                         ["failed_checks"], ["faults_acknowledged"])

    def test_previous_session_facts_cannot_be_overridden(self):
        for name in self.DERIVED:
            if name == "faults_acknowledged":
                continue
            p = SS.prepare_session(fake_carry(**{name: "from the previous session"}), self.ok(), policy=SAFETY,
                                   day=D2, faults=FA_OK)
            self.assertEqual(p["failed_checks"], [name])
            self.assertIn("not overridable", p["checks"][name]["reason"])

    def test_carry_and_fault_blocks_apply_without_s11(self):
        p = SS.prepare_session(fake_carry(s11=False, no_unresolved_positions="K: EXIT_OUTSTANDING"), self.ok(),
                               policy=SAFETY, day=D2, faults=FA_OK)
        self.assertEqual(p["entry_block"], ["CARRY_BLOCKED"])
        p = SS.prepare_session(fake_carry(s11=False), self.ok(), policy=SAFETY, day=D2,
                               faults={"ok": False, "problems": ["marker"], "unacknowledged": []})
        self.assertEqual(p["entry_block"], ["FAULTS_UNACKNOWLEDGED"])
        p = SS.prepare_session(fake_carry(s11=False), dict(self.ok(), token_valid=False), policy=SAFETY, day=D2,
                               faults=FA_OK)
        self.assertEqual(p["entry_block"], [])          # other checks only gate the S11 reset (unchanged)

    def test_no_same_session_reset(self):
        with self.assertRaises(SS.SessionError):
            SS.prepare_session(fake_carry(day="2026-12-21"), self.ok(), policy=SAFETY, day=D, faults=FA_OK)
        with self.assertRaises(SS.SessionError):
            SS.prepare_session(fake_carry(day=None), self.ok(), policy=SAFETY, day=D2, faults=FA_OK)
        with tempfile.TemporaryDirectory() as tmp:
            d = scenario(tmp, extra_signals=[lsig(K2, at("10:05"))])
            d.play(until=at("10:02", 30))
            self.assertIn("S11", d.s.entry_blocks())
            self.assertFalse(any(callable(getattr(d.s, n, None)) for n in ("reset_s11", "clear_s11")))
            d.s._block("DAILY_LOSS", "test", at("10:02", 31))
            with self.assertRaises(SS.SessionError):
                d.s._clear("DAILY_LOSS", "attempted", at("10:02", 32))
            d.play(until=at("10:06"))
            self.assertIn("S11", d.s.entry_blocks())           # still blocked; exits continued meanwhile
            self.assertEqual(d.s.book["positions"][K]["qty"], 50)


# ====================================================================== D13 valuation

class ValuationTests(unittest.TestCase):
    NOW = at("10:30")

    def val(self, bid_age=None, bid=100.0):
        lb = None if bid_age is None else (bid, self.NOW - timedelta(seconds=bid_age))
        return V.value(key=K, last_bid=lb, now=self.NOW, s3=S3)

    def test_fresh_valid_bid_or_unvalued(self):
        lim = S3["quote_max_age_seconds"]
        r = self.val(bid_age=lim)
        self.assertEqual((r["status"], r["price"]), (V.VALUED, 100.0))
        r = self.val(bid_age=lim + 0.001)
        self.assertEqual((r["status"], r["price"]), (V.UNVALUED, None))
        self.assertIn("old", r["method"])
        self.assertEqual(self.val()["status"], V.UNVALUED)
        self.assertEqual(self.val(bid_age=-1)["status"], V.UNVALUED)        # a bid from the future is not fresh
        for r in (self.val(bid_age=0.5), self.val(bid_age=50), self.val()):
            self.assertFalse(r["executable"])
            self.assertEqual(set(r) >= {"inputs", "method", "status", "price"}, True)

    def test_session_unvalued_blocks_entries_daily_loss_unknown_exits_continue(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = scenario(tmp, extra_signals=[lsig(K2, at("10:05"))])
            d.play(until=at("10:00", 5))
            un = ev(d.s, "unvalued_alert", K)                                  # bid 3 s old
            self.assertEqual((un[0]["data"]["status"], un[0]["data"]["severity"]), (V.UNVALUED, "urgent"))
            self.assertNotIn(K, d.s.book["marks"])
            self.assertTrue({"VALUATION", "DAILY_LOSS_UNKNOWN"} <= set(d.s.entry_blocks()))
            d.play(until=at("10:02", 10.5))                                    # trades only: still UNVALUED
            self.assertEqual(len(ev(d.s, "unvalued_alert", K)), 1)
            self.assertTrue({"VALUATION", "DAILY_LOSS_UNKNOWN"} <= set(d.s.entry_blocks()))
            self.assertIn(K, d.s.prot.exits)                                   # the stop triggered: exit pending
            self.assertEqual(d.s.book["positions"][K]["qty"], 100)             # no quote yet: no fill
            d.play(until=at("10:02", 12))                                      # a qualifying quote: VALUED, fill
            self.assertEqual(ev(d.s, "valuation", K)[-1]["data"]["status"], V.VALUED)
            self.assertEqual(d.s.book["positions"][K]["qty"], 70)
            d.play(until=at("10:06"))                                          # no price for minutes
            self.assertIsNone(d.s.emergency)                                   # no escalation (B2)
            self.assertTrue({"VALUATION", "DAILY_LOSS_UNKNOWN"} <= set(d.s.entry_blocks()))
            self.assertEqual(ev(d.s, "valuation_uncertain"), [])
            fills = {f["price"] for o in d.s.orders.values() for f in o.fills}
            marks = {r["data"]["price"] for r in ev(d.s, "valuation", K)}
            self.assertFalse(fills & marks - {None})                           # valuations never used as fills


# ====================================================================== checkpoints and restart

class CheckpointFileTests(unittest.TestCase):
    def test_corrupt_truncated_foreign_tampered_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "c.json"
            CK.write(p, {"a": 1, "b": [1, 2]})
            self.assertEqual(CK.read(p)["body"], {"a": 1, "b": [1, 2]})
            raw = p.read_bytes()
            for bad in (raw[:-7], raw.replace(b'"a":1', b'"a":2'), b"\x00\xff" + raw,
                        raw.replace(b"paper_session_checkpoint", b"backtest_checkpoint"), b""):
                p.write_bytes(bad)
                with self.assertRaises(CK.CheckpointError):
                    CK.read(p)
            with self.assertRaises(CK.CheckpointError):
                CK.read(Path(tmp) / "missing.json")
            (Path(tmp) / "dir.json").mkdir()
            with self.assertRaises(CK.CheckpointError):
                CK.write(Path(tmp) / "dir.json", {"a": 1})


class RestartRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ref = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()
        self.ref.cleanup()

    def uninterrupted(self):
        d = scenario(self.ref.name)
        d.play(until=at("10:06"))
        return d.s

    def outcome(self, s):
        return ({k: (p["qty"], round(p["entry_price"], 9), p["stop"], p["target"])
                 for k, p in s.book["positions"].items()},
                [(t["qty"], round(t["exit_price"], 9), round(t["net_pnl"], 9)) for t in s.book["closed"]],
                round(s.book["realised_gross"], 9), round(s.book["costs_paid"], 9))

    def test_kill_at_minutes_recovers_state_equal_to_journal_and_uninterrupted(self):
        ref = self.outcome(self.uninterrupted())
        for crash in (at("10:01", 30), at("10:02", 1), at("10:02", 12), at("10:02", 30)):
            with self.subTest(crash=crash.isoformat()):
                with tempfile.TemporaryDirectory() as tmp:
                    d = scenario(tmp)
                    d.play(until=crash)
                    s = restart(d, crash)
                    rec = jrecs(Path(tmp) / "journal.jsonl", "restart_recovery")[-1]["data"]
                    self.assertEqual(rec["problems"], [])
                    self.assertEqual(s._integrity_problems(), [])                 # state == journal-only replay
                    self.assertIsNone(s.emergency)
                    self.assertIn("RESTART_D17", s.entry_blocks())
                    play_into(d, s, at("10:06"))
                    if crash == at("10:01", 30):
                        # the 10:01 bar covers recovery and is discarded: no stop update from it and no
                        # participation evidence until five later bars exist, so the exit cannot fill by 10:06
                        self.assertEqual(s.builder.status(K, at("10:01")), CB.UNAVAILABLE)
                        self.assertNotEqual(self.outcome(s), ref)
                        self.assertEqual(self.outcome(s)[1], [])
                        self.assertEqual(s.book["positions"][K]["qty"], 100)
                    else:
                        self.assertEqual(self.outcome(s), ref)
                    self.assertEqual(s._integrity_problems(), [])
                    self.assertTrue(J.verify(Path(tmp) / "journal.jsonl")["ok"])
                    self.assertTrue((Path(tmp) / "runtime" / "CRITICAL_FAULT").exists())   # F1 recorded

    def test_crash_mid_entry_cancels_remainder_d17(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:00", 1.2))
        s = restart(d, at("10:00", 1.2))
        play_into(d, s, at("10:01", 30))
        self.assertEqual(s.book["positions"][K]["qty"], 50)
        canc = [r for r in jrecs(Path(self.tmp.name) / "journal.jsonl", "order_cancelled", K)
                if "restart" in r["data"]["reason"]]
        self.assertEqual(len(canc), 1)

    def test_corrupt_checkpoint_fails_closed_nothing_discarded(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:01", 30))
        ck = Path(self.tmp.name) / "checkpoint.json"
        ck.write_bytes(ck.read_bytes()[:-50])
        s = restart(d, at("10:01", 30))
        self.assertEqual(s.emergency["class"], "F3")
        rr = jrecs(Path(self.tmp.name) / "journal.jsonl", "restart_recovery")[-1]["data"]
        self.assertFalse(rr["recovered"])
        self.assertEqual(rr["positions_from_journal"][K]["qty"], 100)          # still reported, not discarded
        self.assertIn("EMERGENCY", s.entry_blocks())
        emerg = jrecs(Path(self.tmp.name) / "journal.jsonl", "emergency_state")[-1]["data"]
        self.assertEqual(emerg["class"], "F3")
        play_into(d, s, at("10:03"))
        self.assertEqual(jrecs(Path(self.tmp.name) / "journal.jsonl", "exit_triggered"), [])  # no automated action

    def test_checkpoint_behind_journal_is_inconsistent(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:00", 0.9))
        ck = Path(self.tmp.name) / "checkpoint.json"
        old = ck.read_bytes()
        d.play(until=at("10:00", 3))                                         # two fills after that checkpoint
        ck.write_bytes(old)
        s = restart(d, at("10:00", 3))
        self.assertEqual(s.emergency["class"], "F3")
        rr = [r for r in jrecs(Path(self.tmp.name) / "journal.jsonl", "restart_recovery")][-1]["data"]
        self.assertTrue(any("journal" in p for p in rr["problems"]))

    def test_incomplete_and_foreign_checkpoints(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:01", 30))
        ck = Path(self.tmp.name) / "checkpoint.json"
        body = CK.read(ck)["body"]
        good = json.loads(json.dumps(body))
        body.pop("stops")
        CK.write(ck, body)
        s = restart(d, at("10:01", 30))
        self.assertEqual(s.emergency["class"], "F3")
        self.assertTrue(any("incomplete" in p for p in jrecs(Path(self.tmp.name) / "journal.jsonl",
                                                               "restart_recovery")[-1]["data"]["problems"]))
        with tempfile.TemporaryDirectory() as tmp2:
            d2 = scenario(tmp2)
            d2.play(until=at("10:01", 30))
            CK.write(Path(tmp2) / "checkpoint.json", dict(good, run_id="other-run"))
            s2 = restart(d2, at("10:01", 30))
            self.assertEqual(s2.emergency["class"], "F3")

    def test_restart_needs_no_monitoring_chain_and_recovery_is_a_user_action(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:01", 30))
        s = restart(d, at("10:01", 30))
        self.assertIsNone(s.emergency)                                        # clean integrity: management restored
        self.assertIn("RESTART_D17", s.entry_blocks())
        self.assertTrue(jrecs(Path(self.tmp.name) / "journal.jsonl", "recovery")[-1]["data"]["recovered"])
        s.fault("F2", "injected", at("10:01", 31))
        play_into(d, s, at("10:02", 12))
        self.assertEqual(s.book["positions"][K]["qty"], 100)                 # nothing automated in the emergency
        with self.assertRaises(SS.SessionError):
            s.recover_protection(at("10:02", 13), operator_initiated=False)
        s.book["positions"][K]["qty"] += 1                                     # integrity broken: refused
        self.assertFalse(s.recover_protection(at("10:02", 13), operator_initiated=True)["recovered"])
        s.book["positions"][K]["qty"] -= 1
        r = s.recover_protection(at("10:02", 14), operator_initiated=True)
        self.assertTrue(r["recovered"], r)
        self.assertIn("EMERGENCY", s.entry_blocks())                          # entries never restored
        s.feed(trade(K, at("10:02", 20), 990.0), at("10:02", 20, ))
        play_into(d, s, at("10:03"))
        self.assertLess(s.book["positions"][K]["qty"], 100)                   # exits work again
        with self.assertRaises(SS.SessionError):
            restart(d, at("10:03"), operator=False)


# ====================================================================== carry-over across sessions

class CarryOverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def day1(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:06"))
        return d, d.s.end(at("15:31"))

    def day2(self, d, carry, prep=None):
        t2 = Path(self.tmp.name) / "day2"
        t2.mkdir()
        kw = dict(d.kw, day=D2, journal_path=t2 / "journal.jsonl", run_id="p5-day2")
        if prep is None:
            prep = SS.prepare_session(carry, {c: True for c in SAFETY["s11_reset"]["required_checks"]},
                                      policy=SAFETY, day=D2, faults=FA.ack_status(
                                          d.runtime, marker="CRITICAL_FAULT", journals=[carry["journal"]]))
        return SS.PaperSession(source=ScriptedSignals([]), start=at2("09:00"), carry=carry, preparation=prep,
                               **kw), t2

    def test_unresolved_position_exits_next_session_at_first_qualifying_quote(self):
        d, carry = self.day1()
        self.assertEqual(carry["unresolved"], {K: 50})
        lc = SS.load_carry(Path(carry["checkpoint"]), Path(carry["journal"]))
        self.assertTrue(lc["ok"], lc["problems"])
        st = lc["states"][K]
        old_exit = [i for i, o in lc["replay"]["orders"].items() if o["kind"] == "exit"][0]
        self.assertEqual((st["state"], st["qty"], st["replaces_order_id"]), ("CARRIED_RECONCILED", 50, old_exit))
        self.assertEqual(lc["replay"]["orders"][old_exit]["state"], "unresolved")
        self.assertEqual(carry["valuation_at_end"][K], "UNVALUED")             # valuation is not integrity
        ok = {c: True for c in SAFETY["s11_reset"]["required_checks"]}
        prep = SS.prepare_session(lc, ok, policy=SAFETY, day=D2,
                                  faults=FA.ack_status(d.runtime, marker="CRITICAL_FAULT", journals=[carry["journal"]]))
        self.assertTrue(lc["s11_active"])
        self.assertEqual(prep["entry_block"], [])                              # reconciled carry: S11 clears
        self.assertEqual(prep["records"][0]["event"], "entry_block_cleared")
        s, t2 = self.day2(d, lc, prep)
        pj = ev(s, "preparation")[0]["data"]
        self.assertEqual(set(pj["checks"]), set(SAFETY["s11_reset"]["required_checks"]))
        self.assertTrue(all("reason" in v for v in pj["checks"].values()))
        self.assertEqual(pj["carry_states"][K]["state"], "CARRIED_RECONCILED")
        stop = lc["body"]["book"]["positions"][K]["stop"]
        self.assertIn("CARRY_OVER", s.entry_blocks())
        self.assertEqual(s.prot.exits, {})                                     # B6: no scheduled exit at 09:15
        self.assertEqual(s.carry_pending[K]["replaces_order_id"], old_exit)
        self.assertTrue(ev(s, "carry_exit_waiting", K))
        self.assertNotIn("S11", s.entry_blocks())
        s.feed(quote(K, at2("09:10"), bids=((990.0, 400),)), at2("09:10"))       # before any order: no fill
        m = at2("09:15")
        for i in range(6):
            for k in (K, K2):
                c = candle(m + timedelta(minutes=i), o=990.0)
                s.feed(FeedTick(key=k, mode="full", t_recv=c.start + timedelta(seconds=0.5), i1=c.__class__(
                    c.start, c.open, c.high, c.low, c.close, c.volume, 0.0, 1, False)), c.start + timedelta(seconds=0.5))
        o = s.prot.exits[K]                                                    # started on the fifth final bar
        self.assertEqual((o.t_order, o.requested, o.reason), (at2("09:20", 0.5), 50, "CARRY_OVER_EXIT"))
        self.assertEqual((o.label["replaces_order_id"], o.label["trigger"]), (old_exit, "participation_evidence"))
        self.assertEqual(s.book["positions"][K]["qty"], 50)
        self.assertIn("CARRY_OVER", s.entry_blocks())                          # not flat yet
        s.feed(quote(K, at2("09:20", 1), bids=((990.0, 400),)), at2("09:20", 1))   # within the first attempt
        self.assertNotIn(K, s.book["positions"])
        pc = ev(s, "position_closed", K)[-1]["data"]
        self.assertEqual(pc["reason"], "CARRY_OVER_EXIT")
        self.assertEqual(pc["carry_over"]["level_due"], stop)
        self.assertAlmostEqual(pc["carry_over"]["additional_loss_vs_level"], (stop - pc["exit_price"]) * 50)
        self.assertAlmostEqual(pc["exit_price"], 990.0 * (1 - 1e-4))
        self.assertNotIn("CARRY_OVER", s.entry_blocks())
        self.assertEqual(s.entry_blocks(), [])                                # B6: the carry day keeps its entries
        self.assertEqual(ev(s, "exit_alert", K), [])
        carry2 = s.end(at2("15:31"))
        lc2 = SS.load_carry(Path(carry2["checkpoint"]), Path(carry2["journal"]))
        self.assertEqual((lc2["states"], lc2["s11_active"]), ({}, False))
        prep3 = SS.prepare_session(lc2, ok, policy=SAFETY, day=date(2026, 12, 23), faults=FA_OK)
        self.assertEqual(prep3["entry_block"], [])                             # no permanent deadlock
        rp = RP.reconstruct(t2 / "journal.jsonl")
        self.assertEqual(rp["positions"], {})
        self.assertAlmostEqual(rp["realised_gross"], s.book["realised_gross"])   # the book carries across days
        self.assertAlmostEqual(rp["costs_paid"], s.book["costs_paid"])
        self.assertIsNone(s.emergency)

# ====================================================================== outage

class OutageTests(unittest.TestCase):
    def test_outage_transitions_no_retroactive_fills(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = scenario(tmp, extra_signals=[lsig(K2, at("10:05")), lsig(K2, at("10:10"))])
            d.play(until=at("10:01", 40))
            s = d.s
            stop0 = s.book["positions"][K]["stop"]
            s.connection(False, at("10:01", 40))
            self.assertIn("FEED_DOWN", s.entry_blocks())
            self.assertEqual(ev(s, "exit_data_gap", K)[0]["data"]["cause"], "connection_down")
            d.events = [(w, t) for w, t in d.events if not (at("10:01", 40) < w < at("10:03", 10))]
            s.advance(at("10:03", 9))
            self.assertTrue(ev(s, "candle_unavailable", K))
            s.connection(True, at("10:03", 10))
            out = ev(s, "outage_ended")[0]["data"]
            self.assertEqual(out["duration_seconds"], 90.0)
            self.assertEqual(out["open_positions_affected"], [K])
            self.assertIn("S7", s.entry_blocks())
            self.assertNotIn("FEED_DOWN", s.entry_blocks())
            # backlog trade stamped inside the outage, received after: ignored (no retroactive trigger)
            d.add(FeedTick(key=K, mode="full", t_recv=at("10:03", 10.2), ltp=980.0, ltt=at("10:02", 30), ltq=5))
            d.add(trade(K, at("10:03", 15), stop0 - 0.15))
            d.add(quote(K, at("10:03", 16), bids=((stop0 - 0.3, 400),), ltt=at("10:03", 15.9)))
            d.play(until=at("10:03", 20))
            trig = ev(s, "exit_triggered", K)
            self.assertEqual(len(trig), 1)
            self.assertEqual(trig[0]["data"]["ltt"], at("10:03", 15).isoformat(timespec="milliseconds"))
            pc = ev(s, "position_closed", K)[0]["data"]
            self.assertEqual(pc["reason"], "OUTAGE_EXIT")
            self.assertEqual(pc["outage"]["level_due"], stop0)
            self.assertAlmostEqual(pc["outage"]["additional_loss_vs_level"], (stop0 - pc["exit_price"]) * pc["qty"])
            for o in s.orders.values():
                for f in (o.fills if o.kind == "exit" else []):
                    self.assertGreaterEqual(datetime.fromisoformat(f["t_recv"]), at("10:03", 10))
            d.play(until=at("10:12"))
            miss = [r for r in ev(s, "signal_rejected", K2) if any("missed_outage" in x for x in r["data"]["reasons"])]
            self.assertEqual(len(miss), 1)                                      # 10:05 window overlapped the outage
            cleared = [r for r in ev(s, "entry_block_cleared") if r["data"]["rule"] == "S7"]
            self.assertEqual(len(cleared), 1)
            self.assertGreaterEqual(datetime.fromisoformat(cleared[0]["t_journal"]), at("10:10"))
            r10 = [r for r in ev(s, "signal_rejected", K2) if r["data"]["decision_time"].startswith("2026-12-21T10:10")]
            self.assertTrue(r10 and not any("missed_outage" in x for x in r10[0]["data"]["reasons"]))


# ====================================================================== faults

NOW = at("11:00")


class FaultRecorderTests(unittest.TestCase):
    def test_fault_recorder_durability_and_independent_alerts(self):
        with tempfile.TemporaryDirectory() as tmp:
            got = []

            def broken(a):
                raise RuntimeError("sink down")
            r = FT.FaultRecorder(Path(tmp), sinks=[broken, got.append]).record({"class": "F2", "condition": "x"}, NOW)
            self.assertTrue(r["recorded"])
            self.assertTrue((Path(tmp) / "CRITICAL_FAULT").exists())
            self.assertEqual(len(got), 1)                                       # one sink failing never stops others
            self.assertTrue(r["sink_problems"])
            (Path(tmp) / "file").write_text("x")
            got.clear()
            r = FT.FaultRecorder(Path(tmp) / "file", sinks=[got.append]).record({"class": "F3", "condition": "y"}, NOW)
            self.assertFalse(r["recorded"])
            self.assertIn("fault NOT durably recorded", got[0]["message"])


class SessionFaultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_exit_processing_failure_is_emergency_then_user_recovery(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:02", 10.5))
        s = d.s

        def boom(*a, **k):
            raise RuntimeError("injected exit failure")
        s.prot.on_quote = boom
        d.play(until=at("10:02", 12))
        self.assertEqual(s.emergency["class"], "F2")
        oid = s.prot.exits[K].id
        self.assertEqual(ev(s, "exit_status_unknown", K)[0]["data"]["order_id"], oid)
        self.assertEqual(ev(s, "emergency_state")[0]["data"]["positions"], {K: "UNPROTECTED"})
        self.assertTrue(d.alerts and d.alerts[0]["class"] == "F2")
        self.assertTrue((d.runtime / "CRITICAL_FAULT").exists())
        (d.runtime / "FLATTEN").write_text("test")
        t_em = ev(s, "emergency_state")[0]["t_journal"]
        d.play(until=at("10:02", 30))
        self.assertTrue(ev(s, "flatten_refused"))
        self.assertEqual(s.book["positions"][K]["qty"], 100)
        self.assertEqual([r for r in ev(s, "order_expired", K) if r["t_journal"] > t_em], [])   # nothing automated
        del s.prot.on_quote
        r = s.recover_protection(at("10:02", 35), operator_initiated=True)
        self.assertTrue(r["recovered"], r)
        d.play(until=at("10:02", 41))
        self.assertEqual(s.book["positions"][K]["qty"], 80)
        self.assertIn("EMERGENCY", s.entry_blocks())
        self.assertTrue((d.runtime / "FLATTEN").exists() and (d.runtime / "CRITICAL_FAULT").exists())

    def test_storage_failure_is_an_emergency(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:01"))
        d.s.j.append = lambda *a, **k: (_ for _ in ()).throw(J.JournalError("disk gone"))
        d.play(until=at("10:01", 30))
        self.assertEqual(d.s.emergency["class"], "F5")
        self.assertTrue(any(a["class"] == "F5" for a in d.alerts))

    def test_integrity_failure_is_f3(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:00", 1.5))
        d.s.book["positions"][K]["qty"] += 7
        d.play(until=at("10:00", 2.5))
        self.assertEqual(d.s.emergency["class"], "F3")


# ====================================================================== KILL, FLATTEN, daily loss

class ControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_kill_blocks_entries_exits_continue_and_is_never_deleted(self):
        d = scenario(self.tmp.name, extra_signals=[lsig(K2, at("10:05"))])
        d.play(until=at("10:01"))
        (d.runtime / "KILL").write_text("user")
        d.play(until=at("10:02", 41))
        self.assertTrue(ev(d.s, "kill_seen"))
        self.assertEqual(d.s.book["positions"][K]["qty"], 50)                  # exits filled under KILL
        d.play(until=at("10:06"))
        rej = ev(d.s, "signal_rejected", K2)[0]["data"]["reasons"]
        self.assertIn("kill switch active", rej)
        self.assertTrue((d.runtime / "KILL").exists())
        (d.runtime / "KILL").unlink()                                          # the user's action
        d.play(until=at("10:07"))
        self.assertTrue(ev(d.s, "kill_cleared"))
        self.assertNotIn("KILL", d.s.entry_blocks())

    def test_flatten_paper_book_only(self):
        d = scenario(self.tmp.name, exit_quotes=False)
        d.play(until=at("10:01"))
        (d.runtime / "FLATTEN").write_text("user")
        d.add(quote(K, at("10:01", 10), bids=((999.0, 400),), ltt=at("10:01", 9.9)))
        d.play(until=at("10:01", 20))
        self.assertEqual(ev(d.s, "flatten_exit", K)[0]["data"]["route"], "paper book only (no broker route exists)")
        self.assertNotIn(K, d.s.book["positions"])
        pc = ev(d.s, "position_closed", K)[0]["data"]
        self.assertEqual((pc["reason"], pc["qty"]), ("flatten", 100))
        self.assertAlmostEqual(pc["exit_price"], 999.0 * (1 - 1e-4))
        self.assertIn("FLATTEN", d.s.entry_blocks())
        with self.assertRaises(SS.SessionError):
            d.s._clear("FLATTEN", "attempt", at("10:01", 21))
        self.assertTrue((d.runtime / "FLATTEN").exists())

    def test_daily_loss_boundaries(self):
        d = Driver([], tmp=self.tmp.name)
        s = d.s
        start = s.book["day_start_equity"]
        limit = start * s.port["limits"]["max_daily_loss_pct"] / 100
        s.book["costs_paid"] = limit - 0.01
        s._risk_cycle(at("10:00"))
        self.assertNotIn("DAILY_LOSS", s.entry_blocks())
        s.book["costs_paid"] = limit
        s._risk_cycle(at("10:01"))
        self.assertIn("DAILY_LOSS", s.entry_blocks())
        halt = ev(s, "daily_loss_halt")[0]["data"]
        self.assertEqual((halt["loss"], halt["limit"]), (limit, limit))
        s.book["costs_paid"] = 0.0
        s._risk_cycle(at("10:02"))
        self.assertIn("DAILY_LOSS", s.entry_blocks())                          # rest of the session
        with self.assertRaises(SS.SessionError):
            s._clear("DAILY_LOSS", "attempt", at("10:03"))


class NoBrokerRouteTests(unittest.TestCase):
    def test_live_package_has_no_network_or_broker_imports(self):
        bad = ("import socket", "import ssl", "import http", "from http", "import urllib", "from urllib",
               "import requests", "import websockets", "from ..brokers", "from nse_trader.brokers", "subprocess")
        for f in sorted(LIVE.glob("*.py")):
            src = f.read_text(encoding="utf-8")
            for b in bad:
                self.assertNotIn(b, src, f"{f.name}: {b}")

    def test_flatten_and_exits_only_create_paper_orders(self):
        src = (LIVE / "session.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"(?i)\b(place|submit|modify|cancel)_?order\b")
        self.assertEqual(SAFETY["controls"]["broker_routes"], False)


# ====================================================================== other-strategy time exits

class TimeExitTests(unittest.TestCase):
    def test_same_call_as_simulator_step7_for_every_strategy(self):
        common = BASE["common@3"]["doc"]
        e = at("10:00")
        for ref in ("momentum_continuation@2", "vwap_reversal@2", "lsrr@4"):
            sid = ref.split("@")[0]
            mod, spec = STRATEGY_MODULES[sid], BASE[ref]["doc"]
            for t in (at("10:30"), at("11:00"), at("12:00"), at("15:05"), at("15:10")):
                want = (mod.bar_exit(side="long", entry_time=e, bars_5m=[], t=t, spec=spec, common=common)
                        if sid == "momentum_continuation" else
                        mod.bar_exit(entry_time=e, t=t, spec=spec, common=common))
                got = SS.time_exit(sid, mod, side="long", entry_time=e, bars_5m=[], t=t, spec=spec, common=common)
                self.assertEqual(got, want, (ref, t))
            self.assertTrue(SS.time_exit(sid, mod, side="long", entry_time=e, bars_5m=[], t=at("15:10"), spec=spec,
                                         common=common)["exit"], ref)

    def test_other_strategies_cannot_run_a_paper_session(self):
        for ref in ("momentum_continuation@2", "vwap_reversal@2"):
            with self.assertRaises(RR.RunRecordError):
                RR.identity(mode="A", strategy_ref=ref, strategy_folder=REAL, paper_folder=PAPER)

    def test_lsrr_session_square_off_at_1510(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = scenario(tmp, exit_quotes=False)
            d.events = [(w, t) for w, t in d.events if t.ltp is None]           # no trades: no stop trigger
            for k in (K, K2):
                d.candles(k, "10:13", "15:12")
            d.play(until=at("15:10", 30))
            due = [r for r in ev(d.s, "exit_due", K)]
            self.assertEqual(len(due), 1)
            self.assertEqual(due[0]["data"]["due_at"][11:16], "15:10")
            self.assertIn(K, d.s.prot.exits)


# ====================================================================== after-close reconciliation report

class AfterCloseReportTests(unittest.TestCase):
    TRADES = {K: [(at("10:02", 0.2), 996.5), (at("10:02", 5), 997.10), (at("10:02", 10), 997.0)]}

    def test_report_reconciles_and_explains(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = scenario(tmp, extra_signals=[lsig(K2, at("10:05"))])
            d.play(until=at("10:06"))
            d.s.end(at("15:31"))
            r = SR.report(d.s)
            self.assertTrue(r["ok"], r["unexplained"])
            self.assertEqual(r["sections"]["replay"]["positions"], {K: 50})
            self.assertEqual(r["sections"]["decisions"]["signals"], 2)
            sm = SR.stop_model_differences(d.s, self.TRADES)
            self.assertTrue(sm["ok"], sm["unexplained"])
            self.assertIn("fill_price_model", sm["categories"])
            self.assertTrue(sm["positions"])

    def test_report_flags_every_unexplained_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = scenario(tmp)
            d.play(until=at("10:06"))
            d.s.end(at("15:31"))
            d.s.book["costs_paid"] += 1.0
            d.s.orders[next(iter(d.s.orders))].fills[0]["charges_increment"] += 0.5
            r = SR.report(d.s)
            self.assertFalse(r["ok"])
            sections = {m["section"] for m in r["unexplained"]}
            self.assertTrue({"replay", "orders"} <= sections, r["unexplained"])


if __name__ == "__main__":
    unittest.main()
