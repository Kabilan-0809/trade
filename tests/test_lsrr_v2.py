"""LSRR v2: pre-backtest audit items M1 (tick provenance), M2 (per-level duplicates with fallback) and
M3 (signal-candle same-slot RVOL). SYNTHETIC bars and SYNTHETIC reference records only; never market data."""

from __future__ import annotations

import copy
import json
import math
import subprocess
import sys
import unittest
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from nse_trader.indicators import INSUFFICIENT, ZERO_BASELINE
from nse_trader.strategy import lsrr as L
from tests.strategy_fixtures import PRIOR_DAYS, TODAY, at, flat_session, history
from tests.test_lsrr_strategy import COMMON, FLAT, LONG_PDL_0920, T0925, T0935, T0940, ev, today
from tests.test_strategy_phase3 import BASE, KEY, SYM, prev_ok, unknown_el

SPEC1 = BASE["lsrr@1"]["doc"]
SPEC2 = BASE["lsrr@2"]["doc"]
T0920, T0945 = at(TODAY, 9, 20), at(TODAY, 9, 45)
ASSUMED = "TICK SIZE ASSUMED 0.05 (no validated point-in-time reference)"
GOOD_REF = {"value": 0.01, "source": "NSE_TICK_SIZE_CIRCULAR", "verified": True, "units": "INR",
            "effective_from": "2026-01-01"}                       # SYNTHETIC record, complete provenance

OR3 = [(100, 100.1, 99.85, 100)] * 3                              # ORH 100.1 / ORL 99.85 (PDH 100.3, PDL 99.7)
ORL_ONLY = (99.95, 100.0, 99.7, 99.98)                            # sweeps ORL boundary 99.75, not PDL (low = PDL)
ORL_AND_PDL = (100.0, 100.05, 99.4, 100.0)                        # sweeps both; ORL nearer the close
ORH_ONLY = (100.05, 100.3, 100.0, 100.02)                         # mirror: sweeps ORH boundary 100.2, not PDH
ORH_AND_PDH = (100.0, 100.6, 99.95, 100.0)


def ev2(rows, t, **kw):
    return ev(rows, t, spec=kw.pop("spec", SPEC2), **kw)


def cand(d):
    return {c["level"]: c["status"] for c in d["candidates"]}


def with_slot_volume(hist, hhmm, vol=None, drop_days=(), incomplete_days=()):
    out = []
    for b in hist:
        if b.start.strftime("%H:%M") == hhmm:
            if b.start.date() in drop_days:
                continue
            if b.start.date() in incomplete_days:
                b = replace(b, complete=False)
            elif vol is not None:
                b = replace(b, volume=vol)
        out.append(b)
    return out


# ------------------------------------------------------------------ M1: tick-size provenance

class TickProvenanceTests(unittest.TestCase):
    DAY = TODAY

    def r(self, **change):
        ref = dict(GOOD_REF)
        for k, v in change.items():
            if v is ...:
                ref.pop(k, None)
            else:
                ref[k] = v
        return L.resolve_tick(ref, SPEC2, self.DAY)

    def assert_assumed(self, res, why):
        self.assertEqual((res["value"], res["source"], res["verified"], res["label"]), (0.05, "assumed", False, ASSUMED))
        self.assertIn(why, res["reference_rejected"])

    def test_valid_verified_historical_reference(self):
        res = L.resolve_tick(GOOD_REF, SPEC2, TODAY)
        self.assertEqual(res, {"value": 0.01, "source": "NSE_TICK_SIZE_CIRCULAR", "verified": True, "units": "INR",
                               "effective_from": "2026-01-01", "label": None, "reference_rejected": None})
        same_day = self.r(effective_from=TODAY.isoformat(), effective_to=TODAY.isoformat())
        self.assertTrue(same_day["verified"])

    def test_unverified_reference(self):
        for v in (False, None, "true", 1, ...):
            self.assert_assumed(self.r(verified=v), "reference not verified")

    def test_missing_or_unrecognised_source(self):
        self.assert_assumed(self.r(source=...), "reference source missing")
        self.assert_assumed(self.r(source=""), "reference source missing")
        # the current Upstox instrument master is never trusted as historically verified, even if marked verified
        for s in ("UPSTOX_INSTRUMENT_MASTER", "upstox instrument master raw", "reference", "nse_tick_size_circular"):
            self.assert_assumed(self.r(source=s), "not recognised")

    def test_missing_units(self):
        self.assert_assumed(self.r(units=...), "reference units missing")
        self.assert_assumed(self.r(units=""), "reference units missing")

    def test_ambiguous_units_never_inferred_or_converted(self):
        for u in ("paise", "rupees", "inr", "INR/paise", "Rs", 1):
            self.assert_assumed(self.r(units=u), "not accepted")
        # a raw instrument-master style value in paise is never divided by 100
        self.assert_assumed(self.r(value=5.0, units="paise"), "not accepted")
        self.assert_assumed(self.r(value=5.0), "outside the sane range")

    def test_effective_date_after_session_or_expired(self):
        self.assert_assumed(self.r(effective_from=(TODAY + timedelta(days=1)).isoformat()), "is after the session")
        self.assert_assumed(self.r(effective_to=(TODAY - timedelta(days=1)).isoformat()), "is before the session")
        for bad in (..., None, "2026-1-1", "yesterday", 20260101, at(TODAY, 9, 15)):
            self.assert_assumed(self.r(effective_from=bad), "effective_from missing")
        self.assert_assumed(L.resolve_tick(GOOD_REF, SPEC2, None), "trading session day unknown")

    def test_invalid_or_non_positive_value(self):
        for v in (0, 0.0, -0.05, 1.5, 0.005):
            self.assert_assumed(self.r(value=v), "outside the sane range")
        for v in (None, "0.05", True, math.nan, math.inf, ...):
            self.assert_assumed(self.r(value=v), "not a finite number")
        self.assert_assumed(self.r(value=0.025), "not a whole number of paise")
        self.assert_assumed(L.resolve_tick("0.05", SPEC2, TODAY), "not a record")
        self.assert_assumed(L.resolve_tick(None, SPEC2, TODAY), "no tick-size reference supplied")

    def test_fallback_never_labelled_verified_and_reject_mode(self):
        res = self.r(verified=False)
        self.assertFalse(res["verified"])
        self.assertNotEqual(res["source"], GOOD_REF["source"])
        spec = copy.deepcopy(SPEC2)
        spec["tick_size"]["on_missing"] = "reject"
        rej = L.resolve_tick(dict(GOOD_REF, units="paise"), spec, TODAY)
        self.assertIsNone(rej["value"])
        self.assertIn("no validated tick size", rej["reason"])
        self.assertIn("units 'paise' not accepted", rej["reason"])

    def test_labels_propagate_through_decisions(self):
        ok = ev2(LONG_PDL_0920, T0925, tick=GOOD_REF)
        self.assertTrue(ok["signal"], ok["rejections"])
        self.assertEqual((ok["tick"]["verified"], ok["exit_plan"]["tick"], ok["exit_plan"]["tick_source"],
                          ok["exit_plan"]["tick_verified"]), (True, 0.01, "NSE_TICK_SIZE_CIRCULAR", True))
        self.assertNotIn(ASSUMED, ok["labels"])
        bad = ev2(LONG_PDL_0920, T0925, tick=dict(GOOD_REF, effective_from="2027-01-01"))
        self.assertTrue(bad["signal"], bad["rejections"])
        self.assertEqual((bad["tick"]["verified"], bad["exit_plan"]["tick"], bad["exit_plan"]["tick_source"],
                          bad["exit_plan"]["tick_verified"]), (False, 0.05, "assumed", False))
        self.assertIn(ASSUMED, bad["labels"])
        self.assertIn("after the session", bad["tick"]["reference_rejected"])

    def test_labels_propagate_to_orders_and_positions(self):
        from nse_trader.marketdata.models import Candle
        from nse_trader.simulator.signals import StrategySignals
        from tests.sim_fixtures import t
        from tests.test_lsrr_simulator import A, LREFS, lsim
        one, s = [], t("09:15")
        while s <= t("15:29"):
            lo = 99.4 if s == t("09:22") else 99.95
            one.append(Candle(s, 100.0, 100.05, lo, 100.0, 400, 0.0, 1, True))
            s += timedelta(minutes=1)
        for ref, assumed in ((GOOD_REF, False), (dict(GOOD_REF, source="UPSTOX_INSTRUMENT_MASTER"), True)):
            src = StrategySignals(strategies={"lsrr": SPEC2}, common=BASE[LREFS["common"]]["doc"], mode="historical",
                                  prev_by_key={A: prev_ok()}, eligibility_by_key={A: unknown_el()},
                                  circuit_scenario="exploratory", tick_by_key={A: ref})
            st = lsim({A: one}, [], source=src, history_5m={A: history()}).run(until=t("09:30"))
            pos = st["book"]["positions"][A]
            entry = [e for e in st["entries"].values() if e["key"] == A][0]          # the order (entry intent)
            self.assertEqual(ASSUMED in pos["labels"], assumed, pos["labels"])
            self.assertEqual(ASSUMED in entry["labels"], assumed, entry["labels"])
            self.assertEqual(entry["signal"]["exit_plan"]["tick_verified"], not assumed)
            self.assertEqual(entry["signal"]["tick"]["verified"], not assumed)


# ------------------------------------------------------------------ M2: per-level duplicates with fallback

class DuplicateFallbackTests(unittest.TestCase):
    def test_previous_orl_signal_then_fresh_pdl_signal(self):
        rows = OR3 + [ORL_ONLY, ORL_AND_PDL]
        first = ev2(rows, T0935)
        self.assertTrue(first["signal"], first["rejections"])
        self.assertEqual(first["level"]["level"], "ORL")
        d = ev2(rows, T0940)
        self.assertTrue(d["signal"], d["rejections"])
        self.assertEqual(d["level"]["level"], "PDL")
        self.assertEqual(d["selection"]["level"], "PDL")
        self.assertEqual(cand(d), {"ORL": "duplicate", "PDL": "selected"})
        dup = [c for c in d["candidates"] if c["level"] == "ORL"][0]
        self.assertEqual(dup["duplicate_of"], T0935)
        self.assertIn("already gave a complete qualifying signal at 09:35", dup["why"])
        # v1 on the same bars: the nearest level is a duplicate and there is no fallback (the audited behaviour)
        v1 = ev(rows, T0940, spec=SPEC1)
        self.assertFalse(v1["signal"])
        self.assertIn("duplicate: long ORL", v1["rejections"][0])

    def test_nearest_duplicate_next_eligible_short_mirror(self):
        rows = OR3[:2] + [(100, 100.1, 99.85, 100)] + [ORH_ONLY, ORH_AND_PDH]
        self.assertEqual(ev2(rows, T0935)["level"]["level"], "ORH")
        d = ev2(rows, T0940, el=_short_ok())
        self.assertTrue(d["signal"], d["rejections"])
        self.assertEqual((d["side"], d["level"]["level"]), ("short", "PDH"))
        self.assertEqual(cand(d), {"ORH": "duplicate", "PDH": "selected"})

    def test_two_simultaneous_non_duplicate_levels(self):
        d = ev2(OR3 + [ORL_AND_PDL], T0935)
        self.assertTrue(d["signal"], d["rejections"])
        self.assertEqual(d["level"]["level"], "ORL")                     # 99.85 nearer the close 100.0 than 99.7
        self.assertEqual(cand(d), {"ORL": "selected", "PDL": "not_selected"})
        self.assertEqual([c["level"] for c in d["candidates"]], ["ORL", "PDL"])   # ordered by distance

    def test_nearest_ineligible_next_eligible(self):
        # TEST-ONLY spec copy: with the approved 0.70 a bar can never pass close location on both sides; 0.40
        # makes a resistance and a support level both geometry-ok so eligibility decides (historical shorts are
        # ineligible without dated evidence).
        spec = copy.deepcopy(SPEC2)
        spec["entry"]["min_close_location"] = 0.4
        bar = (100.0, 100.6, 99.4, 100.05)                              # sweeps PDH and PDL; PDH nearer the close
        d = ev2([FLAT, bar], T0925, spec=spec)
        self.assertTrue(d["signal"], d["rejections"])
        self.assertEqual((d["side"], d["level"]["level"]), ("long", "PDL"))
        self.assertEqual(cand(d), {"PDH": "ineligible", "PDL": "selected"})
        self.assertEqual(d["candidates"][0]["level"], "PDH")
        v1 = ev([FLAT, bar], T0925, spec=dict(copy.deepcopy(SPEC1), entry=dict(SPEC1["entry"], min_close_location=0.4)))
        self.assertFalse(v1["signal"])                                   # v1: the ineligible level hid the other
        self.assertEqual(v1["side"], "short")

    def test_multiple_duplicate_candidates(self):
        rows = OR3 + [ORL_ONLY, ORL_AND_PDL, ORL_AND_PDL]
        self.assertEqual(ev2(rows, T0940)["level"]["level"], "PDL")
        d = ev2(rows, T0945)
        self.assertFalse(d["signal"])
        self.assertEqual(cand(d), {"ORL": "duplicate", "PDL": "duplicate"})
        self.assertEqual(d["duplicate_of"], T0935)                       # the nearest duplicate (ORL)
        self.assertIn("no qualifying non-duplicate level", d["rejections"][0])
        self.assertIn("long PDL duplicate", d["rejections"][0])

    def test_no_eligible_candidate(self):
        quiet = OR3 + [ORL_AND_PDL[:4] + (1000,)]                        # signal-candle RVOL 1.0 < 1.5
        d = ev2(quiet, T0935)
        self.assertFalse(d["signal"])
        self.assertEqual(cand(d), {"ORL": "rules_failed", "PDL": "rules_failed"})
        self.assertIn("rules failed: signal_candle_rvol", d["candidates"][0]["why"])
        self.assertNotIn("selection", d)

    def test_equal_distance_is_deterministic(self):
        rows = [(100, 100.1, 99.7, 100)] * 3 + [ORL_AND_PDL]           # ORL == PDL == 99.7
        a, b = ev2(rows, T0935), ev2(rows, T0935)
        self.assertEqual(a["level"]["level"], "ORL")                     # tie broken by level name
        self.assertEqual(a["candidates"][0]["distance"], a["candidates"][1]["distance"])
        self.assertEqual(json.dumps(a, default=str, sort_keys=True), json.dumps(b, default=str, sort_keys=True))

    def test_duplicate_state_isolated_by_level_side_and_session(self):
        rows = OR3 + [ORL_ONLY, ORL_AND_PDL]
        bars = history() + today(rows)
        kw = dict(symbol=SYM, key=KEY, prev=prev_ok(), eligibility=unknown_el(), spec=SPEC2, common=COMMON,
                  mode="historical", circuit_scenario="exploratory", tick=None)
        self.assertEqual(L.consumed_levels(bars_5m=bars, t=T0940, **kw), {("long", "ORL"): T0935})
        self.assertEqual(L.consumed_levels(bars_5m=bars, t=T0945, **kw),
                         {("long", "ORL"): T0935, ("long", "PDL"): T0940})
        # the same opening shape in the previous session never consumes anything today
        prior = PRIOR_DAYS[-1]
        shaped = {at(prior, 9, 15 + 5 * i): r for i, r in enumerate(OR3 + [ORL_ONLY])}
        hist = [replace(b, open=shaped[b.start][0], high=shaped[b.start][1], low=shaped[b.start][2],
                        close=shaped[b.start][3]) if b.start in shaped else b for b in history()]
        bars2 = hist + today(rows)
        self.assertEqual(L.consumed_levels(bars_5m=bars2, t=T0935, **kw), {})
        d = ev2(rows, T0935, hist=hist)
        self.assertTrue(d["signal"], d["rejections"])
        self.assertEqual(d["level"]["level"], "ORL")

    def test_fresh_process_determinism(self):
        code = ("import json,sys; sys.path.insert(0, '.');"
                "from tests.test_lsrr_v2 import ev2, OR3, ORL_ONLY, ORL_AND_PDL, T0940;"
                "print(json.dumps(ev2(OR3 + [ORL_ONLY, ORL_AND_PDL], T0940), default=str, sort_keys=True))")
        root = Path(__file__).resolve().parents[1]
        outs = [subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, check=True,
                               timeout=120).stdout for _ in range(2)]
        self.assertEqual(outs[0], outs[1])
        self.assertIn('"PDL"', outs[0])


def _short_ok():
    from tests.test_strategy_phase3 import full_dated_el
    return full_dated_el()


# ------------------------------------------------------------------ M3: signal-candle same-slot RVOL

class SignalCandleRvolTests(unittest.TestCase):
    def rv(self, bars, t):
        return L.signal_candle_rvol(bars, t, 10)

    def test_same_time_slot_comparison(self):
        hist = with_slot_volume(history(), "09:20", vol=4000)            # other slots stay at 1000
        x = self.rv(hist + today([FLAT, FLAT[:4] + (5000,)]), T0925)
        self.assertTrue(x.valid)
        self.assertEqual((x.extra["slot"], x.extra["reference_mean_volume"], x.value), ("09:20", 4000.0, 1.25))
        self.assertEqual(x.extra["reference_days"], [d.isoformat() for d in reversed(PRIOR_DAYS)])
        d = ev2([FLAT, LONG_PDL_0920[1] + (5000,)], T0925, hist=hist)
        self.assertFalse(d["signal"])
        self.assertEqual([r["rule"] for r in d["rules"] if not r["pass"]], ["signal_candle_rvol"])

    def test_first_available_signal_time(self):
        d = ev2([(100.0, 100.05, 99.4, 100.0)], T0920)                   # signal bar 09:15 vs prior 09:15 bars
        self.assertTrue(d["signal"], d["rejections"])
        self.assertEqual(d["indicators"]["signal_candle_rvol"]["value"], 2.0)
        self.assertEqual(d["ranking_values"]["signal_candle_rvol"], 2.0)
        self.assertNotIn("relative_volume", d["ranking_values"])

    def test_missing_historical_observations(self):
        missing = with_slot_volume(history(), "09:20", drop_days=(PRIOR_DAYS[3],))
        x = self.rv(missing + today(LONG_PDL_0920), T0925)
        self.assertEqual(x.status, INSUFFICIENT)
        self.assertIn(f"{PRIOR_DAYS[3]}: no 09:20 bar", x.extra["skipped"])
        d = ev2(LONG_PDL_0920, T0925, hist=missing)
        self.assertFalse(d["signal"])
        self.assertIn("signal_candle_rvol insufficient_history", d["rejections"][0])
        inc = with_slot_volume(history(), "09:20", incomplete_days=(PRIOR_DAYS[4],))
        self.assertIn(f"{PRIOR_DAYS[4]}: 09:20 bar incomplete or invalid", self.rv(inc + today(LONG_PDL_0920), T0925).extra["skipped"])
        # with an older valid session available, the previous 10 VALID sessions are used
        older = flat_session(date(2026, 11, 13), 100.0) + missing
        y = self.rv(older + today(LONG_PDL_0920), T0925)
        self.assertTrue(y.valid)
        self.assertNotIn(PRIOR_DAYS[3].isoformat(), y.extra["reference_days"])
        self.assertEqual(y.extra["reference_days"][-1], "2026-11-13")

    def test_zero_reference_average(self):
        zero = with_slot_volume(history(), "09:20", vol=0)
        x = self.rv(zero + today(LONG_PDL_0920), T0925)
        self.assertEqual((x.status, x.value), (ZERO_BASELINE, None))
        d = ev2(LONG_PDL_0920, T0925, hist=zero)
        self.assertFalse(d["signal"])
        self.assertIn("signal_candle_rvol zero_baseline", d["rejections"][0])

    def test_zero_volume_signal_candle(self):
        d = ev2([FLAT, LONG_PDL_0920[1] + (0,)], T0925)
        self.assertFalse(d["signal"])
        self.assertEqual(d["indicators"]["signal_candle_rvol"]["value"], 0.0)
        self.assertEqual([r["rule"] for r in d["rules"] if not r["pass"]], ["signal_candle_rvol"])

    def test_current_session_excluded(self):
        bars = history() + today([FLAT[:4] + (900000,), FLAT[:4] + (3000,)])
        x = self.rv(bars, T0925)
        self.assertNotIn(TODAY.isoformat(), x.extra["reference_days"])
        self.assertEqual((x.extra["reference_mean_volume"], x.value), (1000.0, 3.0))

    def test_no_future_observations(self):
        base = history() + today(LONG_PDL_0920)
        later_today = today(LONG_PDL_0920 + [FLAT[:4] + (10 ** 9,)] * 3)
        future_day = [replace(b, start=b.start + timedelta(days=1), volume=10 ** 9) for b in today([FLAT] * 3)]
        a = self.rv(base, T0925)
        b = self.rv(history() + later_today + future_day, T0925)
        self.assertEqual((a.value, a.extra), (b.value, b.extra))
        d1, d2 = ev2(LONG_PDL_0920, T0925), ev2(later_today + future_day, T0925)
        self.assertEqual(d1["indicators"]["signal_candle_rvol"], d2["indicators"]["signal_candle_rvol"])

    def test_high_volume_sweep_after_quiet_morning_passes(self):
        rows = [r + (100,) for r in OR3] + [ORL_ONLY + (2000,)]
        d = ev2(rows, T0935)
        self.assertTrue(d["signal"], d["rejections"])
        self.assertEqual(d["indicators"]["signal_candle_rvol"]["value"], 2.0)
        self.assertLess(d["indicators"]["cumulative_session_rvol"]["value"], 1.5)   # 2300 / 4000
        self.assertEqual(d["context"]["cumulative_session_rvol"], d["indicators"]["cumulative_session_rvol"]["value"])
        v1 = ev(rows, T0935, spec=SPEC1)                                 # v1 cumulative RVOL rejected it
        self.assertFalse(v1["signal"])
        self.assertEqual([r["rule"] for r in v1["rules"] if not r["pass"]], ["relative_volume"])

    def test_high_cumulative_rvol_cannot_substitute(self):
        rows = [r + (10000,) for r in OR3] + [ORL_ONLY + (1000,)]
        d = ev2(rows, T0935)
        self.assertFalse(d["signal"])
        self.assertGreater(d["indicators"]["cumulative_session_rvol"]["value"], 1.5)  # 31000 / 4000
        self.assertEqual(d["indicators"]["signal_candle_rvol"]["value"], 1.0)
        self.assertEqual([r["rule"] for r in d["rules"] if not r["pass"]], ["signal_candle_rvol"])
        self.assertNotIn("relative_volume", [r["rule"] for r in d["rules"]])
        self.assertEqual(d["indicators"]["cumulative_session_rvol"]["note"], "diagnostic only; not an entry rule")


class VersionTests(unittest.TestCase):
    def test_v2_changes_only_the_approved_items(self):
        a, b = copy.deepcopy(SPEC1), copy.deepcopy(SPEC2)
        for d in (a, b):
            for k in ("version", "description", "ranking"):
                d.pop(k)
            d["indicators"].pop("rvol_definition", None)
            for k in ("level_choice", "duplicate_rule"):
                d["entry"].pop(k)
            for k in ("source_preference", "note"):
                d["tick_size"].pop(k)
        self.assertEqual(a, b)                                           # levels, zone, thresholds, exits, execution
        self.assertEqual(SPEC2["entry"]["min_relative_volume"], 1.5)
        self.assertEqual((SPEC2["exits"]["initial_stop_pct"], SPEC2["exits"]["target_pct"],
                          SPEC2["exits"]["trail_step_pct"]), (0.5, 2.0, 0.1))
        self.assertEqual(SPEC2["requires_execution"], "execution@3")

    def test_v1_lock_unchanged(self):
        self.assertEqual(BASE["lsrr@1"]["sha256"], "a9c47358b2bddeb98bc4cb1ebbf97dfd39f466c5c2a16f4df1a08b76b9d805b0")


if __name__ == "__main__":
    unittest.main()
