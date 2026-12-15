"""Phase 5 corrections (simulator@2): exit-liquidity scenarios, risk after actual fills,
unresolved exposure at session end. SYNTHETIC fixtures only; no market data."""

from __future__ import annotations

import dataclasses
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from nse_trader.execution.fills import adverse
from nse_trader.portfolio import book as B
from nse_trader.portfolio import risk as K
from nse_trader.simulator import engine as E
from nse_trader.strategy import spec as S
from tests.sim_fixtures import BASE, REFS, DAY, drop, events, flat, mom_signal, rev_signal, setbar, sim, t

PORT = BASE[REFS["portfolio"]]["doc"]
LIM = PORT["limits"]
SIMDOC = BASE[REFS["simulator"]]["doc"]
FALLBACK = SIMDOC["liquidity_scenarios"]["exploratory"]
A = "SYN|AAA"


def vol_from(bars, hhmm, v):
    return [dataclasses.replace(b, volume=v) if b.start >= t(hhmm) else b for b in bars]


def only_from(bars, hhmm):
    return [b for b in bars if b.start >= t(hhmm)]


def exit_fills(st, key=None):
    return events(st, "exit_fill", "exit_fill_continued", key=key)


def seed_position(s: E.Simulator, key: str, *, at: str, qty: int, price: float = 100.0, stop: float,
                  side: str = "long", target=None):
    """Test harness: an open position that exists before the session has volume evidence (as a future
    multi-session continuation would create). The engine itself never creates one: entries need the full
    participation lookback, so within one session every exit has full evidence. Only SYNTHETIC data."""
    fill = {"time": t(at), "price": price, "raw_price": price}
    ch = {"total": 0.0}
    B.open_position(s.book, intent_id=f"seed|{key}", key=key, symbol=key.split("|")[1], side=side,
                    strategy="momentum_continuation", qty=qty, fill=fill, stop=stop, target=target, charges=ch,
                    at=t(at), tradability="ASSUMED", labels=["SYNTHETIC seeded position (test harness)"])
    s.st["positions_meta"][key] = {"intent_id": f"seed|{key}", "strategy": "momentum_continuation",
                                   "entry_time": t(at).isoformat(timespec="minutes"),
                                   "decision_time": t(at).isoformat(timespec="minutes")}


# ---------------------------------------------------------------------- 1. exit liquidity


class ExitCapacityUnitTests(unittest.TestCase):
    def test_initial_session_no_prior_bars(self):
        for sc in ("strict", "exploratory"):
            c = K.exit_capacity([], t("09:15"), PORT, scenario=sc, fallback=FALLBACK)
            self.assertIsNone(c["qty"], sc)
            self.assertIsNone(c["basis"])
            self.assertEqual((c["evidence_bars"], c["needed_bars"]), (0, 5))

    def test_partial_evidence_strict_refuses_exploratory_labelled(self):
        bars = flat(vol=40_000)[:2]                      # 09:15, 09:16
        st = K.exit_capacity(bars, t("09:17"), PORT, scenario="strict", fallback=FALLBACK)
        self.assertIsNone(st["qty"])
        self.assertIn("insufficient volume evidence", st["detail"])
        ex = K.exit_capacity(bars, t("09:17"), PORT, scenario="exploratory", fallback=FALLBACK)
        self.assertEqual((ex["qty"], ex["basis"], ex["evidence_bars"]), (4000, "fallback_reduced_lookback", 2))
        self.assertIn("ASSUMED", ex["label"])
        self.assertIn("not verified", ex["label"])

    def test_full_evidence_is_the_same_in_both_scenarios(self):
        bars = flat(vol=40_000)[:5]
        a = K.exit_capacity(bars, t("09:20"), PORT, scenario="strict", fallback=FALLBACK)
        b = K.exit_capacity(bars, t("09:20"), PORT, scenario="exploratory", fallback=FALLBACK)
        self.assertEqual(a, b)
        self.assertEqual((a["qty"], a["basis"], a["label"]), (4000, "participation_cap", None))

    def test_zero_volume_history_is_evidence_of_no_liquidity(self):
        zero = [dataclasses.replace(b, volume=0) for b in flat()[:5]]
        c = K.exit_capacity(zero, t("09:20"), PORT, scenario="strict", fallback=FALLBACK)
        self.assertEqual((c["qty"], c["basis"]), (0, "participation_cap"))
        c = K.exit_capacity(zero[:2], t("09:17"), PORT, scenario="exploratory", fallback=FALLBACK)
        self.assertEqual((c["qty"], c["basis"]), (0, "fallback_reduced_lookback"))

    def test_missing_volume_history(self):
        gappy = drop(flat(), "09:16", "09:17", "09:18")[:3]          # 09:15, 09:19, 09:20 only
        c = K.exit_capacity(gappy, t("09:21"), PORT, scenario="strict", fallback=FALLBACK)
        self.assertIsNone(c["qty"])
        self.assertEqual(c["evidence_bars"], 3)
        # bars of another session never count as evidence
        from datetime import timedelta
        yday = [dataclasses.replace(b, start=b.start - timedelta(days=1)) for b in flat()[-5:]]
        c = K.exit_capacity(yday, t("09:15"), PORT, scenario="exploratory", fallback=FALLBACK)
        self.assertIsNone(c["qty"])

    def test_scenario_must_be_explicit_and_bounded(self):
        with self.assertRaises(ValueError):
            K.exit_capacity([], t("09:20"), PORT, scenario="unlimited")
        with self.assertRaises(ValueError):
            K.exit_capacity(flat()[:2], t("09:17"), PORT, scenario="exploratory", fallback=None)


class ExitLiquiditySimulatorTests(unittest.TestCase):
    def _run(self, liquidity, bars=None, qty=30_000):
        s = sim({A: bars or flat()}, [], liquidity=liquidity)
        seed_position(s, A, at="09:15", qty=qty, stop=100.5)       # the 09:15 open is already beyond the stop
        return s.run()

    def test_strict_initial_session_exit_waits_for_evidence(self):
        st = self._run("strict")
        held = events(st, "exit_liquidity_unmeasured", key=A)
        self.assertEqual([e["at"][11:16] for e in held], ["09:15", "09:16", "09:17", "09:18", "09:19"])
        self.assertTrue(all(e["executed_qty"] == 0 and "strict" in e["reason"] for e in held))
        ex = exit_fills(st, A)
        self.assertEqual([(e["at"][11:16], e["executed_qty"]) for e in ex],
                         [(f"09:{m}", 5000) for m in range(20, 26)])
        self.assertTrue(all(e["liquidity_basis"] == "participation_cap" for e in ex))
        rep = E.summary(st)["liquidity"]
        self.assertEqual((rep["scenario"], rep["exit_qty_total"], rep["exit_qty_fallback_assumed"],
                          rep["fallback_pct_of_exit_qty"], rep["exit_bars_held_for_volume_evidence"]),
                         ("strict", 30_000, 0, 0.0, 5))

    def test_exploratory_fallback_is_bounded_labelled_and_reported(self):
        st = self._run("exploratory")
        ex = exit_fills(st, A)
        self.assertEqual([(e["at"][11:16], e["executed_qty"], e["liquidity_basis"]) for e in ex],
                         [("09:16", 5000, "fallback_reduced_lookback"), ("09:17", 5000, "fallback_reduced_lookback"),
                          ("09:18", 5000, "fallback_reduced_lookback"), ("09:19", 5000, "fallback_reduced_lookback"),
                          ("09:20", 5000, "participation_cap"), ("09:21", 5000, "participation_cap")])
        self.assertEqual(events(st, "exit_liquidity_unmeasured", key=A)[0]["at"][11:16], "09:15")
        for e in ex:
            if e["liquidity_basis"] == "fallback_reduced_lookback":
                self.assertIn("LIQUIDITY ASSUMED", e["reason"])
                self.assertIn("not verified", e["liquidity_label"])
            else:
                self.assertIsNone(e["liquidity_label"])
        rep = E.summary(st)["liquidity"]
        self.assertEqual((rep["exit_qty_total"], rep["exit_qty_participation_cap"], rep["exit_qty_fallback_assumed"],
                          rep["fallback_fills"]), (30_000, 10_000, 20_000, 4))
        self.assertAlmostEqual(rep["fallback_pct_of_exit_qty"], 200 / 3)
        self.assertIn("EXPLORATORY LIQUIDITY SCENARIO", " ".join(st["metadata"]["labels"]))

    def test_no_report_calls_fallback_verified(self):
        st = self._run("exploratory")
        summ = json.dumps(E.summary(st)).lower()
        for frag in ("verified liquidity", "liquidity verified", "liquidity: verified"):
            self.assertNotIn(frag, summ.replace("not verified liquidity", "").replace("not verified", ""))

    def test_zero_volume_bars_during_fallback(self):
        bars = vol_from(flat(), "09:15", 0)
        bars = [dataclasses.replace(b, volume=50_000) if b.start >= t("09:17") else b for b in bars]
        st = self._run("exploratory", bars)
        # 09:15-09:16 zero volume: never filled on; 09:17 evidence is 2 zero bars -> 0 shares; then it grows
        first = exit_fills(st, A)[0]
        self.assertEqual(first["at"][11:16], "09:18")
        self.assertEqual(first["executed_qty"], 1666)                  # 10 % of mean(0, 0, 50 000)
        self.assertFalse([e for e in exit_fills(st, A) if e["at"][11:16] in ("09:15", "09:16", "09:17")])
        zero = [e for e in events(st, "exit_capacity_zero", key=A) if e["at"][11:16] == "09:17"]
        self.assertEqual(zero[0]["liquidity_basis"], "fallback_reduced_lookback")

    def test_partial_fills_and_unresolved_when_strict_never_has_evidence(self):
        bars = only_from(flat(), "15:26")                                # 4 bars only
        for liq, filled in (("strict", 0), ("exploratory", 15_000)):
            s = sim({A: bars}, [], liquidity=liq)
            seed_position(s, A, at="15:26", qty=20_000, stop=100.5)
            st = s.run()
            self.assertEqual(sum(e["executed_qty"] for e in exit_fills(st, A)), filled, liq)
            u = st["unresolved"][0]
            self.assertEqual(u["remaining_qty"], 20_000 - filled)
            self.assertEqual(u["pending_exit"]["state"], "unresolved")
            self.assertTrue(E.summary(st)["contains_unresolved_exposure"])

    def test_within_a_session_entries_bring_full_evidence(self):
        """Entries need the full lookback, so engine-created positions never use the fallback."""
        bars = setbar(flat(), "10:50", low=98.7)
        a = sim({A: bars}, [mom_signal(A, t("10:30"))], liquidity="strict").run()
        b = sim({A: bars}, [mom_signal(A, t("10:30"))], liquidity="exploratory").run()
        self.assertEqual([e["executed_qty"] for e in exit_fills(a)], [e["executed_qty"] for e in exit_fills(b)])
        self.assertEqual(E.summary(b)["liquidity"]["exit_qty_fallback_assumed"], 0)

    def test_restart_keeps_the_liquidity_scenario(self):
        s = sim({A: flat()}, [], liquidity="exploratory", run_id="liq")
        seed_position(s, A, at="09:15", qty=30_000, stop=100.5)
        st = s.run(until=t("09:17"))
        saved = json.loads(json.dumps(st))
        with self.assertRaisesRegex(E.SimulatorError, "liquidity scenario"):
            sim({A: flat()}, [], liquidity="strict", run_id="liq", state=json.loads(json.dumps(saved)))
        resumed = sim({A: flat()}, [], liquidity="exploratory", run_id="liq", state=saved).run()
        s2 = sim({A: flat()}, [], liquidity="exploratory", run_id="liq")
        seed_position(s2, A, at="09:15", qty=30_000, stop=100.5)
        self.assertEqual(json.dumps(resumed, sort_keys=True), json.dumps(s2.run(), sort_keys=True))

    def test_superseded_v1_spec_and_unknown_scenario_refused(self):
        refs = dict(REFS, simulator="simulator@1")
        with self.assertRaisesRegex(E.SimulatorError, "superseded"):
            E.Simulator(data=E.SessionData(day=DAY, bars_1m={A: flat()}, symbols={A: "AAA"}, dataset_id="x"),
                        baselines=BASE, refs=refs, source=None, run_id="v1", mode="synthetic",
                        slippage_scenario="base", circuit_scenario="exploratory", strategies=["momentum_continuation"])
        with self.assertRaisesRegex(E.SimulatorError, "liquidity scenario"):
            sim({A: flat()}, [], liquidity="unlimited")


# ---------------------------------------------------------------------- 2. risk after actual fills

M1, M2, M3, R4, M5 = "SYN|M1", "SYN|M2", "SYN|M3", "SYN|R4", "SYN|M5"


def breach_session(r4_bars, extra_sigs=(), extra_bars=None):
    """Three momentum positions fill first (0.75 % open risk), then a reversal long whose stop is fixed at
    98 opens gapped up: its actual risk per share exceeds what the reference price implied."""
    bars = {M1: flat(), M2: flat(200.0), M3: flat(150.0), R4: r4_bars, **(extra_bars or {})}
    sigs = [mom_signal(M1, t("10:30"), rank=1),
            mom_signal(M2, t("10:30"), side="short", close=200.0, atr=2.0, rank=2),
            mom_signal(M3, t("10:30"), side="short", close=150.0, atr=1.5, rank=3),
            rev_signal(R4, t("10:30"), vwap=106.0, rank=4), *extra_sigs]
    return sim(bars, sigs)


class PostFillRiskTests(unittest.TestCase):
    def test_adverse_fill_breach_halts_entries_keeps_positions_and_exits(self):
        r4 = setbar(setbar(flat(), "10:30", open=100.6, high=100.65, low=100.55, close=100.6), "10:50", low=97.9)
        st = breach_session(r4, [mom_signal(M5, t("10:40"), side="short", rank=1)], {M5: flat()}).run()
        br = events(st, "risk_limit_breach")
        self.assertEqual(len(br), 1)
        self.assertEqual((br[0]["at"][11:16], br[0]["key"]), ("10:30", R4))
        self.assertEqual(br[0]["breaches"][0]["limit"], "max_open_risk_pct")
        self.assertGreater(br[0]["breaches"][0]["value"], br[0]["breaches"][0]["limit_value"])
        chk = next(c for c in st["risk_checks"] if c["key"] == R4)
        self.assertAlmostEqual(chk["open_risk"], sum(c for c in [br[0]["open_risk"]]))
        # the check closed nothing: no exit at the breach minute, all four positions still open after it
        self.assertFalse([e for e in exit_fills(st) if e["at"][11:16] == "10:30"])
        mid = breach_session(r4).run(until=t("10:45"))
        self.assertEqual(sorted(mid["book"]["positions"]), [M1, M2, M3, R4])
        # new entries are halted for the day (risk manager gate), never bypassed
        rej = events(st, "entry_rejected", key=M5)[0]
        self.assertIn("halted: risk_limit_breach", rej["reason"])
        self.assertFalse(events(st, "entry_fill", key=M5))
        halts = [h for h in st["book"]["halts"] if h["reason"] == "risk_limit_breach"]
        self.assertTrue(halts and halts[0]["active"])
        # protective exits continue: R4's stop fills later under its own rule
        ex = exit_fills(st, R4)
        self.assertEqual((ex[0]["at"][11:16], ex[0]["reason"].split(" ")[0]), ("10:50", "stop"))

    def test_partial_fill_causes_breach_and_remainder_is_cancelled(self):
        # 12 400 shares a bar (allocation: 1240 >= the 1237 risk budget); the 10:30 bar has no volume, so the
        # order first executes at 10:31, gapped up, with capacity 992 (the zero bar is in the lookback)
        r4 = setbar(setbar(flat(vol=12_400), "10:30", volume=0), "10:31", open=100.6, high=100.65, low=100.55,
                    close=100.6)
        st = breach_session(r4).run(until=t("10:40"))
        f = events(st, "entry_fill", "entry_fill_continued", key=R4)
        self.assertEqual([(e["at"][11:16], e["type"], e["executed_qty"]) for e in f], [("10:31", "entry_fill", 992)])
        o = next(o for o in st["entries"].values() if o["key"] == R4)
        self.assertGreater(o["requested_qty"], 992)                          # a partial fill
        checks = [c for c in st["risk_checks"] if c["key"] == R4]
        self.assertEqual(checks[0]["breaches"][0]["limit"], "max_open_risk_pct")   # caused by the partial fill
        br = events(st, "risk_limit_breach", key=R4)
        self.assertEqual(br[0]["at"][11:16], "10:31")
        o = next(o for o in st["entries"].values() if o["key"] == R4)
        self.assertEqual(o["state"], "partial_cancelled")
        self.assertIn("halted: risk_limit_breach", o["reasons"][-1])
        self.assertEqual(o["filled_qty"] + o["unfilled_qty"], o["requested_qty"])
        self.assertEqual(st["book"]["positions"][R4]["qty"], o["filled_qty"])

    def test_slippage_induced_exposure(self):
        """Tight stops make gross exposure the binding limit. The scenario's own slippage and the charges are
        anticipated before the order (no breach); an opening gap is not, and is reported as a breach."""
        tight = mom_signal(A, t("10:30"), atr=0.1)
        deep = flat(vol=1_000_000)
        for scenario in ("base", "conservative", "severe"):
            st = sim({A: deep}, [tight], scenario=scenario).run(until=t("10:31"))
            en = events(st, "entry_fill", key=A)[0]
            self.assertIn(en["risk_decision"], ("accepted (gross_exposure_limit)", "accepted (insufficient_capital)",
                                                "accepted (post_cost_projection)"))
            self.assertEqual(events(st, "risk_limit_breach"), [], scenario)
            bk = st["book"]
            self.assertLessEqual(B.notional(bk), B.equity(bk) * LIM["max_gross_exposure_pct"] / 100)
        gap = setbar(deep, "10:30", open=100.5, high=100.55, low=100.45, close=100.5)
        st = sim({A: gap}, [tight]).run(until=t("10:30"))
        br = events(st, "risk_limit_breach", key=A)
        self.assertEqual({b["limit"] for b in br[0]["breaches"]}, {"max_gross_exposure_pct", "capital_1x_equity"})
        self.assertIn(A, st["book"]["positions"])                          # kept, not force-closed

    def test_multiple_simultaneous_fills_revalidate_against_actual_fills(self):
        """Four orders at one open, the gapped one first: each later order is sized against the book as it
        is after the earlier actual fills, so the open-risk limit is respected without a breach."""
        r4 = setbar(flat(), "10:30", open=100.6, high=100.65, low=100.55, close=100.6)
        bars = {M1: flat(), M2: flat(200.0), M3: flat(150.0), R4: r4}
        sigs = [rev_signal(R4, t("10:30"), vwap=106.0, rank=1), mom_signal(M1, t("10:30"), rank=2),
                mom_signal(M2, t("10:30"), side="short", close=200.0, atr=2.0, rank=3),
                mom_signal(M3, t("10:30"), side="short", close=150.0, atr=1.5, rank=4)]
        st = sim(bars, sigs).run(until=t("10:31"))
        order = [e["key"] for e in events(st, "entry_fill")]
        self.assertEqual(order, [R4, M1, M2, M3])
        self.assertEqual(events(st, "risk_limit_breach"), [])
        self.assertEqual(len(st["risk_checks"]), 4)
        last = st["risk_checks"][-1]
        self.assertLessEqual(last["open_risk"], last["equity"] * LIM["max_open_risk_pct"] / 100)
        m3 = next(o for o in st["entries"].values() if o["key"] == M3)
        self.assertIn(m3["risk_decisions"][-1]["binding"], ("open_risk_limit", "post_cost_projection"))
        self.assertLess(m3["filled_qty"], m3["requested_qty"])

    def test_breach_halt_is_day_scoped_and_never_cleared_by_the_check(self):
        r4 = setbar(flat(), "10:30", open=100.6, high=100.65, low=100.55, close=100.6)
        st = breach_session(r4).run()
        self.assertTrue(any(h["reason"] == "risk_limit_breach" and h["active"] for h in st["book"]["halts"]))
        bk = json.loads(json.dumps(st["book"]))
        from datetime import date
        B.start_day(bk, date(2026, 12, 1), t("09:15"))
        self.assertFalse(any(h["active"] for h in bk["halts"]))

    def test_no_tolerance_in_the_spec(self):
        self.assertEqual(SIMDOC["post_fill_risk_check"]["tolerance_pct"], 0)
        for bad in (0.5, True):
            d = json.loads(json.dumps(SIMDOC))
            d["post_fill_risk_check"]["tolerance_pct"] = bad
            with self.assertRaises(S.SpecError):
                S.validate_simulator(d)


# ---------------------------------------------------------------------- 3. unresolved at session end


class UnresolvedTests(unittest.TestCase):
    def _run(self, **kw):
        bars = drop(flat(101.0), *[f"15:{m:02d}" for m in range(10, 30)])
        bars = [dataclasses.replace(b, close=101.3, high=101.35) if b.start == t("15:09") else b for b in bars]
        return sim({A: bars}, [mom_signal(A, t("14:25"))], **kw)

    def test_final_report(self):
        st = self._run().run()
        summ = E.summary(st)
        u = summ["unresolved"][0]
        pos = st["book"]["positions"][A]
        self.assertEqual((u["remaining_qty"], u["qty"]), (pos["qty"], pos["qty"]))
        v = u["valuation"]
        self.assertEqual((v["last_known_price"], v["price_time"][11:16]), (101.3, "15:10"))
        self.assertAlmostEqual(v["notional"], pos["qty"] * 101.3)
        self.assertAlmostEqual(v["unrealised_gross"], (101.3 - pos["entry_price"]) * pos["qty"])
        self.assertIn("not realised", v["label"])
        self.assertTrue(summ["contains_unresolved_exposure"])
        ux = summ["unresolved_exposure"]
        self.assertEqual((ux["positions"], ux["remaining_qty"]), (1, pos["qty"]))
        self.assertIn("UNRESOLVED EXPOSURE", " ".join(st["metadata"]["labels"]))
        self.assertIn("UNRESOLVED", summ["totals"]["equity_basis"])
        # no square-off at the last close: nothing closed, no exit fill, realised = entry costs only
        self.assertEqual(exit_fills(st), [])
        self.assertEqual(st["book"]["closed"], [])
        self.assertAlmostEqual(summ["totals"]["realised_net"], -st["book"]["costs_paid"])
        ev = events(st, "unresolved_position")[0]
        self.assertIsNone(ev["price"])
        self.assertEqual(ev["last_known_price"], 101.3)

    def test_clean_session_has_no_unresolved_exposure(self):
        st = sim({A: setbar(flat(), "10:50", low=98.7)}, [mom_signal(A, t("10:30"))]).run()
        summ = E.summary(st)
        self.assertFalse(summ["contains_unresolved_exposure"])
        self.assertIsNone(summ["unresolved_exposure"])
        self.assertEqual(summ["totals"]["equity_basis"], "all flat")

    def test_checkpoint_restart_and_saved_report(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            s = self._run(run_id="unres")
            st = s.run(until=t("15:15"))
            self.assertEqual(st["unresolved"], [])                         # not decided before the session ends
            p = E.save_run(st, tmp)
            resumed = self._run(run_id="unres", state=E.load_run(p)).run()
            whole = self._run(run_id="unres").run()
            self.assertEqual(json.dumps(resumed, sort_keys=True), json.dumps(whole, sort_keys=True))
            p = E.save_run(resumed, tmp)
            again = E.load_run(p)
            self.assertEqual(E.summary(again)["unresolved"], E.summary(whole)["unresolved"])
            # a completed run does not change when "resumed"
            self.assertEqual(json.dumps(self._run(run_id="unres", state=again).run(), sort_keys=True),
                             json.dumps(whole, sort_keys=True))
        finally:
            shutil.rmtree(tmp)

    def test_never_carried_into_another_session(self):
        st = self._run(run_id="carry").run()
        from datetime import date
        nxt = date(2026, 12, 1)
        with self.assertRaisesRegex(E.SimulatorError, "continuation policy"):
            sim({A: flat(day=nxt)}, [], run_id="carry", state=json.loads(json.dumps(st)), day=nxt)
        with self.assertRaises(B.BookError):
            B.start_day(json.loads(json.dumps(st["book"])), nxt, t("09:15", nxt))
        self.assertEqual(SIMDOC["session_continuation_policy"], "none")
        d = json.loads(json.dumps(SIMDOC))
        d["session_continuation_policy"] = "carry_positions"
        with self.assertRaises(S.SpecError):
            S.validate_simulator(d)


if __name__ == "__main__":
    unittest.main()
