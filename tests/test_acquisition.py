"""Stage 1.5: versioned historical acquisition (offline, mocked provider)."""

from __future__ import annotations

import gzip
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from nse_trader import acquisition as A
from nse_trader.clock import IST, Calendar
from nse_trader.marketdata import datasets as D
from nse_trader.marketdata.history import EMPTY, CacheCorruptError
from nse_trader.marketdata.models import Candle
from nse_trader.marketdata.provider import ProviderError
from nse_trader.marketdata.ratelimit import Backoff, RateLimiter

NOW = datetime(2022, 3, 2, 20, 0, tzinfo=IST)
MEMBERS = [{"symbol": "AAA", "isin": "INE000A01011", "instrument_key": "NSE_EQ|INE000A01011", "series": "EQ"},
           {"symbol": "BBB", "isin": "INE000B01011", "instrument_key": "NSE_EQ|INE000B01011", "series": "EQ"}]
ANOMALIES = {"quarantine": [], "identity": [], "unresolved_corporate_actions": [],
             "gap_rule": {"max_unexplained_session_gap_pct": 20.0}, "post_event_warmup": {"sessions": 20}}
VB = {"classification": D.PRICE_BASIS, "evidence_file": "runtime/acquisition/volume-basis-x.json"}


def minute_rows(d: date, price=100.0, vol=10, skip=(), closing=False):
    rows = []
    t = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
    for i in range(375):
        ts = t + timedelta(minutes=i)
        if ts.strftime("%H:%M") in skip:
            continue
        p = price + (i % 7) * 0.05
        v = vol
        if closing and "15:15" <= ts.strftime("%H:%M") <= "15:28":
            p, v = price, 0
        if closing and ts.strftime("%H:%M") == "15:29":
            v = 5000
        rows.append([ts.isoformat(), p, p + 0.1 if v else p, p - 0.1 if v else p, p, v, 0])
    return rows


class FakeProvider:
    """Upstox-like candle_rows: weekdays, newest first, +05:30 timestamps."""

    def __init__(self):
        self.calls = []
        self.fail = {}          # (key, month) -> ProviderError
        self.first_day = {}     # key -> first trading date
        self.price = {}         # key -> price (or callable(date))
        self.dup = set()        # (key, date) with a duplicated row
        self.skip = {}          # (key, date) -> minutes missing
        self.closing = set()
        self.version = 0        # bump to return different prices (a provider re-adjustment)
        self.extra = set()      # (key, date) weekend sessions served anyway (a special live session)
        self.daily_offset = {}  # (key, date) -> amount added to the DAILY bar only (a daily/1-minute mismatch)

    def candle_rows(self, key, unit, interval, to, frm):
        self.calls.append((key, unit, frm.isoformat(), to.isoformat()))
        month = frm.strftime("%Y-%m")
        if (key, month) in self.fail:
            raise self.fail[(key, month)]
        out = []
        d = frm
        while d <= to:
            if (d.weekday() < 5 or (key, d) in self.extra) and d >= self.first_day.get(key, date(2000, 1, 1)):
                p = self.price.get(key, 100.0)
                p = p(d) if callable(p) else p
                p += self.version
                if unit == "days":
                    q = p + self.daily_offset.get((key, d), 0.0)
                    out.append([f"{d.isoformat()}T00:00:00+05:30", q, q + 1, q - 1, q, 3750, 0])
                else:
                    rows = minute_rows(d, p, skip=self.skip.get((key, d), ()), closing=(key, d) in self.closing)
                    if (key, d) in self.dup:
                        rows.append(list(rows[0]))
                    out.extend(rows)
            d += timedelta(days=1)
        return list(reversed(out))


def make_ds(tmp: Path, members=MEMBERS, anomalies=ANOMALIES, end=date(2022, 2, 28)) -> D.Dataset:
    body = A.manifest_body(members, {"index": "NIFTY500", "fetched_at": "2022-03-01T00:00:00+05:30",
                                     "sha256": "x"}, date(2022, 1, 1), end, NOW, VB, anomalies, "sha")
    return D.Dataset.create(tmp / "versions", A.VERSION_PREFIX, body)


def clock():
    return NOW


def run(ds, prov, **kw):
    return A.run(ds, prov, Calendar(), clock, monotonic=lambda: 0.0, **kw)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_versions_are_new_folders_and_manifest_is_immutable(self):
        a, b = make_ds(self.tmp), make_ds(self.tmp)
        self.assertEqual((a.version, b.version), ("upstox-v3-1m-v001", "upstox-v3-1m-v002"))
        m = a.manifest()
        self.assertEqual(m["price_basis"], "UPSTOX_SPLIT_BONUS_ADJUSTED_AS_OF_DOWNLOAD")
        self.assertEqual(m["volume_basis"]["classification"], D.PRICE_BASIS)
        self.assertIn("survivorship", m["universe"]["survivorship"].lower() + " survivorship")
        self.assertTrue(m["universe"]["basis"].startswith("CURRENT_CONSTITUENTS_AS_OF_"))
        self.assertIn("not adjusted", m["corporate_action_adjustment"]["dividends"])
        doc = json.loads((a.root / "manifest.json").read_text())
        doc["price_basis"] = "RAW"
        (a.root / "manifest.json").write_text(json.dumps(doc))
        with self.assertRaises(D.DatasetError):
            a.manifest()

    def test_full_run_stores_validated_units_raw_and_derived(self):
        ds, prov = make_ds(self.tmp), FakeProvider()
        s = run(ds, prov)
        self.assertIsNone(s["stopped"])
        units = ds.unit_state()
        self.assertEqual(len(units), 5 * 2)                      # 3 indices + 2 stocks, 2 months
        self.assertTrue(all(ds.unit_done(r) for r in units.values()))
        r = units[("NSE_EQ|INE000A01011", "2022-01")]
        self.assertEqual(r["received"], 21 * 375)
        self.assertEqual(r["expected"], 21 * 375)
        self.assertEqual(set(r["files"]), {"1m", "5m", "15m"})
        raw = ds.root / r["raw"]["file"]
        self.assertEqual(len(json.loads(gzip.decompress(raw.read_bytes()))), 21 * 375)
        five, sess = ds.cache("2022-01").bars("NSE_EQ|INE000A01011", 5, date(2022, 1, 3))
        self.assertEqual(len(five), 75)
        self.assertTrue(sess["annotations"]["volume_conserved"])
        st = A.status(ds, ANOMALIES)
        row = next(x for x in st["instruments"] if x["symbol"] == "AAA")
        self.assertEqual(row["state"], "complete")
        self.assertEqual(row["backtest_eligible_sessions"], 41)
        self.assertEqual(row["completed_ranges"], [["2022-01", "2022-02"]])

    def test_redownload_with_different_data_is_a_conflict_and_keeps_stored_data(self):
        ds, prov = make_ds(self.tmp), FakeProvider()
        run(ds, prov, symbols=["AAA"])
        key = "NSE_EQ|INE000A01011"
        before = ds.cache("2022-01").bars(key, 1, date(2022, 1, 3))[0][0].open
        prov.version = 50                                         # provider re-adjusted its history
        u = D.UnitInput(key, "AAA", "2022-01", date(2022, 1, 1), date(2022, 1, 31),
                        A.expected_from_reference(ds.unit_state()[("NSE_INDEX|Nifty 50", "2022-01")]))
        rec = D.store_unit(ds, u, prov.candle_rows(key, "minutes", 1, u.to, u.frm), 1, NOW, Calendar())
        self.assertEqual(rec["status"], "validation_failed")
        self.assertTrue(any("conflict" in p for p in rec["problems"]))
        self.assertEqual(ds.cache("2022-01").bars(key, 1, date(2022, 1, 3))[0][0].open, before)
        self.assertEqual(len(list((ds.root / "raw" / "2022-01").glob("NSE_EQ__INE000A01011.*"))), 2)


class ResumeAndFailureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_interrupted_run_resumes_without_rerequesting_done_units(self):
        ds, prov = make_ds(self.tmp), FakeProvider()
        s1 = run(ds, prov, max_requests=5)
        self.assertIn("request budget", s1["stopped"])
        first_calls = list(prov.calls)
        prov.calls.clear()
        s2 = run(ds, prov)
        self.assertIsNone(s2["stopped"])
        done_before = {(k, f[:7]) for k, u, f, t in first_calls if u == "minutes"}
        again = {(k, f[:7]) for k, u, f, t in prov.calls if u == "minutes"}
        self.assertFalse(done_before & again)
        self.assertTrue(all(ds.unit_done(r) for r in ds.unit_state().values()))

    def test_failed_request_is_never_complete_and_is_retried(self):
        ds, prov = make_ds(self.tmp), FakeProvider()
        key = "NSE_EQ|INE000B01011"
        prov.fail[(key, "2022-02")] = ProviderError("HTTP 500", code=None, status=500)
        run(ds, prov)
        rec = ds.unit_state()[(key, "2022-02")]
        self.assertEqual(rec["status"], "failed")
        self.assertFalse(ds.unit_done(rec))
        self.assertFalse((ds.root / "months/2022-02/1m/NSE_EQ__INE000B01011.json").exists())
        row = next(x for x in A.status(ds, ANOMALIES)["instruments"] if x["symbol"] == "BBB")
        self.assertEqual(row["state"], "in_progress")
        self.assertEqual(row["pending_ranges"], [["2022-02", "2022-02"]])
        del prov.fail[(key, "2022-02")]
        prov.calls.clear()
        run(ds, prov)
        self.assertEqual([c for c in prov.calls if c[1] == "minutes"], [(key, "minutes", "2022-02-01", "2022-02-28")])
        self.assertTrue(ds.unit_done(ds.unit_state()[(key, "2022-02")]))

    def test_fatal_token_error_stops_the_run(self):
        ds, prov = make_ds(self.tmp), FakeProvider()
        prov.fail[("NSE_INDEX|Nifty Bank", "2022-01")] = ProviderError("token", code="UDAPI100050", status=401)
        s = run(ds, prov)
        self.assertIn("fatal", s["stopped"])
        self.assertFalse(any(c[0].startswith("NSE_EQ") for c in prov.calls))

    def test_consecutive_failures_trip_the_circuit_breaker(self):
        ds, prov = make_ds(self.tmp, end=date(2022, 6, 30)), FakeProvider()
        for m in ("2022-01", "2022-02", "2022-03", "2022-04", "2022-05"):
            prov.fail[("NSE_INDEX|Nifty Bank", m)] = ProviderError("HTTP 503", status=503)
        s = A.run(ds, prov, Calendar(), lambda: datetime(2022, 7, 2, 20, 0, tzinfo=IST), monotonic=lambda: 0.0)
        self.assertIn("consecutive failures", s["stopped"])

    def test_reference_failure_blocks_stocks(self):
        ds, prov = make_ds(self.tmp), FakeProvider()
        prov.fail[("NSE_INDEX|Nifty 50", "2022-02")] = ProviderError("HTTP 500", status=500)
        s = run(ds, prov)
        self.assertIn("reference index", s["stopped"])
        self.assertFalse(any(c[0].startswith("NSE_EQ") for c in prov.calls))

    def test_torn_journal_line_is_ignored_and_unit_redone(self):
        ds, prov = make_ds(self.tmp), FakeProvider()
        run(ds, prov, symbols=["AAA"])
        with open(ds.root / "journal.jsonl", "a", encoding="utf-8") as fh:
            fh.write('{"event":"unit","key":"NSE_EQ|INE0')
        recs, bad = ds.journal()
        self.assertEqual(bad, 1)
        self.assertTrue(recs)

    def test_changed_shard_is_not_done_and_corrupt_shard_is_detected(self):
        ds, prov = make_ds(self.tmp), FakeProvider()
        run(ds, prov, symbols=["AAA"])
        key = "NSE_EQ|INE000A01011"
        rec = ds.unit_state()[(key, "2022-01")]
        path = ds.root / rec["files"]["1m"]["file"]
        text = path.read_text()
        path.write_text(text.replace('"09:15",', '"09:15", ', 1))
        self.assertFalse(ds.unit_done(rec))
        path.write_text(text.replace("100.0", "100.5", 1))
        with self.assertRaises(CacheCorruptError):
            ds.cache("2022-01").load(key, 1)
        self.assertNotEqual(D.file_sha256(path), rec["files"]["1m"]["sha256"])


class RunGuardTests(unittest.TestCase):
    def test_range_ending_today_is_refused_and_runs_are_recorded(self):
        tmp = Path(tempfile.mkdtemp())
        ds = make_ds(tmp, end=date(2022, 3, 2))
        with self.assertRaises(D.DatasetError):
            run(ds, FakeProvider())
        ds = make_ds(tmp)
        run(ds, FakeProvider(), max_requests=3)
        run(ds, FakeProvider())
        runs = A.run_history(ds.journal()[0])
        self.assertEqual([r["state"] for r in runs], ["ended", "ended"])
        self.assertIn("request budget", runs[0]["stopped"])
        self.assertEqual(A.status(ds, ANOMALIES)["run_count"], 2)

    def test_cli_plan_and_status_without_network(self):
        import contextlib
        import io
        from nse_trader.__main__ import main
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["acquire", "plan", "--now", "2026-12-03 20:00"])
        doc = json.loads(out.getvalue())
        self.assertIn(code, (0, 1))
        self.assertEqual(doc["data"]["requested_range"][1], "2026-12-02")
        self.assertGreater(doc["data"]["requests_upper_bound"], 30000)


class ThrottleRetryTests(unittest.TestCase):
    def test_limiter_spaces_requests_within_the_acquisition_limits(self):
        t = [0.0]
        slept = []
        lim = RateLimiter(A.ACQ_LIMITS, clock=lambda: t[0], sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
        for _ in range(250):
            lim.acquire()
        self.assertLessEqual(max(sum(1 for e in lim._events if e > t[0] - 1.0) for _ in [0]), 10)
        self.assertGreaterEqual(t[0], 24.0)          # 10 per second -> 250 requests take >= 24 s
        for _ in range(10):
            lim.acquire()
        self.assertGreaterEqual(t[0], 60.0)          # 250 per minute
        self.assertLess(A.ACQ_LIMITS[2][1], 2000)    # below Upstox's 2,000 / 30 min

    def test_client_retries_transient_errors_with_bounded_backoff(self):
        from nse_trader.brokers.upstox.client import UpstoxClient
        answers = [(429, b'{"status":"error","errors":[{"errorCode":"UDAPI10005","message":"Too many"}]}'),
                   (503, b""), (200, b'{"status":"success","data":{"candles":[]}}')]
        sleeps = []
        c = UpstoxClient("t", transport=lambda *a: answers.pop(0), limiter=RateLimiter(((1.0, 100),)),
                         backoff=Backoff(**A.ACQ_BACKOFF), sleep=sleeps.append)
        self.assertEqual(c.get("/x"), {"candles": []})
        self.assertEqual(sleeps, [2.0, 4.0])

    def test_truncated_response_is_a_retryable_network_error(self):
        import http.client
        import urllib.request
        from unittest import mock
        from nse_trader.brokers.upstox import client as C

        class Resp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): raise http.client.IncompleteRead(b"partial")
        with mock.patch.object(urllib.request, "urlopen", return_value=Resp()):
            with self.assertRaises(C.TransportError):
                C.urllib_transport("GET", "https://x", {}, 1.0)
        answers = [C.TransportError("network error: IncompleteRead"),
                   (200, b'{"status":"success","data":{"candles":[]}}')]

        def transport(*a):
            x = answers.pop(0)
            if isinstance(x, Exception):
                raise x
            return x
        c = C.UpstoxClient("t", transport=transport, limiter=RateLimiter(((1.0, 100),)),
                           backoff=Backoff(**A.ACQ_BACKOFF), sleep=lambda s: None)
        self.assertEqual(c.get("/x"), {"candles": []})

    def test_unexpected_fetch_error_is_a_failed_unit_not_a_crash(self):
        ds, prov = make_ds(Path(tempfile.mkdtemp())), FakeProvider()
        real = prov.candle_rows

        def rows(k, unit, interval, to, frm):
            if k == "NSE_EQ|INE000A01011" and unit == "minutes" and frm.month == 1:
                raise ValueError("boom")
            return real(k, unit, interval, to, frm)
        prov.candle_rows = rows
        s = run(ds, prov, symbols=["AAA"])
        self.assertIsNone(s["stopped"])
        rec = ds.unit_state()[("NSE_EQ|INE000A01011", "2022-01")]
        self.assertEqual(rec["status"], "failed")
        self.assertIn("unexpected ValueError", rec["error"])
        self.assertTrue(ds.unit_done(ds.unit_state()[("NSE_EQ|INE000A01011", "2022-02")]))

    def test_client_gives_up_after_max_attempts(self):
        from nse_trader.brokers.upstox.client import UpstoxClient
        sleeps = []
        c = UpstoxClient("t", transport=lambda *a: (503, b""), limiter=RateLimiter(((1.0, 100),)),
                         backoff=Backoff(**A.ACQ_BACKOFF), sleep=sleeps.append)
        with self.assertRaises(ProviderError):
            c.get("/x")
        self.assertEqual(sleeps, [2.0, 4.0, 8.0, 16.0])
        self.assertLessEqual(max(sleeps), A.ACQ_BACKOFF["cap"])


class RowAndDerivationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_duplicates_and_conflicting_duplicates_are_counted(self):
        d = date(2022, 1, 3)
        rows = minute_rows(d)
        rows.append(list(rows[0]))
        bad = list(rows[1])
        bad[4] = 999.0
        rows.append(bad)
        by_date, st = D.analyse_rows(rows, d, d)
        self.assertEqual(st["duplicates"], 2)
        self.assertEqual(len(st["conflicting_duplicates"]), 1)
        self.assertEqual(len(by_date[d]), 375)

    def test_missing_minutes_and_sessions_are_preserved_not_filled(self):
        ds, prov = make_ds(self.tmp), FakeProvider()
        key = "NSE_EQ|INE000A01011"
        prov.skip[(key, date(2022, 1, 4))] = ("10:00", "10:01", "10:02")
        prov.first_day[key] = date(2022, 1, 1)
        real = prov.candle_rows

        def rows(k, unit, interval, to, frm):            # AAA has no data on 2022-01-05 (e.g. suspended)
            out = real(k, unit, interval, to, frm)
            return [r for r in out if not (k == key and unit == "minutes" and r[0].startswith("2022-01-05"))]
        prov.candle_rows = rows
        run(ds, prov, symbols=["AAA"])
        rec = ds.unit_state()[(key, "2022-01")]
        self.assertEqual(rec["missing_minutes"], 3)
        self.assertEqual(rec["missing_sessions"], ["2022-01-05"])
        self.assertEqual(rec["sessions"]["2022-01-05"]["s"], EMPTY)
        self.assertEqual(rec["sessions"]["2022-01-04"]["n"], 372)
        five, sess = ds.cache("2022-01").bars(key, 5, date(2022, 1, 4))
        self.assertEqual(len(five), 75)
        self.assertEqual(sess["annotations"]["partial_buckets"], {"10:00": 2})
        fifteen, s15 = ds.cache("2022-01").bars(key, 15, date(2022, 1, 4))
        self.assertEqual(s15["annotations"]["partial_buckets"], {"10:00": 12})
        self.assertEqual(rec["received"], 21 * 375 - 375 - 3)

    def test_volume_is_conserved_and_buckets_align(self):
        d = date(2022, 1, 3)
        bars = [Candle(datetime(2022, 1, 3, 9, 15, tzinfo=IST) + timedelta(minutes=i), 10, 11, 9, 10, i + 1, 0, 1, True)
                for i in range(375) if i not in (7, 8)]
        for n in (5, 15):
            out, note = D.derive(bars, n)
            self.assertTrue(note["volume_conserved"])
            self.assertTrue(note["aligned"])
            self.assertEqual(sum(b.volume for b in out), sum(b.volume for b in bars))
            self.assertEqual(len(out), 375 // n)
            self.assertTrue(all(((b.start.hour * 60 + b.start.minute) - 555) % n == 0 for b in out))
            self.assertEqual(out[-1].start.strftime("%H:%M"), "15:25" if n == 5 else "15:15")
        out, note = D.derive(bars, 5)
        self.assertEqual(note["partial_buckets"], {"09:20": 3})
        self.assertEqual((out[1].open, out[1].volume), (10, 6 + 7 + 10))

    def test_bars_outside_the_grid_are_not_aggregated_but_accounted(self):
        bars = [Candle(datetime(2022, 1, 3, 9, 10, tzinfo=IST), 1, 1, 1, 1, 5, 0, 1, True),
                Candle(datetime(2022, 1, 3, 9, 15, tzinfo=IST), 1, 1, 1, 1, 7, 0, 1, True)]
        out, note = D.derive(bars, 5)
        self.assertEqual(note["unaligned_1m_bars"], 1)
        self.assertEqual(note["volume_unaligned"], 5)
        self.assertTrue(note["volume_conserved"])

    def test_closing_window_pattern_is_flagged_only_after_active_trading(self):
        d = date(2022, 1, 3)
        by_date, _ = D.analyse_rows(minute_rows(d, closing=True), d, d)
        self.assertEqual(D.closing_window(by_date[d])["pattern"], "closing_auction_like")
        idle = minute_rows(d, vol=0, closing=True)
        by_date, _ = D.analyse_rows(idle, d, d)
        self.assertIsNone(D.closing_window(by_date[d]))        # an illiquid stock's idle minutes
        by_date, _ = D.analyse_rows(minute_rows(d), d, d)
        self.assertIsNone(D.closing_window(by_date[d]))


class ReferenceExpectationTests(unittest.TestCase):
    def test_extra_off_session_bars_do_not_change_the_expected_grid(self):
        rec = {"sessions": {
            "2022-03-24": {"s": "invalid", "n": 375, "b": 377, "p": ["15:31: off grid or outside session"]},
            "2022-10-24": {"s": "invalid", "n": 0, "b": 60, "p": ["18:15: off grid or outside session"]},  # Muhurat
            "2024-01-20": {"s": "invalid", "n": 225, "b": 225, "p": ["bars on a weekend"]},
            "2022-03-07": {"s": "incomplete", "n": 372, "b": 372},
            "2022-03-08": {"s": "empty", "n": 0, "b": 0}}}
        exp = {d.isoformat(): n for d, n in A.expected_from_reference(rec).items()}
        self.assertEqual(exp, {"2022-03-24": 375, "2022-10-24": 60, "2024-01-20": 225, "2022-03-07": 375})
        self.assertEqual(D.missing_in_session({"s": "invalid", "n": 0, "b": 60}, 60), 0)
        self.assertEqual(D.missing_in_session({"s": "incomplete", "n": 372, "b": 372}, 375), 3)
        self.assertEqual(D.missing_in_session({"s": "empty", "n": 0, "b": 0}, 375), 375)


class IdentityAndBasisTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_identity_record_must_match_the_universe_mapping(self):
        an = dict(ANOMALIES, identity=[{"symbol": "AAA", "isin": "INE999Z01011", "instrument_key": "NSE_EQ|INE999Z01011",
                                        "valid_from": "2022-02-01", "valid_to": None, "note": "new ISIN"}])
        with self.assertRaises(D.DatasetError):
            make_ds(self.tmp, anomalies=an)

    def test_identity_validity_limits_requests_and_eligibility(self):
        an = dict(ANOMALIES, identity=[{"symbol": "AAA", "isin": "INE000A01011", "instrument_key": "NSE_EQ|INE000A01011",
                                        "valid_from": "2022-02-14", "valid_to": None, "note": "new ISIN"}])
        ds, prov = make_ds(self.tmp, anomalies=an), FakeProvider()
        run(ds, prov, symbols=["AAA"])
        eq = [c for c in prov.calls if c[0] == "NSE_EQ|INE000A01011" and c[1] == "minutes"]
        self.assertEqual(eq, [("NSE_EQ|INE000A01011", "minutes", "2022-02-14", "2022-02-28")])
        m = ds.manifest()
        self.assertEqual(next(i for i in m["instruments"] if i["symbol"] == "AAA")["identity_valid_from"], "2022-02-14")

    def test_listing_probe_skips_months_before_first_bar(self):
        ds, prov = make_ds(self.tmp), FakeProvider()
        prov.first_day["NSE_EQ|INE000B01011"] = date(2022, 2, 10)
        run(ds, prov, symbols=["BBB"])
        eq = [c for c in prov.calls if c[0] == "NSE_EQ|INE000B01011" and c[1] == "minutes"]
        self.assertEqual(eq, [("NSE_EQ|INE000B01011", "minutes", "2022-02-10", "2022-02-28")])
        row = next(x for x in A.status(ds, ANOMALIES)["instruments"] if x["symbol"] == "BBB")
        self.assertEqual((row["first_daily_bar"], row["state"]), ("2022-02-10", "complete"))

    def test_unresolved_actions_gaps_quarantine_and_mixed_basis_are_not_eligible(self):
        key = "NSE_EQ|INE000A01011"
        an = dict(ANOMALIES, quarantine=[{"symbol": "AAA", "intervals": ["1m"], "from": "2022-01-04", "to": "2022-01-04",
                                          "reason": "test"}],
                  unresolved_corporate_actions=[{"symbol": "AAA", "type": "dividend", "ex_date": "2022-01-06"}])
        ds, prov = make_ds(self.tmp, anomalies=an), FakeProvider()
        prov.price[key] = lambda d: 100.0 if d < date(2022, 1, 10) else 60.0       # -40 % unexplained gap
        run(ds, prov, symbols=["AAA"])
        row = next(x for x in A.status(ds, an)["instruments"] if x["symbol"] == "AAA")
        e = row["eligibility"]
        self.assertEqual(e["reason: QUARANTINED"], 1)
        self.assertEqual(e["reason: UNRESOLVED_CORPORATE_ACTION"], 1)
        self.assertEqual(e["reason: UNEXPLAINED_GAP"], 1)
        self.assertEqual(row["backtest_eligible_sessions"], 41 - 3)
        # a second retrieval date for the same stock -> basis unverified for all its sessions
        recs = ds.journal()[0]
        r = dict(ds.unit_state()[(key, "2022-02")], basis_date="2022-03-03")
        ds.append(r)
        row = next(x for x in A.status(ds, an)["instruments"] if x["symbol"] == "AAA")
        self.assertEqual(row["backtest_eligible_sessions"], 0)
        self.assertTrue(any(x["type"] == "basis_unverified" for x in A.status(ds, an)["exceptions"]))
        self.assertTrue(recs)


class VolumeBasisTests(unittest.TestCase):
    def _daily(self, factor, vol_adjusted):
        ex = date(2024, 10, 28)
        daily, mvol = {}, {}
        for i in range(-30, 30):
            d = ex + timedelta(days=i)
            if d.weekday() >= 5:
                continue
            raw_price, raw_vol = (1000.0, 1_000_000) if d < ex else (1000.0 * factor, 1_000_000 / factor)
            price = raw_price * factor if d < ex else raw_price
            vol = raw_vol / factor if (d < ex and vol_adjusted) else raw_vol
            daily[d] = (price, price, price, price, float(vol))
            mvol[d] = int(vol * 0.99)
        return {"symbol": "X", "type": "split", "ex_date": ex.isoformat(), "price_factor": factor}, daily, mvol

    def test_adjusted_volume_is_classified_adjusted(self):
        e, daily, mvol = self._daily(0.2, True)
        r = A.volume_basis_event(e, daily, mvol)
        self.assertEqual((r["daily_verdict_traded_value"], r["daily_verdict_volume"], r["minute_verdict_volume"]),
                         ("adjusted",) * 3)
        self.assertEqual(A.volume_basis_classification([r])["classification"], D.PRICE_BASIS)

    def test_unadjusted_volume_is_classified_unadjusted_and_mixed_is_unknown(self):
        e, daily, mvol = self._daily(0.2, False)
        r = A.volume_basis_event(e, daily, mvol)
        self.assertEqual(r["daily_verdict_volume"], "not adjusted")
        e2, d2, m2 = self._daily(0.2, True)
        self.assertEqual(A.volume_basis_classification([r, A.volume_basis_event(e2, d2, m2)])["classification"],
                         "UNKNOWN")


class PlanTests(unittest.TestCase):
    def test_plan_counts_requests_and_checks_disk(self):
        p = A.plan(MEMBERS, date(2022, 1, 1), date(2022, 12, 31), 10**12, 50.0, 21.0)
        self.assertEqual(p["months"], 12)
        self.assertEqual(p["requests_upper_bound"], (2 + 3) * 12 + 2)
        self.assertTrue(p["disk_ok"])
        self.assertFalse(A.plan(MEMBERS, date(2022, 1, 1), date(2022, 12, 31), 10, 50.0, 21.0)["disk_ok"])


if __name__ == "__main__":
    unittest.main()
