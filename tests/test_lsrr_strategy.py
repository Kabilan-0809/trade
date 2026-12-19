"""LSRR v1 strategy rules (pure functions; SYNTHETIC bars only, never market data)."""

from __future__ import annotations

import copy
import unittest
from unittest import mock
from dataclasses import replace
from datetime import timedelta

from nse_trader.strategy import common as C
from nse_trader.strategy import lsrr as L
from nse_trader.strategy import spec as S
from tests.strategy_fixtures import PRIOR_DAYS, TODAY, at, bar, history
from tests.test_strategy_phase3 import BASE, KEY, SYM, full_dated_el, prev_ok, unknown_el

SPEC = BASE["lsrr@1"]["doc"]
COMMON = BASE["common@3"]["doc"]
TICK = 0.05
# The synthetic history: 10 flat sessions around 100 (each bar high 100.3 / low 99.7), volume 1000 per bar.
PDH, PDL = 100.3, 99.7


def today(rows, vol=2000):
    """rows: [(o, h, l, c)] or [(o, h, l, c, v)] from 09:15 on the 5-minute grid."""
    out, t = [], at(TODAY, 9, 15)
    for r in rows:
        o, h, lo, c = r[:4]
        out.append(bar(t, o, h, lo, c, r[4] if len(r) > 4 else vol))
        t += timedelta(minutes=5)
    return out


FLAT = (100.0, 100.05, 99.95, 100.0)
LONG_PDL_0920 = [FLAT, (100.0, 100.05, 99.4, 100.0)]          # 09:20 bar sweeps PDL (boundary 99.6), reclaims
SHORT_PDH_0920 = [FLAT, (100.0, 100.6, 99.95, 100.0)]          # mirror around 100


def ev(rows, t, *, hist=None, el=None, spec=SPEC, mode="historical", tick=None, prev=None):
    bars = (history() if hist is None else hist) + today(rows) if isinstance(rows, list) and rows and \
        isinstance(rows[0], tuple) else (history() if hist is None else hist) + rows
    return L.evaluate(symbol=SYM, key=KEY, bars_5m=bars, t=t, prev=prev or prev_ok(), membership={},
                      eligibility=el or unknown_el(), spec=spec, common=COMMON, mode=mode,
                      circuit_scenario="exploratory" if mode == "historical" else None, tick=tick)


T0925, T0930, T0935, T0940 = at(TODAY, 9, 25), at(TODAY, 9, 30), at(TODAY, 9, 35), at(TODAY, 9, 40)


class SpecTests(unittest.TestCase):
    def test_spec_locked_and_approved_values(self):
        self.assertEqual(SPEC["id"], "lsrr")
        self.assertEqual(SPEC["version"], 1)
        self.assertEqual(SPEC["requires_execution"], "execution@3")
        e, x = SPEC["entry"], SPEC["exits"]
        self.assertEqual((e["zone_atr_mult"], e["zone_min_ticks"], e["min_close_location"],
                          e["min_relative_volume"], e["earliest_decision_time"]), (0.10, 2, 0.70, 1.5, "09:20"))
        self.assertEqual((x["initial_stop_pct"], x["target_pct"], x["trail_step_pct"]), (0.5, 2.0, 0.1))
        self.assertEqual(SPEC["indicators"], {"atr_period": 14, "rvol_lookback_sessions": 10})

    def test_validator_refuses_forbidden_changes(self):
        for path, val in ((("entry", "min_close_location"), 1.5), (("exits", "trail_step_pct"), 0.125), (("exits", "trail_step_pct"), 0.6),
                          (("exits", "initial_stop_pct"), 0.0), (("tick_size", "on_missing"), "guess"),
                          (("requires_execution",), "execution@2"), (("indicators", "ema_fast"), 9)):
            doc = copy.deepcopy(SPEC)
            d = doc
            for k in path[:-1]:
                d = d[k]
            d[path[-1]] = val
            with self.assertRaises(S.SpecError, msg=str(path)):
                S.validate_strategy(doc, set(COMMON["windows"]))


class LevelTests(unittest.TestCase):
    def test_previous_day_high_low(self):
        lv = L.previous_session_levels(history() + today([FLAT]), at(TODAY, 9, 20), PRIOR_DAYS[-1])
        self.assertTrue(lv["available"])
        self.assertEqual((lv["PDH"], lv["PDL"], lv["day"]), (PDH, PDL, PRIOR_DAYS[-1].isoformat()))

    def test_previous_session_uses_only_the_latest_earlier_session(self):
        h = history()
        last = [b for b in h if b.start.date() == PRIOR_DAYS[-1]]
        h = [b for b in h if b.start.date() != PRIOR_DAYS[-1]] + \
            [replace(b, high=b.high + 5) if i == 10 else b for i, b in enumerate(last)]
        self.assertEqual(L.previous_session_levels(h, at(TODAY, 9, 20), PRIOR_DAYS[-1])["PDH"], PDH + 5)

    def test_incomplete_previous_session_fails_closed(self):
        h = history()
        missing = [b for b in h if not (b.start.date() == PRIOR_DAYS[-1] and b.start.hour == 12 and b.start.minute == 0)]
        self.assertFalse(L.previous_session_levels(missing, at(TODAY, 9, 20), PRIOR_DAYS[-1])["available"])
        inc = [replace(b, complete=False) if b.start.date() == PRIOR_DAYS[-1] and b.start.hour == 15 and
               b.start.minute == 25 else b for b in h]
        self.assertFalse(L.previous_session_levels(inc, at(TODAY, 9, 20), PRIOR_DAYS[-1])["available"])
        self.assertFalse(L.previous_session_levels(today([FLAT]), at(TODAY, 9, 20), PRIOR_DAYS[-1])["available"])

    # ---- audit C2: the immediately preceding session, from the session context, never an older one
    def test_c2_normal_case_uses_expected_previous_session(self):
        d = ev(LONG_PDL_0920, T0925)                       # prev_ok(): day = PRIOR_DAYS[-1], present and complete
        self.assertEqual(prev_ok()["day"], PRIOR_DAYS[-1])
        self.assertTrue(d["signal"], d["rejections"])
        self.assertEqual((d["levels"]["PDH"], d["levels"]["PDL"]), (PDH, PDL))
        self.assertNotIn("previous_session", d["levels_unavailable"])

    def test_c2_missing_previous_session_never_substitutes_older(self):
        older = [replace(b, low=b.low - 0.5) if b.start.date() == PRIOR_DAYS[-2] and b.start.hour == 11
                 and b.start.minute == 0 else b for b in history() if b.start.date() != PRIOR_DAYS[-1]]
        lv = L.previous_session_levels(older + today([FLAT]), at(TODAY, 9, 20), PRIOR_DAYS[-1])
        self.assertFalse(lv["available"])
        self.assertNotIn("PDL", lv)
        self.assertIn(f"latest session in the history is {PRIOR_DAYS[-2]}", lv["reason"])
        d = ev([FLAT, (100.0, 100.05, 98.9, 100.0)], T0925, hist=older)   # would sweep the older PDL 99.2
        self.assertFalse(d["signal"])
        self.assertNotIn("PDL", d["levels"])
        self.assertIn("not the immediately preceding session", d["levels_unavailable"]["previous_session"])

    def test_c2_incomplete_previous_session_unavailable(self):
        inc = [replace(b, complete=False) if b.start.date() == PRIOR_DAYS[-1] and b.start.hour == 13 and
               b.start.minute == 5 else b for b in history()]
        lv = L.previous_session_levels(inc, at(TODAY, 9, 20), PRIOR_DAYS[-1])
        self.assertFalse(lv["available"])
        self.assertIn("incomplete", lv["reason"])
        self.assertFalse(ev(LONG_PDL_0920, T0925, hist=inc)["signal"])

    def test_c2_expected_day_comes_from_context_not_bars(self):
        bars = history() + today([FLAT])
        # context names a day that is not the stock's latest session (e.g. a later session absent for this stock)
        self.assertFalse(L.previous_session_levels(bars, at(TODAY, 9, 20), TODAY - timedelta(days=1))["available"])
        # no context day, or today / a future day: fail closed (no future or same-day session substituted)
        for bad in (None, TODAY, TODAY + timedelta(days=1), "not-a-date"):
            self.assertFalse(L.previous_session_levels(bars, at(TODAY, 9, 20), bad)["available"], bad)
        self.assertEqual(L.expected_previous_day({"day": "2026-11-27"}), PRIOR_DAYS[-1])
        self.assertIsNone(L.expected_previous_day({"status": "missing"}))
        no_day = {k: v for k, v in prev_ok().items() if k != "day"}
        d = ev(LONG_PDL_0920, T0925, prev=no_day)
        self.assertFalse(d["signal"])
        self.assertIn("previous_session", d["levels_unavailable"])

    def test_opening_range_only_after_three_complete_bars(self):
        rows = [(100, 101, 99.5, 100), (100, 100.5, 98.8, 99), (99, 100.2, 99, 100), FLAT]
        bars = history() + today(rows)
        self.assertFalse(L.opening_range(bars, T0925)["available"])          # before 09:30
        o = L.opening_range(bars, T0930)
        self.assertTrue(o["available"])
        self.assertEqual((o["ORH"], o["ORL"]), (101, 98.8))
        gap = [b for b in bars if b.start != at(TODAY, 9, 20)]
        self.assertFalse(L.opening_range(gap, T0935)["available"])           # never filled
        inc = [replace(b, complete=False) if b.start == at(TODAY, 9, 25) else b for b in bars]
        self.assertFalse(L.opening_range(inc, T0935)["available"])

    def test_no_lookahead_levels_never_move(self):
        rows = [(100, 101, 99.5, 100), (100, 100.5, 98.8, 99), (99, 100.2, 99, 100), FLAT]
        later = rows + [(100, 120, 80, 100)] * 6
        a = L.opening_range(history() + today(rows), T0935)
        b = L.opening_range(history() + today(later), T0935)
        c = L.opening_range(history() + today(later), at(TODAY, 10, 5))
        self.assertEqual((a["ORH"], a["ORL"]), (b["ORH"], b["ORL"]))
        self.assertEqual((a["ORH"], a["ORL"]), (c["ORH"], c["ORL"]))
        # a decision made with future bars present is identical to one made without them
        d1 = ev(LONG_PDL_0920, T0925)
        d2 = ev(LONG_PDL_0920 + [(100, 130, 70, 100)] * 4, T0925)
        self.assertEqual(L_strip(d1), L_strip(d2))


def L_strip(d):
    return {k: v for k, v in d.items() if k != "indicators"} | \
        {"indicators": {k: v for k, v in d["indicators"].items()}}


class EntryTests(unittest.TestCase):
    def test_bullish_sweep_and_reclaim(self):
        d = ev(LONG_PDL_0920, T0925)
        self.assertTrue(d["signal"], d["rejections"])
        self.assertEqual((d["side"], d["level"]["level"], d["level"]["price"]), ("long", "PDL", PDL))
        self.assertAlmostEqual(d["level"]["zone_half_width"], max(0.1 * d["exit_plan"]["atr"], 2 * TICK))
        self.assertTrue(all(r["pass"] for r in d["rules"]))
        self.assertEqual(d["entry_at"], at(TODAY, 9, 26))                   # strictly after T
        self.assertIn("not verified live execution", d["entry_rule"])
        self.assertIn("TICK SIZE ASSUMED 0.05 (no validated point-in-time reference)", d["labels"])
        self.assertEqual(d["context"]["note"], "session VWAP is context only; no LSRR rule uses it")

    def test_bearish_sweep_and_reclaim_needs_dated_short_eligibility(self):
        d = ev(SHORT_PDH_0920, T0925, el=full_dated_el())
        self.assertTrue(d["signal"], d["rejections"])
        self.assertEqual((d["side"], d["level"]["level"]), ("short", "PDH"))
        # historical policy longs_assumed_shorts_rejected: no dated short evidence -> rejected, never bypassed
        u = ev(SHORT_PDH_0920, T0925, el=unknown_el())
        self.assertFalse(u["signal"])
        self.assertTrue(any(r.startswith("ineligible") for r in u["rejections"]), u["rejections"])
        self.assertTrue(all(r["pass"] for r in u["rules"]))

    def test_long_short_symmetry(self):
        def mirror(rows):
            return [(200 - o, 200 - lo, 200 - h, 200 - c) for o, h, lo, c in rows]
        def mirror_hist():
            return [replace(b, open=200 - b.open, high=200 - b.low, low=200 - b.high, close=200 - b.close)
                    for b in history()]
        rows = [FLAT, (100.0, 100.05, 99.42, 99.98)]
        lo = ev(rows, T0925, el=full_dated_el())
        sh = ev(mirror(rows), T0925, hist=mirror_hist(), el=full_dated_el())
        self.assertTrue(lo["signal"] and sh["signal"], (lo["rejections"], sh["rejections"]))
        self.assertEqual((lo["side"], sh["side"]), ("long", "short"))
        self.assertEqual((lo["level"]["level"], sh["level"]["level"]), ("PDL", "PDH"))
        for a, b in zip(lo["rules"], sh["rules"]):
            self.assertEqual((a["rule"], a["pass"]), (b["rule"], b["pass"]))
            if a["rule"] in ("close_location", "relative_volume"):
                self.assertAlmostEqual(a["value"], b["value"], places=9)
        self.assertAlmostEqual(lo["ranking_values"]["reclaim_depth_atr"], sh["ranking_values"]["reclaim_depth_atr"])

    def test_rejection_geometry(self):
        cases = {
            "close_location": [FLAT, (100.0, 100.4, 99.4, 99.75)],      # loc (99.75-99.4)/1.0 = 0.35
            "sweep": [FLAT, (100.0, 100.05, 99.65, 100.0)],             # low 99.65 not below boundary 99.6
            "approach": [(100, 100.05, 99.5, 99.55), (99.55, 100.05, 99.4, 100.0)],   # previous close < 99.6
        }
        for rule, rows in cases.items():
            d = ev(rows, T0925)
            self.assertFalse(d["signal"], rule)
            failed = {r["rule"] for r in d["rules"] if not r["pass"]}
            self.assertIn(rule, failed, (rule, d["rejections"]))
        no_reclaim = ev([FLAT, (100.0, 100.05, 99.4, 99.65)], T0925)          # close below the level
        self.assertFalse(no_reclaim["signal"])
        self.assertIn("no sweep-and-reclaim", no_reclaim["rejections"][0])

    def test_relative_volume_confirmation(self):
        d = ev([FLAT + (1000,), (100.0, 100.05, 99.4, 100.0, 1000)], T0925)   # RVOL 1.0
        self.assertFalse(d["signal"])
        self.assertEqual([r["rule"] for r in d["rules"] if not r["pass"]], ["relative_volume"])
        ok = ev([FLAT + (1500,), (100.0, 100.05, 99.4, 100.0, 1500)], T0925)  # RVOL exactly 1.5
        self.assertTrue(ok["signal"], ok["rejections"])

    def test_missing_or_incomplete_signal_candle(self):
        bars = history() + today(LONG_PDL_0920)
        inc = [replace(b, complete=False) if b.start == at(TODAY, 9, 20) else b for b in bars]
        d = ev(inc, T0925)
        self.assertFalse(d["signal"])
        self.assertIn("missing or incomplete", d["rejections"][0])
        miss = [b for b in bars if b.start != at(TODAY, 9, 20)]
        self.assertIn("missing or incomplete", ev(miss, T0925)["rejections"][0])

    def test_warm_up(self):
        short = [b for b in history() if b.start.date() == PRIOR_DAYS[-1]]
        d = ev(LONG_PDL_0920, T0925, hist=short)                 # one prior session: RVOL needs 10
        self.assertFalse(d["signal"])
        self.assertIn("indicators not valid", d["rejections"][0])
        spec = copy.deepcopy(SPEC)
        spec["entry"]["earliest_decision_time"] = "09:30"
        self.assertIn("before earliest_decision_time", ev(LONG_PDL_0920, T0925, spec=spec)["rejections"][0])
        # 09:20 (signal bar 09:15): allowed for PDH/PDL; the approach bar is the previous session's last bar
        first = ev([(100.0, 100.05, 99.4, 100.0)], at(TODAY, 9, 20))
        self.assertTrue(first["signal"], first["rejections"])
        self.assertEqual(first["rules"][0]["value"], 99.8)          # the previous session's 15:25 close
        self.assertIn("opening_range", first["levels_unavailable"])
        self.assertIn("outside the strategy's windows", ev(LONG_PDL_0920, at(TODAY, 14, 30))["rejections"][0])

    def test_duplicate_prevention_after_complete_signal_only(self):
        sweep = (100.0, 100.05, 99.4, 100.0)
        d = ev([FLAT, sweep, sweep], T0930)
        self.assertFalse(d["signal"])
        self.assertIn("duplicate", d["rejections"][-1])
        self.assertEqual(d["duplicate_of"], T0925)
        # earlier geometry-only match (relative volume below 1.5) never suppresses a later complete signal
        d2 = ev([FLAT + (1000,), sweep + (1000,), sweep + (8000,)], T0930)
        self.assertFalse(ev([FLAT + (1000,), sweep + (1000,)], T0925)["signal"])
        self.assertTrue(d2["signal"], d2["rejections"])
        # earlier bar failing close location does not suppress either
        d3 = ev([FLAT, (100.0, 100.4, 99.4, 99.75), sweep], T0930)
        self.assertTrue(d3["signal"], d3["rejections"])
        # an earlier bar that met every rule but was INELIGIBLE at that time does not suppress a later one
        real = C.eligibility
        def el_fails_at_first_close(side, close, *a, **k):
            r = real(side, close, *a, **k)
            return dict(r, eligible=False, failures=["synthetic: ineligible at 09:25"]) if close == 100.0 else r
        with mock.patch.object(L.C, "eligibility", el_fails_at_first_close):
            first = ev([FLAT, sweep], T0925)
            later = ev([FLAT, sweep, (100.0, 100.05, 99.4, 100.01)], T0930)
        self.assertFalse(first["signal"])
        self.assertTrue(all(r["pass"] for r in first["rules"]))
        self.assertTrue(later["signal"], later["rejections"])
        self.assertFalse(ev([FLAT, sweep, (100.0, 100.05, 99.4, 100.01)], T0930)["signal"])   # control: suppressed
        # the other side / level is independent
        d4 = ev([FLAT, sweep, (100.0, 100.6, 99.95, 100.0)], T0930, el=full_dated_el())
        self.assertTrue(d4["signal"], d4["rejections"])
        self.assertEqual(d4["side"], "short")

    def test_nearest_qualifying_level(self):
        rows = [(100, 100.1, 99.85, 100), (100, 100.1, 99.85, 100), (100, 100.1, 99.85, 100),
                (100.0, 100.05, 99.3, 100.0)]
        d = ev(rows, T0935)
        self.assertTrue(d["signal"], d["rejections"])
        self.assertEqual(d["level"]["level"], "ORL")             # ORL 99.85 nearer the close than PDL 99.7
        self.assertEqual([x["level"] for x in d["other_levels"]], ["PDL"])

    def test_paper_mode_and_no_live_mode(self):
        with self.assertRaises(C.StrategyInputError):
            ev(LONG_PDL_0920, T0925, mode="live")


class TickTests(unittest.TestCase):
    def test_reference_without_provenance_falls_back_to_labelled_assumption(self):   # audit M1
        d = ev(LONG_PDL_0920, T0925, tick={"value": 0.01, "source": "synthetic reference"})
        self.assertEqual(d["tick"], {"value": 0.05, "source": "assumed", "verified": False,
                                     "reference_rejected": "reference not verified"})
        self.assertIn("TICK SIZE ASSUMED 0.05 (no validated point-in-time reference)", d["labels"])

    def test_verified_reference_tick_wins_and_is_recorded(self):
        ref = {"value": 0.01, "source": "NSE_TICK_SIZE_CIRCULAR", "verified": True, "units": "INR",
               "effective_from": "2026-01-01"}                   # SYNTHETIC record with complete provenance
        d = ev(LONG_PDL_0920, T0925, tick=ref)
        self.assertEqual(d["tick"], {"value": 0.01, "source": "NSE_TICK_SIZE_CIRCULAR", "verified": True,
                                     "reference_rejected": None})
        self.assertFalse(any("TICK SIZE ASSUMED" in x for x in d["labels"]))
        self.assertAlmostEqual(d["level"]["zone_half_width"], max(0.1 * d["exit_plan"]["atr"], 0.02))

    def test_missing_tick_can_be_configured_to_reject(self):
        spec = copy.deepcopy(SPEC)
        spec["tick_size"]["on_missing"] = "reject"
        d = ev(LONG_PDL_0920, T0925, spec=spec)
        self.assertFalse(d["signal"])
        self.assertIn("no validated tick size", d["rejections"][0])

    def test_conservative_rounding(self):
        sig = {"signal": True, "side": "long", "exit_plan": {"initial_stop_pct": 0.5, "target_pct": 2.0,
                                                              "trail_step_pct": 0.1, "tick": 0.05}}
        p = L.plan_exits(sig, 1000.03)               # 995.02985 -> 995.00 ; 1020.0306 -> 1020.05
        self.assertEqual((p["stop"], p["target"]), (995.0, 1020.05))
        s = L.plan_exits(dict(sig, side="short"), 1000.03)   # 1005.03015 -> 1005.05 ; 980.0294 -> 980.00
        self.assertEqual((s["stop"], s["target"]), (1005.05, 980.0))
        e = L.plan_exits(sig, 1000.0)                # exact values stay exact
        self.assertEqual((e["stop"], e["target"]), (995.0, 1020.0))


class TrailingTests(unittest.TestCase):
    def trail(self, fav, side="long", entry=1000.0, target=None):
        target = target if target is not None else (1020.0 if side == "long" else 980.0)
        return L.trailing_stop(side=side, entry_price=entry, favourable=fav, target=target, tick=TICK,
                               initial_stop_pct=0.5, trail_step_pct=0.1)

    def test_exact_progression_long(self):
        table = [(1000.0, 995.0), (1000.99, 995.0), (1001.0, 996.0), (1004.99, 999.0), (1005.0, 1000.0),
                 (1010.0, 1005.0), (1019.99, 1014.0), (1030.0, 1019.95)]
        for fav, want in table:
            self.assertEqual(self.trail(fav), want, fav)

    def test_exact_progression_short_mirror(self):
        table = [(1000.0, 1005.0), (999.01, 1005.0), (999.0, 1004.0), (995.0, 1000.0), (990.0, 995.0),
                 (970.0, 980.05)]
        for fav, want in table:
            self.assertEqual(self.trail(fav, "short"), want, fav)

    def test_steps_are_discrete_and_float_safe(self):
        for entry in (1000.0, 437.15, 2385.6):
            for k in range(0, 200):                      # favourable excursion k basis points, built in floats
                fav = entry * (1 + k / 10_000)
                want = L.floor_tick(entry * (1 + (-50 + (k // 10) * 10) / 10_000), TICK)
                self.assertEqual(self.trail(fav, entry=entry, target=L.ceil_tick(entry * 1.02, TICK)), want,
                                 (entry, k))

    def test_update_stop_never_backwards_and_below_target(self):
        dec = {"exit_plan": {"tick": TICK}}
        hi = lambda h: bar(at(TODAY, 10, 0), 1000, h, 999, 1000, 100, minutes=1)
        up = L.update_stop(side="long", entry_price=1000.0, current_stop=995.0, target=1020.0,
                           bars_1m=[hi(1003.2)], decision=dec, spec=SPEC)
        self.assertEqual(up, 998.0)
        self.assertIsNone(L.update_stop(side="long", entry_price=1000.0, current_stop=998.0, target=1020.0,
                                        bars_1m=[hi(1003.2)], decision=dec, spec=SPEC))
        self.assertIsNone(L.update_stop(side="long", entry_price=1000.0, current_stop=999.0, target=1020.0,
                                        bars_1m=[hi(1003.2)], decision=dec, spec=SPEC))   # never moves back
        capped = L.update_stop(side="long", entry_price=1000.0, current_stop=995.0, target=1020.0,
                               bars_1m=[hi(1050)], decision=dec, spec=SPEC)
        self.assertLess(capped, 1020.0)

    def test_fixed_two_percent_target(self):
        sig = {"signal": True, "side": "long", "exit_plan": {"initial_stop_pct": 0.5, "target_pct": 2.0,
                                                              "trail_step_pct": 0.1, "tick": 0.05}}
        self.assertEqual(L.plan_exits(sig, 500.0)["target"], 510.0)
        self.assertEqual(L.plan_exits(dict(sig, side="short"), 500.0)["target"], 490.0)

    def test_bar_exit_is_square_off_only(self):
        self.assertEqual(L.bar_exit(entry_time=at(TODAY, 9, 26), t=at(TODAY, 14, 0), spec=SPEC, common=COMMON),
                         {"exit": False})
        self.assertTrue(L.bar_exit(entry_time=at(TODAY, 9, 26), t=at(TODAY, 15, 10), spec=SPEC,
                                   common=COMMON)["exit"])


if __name__ == "__main__":
    unittest.main()
