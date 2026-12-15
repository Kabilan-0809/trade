"""Indicator engine: hand-calculated values, session rules, lookahead, edge cases.

Every expected number below is worked out by hand in the comment next to it,
independently of the implementation.
"""

import json
import math
import unittest
from datetime import date, datetime, timedelta

from nse_trader import indicators as I
from nse_trader.clock import IST, parse_ist
from nse_trader.config import ConfigError, Paths, load_scanner_settings
from nse_trader.marketdata.models import Candle

from tests.test_cli import ROOT

D1, D2, D3 = date(2026, 11, 23), date(2026, 11, 24), date(2026, 11, 25)


def bar(d, hhmm, o, h, l, c, v=100, interval=5, complete=True):
    hh, mm = map(int, hhmm.split(":"))
    return Candle(datetime(d.year, d.month, d.day, hh, mm, tzinfo=IST),
                  float(o), float(h), float(l), float(c), int(v), 0.0, interval, complete)


def flat_bars(d, closes, start="09:15", volumes=None, interval=5):
    """Bars at consecutive grid slots from `start`, O=H=L=C=close (zero range)."""
    hh, mm = map(int, start.split(":"))
    t0 = datetime(d.year, d.month, d.day, hh, mm, tzinfo=IST)
    out = []
    for i, c in enumerate(closes):
        t = t0 + timedelta(minutes=interval * i)
        v = volumes[i] if volumes else 100
        out.append(Candle(t, c, c, c, c, v, 0.0, interval, True))
    return out


def at(d, hhmm):
    return parse_ist(f"{d.isoformat()} {hhmm}")


def series(bars, now, interval=5):
    return I.prepare(bars, now, interval)


class LookaheadTests(unittest.TestCase):
    def test_0915_candle_usable_only_from_0920(self):
        b = [bar(D1, "09:15", 10, 11, 9, 10)]
        self.assertEqual(series(b, parse_ist("2026-11-23 09:19:59")).bars, ())
        self.assertEqual(len(series(b, at(D1, "09:20")).bars), 1)

    def test_incomplete_flag_and_future_bars_excluded(self):
        b = [bar(D1, "09:15", 10, 11, 9, 10), bar(D1, "09:20", 10, 11, 9, 10, complete=False),
             bar(D1, "09:25", 10, 11, 9, 10)]
        s = series(b, at(D1, "09:40"))
        self.assertEqual([x.start.strftime("%H:%M") for x in s.bars], ["09:15", "09:25"])
        self.assertEqual(s.excluded_incomplete, 1)
        s = series(b, at(D1, "09:27"))
        self.assertEqual(len(s.bars), 1)
        self.assertEqual(s.excluded_incomplete, 2)

    def test_expected_today_end(self):
        self.assertEqual(I.expected_today_end(at(D1, "09:19"), 5), at(D1, "09:15"))
        self.assertEqual(I.expected_today_end(at(D1, "09:20"), 5), at(D1, "09:20"))
        self.assertEqual(I.expected_today_end(at(D1, "11:03"), 5), at(D1, "11:00"))
        self.assertEqual(I.expected_today_end(at(D1, "18:00"), 5), at(D1, "15:30"))
        self.assertEqual(I.expected_today_end(at(D1, "08:00"), 5), at(D1, "09:15"))

    def test_future_data_never_changes_results(self):
        hist = full_history(sessions=11)
        now = at(D_LAST, "11:00")
        base = I.to_dict(I.compute(hist, now))
        crazy = [bar(D_LAST, f"{h:02d}:{m:02d}", 1e6, 2e6, 1, 1e6, 10**9)
                 for h in range(11, 15) for m in range(0, 60, 5)]
        later = sorted(hist + crazy, key=lambda c: c.start)
        after = I.to_dict(I.compute(later, now))
        self.assertEqual(after["indicators"], base["indicators"])
        self.assertEqual(after["last_completed_bar"], base["last_completed_bar"])
        self.assertEqual(after["excluded_incomplete_or_future"],
                         base["excluded_incomplete_or_future"] + len(crazy))


class InputValidationTests(unittest.TestCase):
    def check(self, bars, msg):
        with self.assertRaisesRegex(I.IndicatorInputError, msg):
            series(bars, at(D1, "23:59"))

    def test_rejections(self):
        a, b = bar(D1, "09:15", 1, 1, 1, 1), bar(D1, "09:20", 1, 1, 1, 1)
        self.check([b, a], "strictly increasing")
        self.check([a, a], "strictly increasing")
        self.check([a, bar(D1, "09:20", 1, 1, 1, 1, interval=1)], "interval")
        self.check([bar(D1, "09:17", 1, 1, 1, 1)], "grid")
        self.check([bar(D1, "09:10", 1, 1, 1, 1)], "outside")
        self.check([bar(D1, "15:30", 1, 1, 1, 1)], "outside")
        utc = Candle(datetime(2026, 11, 23, 4, 0, tzinfo=__import__("datetime").timezone.utc),
                     1, 1, 1, 1, 1, 0.0, 5, True)
        self.check([utc], "IST")

    def test_invalid_ohlc_reported_not_used(self):
        b = [bar(D1, "09:15", 10, 9, 8, 10)]          # high 9 < open 10
        r = I.session_vwap(series(b, at(D1, "09:20")), 0)
        self.assertEqual(r.status, I.INVALID_INPUT)
        self.assertIsNone(r.value)


class EmaTests(unittest.TestCase):
    def test_hand_period_3(self):
        # alpha = 0.5; seed SMA(1,2,3) = 2; then 0.5*4+0.5*2 = 3; 4; 5
        self.assertEqual(I.ema_series([1, 2, 3, 4, 5, 6], 3), [None, None, 2, 3, 4, 5])

    def test_hand_ema9(self):
        # seed SMA(1..9) = 5; alpha = 2/10 = 0.2; 0.2*19 + 0.8*5 = 7.8
        self.assertAlmostEqual(I.ema_series(list(range(1, 10)) + [19], 9)[-1], 7.8, places=12)

    def test_hand_ema21(self):
        # seed SMA(21 x 10) = 10; alpha = 2/22 = 1/11; 10 + (32-10)/11 = 12
        self.assertAlmostEqual(I.ema_series([10.0] * 21 + [32.0], 21)[-1], 12.0, places=12)

    def test_settle_bars(self):
        # ceil(ln 0.01 / ln 0.8) = ceil(20.64) = 21; ln 0.01/ln(10/11) = 48.32 -> 49
        self.assertEqual(I.settle_bars(0.2, 0.01), 21)
        self.assertEqual(I.settle_bars(2 / 22, 0.01), 49)
        self.assertEqual(I.settle_bars(1 / 14, 0.01), 63)   # ln 0.01/ln(13/14) = 62.14

    def test_status_progression(self):
        closes = [100.0 + i for i in range(40)]
        bars = flat_bars(D1, closes)
        for n, status in ((8, I.INSUFFICIENT), (9, I.UNSETTLED), (29, I.UNSETTLED), (30, I.VALID)):
            now = bars[n - 1].start + timedelta(minutes=5)
            r = I.ema(series(bars, now), 9, 0.01, 0)
            self.assertEqual(r.status, status, n)
            self.assertEqual(r.bars_required, 30)
            self.assertEqual(r.value is not None, status == I.VALID)

    def test_carries_state_across_sessions_and_holiday(self):
        # D1 full session, D2 treated as a holiday (no bars), D3 is today.
        d1 = flat_bars(D1, [100.0 + (i % 7) for i in range(75)])
        d3 = flat_bars(D3, [120.0, 121.0, 122.0])
        s = series(d1 + d3, at(D3, "09:30"))
        r = I.ema(s, 9, 0.01, 0)
        self.assertEqual(r.status, I.VALID)
        expected = I.ema_series([b.close for b in d1 + d3], 9)[-1]
        self.assertEqual(r.value, expected)
        self.assertNotEqual(r.value, I.ema_series([b.close for b in d3] * 3, 9)[-1])

    def test_missing_bar_in_window_is_gap(self):
        bars = flat_bars(D1, [100.0] * 40)
        del bars[35]
        r = I.ema(series(bars, at(D1, "12:35")), 9, 0.01, 0)
        self.assertEqual(r.status, I.GAPS)
        self.assertEqual(I.ema(series(bars, at(D1, "12:35")), 9, 0.01, 1).status, I.VALID)


class VwapTests(unittest.TestCase):
    def test_hand_value_and_session_reset(self):
        prev = [bar(D1, "15:25", 500, 600, 400, 550, 10**6)]   # must not leak into D2
        today = [bar(D2, "09:15", 10, 12, 8, 10, 100),          # TP (12+8+10)/3 = 10
                 bar(D2, "09:20", 12, 15, 9, 12, 300)]          # TP (15+9+12)/3 = 12
        r = I.session_vwap(series(prev + today, at(D2, "09:25")), 0)
        # (10*100 + 12*300) / 400 = 4600/400 = 11.5
        self.assertEqual(r.status, I.VALID)
        self.assertAlmostEqual(r.value, 11.5, places=12)
        self.assertEqual(r.extra["volume"], 400)

    def test_before_first_complete_bar(self):
        r = I.session_vwap(series([], at(D2, "09:19")), 0)
        self.assertEqual(r.status, I.INSUFFICIENT)

    def test_zero_volume_and_zero_volume_bar_weight(self):
        b = [bar(D2, "09:15", 10, 10, 10, 10, 0)]
        self.assertEqual(I.session_vwap(series(b, at(D2, "09:20")), 0).status, I.NO_VOLUME)
        b.append(bar(D2, "09:20", 20, 20, 20, 20, 50))           # zero-volume bar has no weight
        self.assertEqual(I.session_vwap(series(b, at(D2, "09:25")), 0).value, 20.0)

    def test_missing_and_lagging_bars(self):
        b = [bar(D2, "09:15", 10, 10, 10, 10), bar(D2, "09:25", 10, 10, 10, 10)]
        r = I.session_vwap(series(b, at(D2, "09:30")), 0)
        self.assertEqual(r.status, I.GAPS)                       # 09:20 missing
        self.assertIn("09:20", r.detail)
        b = [bar(D2, "09:15", 10, 10, 10, 10)]
        self.assertEqual(I.session_vwap(series(b, at(D2, "09:30")), 0).status, I.GAPS)  # data lags
        self.assertEqual(I.session_vwap(series([], at(D2, "09:30")), 5).status, I.INSUFFICIENT)


class AtrTests(unittest.TestCase):
    BARS = [bar(D1, "09:15", 9, 10, 8, 9),
            bar(D1, "09:20", 10, 11, 9, 10),     # TR max(2, |11-9|, |9-9|) = 2
            bar(D1, "09:25", 11, 12, 10, 11),    # TR 2
            bar(D1, "09:30", 12, 15, 11, 14),    # TR max(4, 4, 0) = 4
            bar(D2, "09:15", 18, 20, 18, 19)]    # overnight gap: max(2, |20-14|, |18-14|) = 6

    def test_true_ranges_include_overnight_gap(self):
        self.assertEqual(I.true_ranges(self.BARS), [2, 2, 4, 6])

    def test_hand_wilder_period_3(self):
        # seed (2+2+4)/3 = 8/3; next (8/3*2 + 6)/3 = 34/9 = 3.7777...
        s = series(self.BARS, at(D2, "09:20"))
        r = I.wilder_atr(s, 3, 0.99, 0)      # tolerance 0.99 -> 1 settle bar, required 5
        self.assertEqual((r.status, r.bars_required), (I.VALID, 5))
        self.assertAlmostEqual(r.value, 34 / 9, places=12)
        self.assertEqual(r.to_dict(4)["value"], 3.7778)

    def test_insufficient_and_unsettled(self):
        s = series(self.BARS[:3], at(D1, "09:30"))
        self.assertEqual(I.wilder_atr(s, 3, 0.99, 0).status, I.INSUFFICIENT)
        s = series(self.BARS, at(D2, "09:20"))
        r = I.wilder_atr(s, 3, 0.01, 0)
        self.assertEqual(r.status, I.UNSETTLED)
        self.assertIsNone(r.value)
        self.assertAlmostEqual(r.extra["raw_value"], 34 / 9, places=12)
        self.assertEqual(I.wilder_atr(s, 14, 0.01, 0).bars_required, 14 + 1 + 63)


class RelativeVolumeTests(unittest.TestCase):
    def build(self, d1_vols=(100, 200, 999), d2_vols=(300, 400, 999)):
        d1 = flat_bars(D1, [10.0] * len(d1_vols), volumes=list(d1_vols))
        d2 = flat_bars(D2, [10.0] * len(d2_vols), volumes=list(d2_vols))
        today = flat_bars(D3, [10.0, 10.0, 10.0], volumes=[250, 500, 10**9])
        return d1 + d2 + today

    def test_hand_value_same_time_of_day(self):
        # now 09:25 -> through 09:25: today 250+500 = 750 (09:25 bar incomplete);
        # D1 100+200 = 300, D2 300+400 = 700; mean 500; RVOL 750/500 = 1.5
        r = I.relative_volume(series(self.build(), at(D3, "09:25")), 2, 0)
        self.assertEqual(r.status, I.VALID)
        self.assertAlmostEqual(r.value, 1.5, places=12)
        self.assertEqual((r.extra["today_volume"], r.extra["baseline_volume"]), (750, 500.0))
        self.assertEqual(r.extra["through"], "09:25")

    def test_insufficient_sessions(self):
        r = I.relative_volume(series(self.build(), at(D3, "09:25")), 3, 0)
        self.assertEqual(r.status, I.INSUFFICIENT)
        self.assertIn("2 usable prior session(s), need 3", r.detail)

    def test_prior_session_with_missing_bar_not_used(self):
        bars = self.build()
        bars = [b for b in bars if not (b.start.date() == D1 and b.start.strftime("%H:%M") == "09:20")]
        r = I.relative_volume(series(bars, at(D3, "09:25")), 2, 0)
        self.assertEqual(r.status, I.INSUFFICIENT)
        self.assertIn("2026-11-23: 1 missing", r.detail)

    def test_zero_baseline(self):
        r = I.relative_volume(series(self.build((0, 0, 0), (0, 0, 0)), at(D3, "09:25")), 2, 0)
        self.assertEqual(r.status, I.ZERO_BASELINE)
        self.assertIsNone(r.value)

    def test_not_before_first_completed_interval(self):
        r = I.relative_volume(series(self.build(), at(D3, "09:19")), 2, 0)
        self.assertEqual(r.status, I.INSUFFICIENT)


class EfficiencyRatioTests(unittest.TestCase):
    CLOSES = [10, 11, 10, 11, 12, 13, 12, 13, 14, 15, 14, 15, 16]

    def test_hand_value(self):
        # net |16-10| = 6; path = 12 moves of 1 = 12; ER = 0.5
        bars = flat_bars(D2, [float(c) for c in self.CLOSES])
        r = I.efficiency_ratio(series(bars, at(D2, "10:20")), 12, False, 0)
        self.assertEqual((r.status, r.bars_used), (I.VALID, 13))
        self.assertAlmostEqual(r.value, 0.5, places=12)

    def test_flat_window_is_zero(self):
        bars = flat_bars(D2, [10.0] * 13)
        r = I.efficiency_ratio(series(bars, at(D2, "10:20")), 12, False, 0)
        self.assertEqual((r.status, r.value), (I.VALID, 0.0))

    def test_session_only_by_default(self):
        prev = flat_bars(D1, [10.0] * 75)
        today = flat_bars(D2, [11.0, 12.0, 13.0])
        s = series(prev + today, at(D2, "09:30"))
        self.assertEqual(I.efficiency_ratio(s, 12, False, 0).status, I.INSUFFICIENT)
        r = I.efficiency_ratio(s, 12, True, 0)
        # window: ten 10.0 closes, then 11, 12, 13 -> net 3, path 3 -> 1.0
        self.assertEqual((r.status, r.value), (I.VALID, 1.0))


class EmaSlopeTests(unittest.TestCase):
    def test_hand_calculated(self):
        # EMA3 (alpha 0.5) of 1..6: seed SMA(1,2,3)=2, then 3, 4, 5. Slope over 2 bars: 5 - 3 = 2
        s = series(flat_bars(D1, [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]), at(D1, "09:45"))
        r = I.ema_slope(s, 3, 2, 0.5, 0)                # settle 1 bar -> required 3+1+2 = 6
        self.assertEqual((r.status, r.value, r.name), (I.VALID, 2.0, "ema_3_slope_2"))
        self.assertEqual((r.extra["ema_now"], r.extra["ema_before"]), (5.0, 3.0))
        falling = series(flat_bars(D1, [6.0, 5.0, 4.0, 3.0, 2.0, 1.0]), at(D1, "09:45"))
        self.assertEqual(I.ema_slope(falling, 3, 2, 0.5, 0).value, -2.0)

    def test_insufficient_and_unsettled(self):
        s = series(flat_bars(D1, [1.0, 2.0, 3.0, 4.0]), at(D1, "09:35"))
        self.assertEqual(I.ema_slope(s, 3, 2, 0.5, 0).status, I.INSUFFICIENT)   # 4 < 3 + 2
        s = series(flat_bars(D1, [1.0, 2.0, 3.0, 4.0, 5.0]), at(D1, "09:40"))
        r = I.ema_slope(s, 3, 2, 0.5, 0)
        self.assertEqual((r.status, r.value), (I.UNSETTLED, None))            # 5 < 6 required


class VwapCrossingTests(unittest.TestCase):
    def test_hand_calculated(self):
        # flat bars, volume 100 each; running VWAP = mean of closes so far
        # closes 10, 12, 8, 12, 8, 12 -> VWAP 10, 11, 10, 10.5, 10, 10.333
        # sides: on, above, below, above, below, above -> 4 changes of side
        s = series(flat_bars(D1, [10.0, 12.0, 8.0, 12.0, 8.0, 12.0]), at(D1, "09:45"))
        r = I.vwap_crossings(s, 6, 0)
        self.assertEqual((r.status, r.value, r.extra["last_side"]), (I.VALID, 4.0, "above"))
        self.assertEqual(I.vwap_crossings(s, 3, 0).value, 2.0)                 # above, below, above
        self.assertEqual(I.vwap_crossings(s, 7, 0).status, I.INSUFFICIENT)

    def test_close_on_vwap_keeps_side_and_steady_trend_has_none(self):
        # 10, 12, 11 (VWAP 11: on), 13 -> above, on, above: no crossing
        s = series(flat_bars(D1, [10.0, 12.0, 11.0, 13.0]), at(D1, "09:35"))
        self.assertEqual(I.vwap_crossings(s, 3, 0).value, 0.0)
        s = series(flat_bars(D1, [float(x) for x in range(10, 24)]), at(D1, "10:25"))
        self.assertEqual(I.vwap_crossings(s, 12, 0).value, 0.0)

    def test_uses_today_only_and_gaps_fail(self):
        prev = flat_bars(D1, [50.0] * 75)
        today = flat_bars(D2, [10.0, 12.0, 8.0, 12.0])
        s = series(prev + today, at(D2, "09:35"))
        self.assertEqual(I.vwap_crossings(s, 4, 0).value, 2.0)    # yesterday's 50s ignored
        gap = flat_bars(D2, [10.0, 12.0]) + flat_bars(D2, [8.0], start="09:30")
        self.assertEqual(I.vwap_crossings(series(gap, at(D2, "09:35")), 3, 0).status, I.GAPS)


class PrecisionTests(unittest.TestCase):
    def test_round_half_up(self):
        self.assertEqual(I.round_half_up(2.675, 2), 2.68)      # round() would give 2.67
        self.assertEqual(I.round_half_up(1.005, 2), 1.01)
        self.assertEqual(I.round_half_up(-2.675, 2), -2.68)
        self.assertEqual(I.round_half_up(0.12345, 4), 0.1235)
        self.assertIsNone(I.round_half_up(None, 2))
        with self.assertRaises(ValueError):
            I.round_half_up(math.nan, 2)

    def test_no_internal_rounding(self):
        s = series(AtrTests.BARS, at(D2, "09:20"))
        r = I.wilder_atr(s, 3, 0.99, 0)
        self.assertEqual(r.value, (8 / 3 * 2 + 6) / 3)          # full float precision kept
        self.assertEqual(r.to_dict(2)["value"], 3.78)

    def test_decimal_prices_and_large_volumes(self):
        b = [bar(D2, "09:15", 0.1, 0.1, 0.1, 0.1, 10**12), bar(D2, "09:20", 0.2, 0.2, 0.2, 0.2, 10**12)]
        r = I.session_vwap(series(b, at(D2, "09:25")), 0)
        self.assertAlmostEqual(r.value, 0.15, places=15)
        self.assertEqual(r.extra["volume"], 2 * 10**12)
        self.assertEqual(r.to_dict(4)["value"], 0.15)

    def test_long_series_stable(self):
        closes = [1000.05] * 3000
        self.assertAlmostEqual(I.ema_series(closes, 21)[-1], 1000.05, places=9)


D_LAST = date(2026, 11, 20)


def full_history(sessions=11):
    """`sessions` consecutive weekdays ending on D_LAST, 75 five-minute bars each.
    Deterministic pattern, every bar sane, no gaps."""
    days, d = [], D_LAST
    while len(days) < sessions:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    out = []
    for k, day in enumerate(reversed(days)):
        for i in range(75):
            base = 100 + k + 0.1 * (i % 10)
            t = datetime.combine(day, datetime.min.time(), IST).replace(hour=9, minute=15) + timedelta(minutes=5 * i)
            out.append(Candle(t, base, base + 0.5, base - 0.5, base + 0.2, 1000 + 10 * i + k, 0.0, 5, True))
    return out


class ComputeTests(unittest.TestCase):
    def test_all_valid_with_enough_history_and_deterministic(self):
        hist = full_history(11)
        now = at(D_LAST, "11:00")
        a, b = I.compute(hist, now), I.compute(list(hist), now)
        self.assertEqual(I.to_dict(a), I.to_dict(b))
        statuses = {k: v.status for k, v in a["indicators"].items()}
        self.assertEqual(set(statuses.values()), {I.VALID}, statuses)
        self.assertEqual(set(statuses), {"ema_9", "ema_21", "vwap", "atr_14",
                                         "relative_volume", "efficiency_ratio_12",
                                         "ema_21_slope_3", "vwap_crossings_12"})
        self.assertEqual(a["last_completed_bar"], at(D_LAST, "10:55"))
        self.assertEqual(a["expected_last_bar_today"], at(D_LAST, "10:55"))
        json.dumps(I.to_dict(a))                                 # serialisable

    def test_rvol_needs_ten_prior_sessions(self):
        r = I.compute(full_history(10), at(D_LAST, "11:00"))["indicators"]["relative_volume"]
        self.assertEqual(r.status, I.INSUFFICIENT)

    def test_no_bars_at_all(self):
        res = I.compute([], at(D_LAST, "11:00"))["indicators"]
        self.assertTrue(all(not v.valid for v in res.values()))
        self.assertTrue(all(v.value is None for v in res.values()))


class IndicatorConfigTests(unittest.TestCase):
    def test_example_matches_defaults(self):
        cfg, _ = load_scanner_settings(Paths(ROOT))
        self.assertEqual(cfg["indicators"], I.DEFAULTS)

    def test_invalid_values_rejected(self):
        import shutil
        import tempfile
        from pathlib import Path
        root = Path(tempfile.mkdtemp())
        try:
            (root / "config").mkdir()
            example = json.loads((ROOT / "config" / "scanner.example.json").read_text())
            for key, bad in (("ema_fast", 0), ("interval_minutes", 301), ("seed_weight_tolerance", 1),
                             ("er_cross_sessions", "no"), ("max_missing_bars", -1), ("atr_period", 2.5)):
                doc = dict(example, indicators=dict(example["indicators"], **{key: bad}))
                (root / "config" / "scanner.json").write_text(json.dumps(doc))
                with self.assertRaises(ConfigError, msg=key):
                    load_scanner_settings(Paths(root))
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
