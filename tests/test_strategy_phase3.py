"""Phase 3: decisions Q1-Q11 in the v2 specifications and the two strategy modules.
All market data here is SYNTHETIC (tests/strategy_fixtures.py); offline and deterministic."""

from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from nse_trader.strategy import common as C
from nse_trader.strategy import momentum as M
from nse_trader.strategy import reversal as R
from nse_trader.strategy import spec as S
from tests.strategy_fixtures import (PRIOR_DAYS, TODAY, at, bar, history, prev_session_1m,
                                     today_from_closes)

ROOT = Path(__file__).resolve().parent.parent
REAL = ROOT / "config" / "strategies"
BASE = S.load_baselines(REAL)
EXPS = S.load_experiments(REAL, BASE)
COMMON = BASE["common@2"]["doc"]
COMMON_V1 = BASE["common@1"]["doc"]
MOM = BASE["momentum_continuation@2"]["doc"]
REV = BASE["vwap_reversal@2"]["doc"]
PORT = BASE["portfolio@2"]["doc"]
EXEC = BASE["execution@2"]["doc"]
LABEL = "UNVERIFIED HISTORICAL TRADABILITY ASSUMPTION"
KEY, SYM = "SYNTH|TEST1", "SYN-TEST1"
PREV_DAY = PRIOR_DAYS[-1]


def prev_ok(value=100.0):
    return C.previous_close(value, prev_session_1m(PREV_DAY, (99.6, 100.4)), PREV_DAY, COMMON)


def unknown_el(**kw):
    return C.Eligibility(avg_daily_traded_value=1e9, restrictions={}, circuit=None, **kw)


def dated(*names, state="VERIFIED"):
    return {n: {"state": state, "dated": True, "source": "synthetic dated record"} for n in names}


def full_dated_el(circuit=True):
    r = dated("series", "suspension", "mis", "surveillance_long", "surveillance_short", "short_selling")
    return C.Eligibility(1e9, r, {"lower": 1.0, "upper": 1000.0, "source": "synthetic"} if circuit else None)


def as_gainer(key=KEY):
    return {"gainers": {key: 1}, "losers": {}, "unranked": []}


def as_loser(key=KEY):
    return {"gainers": {}, "losers": {key: 1}, "unranked": []}


RISE = [100 + 0.35 * (i + 1) for i in range(24)]            # 09:15 .. 11:10
FALL = [100 - 0.35 * (i + 1) for i in range(24)]
REV_LONG = [100 - 0.5 * (i + 1) for i in range(20)] + [92.5]   # bounce bar = 10:55 -> T 11:00
REV_SHORT = [100 + 0.5 * (i + 1) for i in range(20)] + [107.5]


def mom(bars, t, *, membership=None, el=None, prev=None, spec=MOM, common=COMMON, mode="historical"):
    return M.evaluate(symbol=SYM, key=KEY, bars_5m=bars, t=t, prev=prev or prev_ok(),
                      membership=membership or as_gainer(), eligibility=el or unknown_el(),
                      spec=spec, common=common, mode=mode)


def rev(bars, t, *, membership=None, el=None, prev=None, spec=REV, mode="historical"):
    return R.evaluate(symbol=SYM, key=KEY, bars_5m=bars, t=t, prev=prev or prev_ok(),
                      membership=membership or as_loser(), eligibility=el or unknown_el(),
                      spec=spec, common=COMMON, mode=mode)


T1020, T1100 = at(TODAY, 10, 20), at(TODAY, 11, 0)


# ================================================================== spec decisions

class SpecDecisionTests(unittest.TestCase):
    def test_v1_baselines_unchanged_and_v2_current(self):
        self.assertEqual(BASE["common@1"]["sha256"][:12], "289936ff9795")
        self.assertEqual(BASE["momentum_continuation@1"]["sha256"][:12], "c53c31170cb5")
        self.assertEqual(BASE["vwap_reversal@1"]["sha256"][:12], "409482f698c9")
        self.assertEqual(BASE["portfolio@1"]["sha256"][:12], "e831f3e49a49")
        self.assertEqual(BASE["execution@1"]["sha256"][:12], "79c610eee5fb")
        cur = S.current_refs(REAL, BASE)
        self.assertEqual(cur, {"common": "common@3", "momentum_continuation": "momentum_continuation@2",
                               "vwap_reversal": "vwap_reversal@2", "portfolio": "portfolio@2",
                               "execution": "execution@2", "simulator": "simulator@2"})
        self.assertEqual(BASE["common@2"]["sha256"][:12], S.spec_hash(COMMON)[:12])   # v2 still loadable

    def test_q1_policy_and_label(self):
        self.assertEqual(COMMON["historical_eligibility_policy"], "longs_assumed_shorts_rejected")
        self.assertIn("UNVERIFIED", COMMON["tradability_assumption_label"])
        self.assertEqual(COMMON["missing_circuit_evidence"], "historical_execution_uncertainty")

    def test_q2_baseline_exits(self):
        x = MOM["exits"]
        self.assertEqual((x["stop_atr"], x["target_r"], x["time_exit_bars"]), (1.2, 2.0, 12))
        self.assertFalse(x["opposite_ema_cross"])
        self.assertFalse(x["close_cross_ema_fast"])
        self.assertEqual(COMMON["square_off"], "15:10")
        self.assertTrue(EXPS["mom_opposite_ema_cross"]["spec"]["exits"]["opposite_ema_cross"])
        self.assertEqual(EXPS["mom_opposite_ema_cross"]["base"], "momentum_continuation@2")
        self.assertTrue(BASE["momentum_continuation@1"]["doc"]["exits"]["opposite_ema_cross"])  # v1 reproducible

    def test_q11_q3_reversal_rules(self):
        self.assertEqual(REV["entry"]["prior_trend_rule"], "consecutive_closes")
        self.assertEqual(REV["exits"]["vwap_target"], "frozen_at_signal")
        self.assertEqual((REV["exits"]["swing_bars"], REV["exits"]["stop_buffer_atr"]), (3, 0.1))
        self.assertIsNone(REV["exits"]["target_r"])
        self.assertEqual(EXPS["rev_target_1_5r"]["spec"]["exits"]["target_r"], 1.5)

    def test_q4_previous_close_rule(self):
        pc = COMMON["previous_close"]
        self.assertEqual((pc["basis"], pc["on_disagreement"]), ("upstox_daily_close", "quarantine_observation"))

    def test_q7_earliest_and_no_cross_session(self):
        self.assertEqual(MOM["entry"]["earliest_decision_time"], "10:20")
        self.assertFalse(MOM["indicators"]["er_cross_sessions"])

    def test_q8_q9_portfolio(self):
        self.assertEqual(PORT["initial_capital"], 1000000.0)
        self.assertIn("PLACEHOLDER", PORT["initial_capital_label"])
        sz = PORT["sizing"]
        self.assertEqual((sz["max_participation_pct_of_bar_volume"], sz["participation_basis"],
                          sz["participation_lookback_bars"]), (10.0, "mean_volume_prior_completed_1m_bars", 5))

    def test_q10_slippage(self):
        sc = EXEC["slippage_scenarios"]
        self.assertEqual([sc[k]["bps_per_side"] for k in ("base", "conservative", "severe")], [2.0, 5.0, 15.0])
        self.assertEqual(sorted(EXEC["report_scenarios"]), ["base", "conservative", "severe"])
        self.assertFalse(EXEC["slippage_verified"])

    def test_q6_date_effective_costs(self):
        a = S.costs_for(EXEC, date(2026, 2, 28))
        b = S.costs_for(EXEC, date(2026, 3, 1))
        old = S.costs_for(EXEC, date(2022, 6, 1))
        self.assertEqual(a["rates"]["exchange_txn_pct"], 0.00297)
        self.assertEqual(b["rates"]["exchange_txn_pct"], 0.00307)
        self.assertTrue(a["assumed"] and old["assumed"])      # start date of 0.00297 % not established
        self.assertIn("ASSUMED", old["label"])
        self.assertFalse(b["assumed"])
        self.assertFalse(b["verified"] or a["verified"])       # nothing claims verified
        r = b["rates"]
        self.assertEqual((r["stt_sell_pct"], r["stamp_duty_buy_pct"], r["gst_pct"]), (0.025, 0.003, 18.0))
        self.assertEqual(r["brokerage"], {"per_order_flat": 20.0, "per_order_pct": 0.1, "rule": "lower_of_flat_and_pct"})
        self.assertIn("sebi_fee_pct", r)
        self.assertIn("ipft_pct", r)
        self.assertIn(1.0, EXEC["cost_sensitivity_multipliers"])


class SpecValidatorV2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.folder = self.tmp / "s"
        shutil.copytree(REAL, self.folder)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def mutate(self, name, fn, text):
        p = self.folder / name
        doc = json.loads(p.read_text(encoding="utf-8"))
        fn(doc)
        p.write_text(json.dumps(doc), encoding="utf-8")
        lock = json.loads((self.folder / S.LOCK_FILE).read_text(encoding="utf-8"))
        lock["baselines"] = S.lock_entries(self.folder)
        (self.folder / S.LOCK_FILE).write_text(json.dumps(lock), encoding="utf-8")
        with self.assertRaisesRegex(S.SpecError, text):
            S.load_baselines(self.folder)

    def test_quarantine_cannot_become_substitution(self):
        self.mutate("common.v2.json", lambda d: d["previous_close"].update(on_disagreement="use_intraday"),
                    "never substitute")

    def test_assumption_label_must_say_unverified(self):
        self.mutate("common.v2.json", lambda d: d.update(tradability_assumption_label="assumed"), "UNVERIFIED")

    def test_participation_never_on_execution_bar(self):
        self.mutate("portfolio.v2.json", lambda d: d["sizing"].update(participation_basis="execution_bar_volume"),
                    "never the execution bar")

    def test_slippage_cannot_claim_verified(self):
        self.mutate("execution.v2.json", lambda d: d.update(slippage_verified=True), "slippage_verified")

    def test_all_scenarios_reported(self):
        self.mutate("execution.v2.json", lambda d: d.update(report_scenarios=["base"]), "every slippage scenario")

    def test_cost_schedule_gap_refused(self):
        self.mutate("execution.v2.json", lambda d: d["cost_schedule"][1].update(
            effective_from="2026-03-02", established_from="2026-03-02"), "day after")

    def test_first_entry_needs_null_start(self):
        self.mutate("execution.v2.json", lambda d: d["cost_schedule"][0].update(effective_from="2020-01-01"),
                    "effective_from null")

    def test_reversal_own_open_rule_refused(self):
        self.mutate("vwap_reversal.v2.json", lambda d: d["entry"].update(prior_trend_rule="bearish_bodies"),
                    "consecutive_closes")

    def test_current_must_be_locked(self):
        p = self.folder / S.LOCK_FILE
        lock = json.loads(p.read_text(encoding="utf-8"))
        lock["current"]["common"] = 9
        p.write_text(json.dumps(lock), encoding="utf-8")
        with self.assertRaisesRegex(S.SpecError, "not a locked baseline"):
            S.load_baselines(self.folder)


# ================================================================== eligibility (Q1)

class EligibilityTests(unittest.TestCase):
    def el(self, side, e, mode="historical", common=COMMON, close=100.0, prev=None):
        return C.eligibility(side, close, prev or prev_ok(), e, common, mode)

    def test_historical_long_assumed_and_labelled_never_verified(self):
        r = self.el("long", unknown_el())
        self.assertTrue(r["eligible"])
        self.assertEqual(r["tradability"], "ASSUMED")
        self.assertTrue(any(LABEL in x for x in r["labels"]))

    def test_historical_short_without_dated_evidence_rejected(self):
        r = self.el("short", unknown_el())
        self.assertFalse(r["eligible"])
        self.assertTrue(any("short-selling" in f for f in r["failures"]))

    def test_current_evidence_never_applied_to_the_past(self):
        e = C.Eligibility(1e9, {n: {"state": "VERIFIED", "dated": False, "source": "today's file"}
                                for n in ("series", "suspension", "mis", "surveillance_short", "short_selling")})
        r = self.el("short", e)
        self.assertFalse(r["eligible"])
        self.assertTrue(any("not dated" in f for f in r["failures"]))

    def test_short_with_dated_evidence_verified(self):
        r = self.el("short", full_dated_el())
        self.assertTrue(r["eligible"])
        self.assertEqual(r["tradability"], "VERIFIED")
        self.assertEqual(r["labels"], [])

    def test_blocked_rejects_even_long(self):
        e = unknown_el()
        e.restrictions["surveillance_long"] = {"state": "BLOCKED", "dated": True, "source": "x"}
        self.assertFalse(self.el("long", e)["eligible"])

    def test_missing_circuit_is_execution_uncertainty_in_history(self):
        r = self.el("long", unknown_el())
        self.assertTrue(r["eligible"])
        self.assertTrue(any("circuit" in u for u in r["execution_uncertainties"]))

    def test_paper_fails_closed_on_unknowns_and_circuit(self):
        r = self.el("long", unknown_el(), mode="paper")
        self.assertFalse(r["eligible"])
        self.assertTrue(any("circuit" in f for f in r["failures"]))

    def test_circuit_room(self):
        e = full_dated_el()
        e.circuit = {"lower": 90.0, "upper": 100.5, "source": "synthetic"}
        r = self.el("long", e)
        self.assertFalse(r["eligible"])
        self.assertTrue(any("circuit room" in f for f in r["failures"]))

    def test_v1_fail_closed_policy_rejects_long(self):
        self.assertFalse(self.el("long", unknown_el(), common=COMMON_V1)["eligible"])

    def test_live_mode_does_not_exist(self):
        with self.assertRaises(C.StrategyInputError):
            self.el("long", unknown_el(), mode="live")

    def test_price_and_traded_value(self):
        e = unknown_el()
        e.avg_daily_traded_value = 1e7
        r = self.el("long", e, close=40.0)
        self.assertEqual(len([f for f in r["failures"] if "price" in f or "traded value" in f]), 2)


# ================================================================== previous close (Q4)

class PreviousCloseTests(unittest.TestCase):
    def test_inside_last_30_minutes_range_ok(self):
        p = prev_ok(100.0)
        self.assertEqual(p["status"], "ok")
        self.assertEqual(p["value"], 100.0)

    def test_disagreement_quarantines_without_substitution(self):
        p = C.previous_close(103.0, prev_session_1m(PREV_DAY, (99.6, 100.4)), PREV_DAY, COMMON)
        self.assertEqual(p["status"], "quarantined")
        self.assertIsNone(p["value"])
        self.assertEqual(p["rejected_value"], 103.0)
        r = mom(history() + today_from_closes(RISE, first_open=100.0), T1020, prev=p)
        self.assertFalse(r["signal"])
        self.assertTrue(any("previous close" in x for x in r["rejections"]))

    def test_tolerance_edge(self):
        # 100.4 + 0.1 % of 100.5 = 100.5005 -> inside
        self.assertEqual(C.previous_close(100.5, prev_session_1m(PREV_DAY, (99.6, 100.4)), PREV_DAY,
                                          COMMON)["status"], "ok")

    def test_no_intraday_bars_is_labelled(self):
        p = C.previous_close(100.0, [], PREV_DAY, COMMON)
        self.assertEqual(p["status"], "unchecked")
        r = mom(history() + today_from_closes(RISE, first_open=100.0), T1020, prev=p)
        self.assertTrue(r["signal"])
        self.assertTrue(any("NOT cross-checked" in x for x in r["labels"]))

    def test_bars_before_cross_check_window_ignored(self):
        early = [bar(at(PREV_DAY, 14, 0), 103, 103.2, 102.8, 103, 100, minutes=1)]
        self.assertEqual(C.previous_close(103.0, early, PREV_DAY, COMMON)["status"], "unchecked")

    def test_missing(self):
        self.assertEqual(C.previous_close(None, [], PREV_DAY, COMMON)["status"], "missing")


# ================================================================== ranking (Q5)

class RankingTests(unittest.TestCase):
    def sig(self, sym, key, a, b, c):
        return {"symbol": sym, "key": key, "ranking_values": {"abs_change_pct": a, "relative_volume": b,
                                                                 "ema_separation_atr": c}}

    def test_lexicographic_first_key_dominates(self):
        order = MOM["ranking"]
        out = C.rank_candidates([self.sig("A", "k1", 2.0, 9.0, 9.0), self.sig("B", "k2", 3.0, 1.0, 0.1)], order)
        self.assertEqual([s["symbol"] for s in out], ["B", "A"])
        self.assertEqual([s["rank"] for s in out], [1, 2])

    def test_ties_fall_through_then_symbol_then_key(self):
        order = MOM["ranking"]
        s = [self.sig("C", "k3", 2.0, 1.5, 0.5), self.sig("A", "k9", 2.0, 1.5, 0.5),
             self.sig("A", "k1", 2.0, 1.5, 0.5), self.sig("D", "k4", 2.0, 1.6, 0.1)]
        out = C.rank_candidates(s, order)
        self.assertEqual([(x["symbol"], x["key"]) for x in out], [("D", "k4"), ("A", "k1"), ("A", "k9"), ("C", "k3")])
        self.assertEqual(out, C.rank_candidates(list(reversed(s)), order))

    def test_missing_value_refused(self):
        with self.assertRaises(C.StrategyInputError):
            C.rank_candidates([{"symbol": "A", "key": "k", "ranking_values": {"abs_change_pct": 1.0}}], MOM["ranking"])

    def test_universe_top_n_and_ties(self):
        rows = [{"symbol": "B", "key": "kb", "change_pct": 2.0}, {"symbol": "A", "key": "ka", "change_pct": 2.0},
                {"symbol": "C", "key": "kc", "change_pct": -1.0}, {"symbol": "Z", "key": "kz", "change_pct": 0.0},
                {"symbol": "N", "key": "kn", "change_pct": None}]
        r = C.rank_universe(rows, 1)
        self.assertEqual(r["gainers"], {"ka": 1})
        self.assertEqual(r["losers"], {"kc": 1})
        self.assertEqual(r["unranked"], ["kn"])


# ================================================================== momentum

class MomentumTests(unittest.TestCase):
    def setUp(self):
        self.bars = history() + today_from_closes(RISE, first_open=100.0)

    def test_long_signal_at_1020_with_assumption_label(self):
        r = mom(self.bars, T1020)
        self.assertTrue(r["signal"], r["rejections"])
        self.assertEqual(r["side"], "long")
        self.assertEqual(r["tradability"], "ASSUMED")
        self.assertTrue(any(LABEL in x for x in r["labels"]))
        self.assertTrue(r["execution_uncertainties"])
        self.assertTrue(all(x["pass"] for x in r["rules"]))
        self.assertEqual(set(r["ranking_values"]), set(MOM["ranking"]))

    def test_spec_sides_are_enforced(self):
        r = mom(self.bars, T1020, spec=EXPS["mom_short_only"]["spec"])
        self.assertFalse(r["signal"])
        self.assertIn("side long not enabled by the spec", r["rejections"][0])
        self.assertTrue(mom(self.bars, T1020, spec=EXPS["mom_long_only"]["spec"])["signal"])

    def test_q7_nothing_before_1020(self):
        r = mom(self.bars, at(TODAY, 10, 15))
        self.assertFalse(r["signal"])
        self.assertIn("earliest_decision_time", r["rejections"][0])

    def test_q7_today_only_warmup_even_without_the_time_guard(self):
        spec = copy.deepcopy(MOM)
        spec["entry"]["earliest_decision_time"] = "09:20"
        r = mom(self.bars, at(TODAY, 10, 0), spec=spec)
        self.assertFalse(r["signal"])
        self.assertIn("er insufficient_history", r["rejections"][0])
        self.assertIn("crossings insufficient_history", r["rejections"][0])

    def test_short_needs_dated_evidence(self):
        bars = history() + today_from_closes(FALL, first_open=100.0)
        r = mom(bars, T1020, membership=as_loser(), prev=prev_ok())
        self.assertFalse(r["signal"])
        self.assertEqual(r["side"], "short")
        self.assertTrue(all(x["pass"] for x in r["rules"]))      # setup valid, eligibility rejects
        ok = mom(bars, T1020, membership=as_loser(), el=full_dated_el())
        self.assertTrue(ok["signal"], ok["rejections"])
        self.assertEqual(ok["tradability"], "VERIFIED")

    def test_not_top_n(self):
        r = mom(self.bars, T1020, membership={"gainers": {}, "losers": {}, "unranked": []})
        self.assertFalse(r["signal"])

    def test_outside_windows(self):
        r = mom(self.bars, at(TODAY, 14, 30))
        self.assertFalse(r["signal"])
        self.assertIn("outside", r["rejections"][0])
        r = mom(self.bars, T1020, spec=EXPS["mom_window_afternoon"]["spec"])
        self.assertFalse(r["signal"])

    def test_missing_signal_bar_never_filled(self):
        bars = [b for b in self.bars if b.start != at(TODAY, 10, 15)]
        r = mom(bars, T1020)
        self.assertFalse(r["signal"])
        self.assertIn("missing", r["rejections"][0])

    def test_rule_failure_rvol(self):
        r = mom(history() + today_from_closes(RISE, vol=1000, first_open=100.0), T1020)
        self.assertFalse(r["signal"])
        self.assertTrue(any("relative_volume" in x for x in r["rejections"]))

    def test_insufficient_history(self):
        r = mom(today_from_closes(RISE, first_open=100.0), T1020)
        self.assertFalse(r["signal"])
        self.assertIn("indicators not valid", r["rejections"][0])

    def test_no_lookahead(self):
        a = mom(self.bars, T1020)
        mutated = [b if b.end <= T1020 else replace(b, close=b.close * 3, high=b.high * 3, volume=b.volume * 50)
                   for b in self.bars]
        self.assertEqual(a, mom(mutated, T1020))
        self.assertEqual(a, mom(self.bars, T1020))      # deterministic

    def test_plan_exits_from_actual_entry(self):
        s = mom(self.bars, T1020)
        p = M.plan_exits(s, 105.0)
        atr = s["exit_plan"]["atr"]
        self.assertAlmostEqual(p["stop"], 105.0 - 1.2 * atr)
        self.assertAlmostEqual(p["target"], 105.0 + 2.0 * 1.2 * atr)
        sh = mom(history() + today_from_closes(FALL, first_open=100.0), T1020, membership=as_loser(),
                 el=full_dated_el())
        q = M.plan_exits(sh, 95.0)
        self.assertGreater(q["stop"], 95.0)
        self.assertLess(q["target"], 95.0)

    def test_q2_baseline_ignores_ema_cross_variant_exits(self):
        entry = T1020
        bars = history() + today_from_closes(RISE[:13] + [RISE[12] - 0.6 * i for i in range(1, 8)], first_open=100.0)
        self.assertFalse(M.bar_exit(side="long", entry_time=entry, bars_5m=bars, t=at(TODAY, 10, 50),
                                    spec=EXPS["mom_opposite_ema_cross"]["spec"], common=COMMON)["exit"])
        t = at(TODAY, 10, 55)              # EMA9 101.969 < EMA21 101.994 first here
        base = M.bar_exit(side="long", entry_time=entry, bars_5m=bars, t=t, spec=MOM, common=COMMON)
        self.assertFalse(base["exit"])
        var = M.bar_exit(side="long", entry_time=entry, bars_5m=bars, t=t,
                         spec=EXPS["mom_opposite_ema_cross"]["spec"], common=COMMON)
        self.assertEqual(var, {"exit": True, "reason": "opposite_ema_cross", "at": t})
        var2 = M.bar_exit(side="long", entry_time=entry, bars_5m=bars, t=at(TODAY, 10, 30),
                          spec=EXPS["mom_ema_exit"]["spec"], common=COMMON)
        self.assertEqual(var2["reason"], "close_cross_ema_fast")

    def test_time_exit_12_bars_and_square_off(self):
        e = T1020
        self.assertFalse(M.bar_exit(side="long", entry_time=e, bars_5m=self.bars, t=at(TODAY, 11, 15),
                                    spec=MOM, common=COMMON)["exit"])
        r = M.bar_exit(side="long", entry_time=e, bars_5m=self.bars, t=at(TODAY, 11, 20), spec=MOM, common=COMMON)
        self.assertEqual((r["reason"], r["bars_held"]), ("time_exit", 12))
        late = at(TODAY, 14, 25)
        r = M.bar_exit(side="long", entry_time=late, bars_5m=self.bars, t=at(TODAY, 15, 10), spec=MOM, common=COMMON)
        self.assertEqual(r["reason"], "square_off")

    def test_off_grid_time_refused(self):
        with self.assertRaises(C.StrategyInputError):
            mom(self.bars, at(TODAY, 10, 22))


# ================================================================== reversal

def rev_bars(closes=REV_LONG):
    return history() + today_from_closes(closes, first_open=100.0)


class ReversalTests(unittest.TestCase):
    def test_long_signal(self):
        r = rev(rev_bars(), T1100)
        self.assertTrue(r["signal"], r["rejections"])
        self.assertEqual(r["side"], "long")
        self.assertEqual(r["tradability"], "ASSUMED")

    def test_spec_sides_are_enforced(self):
        r = rev(rev_bars(), T1100, spec=EXPS["rev_short_only"]["spec"])
        self.assertFalse(r["signal"])
        self.assertIn("side long not enabled by the spec", r["rejections"][0])
        self.assertTrue(rev(rev_bars(), T1100, spec=EXPS["rev_long_only"]["spec"])["signal"])

    def test_short_rejected_without_dated_evidence_and_accepted_with_it(self):
        bars = rev_bars(REV_SHORT)
        r = rev(bars, T1100, membership=as_gainer())
        self.assertFalse(r["signal"])
        self.assertTrue(all(x["pass"] for x in r["rules"]))
        ok = rev(bars, T1100, membership=as_gainer(), el=full_dated_el())
        self.assertTrue(ok["signal"], ok["rejections"])
        self.assertEqual(ok["side"], "short")

    def test_q11_bearish_bodies_without_lower_closes_fail(self):
        bars = rev_bars()
        b1 = at(TODAY, 10, 50)        # B-1: close 90.0 -> make it 90.6 (> B-2 close 90.5) but bearish
        bars = [bar(b.start, 91.5, 91.6, 90.4, 90.6, b.volume) if b.start == b1 else b for b in bars]
        r = rev(bars, T1100)
        self.assertFalse(r["signal"])
        self.assertTrue(any("prior_consecutive_closes" in x for x in r["rejections"]))

    def test_q11_lower_closes_with_bullish_bodies_pass(self):
        bars = rev_bars()
        b1 = at(TODAY, 10, 50)        # B-1 bullish body, close 90.0 < B-2 close 90.5
        bars = [bar(b.start, 89.8, 90.1, 89.7, 90.0, b.volume) if b.start == b1 else b for b in bars]
        r = rev(bars, T1100)
        self.assertTrue(r["signal"], r["rejections"])

    def test_q3_stop_uses_signal_bar_extreme_plus_buffer(self):
        bars = rev_bars()
        b0 = at(TODAY, 10, 55)        # signal bar dips to 88.0 then closes 92.5
        bars = [bar(b.start, 90.0, 92.6, 88.0, 92.5, b.volume) if b.start == b0 else b for b in bars]
        r = rev(bars, T1100)
        self.assertTrue(r["signal"], r["rejections"])
        p = r["exit_plan"]
        self.assertEqual(p["swing_extreme"], 88.0)
        self.assertAlmostEqual(p["stop"], 88.0 - 0.1 * p["atr"])

    def test_q3_vwap_target_frozen_at_signal(self):
        bars = rev_bars()
        r = rev(bars, T1100)
        vwap_t = C.indicators_at(bars, T1100, REV)["vwap"].value
        self.assertEqual(r["exit_plan"]["target_vwap_at_signal"], vwap_t)
        more = rev_bars(REV_LONG + [94.0, 95.0])
        vwap_later = C.indicators_at(more, at(TODAY, 11, 10), REV)["vwap"].value
        self.assertNotEqual(vwap_t, vwap_later)
        p = R.plan_exits(r, 91.5)
        self.assertTrue(p["accepted"], p)
        self.assertEqual(p["target"], vwap_t)

    def test_min_reward_and_entry_checks(self):
        r = rev(rev_bars(), T1100)
        vw, stop = r["exit_plan"]["target_vwap_at_signal"], r["exit_plan"]["stop"]
        ok = R.plan_exits(r, 91.5)                      # risk 1.68, reward 3.26
        self.assertTrue(ok["accepted"], ok)
        self.assertGreaterEqual(ok["reward_r"], 1.0)
        self.assertEqual(R.plan_exits(r, 92.6)["reason"], "insufficient_reward")   # reward 2.16 < risk 2.78
        near = (vw + stop) / 2 + 0.01                   # just under 1R
        self.assertEqual(R.plan_exits(r, near)["reason"], "insufficient_reward")
        self.assertEqual(R.plan_exits(r, vw + 0.1)["reason"], "entry_beyond_target")
        self.assertEqual(R.plan_exits(r, stop - 0.1)["reason"], "entry_beyond_stop")

    def test_fixed_1_5r_variant(self):
        r = rev(rev_bars(), T1100, spec=EXPS["rev_target_1_5r"]["spec"])
        p = R.plan_exits(r, 92.6)
        self.assertAlmostEqual(p["target"], 92.6 + 1.5 * (92.6 - r["exit_plan"]["stop"]))
        self.assertAlmostEqual(p["reward_r"], 1.5)

    def test_pattern_needs_todays_contiguous_bars(self):
        bars = history() + today_from_closes([99.0, 98.0, 97.5, 99.5], first_open=100.0)
        r = rev(bars, at(TODAY, 9, 30))
        self.assertFalse(r["signal"])
        self.assertIn("contiguous", r["rejections"][0])
        gap = [b for b in rev_bars() if b.start != at(TODAY, 10, 45)]
        self.assertIn("contiguous", rev(gap, T1100)["rejections"][0])

    def test_extension_rule(self):
        r = rev(rev_bars(), T1100, spec=EXPS["rev_ext_2_0"]["spec"])
        ext = r["ranking_values"].get("vwap_extension_atr") or next(
            x["value"] for x in r["rules"] if x["rule"] == "vwap_extension_atr")
        self.assertEqual(r["signal"], ext >= 2.0)

    def test_time_exit_6_bars(self):
        e = T1100
        self.assertFalse(R.bar_exit(entry_time=e, t=at(TODAY, 11, 25), spec=REV, common=COMMON)["exit"])
        self.assertEqual(R.bar_exit(entry_time=e, t=at(TODAY, 11, 30), spec=REV, common=COMMON)["reason"],
                         "time_exit")

    def test_no_lookahead_and_deterministic(self):
        bars = rev_bars(REV_LONG + [80.0, 120.0])
        a = rev(bars, T1100)
        self.assertEqual(a, rev(rev_bars(), T1100))
        self.assertEqual(a, rev(bars, T1100))

    def test_wrong_spec_refused(self):
        with self.assertRaises(C.StrategyInputError):
            rev(rev_bars(), T1100, spec=MOM)


if __name__ == "__main__":
    unittest.main()
