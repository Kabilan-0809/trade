"""Phase 3 review corrections: reversal/entry timing, stop and target fills, historical
circuit scenarios, date-effective costs with run metadata, previous-close tolerance.
SYNTHETIC data only; offline and deterministic."""

from __future__ import annotations

import copy
import unittest
from datetime import date, datetime, timedelta

from nse_trader.execution import costs as K
from nse_trader.execution import fills as F
from nse_trader.marketdata.models import Candle
from nse_trader.portfolio.meta import run_metadata
from nse_trader.strategy import common as C
from nse_trader.strategy import reversal as R
from nse_trader.strategy import spec as S
from tests.strategy_fixtures import PRIOR_DAYS, TODAY, at, bar, history, prev_session_1m, today_from_closes
from tests.test_strategy_phase3 import (BASE, EXEC, REAL, REV, REV_LONG, full_dated_el, prev_ok,
                                        unknown_el)

COMMON3 = BASE["common@3"]["doc"]
CONS = F.scenario_bps(EXEC, "conservative")       # (5.0, 0.0)
T1100 = at(TODAY, 11, 0)
KEY, SYM = "SYNTH|TEST1", "SYN-TEST1"


def m1(start: datetime, o, h, l, c, v=1000, complete=True):
    return Candle(start, o, h, l, c, v, 0.0, 1, complete)


def rev_signal(bars=None, el=None, scenario="exploratory", common=COMMON3):
    return R.evaluate(symbol=SYM, key=KEY, bars_5m=bars or (history() + today_from_closes(REV_LONG, first_open=100.0)),
                      t=T1100, prev=prev_ok(), membership={"gainers": {}, "losers": {KEY: 1}, "unranked": []},
                      eligibility=el or unknown_el(), spec=REV, common=common, mode="historical",
                      circuit_scenario=scenario)


# ------------------------------------------------------------------ 1. reversal / entry timing

class EntryTimingTests(unittest.TestCase):
    def test_signal_only_after_the_fourth_bar_closes(self):
        bars = history() + today_from_closes(REV_LONG, first_open=100.0)
        s = rev_signal(bars)
        self.assertTrue(s["signal"], s["rejections"])
        self.assertEqual(s["entry_at"], T1100)
        # the same fourth bar still forming at T: no signal
        forming = [Candle(b.start, b.open, b.high, b.low, b.close, b.volume, 0.0, 5, False)
                   if b.start == at(TODAY, 10, 55) else b for b in bars]
        r = rev_signal(forming)
        self.assertFalse(r["signal"])
        self.assertIn("contiguous completed bars", r["rejections"][0])
        # one decision earlier the fourth bar does not exist yet: the evaluation at 10:55 sees other bars
        early = R.evaluate(symbol=SYM, key=KEY, bars_5m=bars, t=at(TODAY, 10, 55), prev=prev_ok(),
                           membership={"gainers": {}, "losers": {KEY: 1}, "unranked": []},
                           eligibility=unknown_el(), spec=REV, common=COMMON3, mode="historical",
                           circuit_scenario="exploratory")
        self.assertFalse(early["signal"])

    def test_pattern_bars_are_todays_completed_bars(self):
        bars = history() + today_from_closes(REV_LONG, first_open=100.0)
        pb = R.pattern_bars(bars, T1100, 4)
        self.assertEqual([b.start for b in pb], [at(TODAY, 10, 40), at(TODAY, 10, 45), at(TODAY, 10, 50),
                                                 at(TODAY, 10, 55)])
        self.assertTrue(all(b.complete and b.start.date() == TODAY and b.end <= T1100 for b in pb))

    def test_entry_is_next_1m_open_never_signal_close(self):
        s = rev_signal()
        bps = CONS[0]
        bars = [m1(at(TODAY, 10, 59), 92.4, 92.6, 92.3, 92.5), m1(T1100, 92.9, 93.0, 92.8, 92.95),
                m1(T1100 + timedelta(minutes=1), 93.0, 93.1, 92.9, 93.0)]
        f = F.entry_fill(bars, s["entry_at"], "long", bps, at(TODAY, 14, 30))
        self.assertTrue(f["filled"])
        self.assertEqual(f["time"], T1100)
        self.assertEqual(f["raw_price"], 92.9)
        self.assertNotEqual(f["raw_price"], s["signal_bar_close"])
        self.assertAlmostEqual(f["price"], 92.9 * (1 + bps / 10_000))

    def test_missing_entry_bar_takes_next_available_inside_interval(self):
        bars = [m1(T1100 + timedelta(minutes=2), 93.2, 93.3, 93.1, 93.2)]
        f = F.entry_fill(bars, T1100, "long", 0.0, at(TODAY, 14, 30))
        self.assertEqual((f["time"], f["delay_minutes"]), (T1100 + timedelta(minutes=2), 2))
        none = F.entry_fill([m1(T1100 + timedelta(minutes=5), 93, 93, 93, 93)], T1100, "long", 0.0,
                            at(TODAY, 14, 30))
        self.assertFalse(none["filled"])

    def test_entry_cutoff_and_short_slippage(self):
        t = at(TODAY, 14, 30)
        self.assertFalse(F.entry_fill([m1(t, 100, 100, 100, 100)], t, "long", 0.0, at(TODAY, 14, 30))["filled"])
        f = F.entry_fill([m1(at(TODAY, 14, 25), 100, 100, 100, 100)], at(TODAY, 14, 25), "short", 5.0,
                         at(TODAY, 14, 30))
        self.assertAlmostEqual(f["price"], 100 * (1 - 5 / 10_000))       # a short sale receives less


# ------------------------------------------------------------------ 2. stops and targets

class StopTargetTests(unittest.TestCase):
    T = at(TODAY, 11, 30)

    def test_normal_long_stop_with_adverse_slippage(self):
        r = F.exit_on_bar(m1(self.T, 95.0, 95.1, 93.8, 94.0), "long", stop=94.0, target=98.0, bps=5.0,
                          stop_extra_bps=0.0)
        self.assertEqual(r["reason"], "stop")
        self.assertAlmostEqual(r["price"], 94.0 * (1 - 5 / 10_000))
        self.assertLess(r["price"], 94.0)                                   # never the requested price

    def test_long_gap_through_stop_fills_at_open_worse(self):
        r = F.exit_on_bar(m1(self.T, 92.0, 92.5, 91.5, 92.2), "long", stop=94.0, target=98.0, bps=5.0,
                          stop_extra_bps=2.0)
        self.assertEqual((r["reason"], r["raw_price"]), ("stop_gap", 92.0))
        self.assertAlmostEqual(r["price"], 92.0 * (1 - 7 / 10_000))

    def test_short_gap_through_stop(self):
        r = F.exit_on_bar(m1(self.T, 106.0, 106.5, 105.5, 106.2), "short", stop=104.0, target=100.0, bps=5.0,
                          stop_extra_bps=0.0)
        self.assertEqual(r["reason"], "stop_gap")
        self.assertAlmostEqual(r["price"], 106.0 * (1 + 5 / 10_000))

    def test_stop_and_target_same_candle_stop_first(self):
        r = F.exit_on_bar(m1(self.T, 96.0, 98.5, 93.5, 97.0), "long", stop=94.0, target=98.0, bps=5.0,
                          stop_extra_bps=0.0)
        self.assertEqual(r["reason"], "stop_same_bar_as_target")
        self.assertAlmostEqual(r["price"], 94.0 * (1 - 5 / 10_000))
        s = F.exit_on_bar(m1(self.T, 102.0, 104.5, 99.5, 101.0), "short", stop=104.0, target=100.0, bps=5.0,
                          stop_extra_bps=0.0)
        self.assertEqual(s["reason"], "stop_same_bar_as_target")

    def test_target_needs_trade_through(self):
        touch = F.exit_on_bar(m1(self.T, 97.0, 98.0, 96.9, 98.0), "long", stop=94.0, target=98.0, bps=5.0,
                              stop_extra_bps=0.0)
        self.assertFalse(touch["exit"])                                     # touch / close at target only
        thru = F.exit_on_bar(m1(self.T, 97.0, 98.05, 96.9, 97.5), "long", stop=94.0, target=98.0, bps=5.0,
                             stop_extra_bps=0.0)
        self.assertEqual((thru["reason"], thru["price"]), ("target", 98.0))

    def test_gap_beyond_target_takes_no_improvement(self):
        r = F.exit_on_bar(m1(self.T, 99.0, 99.5, 98.8, 99.2), "long", stop=94.0, target=98.0, bps=5.0,
                          stop_extra_bps=0.0)
        self.assertEqual((r["reason"], r["price"]), ("target", 98.0))

    def test_market_exit_adverse(self):
        r = F.market_exit(m1(self.T, 100.0, 100, 100, 100), "short", 15.0, "square_off")
        self.assertAlmostEqual(r["price"], 100.0 * (1 + 15 / 10_000))

    def test_scenarios_and_incomplete_bar(self):
        self.assertEqual([F.scenario_bps(EXEC, s)[0] for s in ("base", "conservative", "severe")], [2.0, 5.0, 15.0])
        with self.assertRaises(ValueError):
            F.exit_on_bar(m1(self.T, 95, 95, 93, 94, complete=False), "long", 94.0, 98.0, 5.0, 0.0)


# ------------------------------------------------------------------ 3. circuit scenarios

class CircuitScenarioTests(unittest.TestCase):
    def test_strict_excludes_exploratory_labels(self):
        strict = rev_signal(scenario="strict")
        self.assertFalse(strict["signal"])
        self.assertEqual(strict["eligibility"]["circuit_status"], "excluded_unverified")
        exp = rev_signal(scenario="exploratory")
        self.assertTrue(exp["signal"])
        self.assertEqual(exp["eligibility"]["circuit_status"], "assumed_unverified")
        self.assertIn("UNVERIFIED CIRCUIT-LIMIT ASSUMPTION", exp["labels"])
        self.assertEqual(exp["tradability"], "ASSUMED")

    def test_assumed_circuit_never_verified_even_with_dated_restrictions(self):
        el = full_dated_el(circuit=False)
        r = rev_signal(el=el, scenario="exploratory")
        self.assertTrue(r["signal"])
        self.assertEqual(r["tradability"], "ASSUMED")
        ok = rev_signal(el=full_dated_el(circuit=True), scenario="strict")
        self.assertEqual((ok["signal"], ok["tradability"]), (True, "VERIFIED"))

    def test_counts_are_separate(self):
        recs = [rev_signal(scenario="strict"), rev_signal(scenario="exploratory"),
                rev_signal(el=full_dated_el(), scenario="strict")]
        self.assertEqual(C.circuit_counts(recs), {"verified_circuit": 1, "excluded_unverified_circuit": 1,
                                                  "assumption_dependent_circuit": 1, "insufficient_circuit_room": 0})

    def test_historical_must_name_scenario_and_paper_stays_strict(self):
        with self.assertRaises(C.StrategyInputError):
            C.eligibility("long", 100.0, prev_ok(), unknown_el(), COMMON3, "historical")
        with self.assertRaises(C.StrategyInputError):
            C.eligibility("long", 100.0, prev_ok(), unknown_el(), COMMON3, "paper", "exploratory")
        p = C.eligibility("long", 100.0, prev_ok(), full_dated_el(circuit=False), COMMON3, "paper")
        self.assertFalse(p["eligible"])
        self.assertEqual(p["circuit_status"], "rejected_missing")


# ------------------------------------------------------------------ 4. costs

class CostTests(unittest.TestCase):
    REF, SHA = "execution@2", BASE["execution@2"]["sha256"]

    def test_buy_and_sell_charges_2026_03(self):
        d = date(2026, 3, 2)
        b = K.order_charges("buy", 100, 1000.0, d, EXEC, self.REF, self.SHA)
        ch = b["charges"]
        self.assertAlmostEqual(ch["brokerage"], 20.0)              # lower of 20 and 0.1 % x 100,000
        self.assertAlmostEqual(ch["stamp_duty"], 3.0)
        self.assertEqual(ch["stt"], 0.0)
        self.assertAlmostEqual(ch["exchange_txn"], 3.07)
        self.assertAlmostEqual(ch["sebi_fee"], 0.1)
        self.assertAlmostEqual(ch["ipft"], 0.1)
        self.assertAlmostEqual(ch["gst"], 0.18 * (20 + 3.07 + 0.1 + 0.1))
        s = K.order_charges("sell", 100, 1000.0, d, EXEC, self.REF, self.SHA)
        self.assertAlmostEqual(s["charges"]["stt"], 25.0)
        self.assertEqual(s["charges"]["stamp_duty"], 0.0)
        small = K.order_charges("buy", 1, 100.0, d, EXEC, self.REF, self.SHA)
        self.assertAlmostEqual(small["charges"]["brokerage"], 0.1)  # 0.1 % below the Rs 20 cap

    def test_rates_model_and_labels_recorded(self):
        new = K.order_charges("buy", 10, 500.0, date(2026, 3, 2), EXEC, self.REF, self.SHA)
        old = K.order_charges("buy", 10, 500.0, date(2023, 3, 2), EXEC, self.REF, self.SHA)
        self.assertEqual(new["applied_rates"]["exchange_txn_pct"], 0.00307)
        self.assertEqual(old["applied_rates"]["exchange_txn_pct"], 0.00297)
        self.assertEqual(new["cost_model"], {"ref": self.REF, "sha256": self.SHA})
        self.assertFalse(new["verified"] or old["verified"])
        self.assertIn("transaction costs UNVERIFIED", new["labels"])
        self.assertTrue(old["assumed"])
        self.assertTrue(any("ASSUMED" in x for x in old["labels"]))

    def test_sensitivity_multiplier(self):
        a = K.order_charges("sell", 10, 500.0, date(2026, 3, 2), EXEC, self.REF, self.SHA)
        b = K.order_charges("sell", 10, 500.0, date(2026, 3, 2), EXEC, self.REF, self.SHA, multiplier=1.5)
        self.assertAlmostEqual(b["total"], 1.5 * a["total"])

    def test_each_charge_independently_configurable(self):
        exp = {"format": 1, "kind": "experiment", "id": "x_stt", "base": "execution@2", "purpose": "sensitivity",
               "change": {"path": "cost_schedule.1.stt_sell_pct", "value": 0.05}, "description": "t"}
        r = S.validate_experiment(exp, BASE)
        self.assertEqual(r["spec"]["cost_schedule"][1]["stt_sell_pct"], 0.05)
        self.assertEqual(r["spec"]["cost_schedule"][0]["stt_sell_pct"], 0.025)
        self.assertEqual(EXEC["cost_schedule"][1]["stt_sell_pct"], 0.025)      # baseline untouched
        bad = dict(exp, change={"path": "cost_schedule.7.stt_sell_pct", "value": 0.05})
        with self.assertRaises(S.SpecError):
            S.validate_experiment(bad, BASE)

    def test_run_metadata_stores_cost_model_and_labels(self):
        refs = S.current_refs(REAL, BASE)
        m = run_metadata(BASE, refs, mode="historical", created_at=at(TODAY, 9, 0),
                         slippage_scenario="conservative", circuit_scenario="exploratory")
        self.assertEqual(m["cost_model"]["ref"], "execution@2")
        self.assertEqual(m["cost_model"]["schedule"], EXEC["cost_schedule"])
        self.assertEqual(m["specs"]["common"]["ref"], "common@3")
        for lab in ("UNVERIFIED HISTORICAL TRADABILITY ASSUMPTION", "UNVERIFIED CIRCUIT-LIMIT ASSUMPTION",
                    "transaction costs UNVERIFIED", "slippage scenarios PROVISIONAL and UNVERIFIED"):
            self.assertIn(lab, m["labels"])
        self.assertFalse(any("costs verified" in x.lower() for x in m["labels"]))


# ------------------------------------------------------------------ 5. previous-close tolerance

class PreviousCloseToleranceTests(unittest.TestCase):
    RANGE = (99.6, 100.4)

    def pc(self, close, tol=None):
        c = COMMON3 if tol is None else copy.deepcopy(COMMON3)
        if tol is not None:
            c["previous_close"]["tolerance_pct"] = tol
        return C.previous_close(close, prev_session_1m(PRIOR_DAYS[-1], self.RANGE), PRIOR_DAYS[-1], c)

    def test_above_range(self):
        self.assertEqual(self.pc(100.45)["status"], "ok")             # 0.05 above, within 0.1 %
        q = self.pc(100.6)                                            # 0.2 above: beyond 0.1 %
        self.assertEqual((q["status"], q["value"]), ("quarantined", None))

    def test_below_range(self):
        self.assertEqual(self.pc(99.55)["status"], "ok")
        self.assertEqual(self.pc(99.45)["status"], "quarantined")

    def test_tolerance_is_configurable(self):
        self.assertEqual(self.pc(100.6, tol=0.5)["status"], "ok")
        self.assertEqual(self.pc(100.45, tol=0.0)["status"], "quarantined")
        exp = {"format": 1, "kind": "experiment", "id": "x_tol", "base": "common@3", "purpose": "sensitivity",
               "change": {"path": "previous_close.tolerance_pct", "value": 0.25}, "description": "t"}
        self.assertEqual(S.validate_experiment(exp, BASE)["spec"]["previous_close"]["tolerance_pct"], 0.25)
        bad = dict(exp, change={"path": "previous_close.tolerance_pct", "value": 9.0})
        with self.assertRaises(S.SpecError):
            S.validate_experiment(bad, BASE)


if __name__ == "__main__":
    unittest.main()
