"""Cash-equity readiness audit: statuses, fail-closed overall decision, probes. Offline."""

import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from nse_trader import readiness
from nse_trader.clock import IST, Calendar
from nse_trader.config import Paths, load_scanner_settings

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 3, 16, 0, tzinfo=IST)
FIELDS = {"id", "area", "name", "status", "status_label", "critical", "critical_for", "implementation",
          "data_source", "source_status", "data_timeliness", "tested_with_real_data", "fails_closed",
          "remaining", "evidence", "verified_facts", "assumptions"}


def member(symbol, isin, series="EQ"):
    return {"name": symbol, "industry": "x", "symbol": symbol, "series": series, "isin": isin,
            "instrument_key": f"NSE_EQ|{isin}"}


class TempRoot:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "config", self.root / "config")
        self.paths = Paths(self.root)

    def universe(self, members, fetched_at="2026-12-03T00:30:00+05:30"):
        d = self.root / "data" / "universe"
        d.mkdir(parents=True, exist_ok=True)
        (d / "nifty500.json").write_text(json.dumps({"index": "NIFTY500", "fetched_at": fetched_at, "sha256": "0",
                                                     "count": len(members), "members": members}), encoding="utf-8")

    def master(self, rows):
        d = self.root / "data" / "instruments"
        d.mkdir(parents=True, exist_ok=True)
        (d / "NSE.json.gz").write_bytes(gzip.compress(json.dumps(rows).encode()))

    def audit(self):
        cfg, _ = load_scanner_settings(self.paths)
        return readiness.audit(self.paths, cfg, NOW)

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)


def by_id(result):
    return {c["id"]: c for c in result["controls"]}


class DecisionRuleTests(unittest.TestCase):
    def ctl(self, status, critical_for=(readiness.LIVE,)):
        return {"id": status, "status": status, "critical_for": list(critical_for)}

    def test_any_unresolved_critical_control_means_not_ready(self):
        for bad in (readiness.UNVERIFIED, readiness.MISSING, readiness.BLOCKED):
            d = readiness._decision([self.ctl(readiness.VERIFIED), self.ctl(bad)], readiness.LIVE)
            self.assertEqual(d["status"], "NOT READY", bad)
            self.assertEqual(d["unresolved_ids"], [bad])

    def test_ready_only_when_every_critical_control_is_resolved(self):
        d = readiness._decision([self.ctl(readiness.VERIFIED), self.ctl(readiness.NA)], readiness.LIVE)
        self.assertEqual(d["status"], "READY")

    def test_non_critical_and_other_scope_controls_do_not_count(self):
        ctls = [self.ctl(readiness.VERIFIED), self.ctl(readiness.MISSING, critical_for=()),
                self.ctl(readiness.MISSING, critical_for=(readiness.BACKTEST,))]
        self.assertEqual(readiness._decision(ctls, readiness.LIVE)["status"], "READY")
        self.assertEqual(readiness._decision(ctls, readiness.BACKTEST)["status"], "NOT READY")

    def test_exactly_the_five_status_labels(self):
        self.assertEqual(set(readiness.LABELS.values()),
                         {"IMPLEMENTED AND VERIFIED", "IMPLEMENTED BUT UNVERIFIED", "MISSING",
                          "BLOCKED BY PERMISSION", "NOT APPLICABLE"})


class RepositoryAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        paths = Paths(ROOT)
        cfg, _ = load_scanner_settings(paths)
        cls.r = readiness.audit(paths, cfg, NOW)
        cls.c = by_id(cls.r)

    def test_every_control_is_complete_and_uses_a_known_status(self):
        ids = [c["id"] for c in self.r["controls"]]
        self.assertEqual(len(ids), len(set(ids)))
        for c in self.r["controls"]:
            self.assertEqual(set(c), FIELDS, c["id"])
            self.assertIn(c["status"], readiness.LABELS)
            self.assertEqual(c["status_label"], readiness.LABELS[c["status"]])
            self.assertIn(c["area"], readiness.AREAS)
            self.assertIn(c["fails_closed"]["value"], {"yes", "no", "partial", "n/a"})
            self.assertEqual(c["critical"], bool(c["critical_for"]))
            self.assertTrue(c["remaining"] and c["evidence"])

    def test_overall_is_not_ready(self):
        o = self.r["overall"]
        self.assertEqual(o["status"], "NOT READY")
        self.assertEqual(o["live_intraday"]["status"], "NOT READY")
        self.assertEqual(o["backtest"]["status"], "NOT READY")

    def test_the_audited_blockers_are_unresolved(self):
        for cid in ("pit_universe", "costs", "slippage", "execution_model", "risk_limits"):
            self.assertEqual(self.c[cid]["status"], readiness.MISSING, cid)
        for cid in ("series_point_in_time", "circuit_historical", "surveillance_asm_gsm", "corporate_actions",
                    "adjusted_prices"):
            self.assertEqual(self.c[cid]["status"], readiness.BLOCKED, cid)
        for cid in ("short_selling", "mis_availability", "series_current"):
            self.assertEqual(self.c[cid]["status"], readiness.UNVERIFIED, cid)
        self.assertEqual(self.c["circuit_live_dynamic"]["status"], readiness.UNVERIFIED)

    def test_fail_closed_answers(self):
        self.assertEqual(self.c["circuit_live_dynamic"]["fails_closed"]["value"], "no")
        for cid in ("surveillance_asm_gsm", "short_selling", "mis_availability", "corporate_actions", "series_current"):
            self.assertEqual(self.c[cid]["fails_closed"]["value"], "yes", cid)
        self.assertEqual(self.c["circuit_historical"]["fails_closed"]["value"], "yes")

    def test_the_audit_agrees_with_the_eligibility_code(self):
        rs = {r["control"]: r for r in self.r["probes"]["restriction_sources"]["controls"]}
        for name in ("mis", "surveillance", "short_selling", "corporate_actions"):
            for where in ("live", "real_replay"):
                self.assertEqual(rs[name][where]["state"], "UNKNOWN", (name, where))
                self.assertFalse(rs[name][where]["passes"], (name, where))
        self.assertTrue(all(not r["verified"] for r in self.r["probes"]["restriction_sources"]["surveillance_rules"]))
        sm = self.r["probes"]["series_master"]
        self.assertIn(sm["state"], ("VERIFIED", "UNVERIFIED", "UNKNOWN"))

    def test_historical_audit_separates_facts_from_assumptions(self):
        h = self.r["historical_data"]
        self.assertEqual(set(h), {"verified_on_disk", "documented_not_verified", "assumptions_and_unknowns", "answers"})
        self.assertFalse(h["answers"]["historical_constituents_available"])
        self.assertFalse(h["answers"]["daily_and_intraday_sufficient"])
        self.assertEqual(h["answers"]["corporate_actions_adjusted"], "unknown")


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.t = TempRoot()

    def tearDown(self):
        self.t.close()

    def test_empty_project_is_not_ready_and_says_why(self):
        r = self.t.audit()
        self.assertEqual(r["overall"]["status"], "NOT READY")
        self.assertFalse(r["probes"]["universe"]["present"])
        self.assertEqual(r["probes"]["coverage"]["members"], 0)
        self.assertEqual(by_id(r)["intraday_completeness"]["status"], readiness.MISSING)
        self.assertFalse(r["probes"]["instrument_master"]["present"])
        self.assertFalse(r["probes"]["permissions"]["present"])

    def test_coverage_counts_only_what_is_cached(self):
        self.t.universe([member("AAA", "INE000A01011"), member("BBB", "INE000B01012", "BE")])
        cov = self.t.audit()["probes"]["coverage"]
        self.assertEqual((cov["members"], cov["with_intraday"], cov["with_daily"], cov["without_any"]), (2, 0, 0, 2))
        self.assertEqual(cov["per_symbol"], [])
        self.assertEqual(self.t.audit()["probes"]["universe"]["series_counts"], {"EQ": 1, "BE": 1})

    def test_cached_member_is_reported_with_its_range(self):
        isin = "INE002A01018"
        for iv in ("5m", "1d"):
            src = ROOT / "data" / "history" / iv / f"NSE_EQ__{isin}.json"
            if not src.exists():
                self.skipTest("no cached RELIANCE file")
            dst = self.t.root / "data" / "history" / iv
            dst.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, dst / src.name)
        self.t.universe([member("RELIANCE", isin), member("OTHER", "INE000B01012")])
        cov = self.t.audit()["probes"]["coverage"]
        self.assertEqual((cov["with_intraday"], cov["with_daily"], cov["without_any"]), (1, 1, 1))
        row = cov["per_symbol"][0]
        self.assertEqual(row["symbol"], "RELIANCE")
        self.assertEqual(row["intraday"]["missing_sessions"], [])

    def test_missing_sessions_use_the_calendar(self):
        class FakeCache:
            def sessions(self, key, interval):
                return {"2026-11-30": {}, "2026-12-02": {}}
        cal = Calendar.load(ROOT / "config" / "nse_holidays.json")
        out = readiness._missing_sessions(FakeCache(), "k", 5, {"date_range": ["2026-11-27", "2026-12-02"]}, cal)
        self.assertEqual(out["missing_sessions"], ["2026-11-27", "2026-12-01"])   # weekend skipped
        out = readiness._missing_sessions(FakeCache(), "k", 5, {"date_range": ["2025-12-30", "2026-01-01"]}, cal)
        self.assertEqual(out["calendar_unverified_days"], 2)                     # 2025 has no calendar

    def test_instrument_master_restriction_fields_and_series_agreement(self):
        self.t.universe([member("AAA", "INE000A01011"), member("BBB", "INE000B01012"), member("CCC", "INE000C01013")])
        base = {"segment": "NSE_EQ", "short_name": "x", "tick_size": 5.0}
        self.t.master([dict(base, instrument_key="NSE_EQ|INE000A01011", instrument_type="EQ"),
                       dict(base, instrument_key="NSE_EQ|INE000B01012", instrument_type="BE", mis_allowed=True)])
        r = self.t.audit()
        im = r["probes"]["instrument_master"]
        self.assertEqual(im["restriction_fields_found"], ["mis_allowed"])          # short_name is not one
        self.assertEqual(im["series_vs_universe"], {"agree": 1, "disagree": 1, "not_in_master": 1})
        # a new field is reported, but it never upgrades the control by itself
        self.assertEqual(by_id(r)["mis_availability"]["status"], readiness.UNVERIFIED)
        self.assertIn("mis_allowed", by_id(r)["mis_availability"]["remaining"])

    def test_stale_universe_keeps_current_series_unverified(self):
        self.t.universe([member("AAA", "INE000A01011")], fetched_at="2026-01-01T00:00:00+05:30")
        r = self.t.audit()
        self.assertEqual(r["probes"]["universe"]["age"]["status"], "stale")
        self.assertEqual(by_id(r)["series_current"]["status"], readiness.UNVERIFIED)

    def test_calendar_years_are_reported(self):
        years = self.t.audit()["probes"]["calendar"]["years"]
        self.assertEqual(years["2022"], "missing")
        self.assertEqual(years["2026"], "provider")

    def test_audit_writes_nothing(self):
        self.t.universe([member("AAA", "INE000A01011")])
        before = sorted((p, p.stat().st_mtime_ns) for p in self.t.root.rglob("*"))
        self.t.audit()
        self.assertEqual(before, sorted((p, p.stat().st_mtime_ns) for p in self.t.root.rglob("*")))


class CliTests(unittest.TestCase):
    def test_cli_envelope_and_exit_code(self):
        t = TempRoot()
        try:
            env = dict(os.environ, NSE_TRADER_ROOT=str(t.root))
            proc = subprocess.run([sys.executable, "-m", "nse_trader", "readiness", "--now", "2026-12-03 16:00"],
                                  cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1)                     # a valid "no"
            out = json.loads(proc.stdout)
            self.assertTrue(out["ok"])
            self.assertEqual(out["command"], "readiness")
            self.assertTrue(out["as_of"].startswith("2026-12-03T16:00"))
            self.assertEqual(out["data"]["overall"]["status"], "NOT READY")
            self.assertTrue(any(w.startswith("NOT READY") for w in out["warnings"]))
            proc = subprocess.run([sys.executable, "-m", "nse_trader", "status", "--now", "2026-12-03 16:00"],
                                  cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertIn("readiness", json.loads(proc.stdout)["data"]["capabilities"])
        finally:
            t.close()


if __name__ == "__main__":
    unittest.main()
