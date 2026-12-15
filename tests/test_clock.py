import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from nse_trader.clock import Calendar, ClockError, next_open, parse_ist, session


def cal_with(holidays=None, verified=True, year=2026):
    return Calendar(
        holidays=holidays or {},
        verified_years=frozenset({year}) if verified else frozenset(),
        known_years=frozenset({year}),
    )


class PhaseTests(unittest.TestCase):
    # 2026-12-02 is a Wednesday.
    def phase(self, text, cal=None):
        return session(parse_ist(text), cal or cal_with())["phase"]

    def test_boundaries(self):
        self.assertEqual(self.phase("2026-12-02 08:59"), "closed")
        self.assertEqual(self.phase("2026-12-02 09:00"), "pre_open")
        self.assertEqual(self.phase("2026-12-02 09:14"), "pre_open")
        self.assertEqual(self.phase("2026-12-02 09:15"), "open")
        self.assertEqual(self.phase("2026-12-02 15:29"), "open")
        self.assertEqual(self.phase("2026-12-02 15:30"), "post_close")
        self.assertEqual(self.phase("2026-12-02 16:00"), "closed")

    def test_weekend_closed(self):
        snap = session(parse_ist("2026-12-05 11:00"), cal_with())  # Saturday
        self.assertEqual(snap["phase"], "closed")
        self.assertEqual(snap["closed_reason"], "weekend")
        self.assertEqual(snap["next_open_ist"], "2026-12-07T09:15+05:30")

    def test_holiday_closed(self):
        cal = cal_with({date(2026, 12, 25): "Christmas"})
        snap = session(parse_ist("2026-12-25 10:00"), cal)
        self.assertFalse(snap["is_trading_day"])
        self.assertEqual(snap["closed_reason"], "holiday: Christmas")
        self.assertEqual(snap["next_open_ist"], "2026-12-28T09:15+05:30")

    def test_minutes(self):
        snap = session(parse_ist("2026-12-02 09:05"), cal_with())
        self.assertEqual(snap["minutes_to_open"], 10)
        snap = session(parse_ist("2026-12-02 15:00"), cal_with())
        self.assertEqual(snap["minutes_to_close"], 30)

    def test_next_open_same_day_and_after_close(self):
        self.assertEqual(
            next_open(parse_ist("2026-12-02 08:00"), cal_with()).isoformat(),
            "2026-12-02T09:15:00+05:30",
        )
        self.assertEqual(
            next_open(parse_ist("2026-12-02 15:45"), cal_with()).isoformat(),
            "2026-12-03T09:15:00+05:30",
        )


class CalendarTests(unittest.TestCase):
    def write(self, doc):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(doc, tmp)
        tmp.close()
        return Path(tmp.name)

    def test_load_and_status(self):
        path = self.write({"years": {
            "2026": {"verified": True, "holidays": {"2026-01-26": "Republic Day"}},
            "2027": {"verified": False, "holidays": {}},
        }})
        cal = Calendar.load(path)
        self.assertEqual(cal.year_status(2026), "verified")
        self.assertEqual(cal.year_status(2027), "unverified")
        self.assertEqual(cal.year_status(2028), "missing")
        self.assertFalse(cal.is_trading_day(date(2026, 1, 26)))

    def test_holiday_in_wrong_year_rejected(self):
        path = self.write({"years": {"2026": {"holidays": {"2027-01-26": "x"}}}})
        with self.assertRaises(ClockError):
            Calendar.load(path)

    def test_missing_file_is_empty_calendar(self):
        cal = Calendar.load(Path("does-not-exist.json"))
        self.assertEqual(cal.year_status(2026), "missing")


class ParseTests(unittest.TestCase):
    def test_bad_time(self):
        with self.assertRaises(ClockError):
            parse_ist("tomorrow")


if __name__ == "__main__":
    unittest.main()
