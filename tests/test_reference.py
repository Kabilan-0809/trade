"""Reference-data store, point-in-time resolution of series and circuit limits
(fixed / dynamic F&O / unknown) and replay integration. SYNTHETIC fixtures only."""

import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from nse_trader import synthetic as S
from nse_trader.clock import IST, parse_ist
from nse_trader.config import Paths, load_scanner_settings
from nse_trader.marketdata.models import Candle
from nse_trader.marketdata.replay import ReplayProvider
from nse_trader.reference import limits as L
from nse_trader.reference import permissions as PM
from nse_trader.reference import store as ST
from nse_trader.scanner import eligibility as E
from nse_trader.scanner import scan as SC

from tests import reference_fixtures as F
from tests.test_cli import ROOT, run
from tests.test_window import CAL

CFG, _ = load_scanner_settings(Paths(ROOT))
D = date(2026, 11, 27)
T1030 = parse_ist("2026-11-27 10:30")
ISIN = F.make_isin(1)


def bar(hh, mm, lo, hi, d=D):
    start = datetime(d.year, d.month, d.day, hh, mm, tzinfo=IST)
    return Candle(start, (lo + hi) / 2, hi, lo, (lo + hi) / 2, 1000, 0.0, 5, True)


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def store(self, sessions, name="r", **kw):
        return ST.ReferenceStore.open(F.build(self.tmp / name, sessions, **kw))

    def resolve(self, rec, now=T1030, bars=(), d=None):
        d = d or now.date()
        st = self.store([F.session(d, [rec])], name=f"r{len(list(self.tmp.iterdir()))}")
        return L.resolve(st, {"isin": rec["isin"]}, now, list(bars))


class StoreValidationTests(Tmp):
    def test_manifest_rules(self):
        bad = [F.manifest(permission_id="x"),                                    # synthetic with permission
               F.manifest(kind="licensed", permission_id=None),
               F.manifest(kind="licensed", retrieval_method="synthetic_fixture"),
               dict(F.manifest(), extra=1), F.manifest(format=2),
               F.manifest(recorded_at="2026-12-01T10:00:00Z")]
        for i, m in enumerate(bad):
            with self.assertRaises(ST.ReferenceError, msg=i):
                ST.validate_manifest(m)
        with self.assertRaises(ST.ReferenceError):
            ST.ReferenceStore.open(self.tmp)                                     # no manifest

    def test_files_are_immutable_and_writes_atomic(self):
        root = F.build(self.tmp / "r", [F.session(D, [F.record(ISIN)])])
        with self.assertRaises(ST.ReferenceError):
            ST.write_session(root, F.session(D, [F.record(ISIN)]))
        with self.assertRaises(ST.ReferenceError):
            ST.write_manifest(root, F.manifest())
        (root / "sessions" / "2026-11-30.v1.json.tmp").write_text("{partial")   # interrupted write
        st = ST.ReferenceStore.open(root)
        self.assertEqual(st.session(date(2026, 11, 30)).status, "unavailable")
        self.assertEqual(st.session(D).status, "available")

    def test_invalid_records_refused_on_write(self):
        with self.assertRaises(ST.ReferenceError):
            F.build(self.tmp / "r", [F.session(D, [F.record("NOTANISIN")])])

    def test_session_level_problems_make_the_session_unavailable(self):
        root = F.build(self.tmp / "r", [])
        folder = root / "sessions"
        folder.mkdir()

        def put(d, doc, v=1):
            doc = dict(doc, records_sha256=ST.canonical_sha(doc["records"]))
            (folder / f"{d.isoformat()}.v{v}.json").write_text(json.dumps(doc))
        days = [D - timedelta(days=i) for i in range(1, 8)]
        put(days[0], F.session(days[0], [F.record(ISIN)], file_date=days[0].isoformat()))
        put(days[1], F.session(days[1], [F.record(ISIN)], published_at=f"{days[1]}T09:20:00+05:30"))
        put(days[2], F.session(days[2], [F.record(ISIN)], expected_count=5))
        doc = F.session(days[3], [F.record(ISIN)])
        (folder / f"{days[3]}.v1.json").write_text(json.dumps(dict(doc, records_sha256="0" * 64)))
        (folder / f"{days[4]}.v1.json").write_text("{corrupt")
        put(days[5], F.session(days[5], [F.record(ISIN)], version=2, supersedes="a" * 64), v=2)
        put(days[6], F.session(days[6], [F.record(ISIN)], kind="licensed"))   # sha given in synthetic: ok
        st = ST.ReferenceStore.open(root)
        expect = {0: "file_date", 1: "before the session opened", 2: "expected_count",
                  3: "records_sha256", 4: "", 5: "not contiguous"}
        for i, text in expect.items():
            v = st.session(days[i])
            self.assertEqual(v.status, "unavailable", i)
            self.assertIn(text, v.detail, i)
        self.assertEqual(st.session(days[6]).status, "available")
        lic = F.session(D, [F.record(ISIN)], kind="synthetic")
        with self.assertRaisesRegex(ValueError, "source_sha256"):
            ST.validate_session(dict(lic, records_sha256=ST.canonical_sha(lic["records"])), D, 1,
                                "licensed")

    def test_bad_and_duplicate_records_only_affect_those_securities(self):
        other = F.make_isin(2)
        recs = [F.record(ISIN), F.record(ISIN), F.record(other),
                F.record(F.make_isin(3), regime="fixed", dynamic_start_lower=1.0)]
        doc = F.session(D, recs)
        good, bad = ST.validate_session(dict(doc, records_sha256=ST.canonical_sha(recs)), D, 1, "synthetic")
        self.assertEqual(list(good), [other])
        self.assertIn("duplicate", bad[ISIN])
        self.assertIn("dynamic-range fields", bad[F.make_isin(3)])

    def test_record_rules(self):
        bad = {"one-sided band": F.record(ISIN, fixed_upper=None),
               "inverted band": F.record(ISIN, fixed_lower=130.0),
               "dynamic with fixed fields": F.record(ISIN, "X", "dynamic_fo", fixed_band_pct=10.0),
               "unknown with fields": F.record(ISIN, "X", "unknown", fixed_lower=1.0),
               "flex off-day": F.record(ISIN, "X", "dynamic_fo", flex_coverage="complete", flex_events=[
                   {"effective_at": "2026-11-26T10:00:00+05:30", "lower": 85.0, "upper": 115.0,
                    "source_ref": "x"}]),
               "flex out of order": F.record(ISIN, "X", "dynamic_fo", flex_coverage="complete", flex_events=[
                   {"effective_at": "2026-11-27T11:00:00+05:30", "lower": 85.0, "upper": 115.0, "source_ref": "x"},
                   {"effective_at": "2026-11-27T10:00:00+05:30", "lower": 80.0, "upper": 120.0, "source_ref": "x"}]),
               "bool tick": F.record(ISIN, tick_size=True),
               "bad regime": F.record(ISIN, band_regime="circuit")}
        for name, r in bad.items():
            with self.assertRaises(ValueError, msg=name):
                ST.validate_record(r, D)


class PointInTimeTests(Tmp):
    def test_corrections(self):
        a, b = F.record(ISIN), F.record(F.make_isin(2))
        v1 = F.session(D, [a, b])
        sha1 = ST.canonical_sha(v1["records"])
        pre = F.session(D, [dict(a, fixed_lower=81.0), b], version=2, supersedes=sha1,
                        published_at="2026-11-27T08:00:00+05:30")
        st = self.store([v1, pre])
        self.assertEqual(st.session(D).records[ISIN]["fixed_lower"], 81.0)   # before open: used
        sha2 = ST.canonical_sha(pre["records"])
        post = F.session(D, [dict(a, fixed_lower=82.0), b], version=3, supersedes=sha2,
                         published_at="2026-11-27T10:00:00+05:30")
        st = self.store([v1, pre, post], name="r2")
        v = st.session(D)
        self.assertEqual((v.records[ISIN]["fixed_lower"], v.corrected), (81.0, {ISIN}))
        res = L.resolve(st, {"isin": ISIN}, T1030, [])
        self.assertEqual((res["record_status"], res["series"], res["circuit"]["reason"]),
                         ("corrected_after_open", None, L.R_CORRECTED))
        self.assertEqual(L.resolve(st, {"isin": F.make_isin(2)}, T1030, [])["circuit"]["basis"],
                         L.FIXED_PUBLISHED)
        broken = F.session(D, [a, b], version=2, supersedes="b" * 64)
        self.assertEqual(self.store([v1, broken], name="r3").session(D).status, "unavailable")

    def test_missing_session_record_or_isin_is_unknown(self):
        st = self.store([F.session(D, [F.record(ISIN)])])
        for member, now, status in [({"isin": F.make_isin(9)}, T1030, "no_record"),
                                    ({"symbol": "X"}, T1030, "no_isin"),
                                    ({"isin": ISIN}, parse_ist("2026-11-30 10:30"), "session_unavailable")]:
            res = L.resolve(st, member, now, [])
            self.assertEqual((res["record_status"], res["series"], res["circuit"]["lower"],
                              res["circuit"]["reason"]), (status, None, None, L.R_NO_REFERENCE))


class LimitTests(Tmp):
    def test_fixed_published(self):
        res = self.resolve(F.record(ISIN))
        self.assertEqual((res["circuit"]["basis"], res["circuit"]["lower"], res["circuit"]["upper"]),
                         (L.FIXED_PUBLISHED, 80.0, 120.0))
        self.assertEqual(res["series"], "EQ")

    def test_fixed_without_absolute_limits_is_not_derived(self):
        res = self.resolve(F.record(ISIN, fixed_lower=None, fixed_upper=None, published_prev_close=100.0))
        self.assertEqual((res["circuit"]["basis"], res["circuit"]["lower"], res["circuit"]["reason"]),
                         (L.FIXED_PCT_ONLY, None, L.R_ABSOLUTE))

    def test_before_2024_07_08_absolute_limits_stay_unknown(self):
        old = parse_ist("2024-07-05 10:30")
        for rec in (F.record(ISIN), F.record(ISIN, "X", "dynamic_fo", flex_coverage="complete")):
            res = self.resolve(rec, now=old)
            self.assertEqual((res["circuit"]["lower"], res["circuit"]["reason"]), (None, L.R_PRE))
        on = self.resolve(F.record(ISIN), now=parse_ist("2024-07-08 10:30"))
        self.assertEqual(on["circuit"]["basis"], L.FIXED_PUBLISHED)

    def test_dynamic_without_complete_widening_record_is_unknown(self):
        ev = [{"effective_at": "2026-11-27T10:00:00+05:30", "lower": 85.0, "upper": 115.0, "source_ref": "x"}]
        res = self.resolve(F.record(ISIN, "X", "dynamic_fo", flex_events=ev))       # coverage none
        c = res["circuit"]
        self.assertEqual((c["basis"], c["lower"], c["upper"], c["reason"]),
                         (L.DYNAMIC_START_ONLY, None, None, L.R_DYNAMIC))
        info = res["informational"]["dynamic_starting_range"]
        self.assertEqual((info["lower"], info["upper"]), (90.0, 110.0))
        self.assertIn("not the circuit limit", info["note"])

    def test_dynamic_with_complete_record_is_point_in_time(self):
        ev = [{"effective_at": "2026-11-27T11:00:00+05:30", "lower": 85.0, "upper": 115.0, "source_ref": "x"}]
        rec = F.record(ISIN, "X", "dynamic_fo", flex_coverage="complete", flex_events=ev)
        before = self.resolve(rec, now=T1030)["circuit"]
        after = self.resolve(rec, now=parse_ist("2026-11-27 11:30"))["circuit"]
        self.assertEqual((before["basis"], before["lower"], before["upper"]), (L.DYNAMIC_COMPLETE, 90.0, 110.0))
        self.assertEqual((after["lower"], after["upper"]), (85.0, 115.0))
        # a bar above the starting range before the widening contradicts the record
        bad = self.resolve(rec, now=T1030, bars=[bar(10, 0, 100.0, 112.0)])["circuit"]
        self.assertEqual((bad["lower"], bad["reason"]), (None, L.R_BARS))
        miss = self.resolve(F.record(ISIN, "X", "dynamic_fo", flex_coverage="complete",
                                     dynamic_start_lower=None, dynamic_start_upper=None))
        self.assertEqual(miss["circuit"]["reason"], L.R_START_MISSING)

    def test_unknown_regime_and_bars_outside_fixed_band(self):
        self.assertEqual(self.resolve(F.record(ISIN, "X", "unknown"))["circuit"]["reason"], L.R_REGIME)
        res = self.resolve(F.record(ISIN), bars=[bar(9, 15, 100.0, 121.0)])
        self.assertEqual((res["circuit"]["lower"], res["circuit"]["reason"]), (None, L.R_BARS))


class EligibilityTests(Tmp):
    def elig(self, ref, price=100.0, series="EQ"):
        from nse_trader.marketdata.models import Quote
        q = Quote("K", "X", price, T1030, 1, {}, None, 1.0, 1000.0, T1030)
        res = E.assess({"symbol": "X", "series": series, "instrument_key": "K"}, [], {"expected": []},
                       q, {"expected": 0}, T1030, CFG["eligibility"], ref)
        return {c["check"]: c for c in res["checks"]}

    def test_reference_replaces_quote_band_and_member_series(self):
        ok = self.elig(self.resolve(F.record(ISIN, series="BE")))
        self.assertEqual((ok["circuit"]["status"], ok["circuit"]["basis"]), ("pass", L.FIXED_PUBLISHED))
        self.assertEqual((ok["series"]["status"], ok["series"]["value"]), ("fail", "BE"))
        near = self.elig(self.resolve(F.record(ISIN)), price=119.9)               # same proximity rule
        self.assertIn("near upper", near["circuit"]["detail"])
        unk = self.elig(self.resolve(F.record(ISIN, "X", "dynamic_fo")))
        self.assertEqual((unk["circuit"]["status"], unk["circuit"]["reason"]), ("fail", L.R_DYNAMIC))
        none = self.elig(self.resolve(F.record(ISIN, series=None)))
        self.assertEqual(none["series"]["status"], "unknown")

    def test_without_reference_nothing_changes(self):
        c = self.elig(None)
        self.assertEqual((c["circuit"]["status"], c["circuit"]["threshold"]), ("pass", [1.0, 1000.0]))
        self.assertNotIn("basis", c["circuit"])


class ReplayIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        S.generate(cls.tmp / "ds", "ds", 7, D, CAL, scenarios=("trend_up", "trend_down", "sideways"))
        cls.man = json.loads((cls.tmp / "ds" / "manifest.json").read_text())
        cls.members = [{"symbol": i["symbol"], "series": i["series"], "instrument_key": i["instrument_key"],
                        "isin": F.make_isin(n + 1)} for n, i in enumerate(cls.man["instruments"])]
        band = {i["symbol"]: i["circuit"][D.isoformat()] for i in cls.man["instruments"]}
        m0, m1, _ = cls.members
        recs = [F.record(m0["isin"], m0["symbol"], fixed_lower=band[m0["symbol"]]["lower"],
                         fixed_upper=band[m0["symbol"]]["upper"]),
                F.record(m1["isin"], m1["symbol"], "dynamic_fo",
                         dynamic_start_lower=band[m1["symbol"]]["lower"],
                         dynamic_start_upper=band[m1["symbol"]]["upper"])]
        F.build(cls.tmp / "ref", [F.session(D, recs, completeness="partial", expected_count=3)])
        cls.noon = parse_ist("2026-11-27 12:00")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def scan(self, with_ref):
        rp = ReplayProvider.open(self.tmp / "ds")
        if with_ref:
            rp.reference = ST.open_for_replay(self.tmp / "ref", "synthetic", PM.Registry({}, [], None, False),
                                              self.noon)
        return SC.run_scan(self.members, rp.cache, rp, self.noon, CAL, CFG)

    def test_fixed_matches_band_dynamic_and_missing_fail_closed(self):
        base, ref = self.scan(False), self.scan(True)
        self.assertNotIn("reference_dataset", base)
        self.assertEqual(ref["reference_dataset"]["dataset_id"], "ref-synth")
        circ = lambda rep, sym: next(c for c in next(s for s in rep["stocks"] if s["symbol"] == sym)
                                     ["trading_eligibility"]["checks"] if c["check"] == "circuit")
        fixed, dyn, missing = (m["symbol"] for m in self.members)
        self.assertEqual(circ(ref, fixed)["status"], circ(base, fixed)["status"])  # same published band
        self.assertEqual(circ(ref, fixed)["basis"], L.FIXED_PUBLISHED)
        self.assertEqual((circ(ref, dyn)["status"], circ(ref, dyn)["reason"]), ("fail", L.R_DYNAMIC))
        self.assertEqual((circ(ref, missing)["status"], circ(ref, missing)["reason"]),
                         ("fail", L.R_NO_REFERENCE))
        rec = next(s for s in ref["stocks"] if s["symbol"] == dyn)
        self.assertIn("dynamic_starting_range", rec["reference"]["informational"])
        for sym in (dyn, missing):
            self.assertNotIn(sym, [c["symbol"] for c in ref["long_candidates"] + ref["short_candidates"]])

    def test_kind_mixing_and_licence_gate(self):
        empty = PM.Registry({}, [], None, False)
        with self.assertRaisesRegex(ST.ReferenceError, "cannot be used"):
            ST.open_for_replay(self.tmp / "ref", "real", empty, self.noon)
        lic = self.tmp / "lic"
        if not lic.exists():
            F.build(lic, [F.session(D, [F.record(F.make_isin(1))], kind="licensed")],
                    kind="licensed", dataset_id="ref-licensed")
        with self.assertRaisesRegex(ST.ReferenceError, "cannot be used"):
            ST.open_for_replay(lic, "synthetic", empty, self.noon)
        with self.assertRaisesRegex(ST.ReferenceError, "not in the registry"):
            ST.open_for_replay(lic, "real", empty, self.noon)
        now = parse_ist("2026-12-03 10:00")
        ok = PM.Registry.from_records([F.permission()], Path("."))
        st = ST.open_for_replay(lic, "real", ok, now)
        self.assertEqual(st.session(D).status, "available")
        narrow = PM.Registry.from_records([F.permission(coverage_to="2026-11-26")], Path("."))
        st = ST.open_for_replay(lic, "real", narrow, now)
        self.assertIn("not permitted", st.session(D).detail)
        nobt = PM.Registry.from_records([F.permission(uses={
            "automated_retrieval": False, "local_storage": True, "personal_backtesting": False,
            "redistribution": False})], Path("."))
        with self.assertRaisesRegex(ST.ReferenceError, "personal_backtesting"):
            ST.open_for_replay(lic, "real", nobt, now)

    def test_cli_scan_and_check(self):
        root = self.tmp / "cliroot"
        if not root.exists():
            shutil.copytree(ROOT / "config", root / "config")
            (root / "config" / "data_permissions.json").unlink(missing_ok=True)
            shutil.copytree(self.tmp / "ds", root / "ds")
            man = json.loads((root / "ds" / "manifest.json").read_text())
            for i, m in zip(man["instruments"], self.members):
                i["isin"] = m["isin"]                        # fixture: give synthetic members ISINs
            (root / "ds" / "manifest.json").write_text(json.dumps(man))
        code, out = run("scan", "--replay", str(root / "ds"), "--reference", str(self.tmp / "ref"),
                        "--now", "2026-11-27 12:00", "--full", root=root)
        self.assertIn(code, (0, 1), out)
        self.assertIn("SYNTHETIC REFERENCE DATA: series and price bands are not NSE data", out["warnings"])
        self.assertEqual(out["data"]["dataset"]["reference"]["dataset_id"], "ref-synth")
        reasons = {s["symbol"]: c.get("reason") for s in out["data"]["stocks"]
                   for c in s["trading_eligibility"]["checks"] if c["check"] == "circuit"}
        self.assertEqual(sorted(reasons.values(), key=str), sorted([None, L.R_DYNAMIC, L.R_NO_REFERENCE], key=str))
        code, out = run("quality", "--now", "2026-11-27 12:00", "--symbols", "X",
                        "--reference", str(self.tmp / "ref"), root=root)
        self.assertEqual(code, 2)
        self.assertIn("needs --replay", out["errors"][0])
        code, out = run("reference", "check", "--dataset", str(self.tmp / "ref"), root=root)
        self.assertEqual((code, out["data"]["sessions"][D.isoformat()]["status"]), (0, "available"))
        code, out = run("scan", "--replay", str(root / "ds"), "--reference", str(self.tmp / "nowhere"),
                        "--now", "2026-11-27 12:00", root=root)
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
