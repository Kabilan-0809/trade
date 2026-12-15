"""Upstox adapter tests: mocked HTTP only, no credentials, no network."""

import gzip
import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from nse_trader.brokers.upstox import instruments
from nse_trader.brokers.upstox.client import MissingCredentials, TransportError, UpstoxClient, path_key
from nse_trader.brokers.upstox.marketdata import (
    UpstoxMarketData, history_windows, parse_candles, token_expiry,
)
from nse_trader.clock import IST, parse_ist
from nse_trader.marketdata.provider import ProviderError
from nse_trader.marketdata.ratelimit import Backoff

from tests import upstox_fakes as F

NOW = parse_ist("2026-12-02 10:00")


def provider(routes, attempts=3):
    transport = F.FakeTransport(routes)
    sleeps = []
    client = UpstoxClient(F.TOKEN, transport=transport, limiter=F.NoSleepLimiter(),
                          backoff=Backoff(max_attempts=attempts), sleep=sleeps.append)
    return UpstoxMarketData(client), transport, sleeps


class ClientTests(unittest.TestCase):
    def test_requires_token(self):
        with self.assertRaises(MissingCredentials):
            UpstoxClient("")

    def test_auth_header_and_key_encoding(self):
        md, transport, _ = provider({"/v2/market-quote/quotes": [(200, F.full_quote())]})
        md.quotes(["NSE_EQ|INE002A01018"], NOW)
        call = transport.calls[0]
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {F.TOKEN}")
        self.assertIn("instrument_key=NSE_EQ%7CINE002A01018", call["url"])
        self.assertEqual(path_key("NSE_INDEX|Nifty 50"), "NSE_INDEX%7CNifty%2050")

    def test_retries_429_then_succeeds(self):
        md, transport, sleeps = provider({"/v2/market-quote/quotes": [
            (429, F.error("UDAPI10005", "Too many requests")), (200, F.full_quote())]})
        self.assertIn("NSE_EQ|INE002A01018", md.quotes(["NSE_EQ|INE002A01018"], NOW))
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(sleeps, [0.5])

    def test_network_errors_exhaust_retries(self):
        md, transport, sleeps = provider(
            {"/v2/market-quote/quotes": [(0, TransportError("network error: refused"))]})
        with self.assertRaises(TransportError):
            md.quotes(["NSE_EQ|X"], NOW)
        self.assertEqual(len(transport.calls), 3)
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_401_not_retried_and_token_not_leaked(self):
        md, transport, _ = provider({"/v2/market-quote/quotes": [
            (401, F.error("UDAPI100050", "Invalid token used to access API"))]})
        with self.assertRaises(ProviderError) as ctx:
            md.quotes(["NSE_EQ|X"], NOW)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(ctx.exception.code, "UDAPI100050")
        self.assertIn("03:30 IST", str(ctx.exception))
        self.assertNotIn(F.TOKEN, str(ctx.exception))

    def test_sends_non_default_user_agent(self):
        # Live finding 2026-12-03: Cloudflare blocks "Python-urllib/x.y" (error 1010).
        md, transport, _ = provider({"/v2/market-quote/quotes": [(200, F.full_quote())]})
        md.quotes(["NSE_EQ|INE002A01018"], NOW)
        ua = transport.calls[0]["headers"].get("User-Agent", "")
        self.assertTrue(ua)
        self.assertNotIn("Python-urllib", ua)

    def test_cloudflare_403_reported_clearly_and_not_retried(self):
        md, transport, _ = provider({"/v2/user/profile": [
            (403, F.CLOUDFLARE_1010)]})
        with self.assertRaises(ProviderError) as ctx:
            md.client.get("/v2/user/profile")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(ctx.exception.code, "cloudflare_1010")
        self.assertIn("Cloudflare", str(ctx.exception))

    def test_live_401_shape_with_both_key_styles(self):
        # Shape observed live 2026-12-03 for an invalid token.
        md, _, _ = provider({"/v2/user/profile": [(401, F.LIVE_INVALID_TOKEN)]})
        with self.assertRaises(ProviderError) as ctx:
            md.client.get("/v2/user/profile")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (401, "UDAPI100050"))


class QuoteTests(unittest.TestCase):
    def test_normalised_to_ist_and_keyed_by_instrument(self):
        md, _, _ = provider({"/v2/market-quote/quotes": [(200, F.full_quote())]})
        q = md.quotes(["NSE_EQ|INE002A01018"], NOW)["NSE_EQ|INE002A01018"]
        self.assertEqual(q.symbol, "RELIANCE")
        self.assertEqual(q.last_trade_time, datetime(2026, 12, 2, 10, 0, tzinfo=IST))
        self.assertEqual(q.last_trade_time.utcoffset().total_seconds(), 19800)
        self.assertEqual(q.upper_circuit, 1534.5)

    def test_chunks_over_500_keys(self):
        md, transport, _ = provider({"/v2/market-quote/quotes": [(200, {"status": "success", "data": {}})]})
        md.quotes([f"NSE_EQ|K{i}" for i in range(501)], NOW)
        self.assertEqual(len(transport.calls), 2)


class CandleTests(unittest.TestCase):
    def test_sorted_oldest_first_and_partial_flagged(self):
        md, transport, _ = provider({"/intraday/": [(200, F.candles_newest_first())]})
        now = parse_ist("2026-12-02 09:27")
        candles = md.intraday_candles("NSE_EQ|INE002A01018", 5, now)
        self.assertEqual([c.start.strftime("%H:%M") for c in candles], ["09:15", "09:20", "09:25"])
        self.assertEqual([c.complete for c in candles], [True, True, False])
        self.assertTrue(transport.calls[0]["url"].endswith(
            "/v3/historical-candle/intraday/NSE_EQ%7CINE002A01018/minutes/5"))

    def test_converts_other_offsets_to_ist(self):
        c = parse_candles([["2026-12-02T03:45:00+00:00", 1, 2, 0.5, 1.5, 10, 0]], 1, NOW)[0]
        self.assertEqual(c.start, datetime(2026, 12, 2, 9, 15, tzinfo=IST))

    def test_history_windows(self):
        w = history_windows(date(2026, 1, 1), date(2026, 3, 1), 5)
        self.assertEqual(w[0], (date(2026, 1, 1), date(2026, 1, 28)))
        self.assertEqual(w[-1][1], date(2026, 3, 1))
        self.assertTrue(all((b - a).days < 28 for a, b in w))
        self.assertEqual(len(history_windows(date(2026, 1, 1), date(2026, 3, 1), 30)), 1)

    def test_historical_url_is_to_then_from(self):
        md, transport, _ = provider({"/v3/historical-candle/": [(200, F.candles_newest_first("2026-11-03"))]})
        md.historical_candles("NSE_EQ|X", 5, date(2026, 11, 3), date(2026, 11, 3), NOW)
        self.assertTrue(transport.calls[0]["url"].endswith("/minutes/5/2026-11-03/2026-11-03"))

    def test_minute_floor_and_bad_interval(self):
        md, _, _ = provider({})
        with self.assertRaises(ProviderError):
            md.historical_candles("NSE_EQ|X", 5, date(2021, 12, 1), date(2022, 1, 5), NOW)
        with self.assertRaises(ProviderError):
            md.intraday_candles("NSE_EQ|X", 0, NOW)


class HealthTests(unittest.TestCase):
    def test_healthy(self):
        md, _, _ = provider({"/v2/user/profile": [(200, F.PROFILE)],
                             "/v2/market/status/NSE": [(200, F.MARKET_STATUS)]})
        h = md.health(NOW)
        self.assertTrue(h.healthy)
        self.assertEqual(h.token_expires_at, datetime(2026, 12, 3, 3, 30, tzinfo=IST))
        self.assertEqual([c["check"] for c in h.checks], ["token", "exchange_status", "account"])
        self.assertIn("NORMAL_OPEN", h.checks[1]["detail"])

    def test_invalid_token_unhealthy_without_raising(self):
        md, _, _ = provider({"/v2/market/status": [(401, F.error("UDAPI100050", "Invalid token"))]})
        h = md.health(NOW)
        self.assertFalse(h.healthy)
        self.assertEqual(len(h.checks), 1)
        self.assertIn("expire daily", h.checks[0]["detail"])

    def test_static_ip_restricted_profile_is_skipped_not_token_failure(self):
        md, _, _ = provider({"/v2/user/profile": [(401, F.LIVE_STATIC_IP)],
                             "/v2/market/status/NSE": [(200, F.MARKET_STATUS)]})
        h = md.health(NOW)
        self.assertTrue(h.healthy)
        acc = h.checks[-1]
        self.assertEqual(acc["check"], "account")
        self.assertIn("skipped", acc["detail"])
        with self.assertRaises(ProviderError) as ctx:
            md.client.get("/v2/user/profile")
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("UDAPI1221", 401))
        self.assertIn("static IP", str(ctx.exception))
        self.assertNotIn("expire daily", str(ctx.exception))

    def test_inactive_account_unhealthy(self):
        inactive = {"status": "success", "data": dict(F.PROFILE["data"], is_active=False)}
        md, _, _ = provider({"/v2/user/profile": [(200, inactive)],
                             "/v2/market/status/NSE": [(200, F.MARKET_STATUS)]})
        self.assertFalse(md.health(NOW).healthy)

    def test_token_expiry_rule(self):
        self.assertEqual(token_expiry(parse_ist("2026-12-02 02:30")),
                         datetime(2026, 12, 2, 3, 30, tzinfo=IST))
        self.assertEqual(token_expiry(parse_ist("2026-12-01 20:00")),
                         datetime(2026, 12, 2, 3, 30, tzinfo=IST))


class InstrumentTests(unittest.TestCase):
    def test_find_and_resolve(self):
        rows = [
            {"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "RELIANCE",
             "instrument_key": "NSE_EQ|INE002A01018", "tick_size": 10, "isin": "INE002A01018"},
            {"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "M&M",
             "instrument_key": "NSE_EQ|INE101A01026", "tick_size": 5.0},
            {"segment": "NSE_FO", "trading_symbol": "RELIANCE", "instrument_key": "NSE_FO|1"},
        ]
        path = Path(tempfile.mkdtemp()) / "NSE.json.gz"
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            json.dump(rows, fh)
        loaded = instruments.load(path)
        hit = instruments.find(loaded, "reliance")
        self.assertEqual(len(hit), 1)
        self.assertEqual(hit[0]["tick_size_raw"], 10)
        mapping, missing = instruments.resolve_keys(loaded, ["M&M", "NOPE"])
        self.assertEqual(mapping, {"M&M": "NSE_EQ|INE101A01026"})
        self.assertEqual(missing, ["NOPE"])

    def test_missing_file(self):
        with self.assertRaises(instruments.InstrumentError):
            instruments.load(Path("nope.json.gz"))


if __name__ == "__main__":
    unittest.main()
