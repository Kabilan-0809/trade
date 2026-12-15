"""History cache: provenance, validation, merge safety, corruption, interruption,
duplicates, recovery, reproducibility and timezone handling. Offline only."""

import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from nse_trader.clock import IST, Calendar, parse_ist
from nse_trader.marketdata import history as H
from nse_trader.marketdata.models import Candle, DailyBar

CAL = Calendar(holidays={date(2026, 11, 24): "Guru Nanak Jayanti"},
               provider_years=frozenset({2026}), known_years=frozenset({2026}))
D = date(2026, 11, 23)                     # Monday, trading day
NOW = parse_ist("2026-11-26 08:00")
KEY = "NSE_EQ|INE002A01018"


def session_bars(d=D, n=75, price=100.0, skip=(), tz=IST, bad_at=None):
    out = []
    t0 = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
    for i in range(n):
        if i in skip:
            continue
        t = (t0 + timedelta(minutes=5 * i)).astimezone(tz)
        p = price + i * 0.05
        h = p - 1 if i == bad_at else p + 0.5      # bad_at -> high below open
        out.append(Candle(t, p, h, p - 0.5, p + 0.1, 1000 + i, 0.0, 5, True))
    return out


class CacheTestCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.cache = H.HistoryCache(self.root / "history", "real")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def merge(self, bars, d=D, when=NOW, source="upstox", cache=None, expected=()):
        return (cache or self.cache).merge(KEY, 5, {d: bars} if bars is not None else {}, source,
                                           when, CAL, expected)


class ValidationTests(unittest.TestCase):
    def test_statuses(self):
        self.assertEqual(H.validate_intraday(D, session_bars(), 5, CAL)["status"], H.COMPLETE)
        v = H.validate_intraday(D, session_bars(skip={3}), 5, CAL)
        self.assertEqual((v["status"], v["missing"]), (H.INCOMPLETE, ["09:30"]))
        self.assertEqual(H.validate_intraday(D, session_bars(bad_at=5), 5, CAL)["status"], H.INVALID)
        self.assertEqual(H.validate_intraday(D, [], 5, CAL)["status"], H.EMPTY)
        hol = date(2026, 11, 24)
        v = H.validate_intraday(hol, session_bars(hol), 5, CAL)
        self.assertEqual(v["status"], H.INVALID)
        self.assertIn("bars on a holiday", v["problems"])

    def test_timezone_must_be_ist(self):
        utc = session_bars(tz=timezone.utc)                 # same instants, UTC offset
        v = H.validate_intraday(D, utc, 5, CAL)
        self.assertEqual(v["status"], H.INVALID)
        self.assertIn("not IST", v["problems"][0])
        # grouping uses the IST date even for UTC-stamped bars
        self.assertEqual(list(H.group_by_date(utc)), [D])

    def test_unverified_calendar_flagged_not_rejected(self):
        v = H.validate_intraday(D, session_bars(), 5, Calendar())
        self.assertEqual((v["status"], v["calendar"]), (H.COMPLETE, "calendar_unverified"))


class MergeTests(CacheTestCase):
    def test_provenance_recorded(self):
        self.merge(session_bars())
        doc = self.cache.load(KEY, 5)
        s = doc["sessions"]["2026-11-23"]
        self.assertEqual((doc["kind"], doc["instrument_key"], doc["interval"]), ("real", KEY, "5m"))
        self.assertEqual((s["status"], s["source"], s["retrieved_at"]),
                         (H.COMPLETE, "upstox", "2026-11-26T08:00:00+05:30"))
        self.assertEqual(s["validation"]["present"], 75)
        summary = self.cache.summary(KEY, 5)
        self.assertEqual(summary["date_range"], ["2026-11-23", "2026-11-23"])
        self.assertEqual(summary["by_status"], {H.COMPLETE: 1})

    def test_roundtrip_exact(self):
        bars = session_bars()
        self.merge(bars)
        got, sess = self.cache.bars(KEY, 5, D)
        self.assertEqual(got, bars)

    def test_duplicate_download_unchanged(self):
        self.merge(session_bars())
        r = self.merge(session_bars(), when=NOW + timedelta(hours=1))
        self.assertEqual(r.actions, {"2026-11-23": "unchanged"})
        s = self.cache.sessions(KEY, 5)["2026-11-23"]
        self.assertEqual(s["retrieved_at"], "2026-11-26T08:00:00+05:30")      # original kept
        self.assertEqual(s["last_confirmed_at"], "2026-11-26T09:00:00+05:30")

    def test_complete_never_downgraded_or_silently_replaced(self):
        self.merge(session_bars())
        sha = self.cache.sessions(KEY, 5)["2026-11-23"]["bars_sha256"]
        for bars, action in ((session_bars(skip={10}), "rejected_downgrade"),
                             (session_bars(bad_at=2), "rejected_downgrade"),
                             ([], "rejected_downgrade"),
                             (session_bars(price=200.0), "conflict")):
            r = self.merge(bars)
            self.assertEqual(r.actions["2026-11-23"], action)
            self.assertEqual(self.cache.sessions(KEY, 5)["2026-11-23"]["bars_sha256"], sha)

    def test_upgrades(self):
        self.merge(session_bars(skip={1, 2}))
        self.assertEqual(self.merge(session_bars(skip={1})).actions["2026-11-23"], "upgraded")
        self.assertEqual(self.merge(session_bars(skip={1, 2, 3})).actions["2026-11-23"],
                         "rejected_not_better")
        self.assertEqual(self.merge(session_bars()).actions["2026-11-23"], "upgraded")
        self.assertEqual(self.cache.sessions(KEY, 5)["2026-11-23"]["status"], H.COMPLETE)

    def test_today_and_future_never_cached(self):
        r = self.merge(session_bars(date(2026, 11, 26)), d=date(2026, 11, 26))
        self.assertEqual(r.actions["2026-11-26"], "rejected_not_final")
        self.assertFalse(r.written)
        self.assertIsNone(self.cache.load(KEY, 5))

    def test_expected_session_without_bars_is_empty_not_holiday(self):
        r = self.merge(None, expected=[date(2026, 11, 25)])
        s = self.cache.sessions(KEY, 5)["2026-11-25"]
        self.assertEqual((r.actions["2026-11-25"], s["status"]), ("added", H.EMPTY))

    def test_real_and_synthetic_separated(self):
        with self.assertRaises(H.CacheError):
            self.merge(session_bars(), source="synthetic:test")
        syn = H.HistoryCache(self.root / "synthetic", "synthetic")
        with self.assertRaises(H.CacheError):
            self.merge(session_bars(), cache=syn, source="upstox")
        self.merge(session_bars(), cache=syn, source="synthetic:test")
        wrong = H.HistoryCache(self.root / "synthetic", "real")      # real reader, synthetic file
        with self.assertRaisesRegex(H.CacheError, "kind"):
            wrong.load(KEY, 5)

    def test_daily_sessions(self):
        bars = {date(2026, 11, 23): [DailyBar(date(2026, 11, 23), 10, 11, 9, 10.5, 100, 0.0, True)],
                date(2026, 11, 24): [DailyBar(date(2026, 11, 24), 10, 11, 9, 10.5, 100, 0.0, True)],
                date(2026, 11, 25): [DailyBar(date(2026, 11, 25), 10, 9, 9, 10.5, 100, 0.0, True)]}
        r = self.cache.merge(KEY, None, bars, "upstox", NOW, CAL)
        st = {d: s["status"] for d, s in self.cache.sessions(KEY, None).items()}
        self.assertEqual(st, {"2026-11-23": H.COMPLETE, "2026-11-24": H.INVALID, "2026-11-25": H.INVALID})
        self.assertTrue(self.cache.path(KEY, None).parent.name == "1d")
        got, _ = self.cache.bars(KEY, None, date(2026, 11, 23))
        self.assertEqual(got[0].close, 10.5)
        self.assertEqual(r.count("added"), 3)


class CorruptionAndInterruptionTests(CacheTestCase):
    def test_truncated_file_detected_and_quarantined(self):
        self.merge(session_bars())
        path = self.cache.path(KEY, 5)
        path.write_bytes(path.read_bytes()[:200])
        with self.assertRaises(H.CacheCorruptError):
            self.cache.load(KEY, 5)
        doc, warnings = self.cache.load_or_quarantine(KEY, 5, NOW)
        self.assertIsNone(doc)
        self.assertFalse(path.exists())
        self.assertEqual(len(list(path.parent.glob("*.corrupt-*"))), 1)
        self.assertIn("unreadable", warnings[0])
        # recovery: a fresh download rebuilds the file
        self.assertEqual(self.merge(session_bars()).actions["2026-11-23"], "added")
        self.assertEqual(self.cache.sessions(KEY, 5)["2026-11-23"]["status"], H.COMPLETE)

    def test_tampered_bar_detected(self):
        self.merge(session_bars())
        path = self.cache.path(KEY, 5)
        doc = json.loads(path.read_text())
        doc["sessions"]["2026-11-23"]["bars"][0][4] = 999.0
        path.write_text(json.dumps(doc))
        with self.assertRaisesRegex(H.CacheCorruptError, "checksum"):
            self.cache.load(KEY, 5)

    def test_merge_refuses_to_build_on_corrupt_file(self):
        self.merge(session_bars())
        self.cache.path(KEY, 5).write_text("{not json")
        with self.assertRaises(H.CacheCorruptError):
            self.merge(session_bars())

    def test_interrupted_write_keeps_previous_file(self):
        self.merge(session_bars())
        before = self.cache.path(KEY, 5).read_bytes()
        with mock.patch("nse_trader.marketdata.history.os.replace", side_effect=OSError("power cut")):
            with self.assertRaises(OSError):
                self.merge(session_bars(date(2026, 11, 25)), d=date(2026, 11, 25))
        self.assertEqual(self.cache.path(KEY, 5).read_bytes(), before)
        self.assertTrue(self.cache.path(KEY, 5).with_name(self.cache.path(KEY, 5).name + ".tmp").exists())
        # next run succeeds and the stale .tmp is simply replaced
        r = self.merge(session_bars(date(2026, 11, 25)), d=date(2026, 11, 25))
        self.assertEqual(r.actions["2026-11-25"], "added")
        self.assertEqual(sorted(self.cache.sessions(KEY, 5)), ["2026-11-23", "2026-11-25"])
        self.assertEqual(list(self.cache.path(KEY, 5).parent.glob("*.tmp")), [])

    def test_reproducible_bytes(self):
        a = H.HistoryCache(self.root / "a", "real")
        b = H.HistoryCache(self.root / "b", "real")
        for c in (a, b):
            self.merge(session_bars(), cache=c)
            self.merge(session_bars(date(2026, 11, 25)), d=date(2026, 11, 25), cache=c)
        self.assertEqual(a.path(KEY, 5).read_bytes(), b.path(KEY, 5).read_bytes())

    def test_bad_instrument_key_for_file_name(self):
        with self.assertRaises(H.CacheError):
            self.cache.path("../evil", 5)


if __name__ == "__main__":
    unittest.main()
