"""Fixed lookback window, history prepare, and the replay CLI. Offline only."""

import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from nse_trader import indicators as I
from nse_trader import synthetic as S
from nse_trader import window as W
from nse_trader.clock import IST, Calendar, parse_ist
from nse_trader.config import ConfigError, Paths, load_scanner_settings
from nse_trader.marketdata import history as H
from nse_trader.marketdata.models import Candle, DailyBar, Health
from nse_trader.marketdata.provider import MarketDataProvider, ProviderError
from nse_trader.marketdata.replay import ReplayProvider

from tests.test_cli import ROOT, run

CAL = Calendar(holidays={date(2026, 11, 24): "Guru Nanak Jayanti", date(2026, 11, 10): "Diwali"},
               provider_years=frozenset({2026}), known_years=frozenset({2026}))
CFG, _ = load_scanner_settings(Paths(ROOT))
KEY = "NSE_EQ|INE002A01018"
TODAY = date(2026, 11, 27)
NOW = parse_ist("2026-11-27 11:00")


def day_bars(d, n=75, base=100.0, complete=True):
    t0 = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
    return [Candle(t0 + timedelta(minutes=5 * i), base + i * 0.05, base + i * 0.05 + 0.5,
                   base + i * 0.05 - 0.5, base + i * 0.05 + 0.1, 1000 + 7 * i + d.day, 0.0, 5, complete)
            for i in range(n)]


class LiveLike(MarketDataProvider):
    """Stands in for the live provider: today's bars incl. a forming and a future candle."""
    name = "upstox"

    def __init__(self, today_bars, fail_keys=()):
        self.today_bars, self.fail_keys, self.calls = today_bars, set(fail_keys), []

    def health(self, now):
        return Health(self.name)

    def quotes(self, keys, now):
        return {}

    def intraday_candles(self, key, interval, now):
        return self.today_bars

    def historical_candles(self, key, interval, frm, to, now):
        self.calls.append(("hist", key, frm, to))
        if key in self.fail_keys:
            raise ProviderError("HTTP 500")
        out, d = [], frm
        while d <= to:
            if CAL.day_status(d) == "trading_day":
                out += day_bars(d)
            d += timedelta(days=1)
        return out

    def daily_candles(self, key, frm, to, now):
        self.calls.append(("daily", key, frm, to))
        out, d = [], frm
        while d <= to:
            if CAL.day_status(d) == "trading_day":
                out.append(DailyBar(d, 100, 104, 99, 103, 75000, 0.0, True))
            d += timedelta(days=1)
        return out


class WindowCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cache = H.HistoryCache(self.tmp / "history", "real")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class LookbackConfigTests(unittest.TestCase):
    def test_default_window_settles_every_indicator(self):
        W.check_lookback(CFG)
        self.assertEqual(CFG["history"]["lookback_sessions"], 10)

    def test_too_short_window_rejected(self):
        bad = dict(CFG, history=dict(CFG["history"], lookback_sessions=1))
        with self.assertRaisesRegex(ConfigError, "indicators need"):
            W.check_lookback(bad)
        bad = dict(CFG, indicators=dict(CFG["indicators"], rvol_lookback_sessions=12))
        with self.assertRaisesRegex(ConfigError, "rvol"):
            W.check_lookback(bad)


class BuildTests(WindowCase):
    def test_sessions_from_calendar_and_today_cutoff(self):
        prov = LiveLike(day_bars(TODAY, n=30) + [day_bars(TODAY, n=31)[-1]])
        W.prepare(prov, self.cache, [KEY], NOW, CAL, CFG)
        today = day_bars(TODAY, n=21) + [Candle(datetime(2026, 11, 27, 11, 0, tzinfo=IST),
                                                 1, 2, 1, 1, 1, 0.0, 5, False)]
        win = W.build(self.cache, LiveLike(today + day_bars(TODAY, n=40)[21:]), KEY, NOW, CAL, CFG)
        self.assertEqual(win["status"], "complete")
        dates = [s["date"] for s in win["sessions"]]
        self.assertEqual(len(dates), 10)
        self.assertNotIn("2026-11-24", dates)
        self.assertNotIn("2026-11-10", dates)
        self.assertEqual(dates[-1], "2026-11-26")
        self.assertEqual(win["today"]["bars"], 21)                  # 09:15..10:55 only
        self.assertTrue(all(b.start + timedelta(minutes=5) <= NOW for b in win["bars"]))

    def test_missing_session_reported_not_skipped(self):
        prov = LiveLike([])
        W.prepare(prov, self.cache, [KEY], NOW, CAL, CFG)
        path = self.cache.path(KEY, 5)
        doc = json.loads(path.read_text())
        del doc["sessions"]["2026-11-25"]
        doc["checksum"] = H._sha(doc["sessions"])
        path.write_text(json.dumps(doc))
        win = W.build(self.cache, prov, KEY, NOW, CAL, CFG)
        self.assertEqual(win["status"], "incomplete")
        self.assertIn("2026-11-25: not_cached", win["problems"])

    def test_unverified_calendar_makes_window_incomplete(self):
        prov = LiveLike([])
        W.prepare(prov, self.cache, [KEY], NOW, CAL, CFG)
        win = W.build(self.cache, prov, KEY, NOW, Calendar(), CFG)
        self.assertEqual(win["status"], "incomplete")
        self.assertTrue(any("calendar_unverified" in w for w in win["warnings"]))

    def test_holiday_today_has_no_today_bars(self):
        prov = LiveLike(day_bars(date(2026, 11, 24), n=10))
        win = W.build(self.cache, prov, KEY, parse_ist("2026-11-24 11:00"), CAL, CFG)
        self.assertEqual((win["today"]["day_status"], win["today"]["bars"]), ("holiday", 0))


class SameRulesLiveAndReplayTests(WindowCase):
    def test_identical_indicators(self):
        live = LiveLike(day_bars(TODAY, n=21))
        W.prepare(live, self.cache, [KEY], NOW, CAL, CFG)
        live_win = W.build(self.cache, live, KEY, NOW, CAL, CFG)
        # replay dataset: same past sessions + today's full session, read at the same --now
        rcache = H.HistoryCache(self.tmp / "replay", "real")
        W.prepare(live, rcache, [KEY], NOW, CAL, CFG)
        rcache.merge(KEY, 5, {TODAY: day_bars(TODAY)}, "upstox", parse_ist("2026-11-28 00:00"), CAL)
        rp = ReplayProvider.open(rcache.root)
        replay_win = W.build(rcache, rp, KEY, NOW, CAL, CFG)
        a = I.to_dict(I.compute(live_win["bars"], NOW, CFG["indicators"]))
        b = I.to_dict(I.compute(replay_win["bars"], NOW, CFG["indicators"]))
        self.assertEqual(a, b)
        self.assertEqual({v["status"] for v in a["indicators"].values()}, {"valid"})


class PrepareTests(WindowCase):
    def test_fetch_once_then_skip(self):
        prov = LiveLike([])
        out = W.prepare(prov, self.cache, [KEY], NOW, CAL, CFG)
        self.assertEqual(out["results"][KEY]["intraday"], {"added": 10})
        self.assertEqual(out["results"][KEY]["daily"], {"added": 30})
        self.assertEqual([c[0] for c in prov.calls], ["hist", "daily"])
        self.assertEqual(prov.calls[0][2:], (date(2026, 11, 12), date(2026, 11, 26)))
        prov.calls.clear()
        out = W.prepare(prov, self.cache, [KEY], NOW, CAL, CFG)
        self.assertEqual(prov.calls, [])                           # nothing re-downloaded
        self.assertEqual(out["results"][KEY]["intraday"], "already_complete")
        summ = self.cache.summary(KEY, 5)
        self.assertEqual((summ["sources"], summ["by_status"]), (["upstox"], {"complete": 10}))

    def test_errors_isolated_per_instrument(self):
        prov = LiveLike([], fail_keys={"BAD|1"})
        out = W.prepare(prov, self.cache, ["BAD|1", KEY], NOW, CAL, CFG)
        self.assertIn("HTTP 500", out["results"]["BAD|1"]["errors"][0])
        self.assertEqual(out["results"][KEY]["intraday"], {"added": 10})

    def test_corrupt_cache_quarantined_and_rebuilt(self):
        prov = LiveLike([])
        W.prepare(prov, self.cache, [KEY], NOW, CAL, CFG)
        self.cache.path(KEY, 5).write_text("garbage")
        out = W.prepare(prov, self.cache, [KEY], NOW, CAL, CFG)
        self.assertIn("moved to", out["results"][KEY]["warnings"][0])
        self.assertEqual(out["results"][KEY]["intraday"], {"added": 10})

    def test_daily_window_previous_close(self):
        W.prepare(LiveLike([]), self.cache, [KEY], NOW, CAL, CFG)
        dw = W.daily_window(self.cache, KEY, NOW, CAL, CFG)
        self.assertEqual((dw["previous_close"]["status"], dw["previous_close"]["date"]), ("ok", "2026-11-26"))
        self.assertEqual(len(dw["bars"]), 30)
        self.assertEqual(dw["missing"], [])


class ReplayCliTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "config", self.root / "config")
        doc = {"years": {"2026": {"status": "provider", "holidays": {"2026-11-24": "Guru Nanak Jayanti",
                                                                     "2026-11-10": "Diwali"}}}}
        (self.root / "config" / "nse_holidays.json").write_text(json.dumps(doc))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_generate_then_replay_indicators_reproducibly(self):
        code, out = run("synthetic", "generate", "--name", "t", "--seed", "3", "--end", "2026-11-27",
                        "--scenarios", "trend_up,stale", root=self.root)
        self.assertEqual(code, 0, out)
        self.assertIn("SYNTHETIC DATA: not NSE market data", out["warnings"])
        ds = str(self.root / "data" / "synthetic" / "t")
        args = ("indicators", "--symbols", "SYN-TREND-UP,SYN-STALE,NOPE", "--replay", ds,
                "--now", "2026-11-27 12:00")
        code, a = run(*args, root=self.root)
        self.assertEqual(code, 0, a)
        code, b = run(*args, root=self.root)
        self.assertEqual(a["data"], b["data"])
        res = {r["label"]: r for r in a["data"]["results"]}
        self.assertEqual({v["status"] for v in res["SYN-TREND-UP"]["indicators"].values()}, {"valid"})
        self.assertEqual(res["SYN-STALE"]["indicators"]["vwap"]["status"], "gaps_in_window")
        self.assertIn("symbol not in replay dataset: NOPE", a["warnings"])
        self.assertEqual(a["data"]["provider"], "replay:synthetic")

    def test_quote_and_history_show_over_replay(self):
        run("synthetic", "generate", "--name", "t", "--seed", "3", "--end", "2026-11-27",
            "--scenarios", "normal", root=self.root)
        ds = str(self.root / "data" / "synthetic" / "t")
        code, out = run("quote", "--symbols", "SYN-NORMAL", "--replay", ds, "--now", "2026-11-27 10:00",
                        root=self.root)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["data"]["quotes"][0]["last_trade_time"], "2026-11-27T10:00:00+05:30")
        code, out = run("history", "show", "--symbols", "SYN-NORMAL", "--replay", ds, root=self.root)
        self.assertEqual(out["data"]["kind"], "synthetic")
        self.assertEqual(out["data"]["datasets"]["SYN-NORMAL"]["intraday"]["sessions"], 12)

    def test_guards(self):
        code, out = run("synthetic", "generate", "--name", "../x", "--seed", "1", "--end", "2026-11-27",
                        root=self.root)
        self.assertEqual(code, 2)
        code, out = run("history", "prepare", "--symbols", "X", "--replay", "d", root=self.root)
        self.assertEqual(code, 2)
        code, out = run("indicators", "--symbols", "X", "--replay", str(self.root / "nope"), root=self.root)
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
