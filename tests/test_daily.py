"""Read-only daily candles (Upstox adapter, mocked) and previous-close logic.

The daily row shape is the documented [timestamp, o, h, l, c, volume, oi] with
a midnight-IST timestamp. It is NOT verified against the live API.
"""

import unittest
from datetime import date, datetime

from nse_trader.brokers.upstox.marketdata import DAILY_WINDOW_DAYS, UpstoxMarketData, parse_daily
from nse_trader.clock import IST, Calendar, parse_ist
from nse_trader.marketdata import daily as D
from nse_trader.marketdata.models import DailyBar, Quote
from nse_trader.marketdata.provider import ProviderError

from tests.test_upstox import provider

NOW = parse_ist("2026-11-26 10:00")      # Thursday; Tue 24 Nov is an NSE holiday
CAL = Calendar(holidays={date(2026, 11, 24): "Guru Nanak Jayanti"},
               provider_years=frozenset({2026}), known_years=frozenset({2026}))


def row(day, o, h, l, c, v=1000, tz="+05:30", hhmm="00:00"):
    return [f"{day}T{hhmm}:00{tz}", o, h, l, c, v, 0]


def bar(day, close, complete=True):
    return DailyBar(date.fromisoformat(day), close, close + 1, close - 1, close, 1000, 0.0, complete)


class ParseDailyTests(unittest.TestCase):
    def test_sorted_dedup_and_today_incomplete(self):
        rows = [row("2026-11-26", 10, 11, 9, 10.5), row("2026-11-25", 9, 10, 8, 9.5),
                row("2026-11-25", 9, 10, 8, 9.6)]
        bars = parse_daily(rows, NOW)
        self.assertEqual([b.day for b in bars], [date(2026, 11, 25), date(2026, 11, 26)])
        self.assertEqual(bars[0].close, 9.6)                 # last duplicate wins
        self.assertEqual([b.complete for b in bars], [True, False])

    def test_non_midnight_ist_timestamp_fails_closed(self):
        # 2026-11-24T18:30Z is midnight IST on the 25th: accepted.
        self.assertEqual(parse_daily([row("2026-11-24", 1, 2, 1, 1, tz="+00:00", hhmm="18:30")], NOW)[0].day,
                         date(2026, 11, 25))
        with self.assertRaisesRegex(ProviderError, "not midnight IST"):
            parse_daily([row("2026-11-25", 1, 2, 1, 1, tz="+00:00", hhmm="00:00")], NOW)


class AdapterDailyTests(unittest.TestCase):
    def test_url_is_to_then_from_and_windows(self):
        md, transport, _ = provider({"/days/1/": [(200, {"status": "success", "data": {"candles": [
            row("2026-11-25", 9, 10, 8, 9.5)]}})]})
        bars = md.daily_candles("NSE_EQ|INE002A01018", date(2026, 11, 1), date(2026, 11, 25), NOW)
        self.assertEqual(len(bars), 1)
        self.assertIn("/v3/historical-candle/NSE_EQ%7CINE002A01018/days/1/2026-11-25/2026-11-01",
                      transport.calls[0]["url"])
        self.assertEqual(transport.calls[0]["method"], "GET")
        md.daily_candles("K", date(2005, 1, 1), date(2026, 1, 1), NOW)
        self.assertEqual(len(transport.calls), 1 + 3)        # 21 years -> 3 windows of <=3650 days
        self.assertEqual(DAILY_WINDOW_DAYS, 3650)

    def test_bounds(self):
        md, _, _ = provider({})
        with self.assertRaises(ProviderError):
            md.daily_candles("K", date(2026, 2, 1), date(2026, 1, 1), NOW)
        with self.assertRaises(ProviderError):
            md.daily_candles("K", date(1999, 12, 31), date(2026, 1, 1), NOW)

    def test_provider_is_read_only(self):
        self.assertFalse(any(n.startswith(("place", "modify", "cancel")) for n in dir(UpstoxMarketData)))


class PreviousCloseTests(unittest.TestCase):
    def test_uses_session_before_today_across_holiday(self):
        bars = [bar("2026-11-23", 100), bar("2026-11-25", 105), bar("2026-11-26", 999, complete=False)]
        r = D.previous_close(bars, NOW.date(), CAL)
        self.assertEqual((r["status"], r["value"], r["date"]), (D.OK, 105, "2026-11-25"))
        # On Wed 25th the previous session is Mon 23rd (24th holiday)
        r = D.previous_close(bars, date(2026, 11, 25), CAL)
        self.assertEqual((r["status"], r["value"]), (D.OK, 100))

    def test_missing_previous_session_not_skipped(self):
        bars = [bar("2026-11-23", 100)]                      # 25th missing from data
        r = D.previous_close(bars, NOW.date(), CAL)
        self.assertEqual(r["status"], D.NOT_PREVIOUS_SESSION)
        self.assertIsNone(r["value"])
        self.assertEqual(r["expected_date"], "2026-11-25")

    def test_no_bars_invalid_bar_and_unverified_calendar(self):
        self.assertEqual(D.previous_close([], NOW.date(), CAL)["status"], D.MISSING)
        bad = DailyBar(date(2026, 11, 25), 10, 9, 8, 10, 100, 0.0, True)
        self.assertEqual(D.previous_close([bad], NOW.date(), CAL)["status"], D.INVALID)
        unverified = Calendar()
        r = D.previous_close([bar("2026-11-25", 105)], NOW.date(), unverified)
        self.assertEqual((r["status"], r["value"]), (D.CALENDAR_UNVERIFIED, 105))

    def test_reconcile_with_quote_is_explicit(self):
        prev = {"value": 100.0}
        q = Quote("K", "X", 102.0, None, 1, {}, 2.0, None, None, NOW)      # 102 - 2 = 100
        self.assertEqual(D.reconcile(prev, q)["status"], "match")
        q = Quote("K", "X", 102.0, None, 1, {}, 1.0, None, None, NOW)      # 101: 1% off
        r = D.reconcile(prev, q)
        self.assertEqual(r["status"], "mismatch")
        self.assertAlmostEqual(r["diff_pct"], 1.0, places=12)
        self.assertEqual(D.reconcile({"value": None}, q)["status"], "not_comparable")


if __name__ == "__main__":
    unittest.main()
