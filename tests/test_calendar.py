"""Trading calendar: day status, provider import, merge rules. Offline only.

Fixture entries copy the shape of Upstox GET /v2/market/holidays as observed
live on 2026-12-03 (values trimmed).
"""

import json
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from nse_trader import calendar_sync
from nse_trader.brokers.upstox import calendar as UC
from nse_trader.clock import (CALENDAR_UNVERIFIED, HOLIDAY, SPECIAL_SESSION, TRADING_DAY, WEEKEND,
                              Calendar, ClockError, parse_ist)
from nse_trader.marketdata.provider import ProviderError

from tests.test_cli import ROOT, run

ENTRIES = [
    {"date": "2026-01-26", "description": "Republic Day", "holiday_type": "TRADING_HOLIDAY",
     "closed_exchanges": ["NSE", "NFO", "BSE"], "open_exchanges": []},
    {"date": "2026-02-01", "description": "Budget Day Session", "holiday_type": "SPECIAL_TIMING",
     "closed_exchanges": [], "open_exchanges": [
         {"exchange": "NSE", "start_time": 1769917500000, "end_time": 1769940000000}]},
    {"date": "2026-02-19", "description": "Chhatrapati Shivaji Maharaj Jayanti",
     "holiday_type": "SETTLEMENT_HOLIDAY", "closed_exchanges": [], "open_exchanges": [
         {"exchange": "NSE", "start_time": 1771472700000, "end_time": 1771495200000}]},
    {"date": "2026-11-08", "description": "Diwali Laxmi Pujan", "holiday_type": "SPECIAL_TIMING",
     "closed_exchanges": [], "open_exchanges": [
         {"exchange": "NSE", "start_time": 1794127800000, "end_time": 1794132000000}]},
    {"date": "2026-11-24", "description": "Guru Nanak Jayanti", "holiday_type": "TRADING_HOLIDAY",
     "closed_exchanges": ["NSE"], "open_exchanges": [{"exchange": "MCX", "start_time": 1, "end_time": 2}]},
]
NOW = parse_ist("2026-12-03 08:00")


def transport_returning(status, payload):
    calls = []

    def t(method, url, headers, timeout):
        calls.append(headers)
        return status, json.dumps(payload).encode()
    return t, calls


class UpstoxHolidayTests(unittest.TestCase):
    def test_normalise(self):
        n = UC.normalise_nse(ENTRIES)[2026]
        self.assertEqual(n["holidays"], {"2026-01-26": "Republic Day", "2026-11-24": "Guru Nanak Jayanti"})
        self.assertEqual(n["special_sessions"]["2026-02-01"],
                         {"name": "Budget Day Session", "open": "09:15", "close": "15:30"})
        # 1794127800000 / 1794132000000 ms = 14:20 / 15:30 IST (checked by hand conversion)
        self.assertEqual(n["special_sessions"]["2026-11-08"]["open"], "14:20")
        self.assertEqual(n["special_sessions"]["2026-11-08"]["close"], "15:30")
        self.assertTrue(any("2026-02-19 SETTLEMENT_HOLIDAY" in x for x in n["ignored"]))

    def test_fetch_sends_no_token_and_checks_shape(self):
        t, calls = transport_returning(200, {"status": "success", "data": ENTRIES})
        self.assertEqual(len(UC.fetch_holidays(t)), 5)
        self.assertNotIn("Authorization", calls[0])
        self.assertNotIn("Python-urllib", calls[0]["User-Agent"])
        for status, payload in ((500, {}), (200, {"status": "error"}), (200, {"status": "success", "data": {}})):
            with self.assertRaises(ProviderError):
                UC.fetch_holidays(transport_returning(status, payload)[0])

    def test_malformed_entry(self):
        with self.assertRaises(ProviderError):
            UC.normalise_nse([{"date": "26-01-2026", "holiday_type": "X"}])


class MergeTests(unittest.TestCase):
    def test_imports_as_provider(self):
        doc, updated, warnings = calendar_sync.merge(
            {"years": {"2027": {"verified": False, "holidays": {}}}}, UC.normalise_nse(ENTRIES), NOW)
        self.assertEqual(updated, ["2026"])
        y = doc["years"]["2026"]
        self.assertEqual((y["status"], y["verified"]), ("provider", False))
        self.assertEqual(y["fetched_at"], "2026-12-03T08:00:00+05:30")
        self.assertIn("2027", doc["years"])                     # untouched

    def test_verified_year_never_overwritten(self):
        verified = {"years": {"2026": {"verified": True, "source": "NSE circular",
                                       "holidays": {"2026-01-26": "Republic Day"}}}}
        doc, updated, warnings = calendar_sync.merge(verified, UC.normalise_nse(ENTRIES), NOW)
        self.assertEqual(updated, [])
        self.assertEqual(doc, verified)
        self.assertIn("kept the verified one", warnings[0])


class DayStatusTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def cal(self):
        doc, _, _ = calendar_sync.merge({"years": {"2027": {"verified": False, "holidays": {}}}},
                                        UC.normalise_nse(ENTRIES), NOW)
        path = self.dir / "h.json"
        calendar_sync.write(path, doc)
        return Calendar.load(path)

    def test_statuses(self):
        cal = self.cal()
        self.assertEqual(cal.year_status(2026), "provider")
        self.assertEqual(cal.day_status(date(2026, 11, 24)), HOLIDAY)
        self.assertEqual(cal.day_status(date(2026, 11, 23)), TRADING_DAY)
        self.assertEqual(cal.day_status(date(2026, 11, 22)), WEEKEND)
        self.assertEqual(cal.day_status(date(2026, 11, 8)), SPECIAL_SESSION)    # a Sunday
        self.assertEqual(cal.day_status(date(2026, 2, 19)), TRADING_DAY)        # settlement holiday
        self.assertEqual(cal.day_status(date(2027, 1, 4)), CALENDAR_UNVERIFIED)  # 2027 unverified
        self.assertEqual(cal.day_status(date(2028, 1, 4)), CALENDAR_UNVERIFIED)  # 2028 missing

    def test_regular_sessions_before_skips_holidays_and_specials(self):
        cal = self.cal()
        days, warnings = cal.regular_sessions_before(date(2026, 11, 26), 3)
        # 25 Wed, 24 Tue holiday skipped, 23 Mon, (22/21 weekend), 20 Fri
        self.assertEqual(days, [date(2026, 11, 25), date(2026, 11, 23), date(2026, 11, 20)])
        self.assertEqual(warnings, [])
        days, warnings = cal.regular_sessions_before(date(2027, 1, 5), 2)
        self.assertEqual(days, [date(2027, 1, 4), date(2027, 1, 1)])
        self.assertEqual(len(warnings), 2)
        self.assertIn("calendar_unverified", warnings[0])

    def test_conflicting_file_rejected(self):
        path = self.dir / "bad.json"
        path.write_text(json.dumps({"years": {"2026": {"status": "provider",
                                                       "holidays": {"2026-11-08": "x"},
                                                       "special_sessions": {"2026-11-08": {}}}}}))
        with self.assertRaises(ClockError):
            Calendar.load(path)
        path.write_text(json.dumps({"years": {"2026": {"status": "official"}}}))
        with self.assertRaises(ClockError):
            Calendar.load(path)

    def test_old_format_still_loads(self):
        path = self.dir / "old.json"
        path.write_text(json.dumps({"years": {"2026": {"verified": True, "holidays": {}}}}))
        self.assertEqual(Calendar.load(path).year_status(2026), "verified")


class CalendarCliTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "config", self.root / "config")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_show_unverified_year_exits_1(self):
        (self.root / "config" / "nse_holidays.json").write_text(
            json.dumps({"years": {"2027": {"verified": False, "holidays": {}}}}))
        code, out = run("calendar", "show", "--date", "2027-01-01", "--days", "3", root=self.root)
        self.assertEqual(code, 1)
        self.assertEqual([d["day_status"] for d in out["data"]["days"]],
                         [CALENDAR_UNVERIFIED, WEEKEND, WEEKEND])

    def test_clock_reports_provider_and_special_session(self):
        doc, _, _ = calendar_sync.merge({}, UC.normalise_nse(ENTRIES), NOW)
        calendar_sync.write(self.root / "config" / "nse_holidays.json", doc)
        code, out = run("clock", "--now", "2026-11-08 14:30", root=self.root)
        self.assertEqual(out["data"]["day_status"], SPECIAL_SESSION)
        self.assertTrue(any("Upstox holiday API" in w for w in out["warnings"]))
        self.assertTrue(any("special session" in w for w in out["warnings"]))


if __name__ == "__main__":
    unittest.main()
