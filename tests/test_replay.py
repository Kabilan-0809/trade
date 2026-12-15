"""Synthetic generator and ReplayProvider: separation, determinism, scenarios,
and no lookahead at any replay time. Offline only."""

import shutil
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path

from nse_trader import indicators as I
from nse_trader import synthetic as S
from nse_trader.clock import IST, Calendar, parse_ist
from nse_trader.marketdata import history as H
from nse_trader.marketdata.freshness import quote_freshness
from nse_trader.marketdata.replay import ReplayProvider

CAL = Calendar(holidays={date(2026, 11, 24): "Guru Nanak Jayanti"},
               provider_years=frozenset({2026}), known_years=frozenset({2026}))
END = date(2026, 11, 27)                   # Friday


def at(hhmm, d=END):
    return parse_ist(f"{d.isoformat()} {hhmm}")


class DatasetCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.root = cls.tmp / "demo"
        cls.manifest = S.generate(cls.root, "demo", 7, END, CAL)
        cls.rp = ReplayProvider.open(cls.root)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def window(self, scenario, now):
        key = S.key_for(scenario)
        past = self.rp.historical_candles(key, 5, END - timedelta(days=30), END, now)
        return past + self.rp.intraday_candles(key, 5, now)


class GeneratorTests(DatasetCase):
    def test_clearly_synthetic_and_separated(self):
        self.assertEqual(self.manifest["kind"], "synthetic")
        self.assertIn("not NSE market data", self.manifest["note"])
        self.assertTrue(all(i["instrument_key"].startswith("SYNTH|") for i in self.manifest["instruments"]))
        self.assertTrue(all(i["symbol"].startswith("SYN-") for i in self.manifest["instruments"]))
        self.assertEqual(self.rp.name, "replay:synthetic")
        with self.assertRaisesRegex(H.CacheError, "kind"):
            H.HistoryCache(self.root, "real").load(S.key_for("normal"), 5)
        summ = self.rp.cache.summary(S.key_for("normal"), 5)
        self.assertTrue(summ["sources"][0].startswith("synthetic:demo:seed=7"))

    def test_sessions_follow_calendar(self):
        days = self.manifest["intraday_sessions"]
        self.assertEqual(len(days), 12)
        self.assertNotIn("2026-11-24", days)                 # holiday
        self.assertEqual(days[-1], "2026-11-27")
        self.assertTrue(all(date.fromisoformat(d).weekday() < 5 for d in self.manifest["daily_sessions"]))

    def test_deterministic_bytes(self):
        other = self.tmp / "again"
        S.generate(other, "demo", 7, END, CAL)
        a = sorted(p.relative_to(self.root) for p in self.root.rglob("*") if p.is_file())
        b = sorted(p.relative_to(other) for p in other.rglob("*") if p.is_file())
        self.assertEqual(a, b)
        for rel in a:
            self.assertEqual((self.root / rel).read_bytes(), (other / rel).read_bytes(), rel)
        changed = self.tmp / "seed8"
        S.generate(changed, "demo", 8, END, CAL, scenarios=("normal",))
        self.assertNotEqual((changed / "5m" / "SYNTH__NORMAL.json").read_bytes(),
                            (self.root / "5m" / "SYNTH__NORMAL.json").read_bytes())

    def test_rejects_bad_inputs(self):
        with self.assertRaises(S.SyntheticError):
            S.generate(self.tmp / "x", "x", 1, date(2026, 11, 24), CAL)       # holiday
        with self.assertRaises(S.SyntheticError):
            S.generate(self.tmp / "x", "x", 1, END, CAL, scenarios=("moon",))

    def test_all_bars_sane_and_on_tick(self):
        for sc in S.SCENARIOS:
            insane = [b for b in self.window(sc, at("15:30")) if not b.is_sane()]
            if sc == "invalid_ohlc":                  # deliberately one bad bar at 11:45
                self.assertEqual([b.start.strftime("%H:%M") for b in insane], ["11:45"])
            else:
                self.assertEqual(insane, [], sc)
            for b in self.window(sc, at("15:30")):
                for p in (b.open, b.high, b.low, b.close):
                    self.assertAlmostEqual(round(p / 0.05), p / 0.05, places=6)


class ScenarioTests(DatasetCase):
    def last_day(self, sc):
        return self.rp.intraday_candles(S.key_for(sc), 5, at("15:30"))

    def test_trend_vs_sideways(self):
        res = {sc: I.compute(self.window(sc, at("12:00")), at("12:00"))["indicators"]
               for sc in ("trend_up", "trend_down", "sideways")}
        up, down, side = res["trend_up"], res["trend_down"], res["sideways"]
        self.assertGreater(up["ema_9"].value, up["ema_21"].value)
        self.assertLess(down["ema_9"].value, down["ema_21"].value)
        self.assertGreater(up["efficiency_ratio_12"].value, side["efficiency_ratio_12"].value)
        self.assertGreater(up["relative_volume"].value, 1.3)

    def test_gaps(self):
        prev = self.rp.daily_candles(S.key_for("gap_up"), END - timedelta(days=10), END, at("09:20"))[-1]
        first = self.last_day("gap_up")[0]
        self.assertGreater(first.open / prev.close, 1.035)
        prev = self.rp.daily_candles(S.key_for("gap_down"), END - timedelta(days=10), END, at("09:20"))[-1]
        self.assertLess(self.last_day("gap_down")[0].open / prev.close, 0.965)

    def test_volatility(self):
        atr = {sc: I.compute(self.window(sc, at("15:30")), at("15:30"))["indicators"]["atr_14"].value
               for sc in ("normal", "high_volatility")}
        self.assertGreater(atr["high_volatility"], 2 * atr["normal"])

    def test_low_liquidity_has_no_trade_intervals(self):
        bars = self.last_day("low_liquidity")
        zero = [b for b in bars if b.volume == 0]
        self.assertGreater(len(zero), 10)
        self.assertTrue(all(b.open == b.high == b.low == b.close for b in zero))
        self.assertEqual(len(bars), 75)                       # present, not missing

    def test_missing_bars_and_stale(self):
        self.assertEqual(len(self.last_day("missing_bars")), 72)
        sess = self.rp.cache.sessions(S.key_for("missing_bars"), 5)["2026-11-27"]
        self.assertEqual((sess["status"], len(sess["validation"]["missing"])), (H.INCOMPLETE, 3))
        stale = self.last_day("stale")
        self.assertEqual(stale[-1].start.time(), time(10, 55))
        q = self.rp.quotes([S.key_for("stale")], at("12:00"))[S.key_for("stale")]
        self.assertEqual(quote_freshness(q, at("12:00"), "open", 60)["status"], "stale")

    def test_circuits(self):
        for sc, side in (("upper_circuit", "upper"), ("lower_circuit", "lower")):
            band = next(i for i in self.manifest["instruments"] if i["scenario"] == sc)["circuit"]["2026-11-27"]
            bars = self.last_day(sc)
            self.assertEqual(bars[-1].close, band[side])
            self.assertTrue(all(band["lower"] <= b.low and b.high <= band["upper"] for b in bars))
            q = self.rp.quotes([S.key_for(sc)], at("15:30"))[S.key_for(sc)]
            self.assertEqual((q.lower_circuit, q.upper_circuit), (band["lower"], band["upper"]))
            self.assertEqual(q.last_price, band[side])


class NoLookaheadTests(DatasetCase):
    def test_every_minute_of_the_day(self):
        key = S.key_for("normal")
        t = at("09:00")
        while t <= at("15:45"):
            bars = self.rp.intraday_candles(key, 5, t)
            self.assertTrue(all(b.start + timedelta(minutes=5) <= t for b in bars), t)
            q = self.rp.quotes([key], t).get(key)
            if q:
                self.assertLessEqual(q.last_trade_time, t)
                self.assertEqual(q.volume, sum(b.volume for b in bars))
            hist = self.rp.historical_candles(key, 5, END - timedelta(days=30), END + timedelta(days=5), t)
            self.assertTrue(all(b.start.date() < END for b in hist))
            daily = self.rp.daily_candles(key, END - timedelta(days=60), END + timedelta(days=5), t)
            self.assertTrue(all(b.day < END for b in daily))
            t += timedelta(minutes=1)

    def test_first_bar_boundary(self):
        key = S.key_for("normal")
        self.assertEqual(self.rp.intraday_candles(key, 5, parse_ist("2026-11-27 09:19:59")), [])
        self.assertEqual(self.rp.quotes([key], parse_ist("2026-11-27 09:19:59")), {})
        self.assertEqual(len(self.rp.intraday_candles(key, 5, at("09:20"))), 1)

    def test_indicators_identical_whatever_the_dataset_holds_later(self):
        now = at("11:00")
        full = self.window("trend_up", now)
        trimmed_root = self.tmp / "trimmed"
        cache = H.HistoryCache(trimmed_root, "synthetic")
        key = S.key_for("trend_up")
        by_day = H.group_by_date(full)                # only what was knowable at 11:00
        cache.merge(key, 5, by_day, "synthetic:trimmed", at("00:00", END + timedelta(days=1)), CAL)
        trimmed = ReplayProvider(cache, {"kind": "synthetic",
                                         "source_behaviour": {"emits_zero_volume_bars": True}})
        other = trimmed.historical_candles(key, 5, END - timedelta(days=30), END, now) + \
            trimmed.intraday_candles(key, 5, now)
        self.assertEqual(I.to_dict(I.compute(full, now)), I.to_dict(I.compute(other, now)))

    def test_net_change_from_previous_daily_close(self):
        key = S.key_for("normal")
        q = self.rp.quotes([key], at("10:00"))[key]
        prev = self.rp.daily_candles(key, END - timedelta(days=10), END, at("10:00"))[-1]
        self.assertEqual(prev.day, date(2026, 11, 26))
        self.assertAlmostEqual(q.net_change, q.last_price - prev.close, places=9)


if __name__ == "__main__":
    unittest.main()
