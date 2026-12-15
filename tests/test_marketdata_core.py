"""Broker-neutral pieces: freshness, rate limiter, CLI wiring with a fake provider."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from nse_trader import __main__ as cli
from nse_trader.clock import IST, parse_ist
from nse_trader.marketdata.freshness import candle_freshness, quote_freshness
from nse_trader.marketdata.models import Candle, Health, Quote
from nse_trader.marketdata.provider import MarketDataProvider
from nse_trader.marketdata.ratelimit import RateLimiter

ROOT = Path(__file__).resolve().parent.parent


def candle(hhmm, interval=5, complete=True, day="2026-12-02"):
    return Candle(parse_ist(f"{day} {hhmm}"), 100, 101, 99, 100.5, 10, 0, interval, complete)


def quote(ltt):
    return Quote("NSE_EQ|X", "X", 100.0, ltt, 10, {}, 0.0, 90.0, 110.0, ltt)


class FreshnessTests(unittest.TestCase):
    def test_quote(self):
        now = parse_ist("2026-12-02 10:00")
        self.assertEqual(quote_freshness(quote(now - timedelta(seconds=30)), now, "open", 60)["status"], "fresh")
        self.assertEqual(quote_freshness(quote(now - timedelta(seconds=90)), now, "open", 60)["status"], "stale")
        self.assertEqual(quote_freshness(quote(None), now, "open", 60)["status"], "no_timestamp")
        self.assertEqual(quote_freshness(quote(now), now, "closed", 60)["status"], "market_not_open")

    def test_candles_fresh_gap_and_stale(self):
        now = parse_ist("2026-12-02 09:31")   # 09:25 bar ended 09:30 but not yet delivered
        full = [candle("09:15"), candle("09:20"), candle("09:25", complete=False)]
        r = candle_freshness(full, 5, now, "open", 90)
        self.assertEqual((r["status"], r["expected_complete"], r["missing_starts"]),
                         ("fresh", 3, ["09:25"]))  # within the 90 s grace
        gap = [candle("09:20"), candle("09:25")]
        r = candle_freshness(gap, 5, now, "open", 90)
        self.assertEqual(r["missing_starts"], ["09:15"])
        self.assertEqual(r["status"], "fresh")       # newest expected bar is present
        late = parse_ist("2026-12-02 09:38")         # 09:30 bar ended 09:35, >90s ago, missing
        r = candle_freshness(full, 5, late, "open", 90)
        self.assertEqual(r["status"], "stale")
        self.assertEqual(r["missing_starts"], ["09:25", "09:30"])

    def test_insane_candle_reported(self):
        bad = Candle(parse_ist("2026-12-02 09:15"), 100, 99, 98, 100.5, 10, 0, 5, True)
        r = candle_freshness([bad], 5, parse_ist("2026-12-02 09:21"), "open", 90)
        self.assertEqual(r["insane_starts"], ["09:15"])


class RateLimiterTests(unittest.TestCase):
    def test_blocks_when_window_full(self):
        t = [0.0]
        sleeps = []

        def sleep(s):
            sleeps.append(s)
            t[0] += s

        rl = RateLimiter(limits=((1.0, 2), (60.0, 3)), clock=lambda: t[0], sleep=sleep)
        rl.acquire(); rl.acquire()
        rl.acquire()                       # waits for the 1-second window
        self.assertEqual(sleeps, [1.0])
        rl.acquire()                       # minute window (3) now full: wait until 60s
        self.assertAlmostEqual(sum(sleeps), 60.0)


class FakeProvider(MarketDataProvider):
    name = "fake"

    def __init__(self, healthy=True, ltt=None):
        self._healthy, self._ltt = healthy, ltt

    def health(self, now):
        h = Health("fake", token_expires_at=now)
        h.add("token", self._healthy, "fake")
        return h

    def quotes(self, keys, now):
        return {k: quote(self._ltt or now) for k in keys}

    def intraday_candles(self, key, interval, now):
        return [candle("09:15"), candle("09:20")]

    def historical_candles(self, key, interval, frm, to, now):
        return []

    def daily_candles(self, key, frm, to, now):
        return []


class CliWiringTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "config", self.root / "config")
        self.env = mock.patch.dict(os.environ, {"NSE_TRADER_ROOT": str(self.root)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def run_cli(self, argv, provider):
        buf = io.StringIO()
        with mock.patch("nse_trader.marketdata.factory.build_provider", return_value=provider), \
                redirect_stdout(buf):
            code = cli.main(argv)
        return code, json.loads(buf.getvalue())

    def test_health_exit_codes(self):
        code, out = self.run_cli(["md-health", "--now", "2026-12-02 10:00"], FakeProvider(True))
        self.assertEqual((code, out["data"]["healthy"]), (0, True))
        code, out = self.run_cli(["md-health", "--now", "2026-12-02 10:00"], FakeProvider(False))
        self.assertEqual((code, out["ok"]), (1, True))

    def test_quote_stale_exits_1(self):
        old = parse_ist("2026-12-02 09:50")
        code, out = self.run_cli(["quote", "--keys", "NSE_EQ|X", "--now", "2026-12-02 10:00"],
                                 FakeProvider(ltt=old))
        self.assertEqual(code, 1)
        self.assertEqual(out["data"]["quotes"][0]["freshness"]["status"], "stale")

    def test_candles_intraday(self):
        code, out = self.run_cli(["candles", "--keys", "NSE_EQ|X", "--interval", "5",
                                  "--now", "2026-12-02 09:26"], FakeProvider())
        self.assertEqual(code, 0)
        self.assertEqual(out["data"]["count"], 2)
        self.assertEqual(out["data"]["freshness"]["status"], "fresh")

    def test_missing_token_is_error_without_secret(self):
        with mock.patch.dict(os.environ, {"UPSTOX_ACCESS_TOKEN": ""}):
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = cli.main(["md-health"])
        out = json.loads(buf.getvalue())
        self.assertEqual(code, 2)
        self.assertIn("UPSTOX_ACCESS_TOKEN is not set", out["errors"][0])


if __name__ == "__main__":
    unittest.main()
