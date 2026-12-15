"""Stage 6: end-to-end full-session offline replay.

Every five-minute decision point 09:15-15:30 of a synthetic session; no
lookahead (future-bar mutation at several points); market scenarios;
operational failures; determinism across runs and process restarts; fail
closed; synthetic data always labelled. Offline only.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from nse_trader import session_replay as SR
from nse_trader import synthetic as S
from nse_trader.clock import IST, Calendar, parse_ist
from nse_trader.config import Paths, load_scanner_settings
from nse_trader.marketdata.history import HistoryCache
from nse_trader.marketdata.models import Candle, DailyBar
from nse_trader.marketdata.provider import ProviderError
from nse_trader.marketdata.replay import MANIFEST, ReplayProvider
from nse_trader.scanner import scan as SC

from tests.test_cli import ROOT, run
from tests.test_window import CAL

CFG, _ = load_scanner_settings(Paths(ROOT))
END = date(2026, 11, 27)
FUTURE = date(2026, 11, 30)                    # a later session the replay must never see


def at(hhmm, d=END):
    return parse_ist(f"{d.isoformat()} {hhmm}")


def members_of(rp, only=None):
    out = [{"symbol": i["symbol"], "series": i["series"], "instrument_key": i["instrument_key"]}
           for i in rp.manifest["instruments"]]
    return [m for m in out if only is None or m["symbol"] in only]


def dump(rep):
    return json.dumps(rep, sort_keys=True, default=str)


def copy_dataset(src: Path, dst: Path, transform=None, extra=None):
    """Rebuild a synthetic dataset through the cache API. transform(key, interval, d, bars)
    returns new bars or None (session dropped). extra(key, interval) -> {date: bars}."""
    rp = ReplayProvider.open(src)
    cache = HistoryCache(dst, "synthetic")
    for inst in rp.manifest["instruments"]:
        key = inst["instrument_key"]
        for interval in (5, None):
            by_day = {}
            for d_text in sorted(rp.cache.sessions(key, interval)):
                d = date.fromisoformat(d_text)
                bars, _ = rp.cache.bars(key, interval, d)
                new = transform(key, interval, d, bars) if transform else bars
                if new is not None:
                    by_day[d] = new
            if extra:
                by_day.update(extra(key, interval))
            cache.merge(key, interval, by_day, "synthetic:copy", at("00:00", date(2026, 12, 2)), CAL)
    shutil.copy(src / MANIFEST, dst / MANIFEST)
    return ReplayProvider.open(dst)


def garbage_intraday(d, bars, keep_until=None):
    """Wild future bars: x3 price, x100 volume, every third insane, every fifth deleted."""
    out = []
    for i, b in enumerate(bars):
        if keep_until is not None and b.start + timedelta(minutes=5) <= keep_until:
            out.append(b)
            continue
        if i % 5 == 0:
            continue
        hi, lo = b.high * 3, b.low * 3
        if i % 3 == 0:
            hi, lo = lo - 1, hi + 1                            # high < low
        out.append(Candle(b.start, b.open * 3, hi, lo, b.close * 3, b.volume * 100 + 1, 0.0, 5, True))
    return out


def future_session(interval):
    if interval is None:
        return {FUTURE: [DailyBar(FUTURE, 1.0, 9e6, 0.5, 9e6, 10**12, 0.0, True)]}
    t0 = datetime(FUTURE.year, FUTURE.month, FUTURE.day, 9, 15, tzinfo=IST)
    return {FUTURE: [Candle(t0 + timedelta(minutes=5 * i), 9e5, 9e5 + 1, 9e5 - 1, 9e5, 10**9, 0.0, 5, True)
                     for i in range(75)]}


class Dataset(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.root = cls.tmp / "ds"
        S.generate(cls.root, "ds", 7, END, CAL)
        cls.rp = ReplayProvider.open(cls.root)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)


# ---------------------------------------------------------------- full session

class FullSessionTests(Dataset):
    """One scan per decision point, kept in memory; then the runner must reproduce them."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.members = members_of(cls.rp)
        cls.points = SR.decision_points(END)
        cls.reports = {}
        cls.summary = SR.run_session(cls.members, cls.rp, END, CAL, CFG, cls.tmp / "run", keep=cls.reports)

    def by(self, t, sym):
        return next(r for r in self.reports[t]["stocks"] if r["symbol"] == sym)

    def cand(self, t, sym):
        return self.by(t, sym).get("candidate")

    def test_every_decision_point_open_through_close(self):
        self.assertEqual(len(self.points), 76)
        self.assertEqual((self.points[0], self.points[-1]), (at("09:15"), at("15:30")))
        self.assertEqual([p["time"] for p in self.summary["per_point"]],
                         [f"{t:%H:%M}" for t in self.points])

    def test_runner_matches_individual_scans(self):
        for p, t in zip(self.summary["per_point"], self.points):
            self.assertEqual(p["report_sha256"], SR.sha(self.reports[t]), p["time"])
        for t in (at("09:15"), at("10:20"), at("12:35"), at("15:30")):     # a separate single scan
            single = SC.run_scan(self.members, self.rp.cache, self.rp, t, CAL, CFG)
            self.assertEqual(dump(single), dump(self.reports[t]), t)

    def test_no_point_uses_a_bar_that_was_not_complete(self):
        for t, rep in self.reports.items():
            for r in rep["stocks"]:
                for name, ind in r.get("indicators", {}).items():
                    if ind["as_of_bar"]:
                        self.assertLessEqual(parse_ist(ind["as_of_bar"].replace("T", " ")[:16])
                                             + timedelta(minutes=5), t, (t, r["symbol"], name))
        self.assertEqual(self.reports[at("09:15")]["top_gainers"], [])        # nothing complete yet

    def test_candidate_invariants_at_every_point(self):
        for t, rep in self.reports.items():
            for c in rep["long_candidates"] + rep["short_candidates"]:
                self.assertGreaterEqual(t, at("10:20"), c["symbol"])          # ER needs 13 bars today
                self.assertEqual((c["data_quality"]["status"], c["trading_eligibility"]["status"]),
                                 ("ok", "eligible"))
                rules = c["classification"]["rules_up" if c["candidate"] == "long" else "rules_down"]
                self.assertTrue(all(x["pass"] for x in rules + c["momentum"]["rules"]))
                self.assertGreaterEqual(c["indicators"]["relative_volume"]["value"], 1.5)
            g = [x["change_pct"] for x in rep["top_gainers"]]
            l = [x["change_pct"] for x in rep["top_losers"]]
            self.assertEqual(g, sorted(g, reverse=True))
            self.assertEqual(l, sorted(l))
            self.assertTrue(all(x > 0 for x in g) and all(x < 0 for x in l))
            self.assertLessEqual(len(g), 10)

    def test_fail_closed_at_every_point(self):
        for t, rep in self.reports.items():
            if rep["entries_allowed"]:
                self.assertEqual((rep["status"], rep["phase"], rep["day_status"], rep["problems"]),
                                 ("ok", "open", "trading_day", []), t)
            else:
                self.assertEqual(rep["status"], "degraded", t)
                self.assertTrue(rep["problems"], t)
        self.assertFalse(self.reports[at("09:15")]["entries_allowed"])       # no data yet
        self.assertIn("market phase post_close", " ".join(self.reports[at("15:30")]["problems"]))
        afternoon = [t for t in self.points if t >= at("11:50")]
        self.assertTrue(all(not self.reports[t]["entries_allowed"] for t in afternoon))  # 3 bad of 17
        self.assertEqual(self.summary["entries_allowed_points"],
                         sum(1 for r in self.reports.values() if r["entries_allowed"]))

    def test_trending_up_and_down(self):
        late = [t for t in self.points if at("10:30") <= t <= at("15:25")]
        self.assertGreater(sum(self.cand(t, "SYN-TREND-UP") == "long" for t in late), 50)
        self.assertGreater(sum(self.cand(t, "SYN-TREND-DOWN") == "short" for t in late), 50)
        self.assertFalse(any(self.cand(t, "SYN-TREND-UP") == "short" for t in self.points))
        self.assertFalse(any(self.cand(t, "SYN-TREND-DOWN") == "long" for t in self.points))

    def test_sideways_and_low_liquidity_never_candidates(self):
        for sym in ("SYN-SIDEWAYS", "SYN-LOW-LIQUIDITY", "SYN-ILLIQUID", "SYN-SERIES-BE", "SYN-SERIES-RR"):
            self.assertFalse(any(self.cand(t, sym) for t in self.points), sym)
        side = [t for t in self.points if t >= at("10:20")]
        self.assertGreater(sum(self.by(t, "SYN-SIDEWAYS").get("classification", {}).get("classification")
                               == SC.SIDEWAYS for t in side), 50)

    def test_opening_gaps_lead_the_rankings(self):
        for t in self.points[1:-1]:
            self.assertIn("SYN-GAP-UP", [g["symbol"] for g in self.reports[t]["top_gainers"]], t)
            self.assertIn("SYN-GAP-DOWN", [g["symbol"] for g in self.reports[t]["top_losers"]], t)

    def test_sudden_reversal(self):
        before = [t for t in self.points if at("10:20") <= t <= at("12:30")]
        after = [t for t in self.points if t >= at("14:00")]
        self.assertTrue(any(self.cand(t, "SYN-REVERSAL") == "long" for t in before))
        self.assertFalse(any(self.cand(t, "SYN-REVERSAL") == "long" for t in after))
        self.assertTrue(any(self.cand(t, "SYN-REVERSAL") == "short" for t in after))

    def test_high_volatility_only_with_all_rules(self):
        for t in self.points:
            r = self.by(t, "SYN-HIGH-VOLATILITY")
            if r.get("candidate"):
                self.assertGreaterEqual(r["indicators"]["relative_volume"]["value"], 1.5)

    def test_circuit_limits_exclude_at_the_band(self):
        for sym in ("SYN-UPPER-CIRCUIT", "SYN-LOWER-CIRCUIT"):
            r = self.by(at("15:25"), sym)
            self.assertIn("trading_eligibility", r["exclusion_stages"], sym)
            self.assertTrue(any("circuit" in x for x in r["reasons"]), sym)
            pinned = [t for t in self.points if t >= at("12:00")]
            self.assertFalse(any(self.cand(t, sym) for t in pinned), sym)

    def test_missing_stale_and_invalid_data(self):
        for t in self.points:
            if t >= at("11:05"):
                r = self.by(t, "SYN-STALE")
                self.assertIn("data_quality", r["exclusion_stages"], t)
                self.assertNotIn("classification", r, t)
            if t >= at("11:50"):
                r = self.by(t, "SYN-INVALID-OHLC")
                self.assertEqual(r["data_quality"]["status"], "invalid_ohlc", t)
                self.assertFalse(r.get("candidate"))
        missing = [t for t in self.points
                   if self.by(t, "SYN-MISSING-BARS")["data_quality"]["status"] == "missing_provider_data"]
        self.assertTrue(missing)
        self.assertTrue(all(self.by(t, "SYN-MISSING-BARS").get("candidate") is None for t in missing))

    def test_synthetic_labelled_everywhere(self):
        self.assertTrue(all(r["data_label"] == SC.SYNTHETIC_LABEL for r in self.reports.values()))
        self.assertEqual(self.summary["data_label"], SC.SYNTHETIC_LABEL)
        for f in (self.tmp / "run").glob("[0-9]*.json"):
            self.assertEqual(json.loads(f.read_text())["compact"]["data_label"], SC.SYNTHETIC_LABEL)
        keys = {r["instrument_key"] for r in self.reports[at("12:00")]["stocks"]}
        self.assertTrue(all(k.startswith("SYNTH|") for k in keys))


# ---------------------------------------------------------------- lookahead

class FutureMutationTests(Dataset):
    POINTS = ("09:20", "09:45", "10:30", "12:35", "14:00", "15:25", "15:30")

    def test_future_bars_never_change_any_output(self):
        members = members_of(self.rp)
        for hhmm in self.POINTS:
            t = at(hhmm)

            def mutate(key, interval, d, bars, t=t):
                if d != END:
                    return bars
                if interval is None:                                   # today's daily bar: not final
                    b = bars[0]
                    return [DailyBar(d, b.open * 5, b.high * 9, b.low, b.close * 7, b.volume * 50, 0.0, True)]
                return garbage_intraday(d, bars, keep_until=t)

            mutated = copy_dataset(self.root, self.tmp / f"mut{hhmm.replace(':', '')}", mutate,
                                   lambda key, interval: future_session(interval))
            a = SC.run_scan(members, self.rp.cache, self.rp, t, CAL, CFG)
            b = SC.run_scan(members, mutated.cache, mutated, t, CAL, CFG)
            self.assertEqual(dump(a), dump(b), hhmm)

    def test_mutation_is_visible_once_it_is_in_the_past(self):
        # sanity check of the test itself: the same mutation changes results after it happens
        def mutate(key, interval, d, bars):
            return garbage_intraday(d, bars, keep_until=at("10:30")) if d == END and interval else bars
        mutated = copy_dataset(self.root, self.tmp / "visible", mutate)
        m = members_of(self.rp, {"SYN-NORMAL"})
        a = SC.run_scan(m, self.rp.cache, self.rp, at("11:00"), CAL, CFG)
        b = SC.run_scan(m, mutated.cache, mutated, at("11:00"), CAL, CFG)
        self.assertNotEqual(dump(a), dump(b))


# ---------------------------------------------------------------- failures

class Failing(ReplayProvider):
    def __init__(self, base, quotes_fail=False, drop_quotes=(), candle_fail=()):
        super().__init__(base.cache, base.manifest)
        self.quotes_fail, self.drop, self.candle_fail = quotes_fail, set(drop_quotes), set(candle_fail)

    def quotes(self, keys, now):
        if self.quotes_fail:
            raise ProviderError("HTTP 503 service unavailable")
        return {k: v for k, v in super().quotes(keys, now).items() if k not in self.drop}

    def intraday_candles(self, key, interval, now):
        if key in self.candle_fail:
            raise ProviderError("network timeout")
        return super().intraday_candles(key, interval, now)


class OperationalFailureTests(Dataset):
    FOUR = {"SYN-NORMAL", "SYN-TREND-UP", "SYN-TREND-DOWN", "SYN-REVERSAL"}

    def scan(self, provider, t="12:00", only=FOUR, cal=CAL):
        return SC.run_scan(members_of(self.rp, only), provider.cache, provider, at(t), cal, CFG)

    def test_api_unavailable_is_an_invalid_scan(self):
        with self.assertRaisesRegex(SC.ScanError, "snapshot unavailable"):
            self.scan(Failing(self.rp, quotes_fail=True))
        summ = SR.run_session(members_of(self.rp, self.FOUR), Failing(self.rp, quotes_fail=True), END, CAL,
                              CFG, self.tmp / "down")
        self.assertEqual(summ["statuses"], {"invalid": 76})
        self.assertEqual(summ["entries_allowed_points"], 0)

    def test_candle_api_failure_isolated_per_stock(self):
        key = S.key_for("trend_up")
        rep = self.scan(Failing(self.rp, candle_fail={key}))
        r = next(x for x in rep["stocks"] if x["instrument_key"] == key)
        self.assertEqual(r["data_quality"]["status"], SC.SOURCE_ERROR)
        self.assertIn("network timeout", r["reasons"][-1])
        self.assertNotIn("SYN-TREND-UP", [c["symbol"] for c in rep["long_candidates"]])
        self.assertEqual((rep["status"], rep["entries_allowed"]), ("degraded", False))   # 1 of 4

    def test_missing_quote_responses(self):
        key = S.key_for("trend_down")
        rep = self.scan(Failing(self.rp, drop_quotes={key}))
        r = next(x for x in rep["stocks"] if x["instrument_key"] == key)
        self.assertEqual(r["price"]["status"], "no_quote")
        self.assertIn("ranking", r["exclusion_stages"])
        self.assertEqual(r["data_quality"]["status"], "stale_quote")
        self.assertIsNone(r.get("candidate"))
        self.assertFalse(rep["entries_allowed"])

    def test_incomplete_download(self):
        key = S.key_for("trend_up")
        gone = date(2026, 11, 20)

        def drop(k, interval, d, bars):
            return None if (k == key and d == gone) else bars
        part = copy_dataset(self.root, self.tmp / "partial", drop)
        rep = self.scan(part)
        r = next(x for x in rep["stocks"] if x["instrument_key"] == key)
        self.assertEqual(r["data_quality"]["status"], "insufficient_history")
        self.assertIn("2026-11-20", " ".join(r["reasons"]))
        self.assertIsNone(r.get("candidate"))

    def test_corrupted_cache_isolated_and_fails_closed(self):
        dst = self.tmp / "corrupt"
        shutil.copytree(self.root, dst)
        path = HistoryCache(dst, "synthetic").path(S.key_for("trend_down"), 5)
        raw = path.read_bytes()
        path.write_bytes(raw[: len(raw) // 2])                            # truncated file
        bad = ReplayProvider.open(dst)
        rep = self.scan(bad)
        r = next(x for x in rep["stocks"] if x["symbol"] == "SYN-TREND-DOWN")
        self.assertEqual(r["data_quality"]["status"], SC.SOURCE_ERROR)
        self.assertIn("CacheCorruptError", r["reasons"][-1])
        self.assertFalse(rep["entries_allowed"])
        self.assertEqual([c["symbol"] for c in rep["long_candidates"]], ["SYN-REVERSAL", "SYN-TREND-UP"])
        dpath = HistoryCache(dst, "synthetic").path(S.key_for("normal"), None)
        dpath.write_text("{not json")                                     # corrupt daily file
        rep = self.scan(ReplayProvider.open(dst))
        r = next(x for x in rep["stocks"] if x["symbol"] == "SYN-NORMAL")
        self.assertEqual(r["data_quality"]["status"], SC.SOURCE_ERROR)
        self.assertIn("ranking", r["exclusion_stages"])

    def test_calendar_uncertainty_blocks_entries(self):
        unverified = Calendar(holidays={}, known_years=frozenset())
        rep = self.scan(self.rp, cal=unverified)
        self.assertEqual(rep["day_status"], "calendar_unverified")
        self.assertFalse(rep["entries_allowed"])
        self.assertIn("calendar_unverified", rep["problems"][0])
        self.assertTrue(all(r["data_quality"]["status"] != "ok" for r in rep["stocks"]))

    def test_resume_after_interruption_matches_uninterrupted(self):
        m = members_of(self.rp, {"SYN-TREND-UP", "SYN-REVERSAL", "SYN-STALE"})
        clean = SR.run_session(m, self.rp, END, CAL, CFG, self.tmp / "clean")
        run_dir = self.tmp / "crash"
        with self.assertRaises(SR.SimulatedInterruption):
            SR.run_session(m, self.rp, END, CAL, CFG, run_dir, stop_after=30)
        self.assertEqual(len(list(run_dir.glob("[0-9]*.json"))), 30)
        (run_dir / "1200.json.tmp").write_text("half a write")                  # killed mid-write
        (run_dir / "0930.json").write_text('{"truncated": ')                    # damaged point file
        resumed = SR.run_session(m, self.rp, END, CAL, CFG, run_dir)
        self.assertEqual(resumed["session_sha256"], clean["session_sha256"])
        self.assertEqual(resumed["resumed_points"], 29)
        self.assertEqual(resumed["recomputed_invalid_files"], ["09:30"])
        self.assertFalse(list(run_dir.glob("*.tmp")))
        again = SR.run_session(m, self.rp, END, CAL, CFG, run_dir)              # fully resumed
        self.assertEqual((again["resumed_points"], again["session_sha256"]), (76, clean["session_sha256"]))
        fresh = SR.run_session(m, self.rp, END, CAL, CFG, run_dir, fresh=True)  # repeated run
        self.assertEqual((fresh["resumed_points"], fresh["session_sha256"]), (0, clean["session_sha256"]))

    def test_run_folder_of_another_run_is_refused(self):
        run_dir = self.tmp / "mixed"
        SR.run_session(members_of(self.rp, {"SYN-NORMAL"}), self.rp, END, CAL, CFG, run_dir, stop_after=None)
        with self.assertRaises(SR.SessionReplayError):
            SR.run_session(members_of(self.rp, {"SYN-TREND-UP"}), self.rp, END, CAL, CFG, run_dir)


# ---------------------------------------------------------------- separate processes

class ProcessTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "config", self.root / "config")
        doc = {"years": {"2026": {"status": "provider", "holidays": {"2026-11-24": "x", "2026-11-10": "y"}}}}
        (self.root / "config" / "nse_holidays.json").write_text(json.dumps(doc))
        run("synthetic", "generate", "--name", "p", "--seed", "7", "--end", "2026-11-27",
            "--scenarios", "trend_up,sideways,reversal", root=self.root)
        self.ds = str(self.root / "data" / "synthetic" / "p")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_killed_process_resumes_to_identical_result(self):
        import os
        env = dict(os.environ, NSE_TRADER_ROOT=str(self.root))
        proc = subprocess.Popen([sys.executable, "-m", "nse_trader", "replay-session", "--replay", self.ds],
                                cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        replays = self.root / "runtime" / "replays"
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            done = list(replays.glob("*/[0-9]*.json")) if replays.exists() else []
            if len(done) >= 10 or proc.poll() is not None:
                break
            time.sleep(0.05)
        proc.kill()
        proc.wait()
        partial = len(list(replays.glob("*/[0-9]*.json")))
        code, out = run("replay-session", "--replay", self.ds, root=self.root)
        self.assertEqual(code, 0, out)
        d = out["data"]
        self.assertEqual(d["points"], 76)
        self.assertGreaterEqual(d["resumed_points"], min(partial, 76) - 1)    # at most one lost mid-write
        code, fresh = run("replay-session", "--replay", self.ds, "--fresh", root=self.root)
        self.assertEqual(fresh["data"]["session_sha256"], d["session_sha256"])
        self.assertEqual(fresh["data"]["resumed_points"], 0)
        self.assertIn("SYNTHETIC DATA: not NSE market data", out["warnings"])
        self.assertEqual(d["data_label"], SC.SYNTHETIC_LABEL)
        rp = ReplayProvider.open(Path(self.ds))
        cal = Calendar.load(self.root / "config" / "nse_holidays.json")
        inproc = SR.run_session(members_of(rp), rp, END, cal, CFG, self.root / "inproc")
        self.assertEqual(inproc["session_sha256"], d["session_sha256"])        # same across processes

    def test_duplicate_scan_execution_is_idempotent(self):
        args = ("scan", "--replay", self.ds, "--now", "2026-11-27 12:00")
        c1, o1 = run(*args, root=self.root)
        c2, o2 = run(*args, root=self.root)
        self.assertEqual((c1, o1["data"]["audit_status"]), (0, "new"))
        self.assertEqual((c2, o2["data"]["audit_status"]), (0, "identical_existing"))
        self.assertEqual(o1["data"]["audit_file"], o2["data"]["audit_file"])
        self.assertTrue(any("duplicate scan" in w for w in o2["warnings"]))
        self.assertEqual(len(list((self.root / "runtime" / "scans").rglob("*.json"))), 1)
        stages = o1["data"]["timings_seconds"]
        for k in ("stage1_quotes", "stage1_daily_and_ranking", "stage2_quality_eligibility",
                  "stage2_indicators", "stage2_classification", "report", "total"):
            self.assertIn(k, stages)

    def test_degraded_and_invalid_scans_exit_non_zero(self):
        code, out = run("scan", "--replay", self.ds, "--now", "2026-11-27 15:45", root=self.root)
        self.assertEqual((code, out["data"]["entries_allowed"]), (1, False))         # after the close
        code, out = run("scan", "--replay", self.ds, "--now", "2026-11-27 09:15", root=self.root)
        self.assertEqual((code, out["data"]["entries_allowed"]), (1, False))         # no data yet
        code, out = run("scan", "--now", "2026-11-27 12:00", root=self.root)
        self.assertEqual(code, 2)                                                    # live: refused
        code, out = run("replay-session", "--replay", str(self.root / "nope"), root=self.root)
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
