"""Per-bar indicator series (EMA fast/slow, session VWAP) for charts.

The series must be the existing indicator functions evaluated at each bar's close:
no second calculation path, same warm-up, gap and validity rules, no forward-fill,
no forming bars. Each expected number is either taken from compute() at the same
moment or worked out by hand in the comment next to it.
"""

import json
import math
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from nse_trader import indicators as I
from nse_trader.marketdata.models import Candle

from tests.test_cli import ROOT, run
from tests.test_indicators import at, bar, flat_bars

D1, D2, D3 = date(2026, 11, 23), date(2026, 11, 25), date(2026, 11, 26)   # D2/D3 skip a "holiday"
STEP = timedelta(minutes=5)
NAMES = ("ema_9", "ema_21", "vwap")


def wavy_session(d, base, n=75, vol0=1000):
    """Sane bars with varying prices and volumes on the 09:15 grid (deterministic)."""
    out = []
    t0 = at(d, "09:15")
    for i in range(n):
        c = base + 3 * math.sin(i / 4.0) + 0.05 * i
        o = c - 0.4 * math.cos(i / 3.0)
        h, l = max(o, c) + 0.3, min(o, c) - 0.25
        out.append(Candle(t0 + STEP * i, round(o, 2), round(h, 2), round(l, 2), round(c, 2),
                          vol0 + 37 * (i % 11), 0.0, 5, True))
    return out


def history_and_today(today_n=40):
    return wavy_session(D1, 100) + wavy_session(D2, 104) + wavy_session(D3, 107, today_n)


def point_map(res):
    return {p["time"]: p for p in res["points"]}


class MatchesExistingIndicators(unittest.TestCase):
    def test_every_point_equals_compute_at_that_bar_close(self):
        bars = history_and_today(40)
        now = at(D3, "12:35")                               # 40 bars complete: 09:15 .. 12:30
        res = I.session_series(bars, now)
        self.assertEqual(len(res["points"]), 40)
        for p in res["points"]:
            ref = I.compute(bars, p["time"] + STEP)["indicators"]
            for n in NAMES:
                self.assertEqual(p["indicators"][n], ref[n], (p["time"], n))
        latest = I.compute(bars, now)["indicators"]
        for n in NAMES:
            self.assertEqual(res["points"][-1]["indicators"][n], latest[n])

    def test_presentation_matches_to_dict_rounding(self):
        bars = history_and_today(40)
        now = at(D3, "12:35")
        out = I.series_to_dict(I.session_series(bars, now), 4)
        ref = I.to_dict(I.compute(bars, now), 4)["indicators"]
        for n in NAMES:
            self.assertEqual(out["points"][-1][n]["value"], ref[n]["value"])
            self.assertEqual(out["points"][-1][n]["status"], ref[n]["status"])
        raw = I.session_series(bars, now)["points"][-1]["indicators"]["vwap"].value
        self.assertNotEqual(raw, round(raw, 4))             # no internal rounding in the engine result

    def test_custom_config_is_respected(self):
        bars = history_and_today(20)
        res = I.session_series(bars, at(D3, "10:55"), {"ema_fast": 5, "ema_slow": 13})
        self.assertEqual(res["indicator_names"], ["ema_5", "ema_13", "vwap"])
        ref = I.compute(bars, at(D3, "10:55"), {"ema_fast": 5, "ema_slow": 13})["indicators"]
        self.assertEqual(res["points"][-1]["indicators"]["ema_13"], ref["ema_13"])


class WarmUp(unittest.TestCase):
    def test_ema_status_progression_without_history(self):
        # Only today's bars. EMA 9: seed needs 9 bars; alpha 0.2, settle = ceil(ln 0.01 / ln 0.8) = 21,
        # so required = 30. Points 0-7 insufficient, 8-28 unsettled (no value), 29+ valid.
        bars = wavy_session(D3, 107, 40)
        res = I.session_series(bars, at(D3, "12:35"))
        st = [p["indicators"]["ema_9"].status for p in res["points"]]
        self.assertEqual(st[:8], [I.INSUFFICIENT] * 8)
        self.assertEqual(st[8:29], [I.UNSETTLED] * 21)
        self.assertEqual(st[29:], [I.VALID] * 11)
        for p in res["points"][:29]:
            self.assertIsNone(p["indicators"]["ema_9"].value)   # unsettled raw value is never exposed
        # EMA 21: alpha 1/11, settle = ceil(ln 0.01 / ln(10/11)) = 49 -> required 70 > 40: never valid
        self.assertFalse(any(p["indicators"]["ema_21"].valid for p in res["points"]))
        self.assertEqual(res["warmup_bars_before_session"], 0)

    def test_history_warms_up_from_the_first_bar(self):
        res = I.session_series(history_and_today(10), at(D3, "10:05"))
        self.assertEqual(res["warmup_bars_before_session"], 150)
        self.assertTrue(all(p["indicators"]["ema_21"].valid for p in res["points"]))


class VwapSessionReset(unittest.TestCase):
    def test_vwap_restarts_at_0915(self):
        prior = flat_bars(D2, [500.0] * 75, volumes=[10_000] * 75)
        today = [bar(D3, "09:15", 10, 12, 8, 11, v=100), bar(D3, "09:20", 11, 14, 11, 14, v=300)]
        res = I.session_series(prior + today, at(D3, "09:25"))
        v = [p["indicators"]["vwap"].value for p in res["points"]]
        # 09:15: typical (12+8+11)/3 = 31/3; yesterday's 500s do not count.
        self.assertAlmostEqual(v[0], 31 / 3, places=12)
        # 09:20: (31/3*100 + 13*300) / 400 = (3100/3 + 3900)/400 = 12.25 - 1/12 ... = 12.333333...
        self.assertAlmostEqual(v[1], (31 / 3 * 100 + 13 * 300) / 400, places=12)
        self.assertEqual(res["session"], D3)

    def test_zero_volume_session_start(self):
        today = [bar(D3, "09:15", 10, 10, 10, 10, v=0), bar(D3, "09:20", 10, 11, 9, 10, v=50)]
        res = I.session_series(today, at(D3, "09:25"))
        self.assertEqual(res["points"][0]["indicators"]["vwap"].status, I.NO_VOLUME)
        self.assertIsNone(res["points"][0]["indicators"]["vwap"].value)
        self.assertTrue(res["points"][1]["indicators"]["vwap"].valid)


class MissingAndInvalid(unittest.TestCase):
    def test_missing_bar_is_a_gap_not_filled(self):
        bars = history_and_today(40)
        gap = at(D3, "10:00")
        bars = [b for b in bars if b.start != gap]
        res = I.session_series(bars, at(D3, "12:35"))
        pts = point_map(res)
        self.assertEqual(len(res["points"]), 40)          # the grid slot is still listed
        self.assertEqual(pts[gap]["bar"], "missing")
        for n in NAMES:
            self.assertEqual(pts[gap]["indicators"][n].status, I.SERIES_MISSING)
            self.assertIsNone(pts[gap]["indicators"][n].value)
        # before the gap: valid; after it (max_missing_bars 0): gaps_in_window, no value
        self.assertTrue(pts[at(D3, "09:55")]["indicators"]["vwap"].valid)
        after = [p for t, p in pts.items() if t > gap]
        self.assertTrue(all(p["indicators"]["vwap"].status == I.GAPS for p in after))
        self.assertTrue(all(p["indicators"]["vwap"].value is None for p in after))
        # the same result compute() gives at those times
        self.assertEqual(pts[at(D3, "11:00")]["indicators"]["vwap"],
                         I.compute(bars, at(D3, "11:05"))["indicators"]["vwap"])

    def test_tolerated_gap_follows_config(self):
        bars = [b for b in history_and_today(40) if b.start != at(D3, "10:00")]
        res = I.session_series(bars, at(D3, "12:35"), {"max_missing_bars": 1})
        self.assertTrue(point_map(res)[at(D3, "11:00")]["indicators"]["vwap"].valid)
        self.assertEqual(point_map(res)[at(D3, "10:00")]["bar"], "missing")

    def test_trailing_missing_bars_are_listed(self):
        bars = history_and_today(30)                     # bars to 11:40, now 12:00 -> 11:45, 11:50, 11:55 missing
        res = I.session_series(bars, at(D3, "12:00"))
        self.assertEqual([p["bar"] for p in res["points"][-3:]], ["missing"] * 3)
        self.assertEqual(len(res["points"]), 33)

    def test_invalid_ohlc_marks_points_invalid_from_that_bar(self):
        bars = history_and_today(40)
        bad_t = at(D3, "10:30")
        bars = [Candle(b.start, b.open, b.low - 1, b.high + 1, b.close, b.volume, 0.0, 5, True)
                if b.start == bad_t else b for b in bars]       # high < low
        pts = point_map(I.session_series(bars, at(D3, "12:35")))
        self.assertTrue(pts[at(D3, "10:25")]["indicators"]["vwap"].valid)
        self.assertEqual(pts[bad_t]["indicators"]["vwap"].status, I.INVALID_INPUT)
        self.assertEqual(pts[at(D3, "12:30")]["indicators"]["vwap"].status, I.INVALID_INPUT)
        self.assertEqual(pts[bad_t]["indicators"]["ema_9"].status, I.INVALID_INPUT)

    def test_rejects_unsorted_and_duplicate_bars(self):
        bars = history_and_today(10)
        with self.assertRaises(I.IndicatorInputError):
            I.session_series(bars + [bars[-1]], at(D3, "10:05"))            # duplicate timestamp
        with self.assertRaises(I.IndicatorInputError):
            I.session_series(bars[:-2] + [bars[-1], bars[-2]], at(D3, "10:05"))   # out of order
        off = Candle(at(D3, "09:17"), 1, 1, 1, 1, 1, 0.0, 5, True)
        with self.assertRaises(I.IndicatorInputError):
            I.session_series([off], at(D3, "10:00"))                         # off the grid


class FormingAndOrdering(unittest.TestCase):
    def test_forming_and_future_bars_excluded(self):
        bars = history_and_today(40)                     # last bar 12:30, complete at 12:35
        now = at(D3, "12:37")
        forming = Candle(at(D3, "12:35"), 110, 111, 109, 110.5, 500, 0.0, 5, False)
        future = Candle(at(D3, "12:35"), 110, 999, 1, 500, 10**9, 0.0, 5, True)
        a = I.session_series(bars, now)
        b = I.session_series(bars + [forming, future], now)
        self.assertEqual(a["points"], b["points"])
        self.assertEqual(b["excluded_incomplete_or_future"], 2)
        self.assertEqual(b["points"][-1]["time"], at(D3, "12:30"))

    def test_times_are_ist_grid_ordered_and_aligned_to_bars(self):
        bars = history_and_today(40)
        res = I.session_series(bars, at(D3, "12:35"))
        times = [p["time"] for p in res["points"]]
        self.assertEqual(times, [at(D3, "09:15") + STEP * i for i in range(40)])
        self.assertTrue(all(t.utcoffset() == timedelta(hours=5, minutes=30) for t in times))
        starts = {b.start for b in bars}
        self.assertTrue(all(p["time"] in starts for p in res["points"] if p["bar"] == "present"))
        out = I.series_to_dict(res)
        self.assertEqual(out["points"][0]["time"], "2026-11-26T09:15+05:30")
        self.assertEqual(out["points_total"], 40)
        self.assertEqual(json.loads(json.dumps(out)), out)


class InsufficientHistory(unittest.TestCase):
    def test_before_first_complete_bar_and_empty_input(self):
        self.assertEqual(I.session_series(history_and_today(1), at(D3, "09:19"))["points"], [])
        self.assertEqual(I.session_series([], at(D3, "08:00"))["points"], [])
        res = I.session_series([], at(D3, "09:40"))          # no data at all: every slot missing
        self.assertEqual([p["bar"] for p in res["points"]], ["missing"] * 5)
        out = I.series_to_dict(res)
        self.assertEqual(out["points_missing_bar"], 5)
        self.assertEqual(out["valid_points"], {"ema_9": 0, "ema_21": 0, "vwap": 0})
        self.assertNotIn("detail", {k for p in I.series_to_dict(I.session_series(
            history_and_today(10), at(D3, "10:05")))["points"] for k in p["vwap"]})


class SeriesCli(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "config", self.root / "config")
        doc = {"years": {"2026": {"status": "provider", "holidays": {"2026-11-24": "Guru Nanak Jayanti",
                                                                     "2026-11-10": "Diwali"}}}}
        (self.root / "config" / "nse_holidays.json").write_text(json.dumps(doc))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_series_flag_over_synthetic_replay(self):
        code, out = run("synthetic", "generate", "--name", "t", "--seed", "3", "--end", "2026-11-27",
                        "--scenarios", "trend_up,stale", root=self.root)
        self.assertEqual(code, 0, out)
        ds = str(self.root / "data" / "synthetic" / "t")
        base = ("indicators", "--symbols", "SYN-TREND-UP,SYN-STALE", "--replay", ds, "--now", "2026-11-27 12:00")
        code, plain = run(*base, root=self.root)
        code2, out = run(*base, "--series", root=self.root)
        self.assertEqual((code, code2), (0, 0), out)
        self.assertIn("SYNTHETIC DATA: not NSE market data", out["warnings"])
        self.assertEqual(out["data"]["provider"], "replay:synthetic")
        res = {r["label"]: r for r in out["data"]["results"]}
        for r in plain["data"]["results"]:                   # existing output unchanged by the flag
            self.assertNotIn("series", r)
            self.assertEqual(r["indicators"], res[r["label"]]["indicators"])
        s = res["SYN-TREND-UP"]["series"]
        self.assertEqual((s["session"], s["points_total"]), ("2026-11-27", 33))   # 09:15 .. 11:55
        self.assertEqual(s["points"][-1]["time"], "2026-11-27T11:55+05:30")
        for n in ("ema_9", "ema_21", "vwap"):
            self.assertEqual(s["points"][-1][n]["value"], res["SYN-TREND-UP"]["indicators"][n]["value"])
        stale = res["SYN-STALE"]["series"]                   # no bars after 11:00
        self.assertGreater(stale["points_missing_bar"], 0)
        self.assertEqual(stale["points"][-1]["bar"], "missing")
        self.assertIsNone(stale["points"][-1]["vwap"]["value"])


if __name__ == "__main__":
    unittest.main()
