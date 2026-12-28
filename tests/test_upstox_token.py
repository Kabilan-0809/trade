"""Upstox token types and expiry (brokers/upstox/token.py): offline, fake transport, no credentials."""

import contextlib
import io
import json
import os
import unittest
from datetime import date, datetime
from unittest import mock

from nse_trader import __main__ as CLI
from nse_trader import acquisition as A
from nse_trader.brokers.upstox import token as T
from nse_trader.brokers.upstox.client import TOKEN_ENV, UpstoxClient
from nse_trader.brokers.upstox.marketdata import UpstoxMarketData
from nse_trader.clock import IST, parse_ist
from nse_trader.marketdata.provider import ProviderError

from tests import upstox_fakes as F

NOW = parse_ist("2026-12-23 23:50")
OK = {"/v2/user/profile": [(200, F.PROFILE)], "/v2/market/status/NSE": [(200, F.MARKET_STATUS)]}
REJECTED = {"/v2/market/status": [(401, F.error("UDAPI100050", "Invalid token"))]}


def env(kind=None, expires=None, token=F.TOKEN):
    clean = {k: v for k, v in os.environ.items() if k not in (T.TYPE_ENV, T.EXPIRES_ENV, TOKEN_ENV)}
    clean[TOKEN_ENV] = token
    if kind is not None:
        clean[T.TYPE_ENV] = kind
    if expires is not None:
        clean[T.EXPIRES_ENV] = expires
    return mock.patch.dict(os.environ, clean, clear=True)


def info(kind=None, expires=None):
    with env(kind, expires):
        return T.TokenInfo.from_env()


def provider(routes=OK):
    """Provider built the way the CLI builds it (from the environment), over a fake transport."""
    return UpstoxMarketData(UpstoxClient.from_env(transport=F.FakeTransport(routes), limiter=F.NoSleepLimiter()))


def cli(argv, *patches):
    out = io.StringIO()
    with contextlib.ExitStack() as st:
        for p in patches:
            st.enter_context(p)
        with contextlib.redirect_stdout(out):
            code = CLI.main(argv)
    return code, json.loads(out.getvalue()), out.getvalue()


class DeclarationTests(unittest.TestCase):
    def test_unset_or_empty_is_standard(self):
        for i in (info(), info(""), info("STANDARD"), info(" standard ")):
            self.assertEqual(i, T.TokenInfo("STANDARD", None))

    def test_analytics_with_and_without_date(self):
        self.assertEqual(info("ANALYTICS"), T.TokenInfo("ANALYTICS", None))
        self.assertEqual(info("analytics", "2027-12-20"), T.TokenInfo("ANALYTICS", date(2027, 12, 20)))

    def test_invalid_values_refused_without_repeating_them(self):
        secret = "eyJ-pasted-into-the-wrong-variable"
        cases = [(secret, None), ("ANALYTICS", secret), ("ANALYTICS", "2027-02-29"), ("ANALYTICS", "20271220"),
                 ("ANALYTICS", "20-12-2027"), ("STANDARD", "2027-12-20"), (None, "2027-12-20")]
        for kind, exp in cases:
            with self.subTest(kind=kind, exp=exp), self.assertRaises(T.TokenConfigError) as ctx:
                info(kind, exp)
            self.assertNotIn(secret, str(ctx.exception))

    def test_type_is_never_inferred_from_the_token(self):
        for tok in ("ANALYTICS", "eyJhbGciOiJ.analytics.token"):
            with env(token=tok):
                self.assertEqual(UpstoxClient.from_env().token_info.type, "STANDARD")


class ExpiryTests(unittest.TestCase):
    def test_standard_boundaries(self):
        i = T.TokenInfo()
        for now, exp in (("2026-12-23 03:29", (23, 3, 30)), ("2026-12-23 03:30", (24, 3, 30)),
                         ("2026-12-23 23:59", (24, 3, 30)), ("2026-12-24 00:00", (24, 3, 30))):
            with self.subTest(now=now):
                want = datetime(2026, 12, *exp, tzinfo=IST)
                self.assertEqual(i.expires_at(parse_ist(now)), want)
                self.assertEqual(i.expiry_text(parse_ist(now)), want.isoformat())
                self.assertEqual(i.stop_at(parse_ist(now)), want.replace(minute=20))
        self.assertEqual(i.expires_at(parse_ist("2026-12-31 20:00")), datetime(2027, 1, 1, 3, 30, tzinfo=IST))
        self.assertIsNone(i.problem(NOW))

    def test_analytics_unknown(self):
        i = T.TokenInfo("ANALYTICS")
        self.assertEqual((i.expires_at(NOW), i.expiry_text(NOW), i.stop_at(NOW), i.problem(NOW)),
                         (None, "UNKNOWN", None, None))

    def test_analytics_known_date(self):
        i = T.TokenInfo("ANALYTICS", date(2027, 12, 20))
        self.assertIsNone(i.expires_at(NOW))                                 # no invented time of day
        self.assertEqual(i.expiry_text(NOW), "2027-12-20")
        self.assertEqual(i.stop_at(NOW), datetime(2027, 12, 19, 23, 50, tzinfo=IST))

    def test_analytics_date_boundaries(self):
        i = T.TokenInfo("ANALYTICS", date(2027, 12, 20))
        self.assertIsNone(i.problem(parse_ist("2027-12-20 23:59")))          # expiry day: Upstox decides
        self.assertIn("has passed", i.problem(parse_ist("2027-12-21 00:00")))
        self.assertIsNone(i.problem(parse_ist("2026-12-19 00:00")))          # 366 days ahead
        self.assertIn("more than one year", i.problem(parse_ist("2026-12-18 23:59")))


class HealthTests(unittest.TestCase):
    def health(self, kind=None, expires=None, routes=OK, now="2026-12-23 23:50"):
        def build(*_a, **_k):
            return provider(routes)
        with env(kind, expires):
            code, doc, raw = cli(["md-health", "--now", now], mock.patch.object(CLI.factory, "build_provider", build))
        self.assertNotIn(F.TOKEN, raw)
        return code, doc["data"]

    def test_standard(self):
        code, d = self.health()
        self.assertEqual(code, 0)
        self.assertEqual((d["token_type"], d["token_expiry"], d["token_expires_at"][:16]),
                         ("STANDARD", "2026-12-24T03:30:00+05:30", "2026-12-24T03:30"))

    def test_analytics_unknown_and_known(self):
        code, d = self.health("ANALYTICS")
        self.assertEqual((code, d["token_type"], d["token_expiry"], d["token_expires_at"]),
                         (0, "ANALYTICS", "UNKNOWN", None))
        code, d = self.health("ANALYTICS", "2027-12-20")
        self.assertEqual((code, d["token_expiry"], d["token_expires_at"]), (0, "2027-12-20", None))

    def test_analytics_past_date_is_unhealthy(self):
        code, d = self.health("ANALYTICS", "2026-12-22")
        self.assertEqual((code, d["healthy"]), (1, False))
        self.assertEqual([c["check"] for c in d["checks"] if not c["ok"]], ["token_expiry"])

    def test_rejected_token_text_per_type(self):
        self.assertIn("expire daily at 03:30 IST", self.health(routes=REJECTED)[1]["checks"][0]["detail"])
        code, d = self.health("ANALYTICS", routes=REJECTED)
        self.assertEqual(code, 1)
        self.assertNotIn("03:30", json.dumps(d))
        self.assertIn("revoked", d["checks"][0]["detail"])

    def test_invalid_type_stops_the_command(self):
        with env("WEEKLY"):
            code, doc, raw = cli(["md-health", "--now", "2026-12-23 23:50"])
        self.assertEqual((code, doc["ok"]), (2, False))
        self.assertIn(T.TYPE_ENV, doc["errors"][0])
        self.assertNotIn("WEEKLY", raw)


class RunTests(unittest.TestCase):
    """`acquire run` default stop time; `feed run` has no expiry timer."""

    def stop_at(self, kind=None, expires=None, extra=()):
        seen = {}

        def run(ds, prov, cal, clock, **kw):
            seen.update(kw)
            return {"stopped": None, "units": {}}
        with env(kind, expires):
            code, _, _ = cli(["acquire", "run", *extra],
                             mock.patch.object(CLI, "_dataset", return_value=mock.Mock(version="v")),
                             mock.patch("nse_trader.universe.load", return_value={"members": []}),
                             mock.patch.object(CLI.factory, "build_provider", return_value=mock.Mock()),
                             mock.patch.object(CLI, "now_ist", return_value=NOW),
                             mock.patch.object(A, "run", run))
        self.assertEqual(code, 0)
        return seen["stop_at"]

    def test_acquire_stop_time(self):
        self.assertEqual(self.stop_at(), datetime(2026, 12, 24, 3, 20, tzinfo=IST))
        self.assertIsNone(self.stop_at("ANALYTICS"))
        self.assertEqual(self.stop_at("ANALYTICS", "2027-12-20"), datetime(2027, 12, 19, 23, 50, tzinfo=IST))

    def test_explicit_stop_at_still_wins(self):
        for kind in (None, "ANALYTICS"):
            self.assertEqual(self.stop_at(kind, extra=("--stop-at", "2026-12-24 01:00")),
                             datetime(2026, 12, 24, 1, 0, tzinfo=IST))

    def test_feed_authorize_error_text_per_type(self):
        from nse_trader.brokers.upstox import feed
        routes = {"/v3/feed/market-data-feed/authorize": [(401, F.error("UDAPI100050", "Invalid token"))]}
        for kind, has in ((None, True), ("ANALYTICS", False)):
            with env(kind), self.assertRaises(ProviderError) as ctx:
                feed.authorize(provider(routes).client)
            self.assertEqual("03:30" in str(ctx.exception), has, kind)


if __name__ == "__main__":
    unittest.main()
