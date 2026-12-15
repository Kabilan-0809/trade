"""Stage 1.3: separate long / short eligibility, MIS, surveillance, short selling,
current-series verification and the corporate-action guard. Offline, deterministic."""

import gzip
import json
import shutil
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from nse_trader import corporate_actions as CA
from nse_trader import synthetic as S
from nse_trader.brokers.upstox import instruments
from nse_trader.clock import IST, parse_ist
from nse_trader.config import Paths, load_scanner_settings
from nse_trader.marketdata.models import DailyBar
from nse_trader.marketdata.replay import ReplayProvider
from nse_trader.scanner import restrictions as R
from nse_trader.scanner import scan as SC
from tests.test_cli import ROOT, run
from tests.test_window import CAL

CFG, _ = load_scanner_settings(Paths(ROOT))
END = date(2026, 11, 27)
NOON = parse_ist("2026-11-27 12:00")
RC = CFG["restrictions"]


def common(*failing):
    """A common eligibility result whose listed checks fail."""
    checks = [{"check": n, "status": "unknown", "detail": f"{n} missing", "source": "src", "as_of": "t"}
              for n in failing] + [{"check": "min_price", "status": "pass", "detail": "ok"}]
    return {"status": "ineligible" if failing else "eligible", "checks": checks}


def ok_facts(**over):
    f = {"mis": "allowed", "short_selling": "allowed", "surveillance": {"status": "none"}}
    f.update(over)
    return f


def side_controls(facts, rules=None):
    surv = R.surveillance(facts, "src", "2026-11-27", rules)
    return {R.LONG: [surv[R.LONG]], R.SHORT: [surv[R.SHORT], R.short_selling(facts, "src", "2026-11-27")]}


# ------------------------------------------------------------------ unit rules

class SideEligibilityTests(unittest.TestCase):
    def test_unknown_mis_blocks_both_sides(self):
        mis = R.mis(None, "none: no source", None)
        self.assertEqual((mis["state"], mis["status"]), ("UNKNOWN", "unknown"))
        c = common()
        c["checks"].append(mis)
        c["status"] = "ineligible"
        s = R.sides(c, side_controls(ok_facts()))
        for side in (R.LONG, R.SHORT):
            self.assertEqual(s[side]["status"], "ineligible")
            self.assertEqual([f["check"] for f in s[side]["failed"]], ["mis"])
            self.assertEqual(s[side]["failed"][0]["state"], "UNKNOWN")
        self.assertEqual(R.mis({"mis": "not_allowed"}, "s", None)["state"], "BLOCKED")
        self.assertEqual(R.mis({"mis": "allowed"}, "s", None)["state"], "VERIFIED")

    def test_unknown_short_blocks_shorts_but_not_eligible_longs(self):
        s = R.sides(common(), side_controls(ok_facts(short_selling=None)))
        self.assertEqual(s[R.LONG]["status"], "eligible")
        self.assertEqual(s[R.SHORT]["status"], "ineligible")
        f = s[R.SHORT]["failed"][0]
        self.assertEqual((f["check"], f["state"], f["source"], f["as_of"]),
                         ("short_selling", "UNKNOWN", "src", "2026-11-27"))
        s = R.sides(common(), side_controls(ok_facts(short_selling="not_allowed")))
        self.assertEqual((s[R.LONG]["status"], s[R.SHORT]["failed"][0]["state"]), ("eligible", "BLOCKED"))

    def test_unknown_surveillance_fails_closed(self):
        for facts in (None, ok_facts(surveillance=None), ok_facts(surveillance={"status": "maybe"})):
            s = R.sides(common(), side_controls(facts if facts else {"short_selling": "allowed"}))
            for side in (R.LONG, R.SHORT):
                self.assertEqual(s[side]["status"], "ineligible", (facts, side))
                self.assertIn("surveillance", [f["check"] for f in s[side]["failed"]])

    def test_known_classifications_follow_their_rule(self):
        rules = {
            "ASM-ST": {"restriction": "50% margin", "effect": {R.LONG: "allowed", R.SHORT: "blocked"},
                       "verified": True, "source": "fixture circular A"},
            "GSM": {"restriction": "trade-for-trade", "effect": {R.LONG: "blocked", R.SHORT: "blocked"},
                    "verified": True, "source": "fixture circular B"},
            "ASM-LT": {"restriction": "higher margin", "effect": {R.LONG: "allowed", R.SHORT: "allowed"},
                       "verified": False, "source": "not verified"},
        }

        def run_(lst, stage="I"):
            return R.sides(common(), side_controls(ok_facts(surveillance={"status": "listed", "list": lst,
                                                                          "stage": stage}), rules))
        s = run_("ASM-ST")                         # a restriction, not a prohibition, for longs
        self.assertEqual(s[R.LONG]["status"], "eligible")
        self.assertEqual(s[R.LONG]["controls"][0]["state"], "RESTRICTED")
        self.assertIn("50% margin", s[R.LONG]["controls"][0]["detail"])
        self.assertEqual(s[R.SHORT]["failed"][0]["state"], "BLOCKED")
        s = run_("GSM", "II")
        self.assertEqual([s[x]["failed"][0]["state"] for x in (R.LONG, R.SHORT)], ["BLOCKED", "BLOCKED"])
        s = run_("ASM-LT")                         # an unverified rule never allows a trade
        self.assertEqual([s[x]["failed"][0]["state"] for x in (R.LONG, R.SHORT)], ["UNVERIFIED", "UNVERIFIED"])
        s = run_("IRP")                            # a classification without any rule
        self.assertEqual(s[R.LONG]["failed"][0]["state"], "UNKNOWN")
        s = R.sides(common(), side_controls(ok_facts(), rules))
        self.assertEqual(s[R.LONG]["controls"][0]["state"], "VERIFIED")

    def test_shipped_rules_are_unverified_so_listed_stocks_fail(self):
        self.assertTrue(all(not r["verified"] for r in R.SURVEILLANCE_RULES.values()))
        surv = R.surveillance(ok_facts(surveillance={"status": "listed", "list": "ASM-ST", "stage": "I"}), "s", None)
        self.assertEqual({surv[x]["state"] for x in (R.LONG, R.SHORT)}, {"UNVERIFIED"})


# ------------------------------------------------------------------ current series

class SeriesTests(unittest.TestCase):
    MEMBER = {"symbol": "AAA", "series": "EQ", "isin": "INE000A01011", "instrument_key": "NSE_EQ|INE000A01011"}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.master = self.tmp / "NSE.json.gz"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rows, fetched_at=None):
        self.master.write_bytes(gzip.compress(json.dumps(rows).encode()))
        instruments.meta_path(self.master).unlink(missing_ok=True)
        if fetched_at:
            instruments.write_meta(self.master, parse_ist(fetched_at))
        return R.load_master(self.master)

    def row(self, **over):
        r = {"segment": "NSE_EQ", "instrument_key": "NSE_EQ|INE000A01011", "isin": "INE000A01011",
             "trading_symbol": "AAA", "instrument_type": "EQ"}
        r.update(over)
        return r

    def check(self, master, now="2026-12-03 10:00", member=None):
        return R.verify_current_series(master, member or self.MEMBER, parse_ist(now), RC, ["EQ"])

    def test_fresh_consistent_file_verifies(self):
        c = self.check(self.write([self.row()], "2026-12-03 07:00"))
        self.assertEqual((c["state"], c["status"], c["value"]), ("VERIFIED", "pass", "EQ"))
        self.assertEqual(c["as_of"], "2026-12-03T07:00:00+05:30")

    def test_stale_or_unrecorded_files_are_rejected(self):
        for fetched, state in (("2026-12-02 23:00", "UNVERIFIED"),     # previous day
                               ("2026-12-03 06:10", "UNVERIFIED"),     # before the publish margin
                               (None, "UNKNOWN")):                     # no fetch record at all
            c = self.check(self.write([self.row()], fetched))
            self.assertEqual((c["state"], c["status"] != "pass"), (state, True), fetched)
        m = self.write([self.row()], "2026-12-03 07:00")
        self.master.write_bytes(gzip.compress(json.dumps([self.row(instrument_type="BE")]).encode()))
        c = self.check(R.load_master(self.master))                     # file changed after the record
        self.assertEqual(c["state"], "UNKNOWN")
        self.assertIn("does not match", c["detail"])
        c = self.check(m, now="2026-12-03 06:50")                     # record from the future
        self.assertNotEqual(c["status"], "pass")

    def test_mismatches_are_rejected(self):
        cases = {"series": self.row(instrument_type="BE"), "ISIN": self.row(isin="INE999Z01019"),
                 "symbol": self.row(trading_symbol="AAB")}
        for what, row in cases.items():
            c = self.check(self.write([row], "2026-12-03 07:00"))
            self.assertEqual((c["state"], c["status"]), ("UNVERIFIED", "fail"), what)
            self.assertIn(what, c["detail"])
        c = self.check(self.write([self.row(instrument_key="NSE_EQ|INE000B01012")], "2026-12-03 07:00"))
        self.assertEqual(c["state"], "UNKNOWN")                       # not mapped
        c = self.check(self.write([self.row(instrument_type="BE")], "2026-12-03 07:00"),
                       member=dict(self.MEMBER, series=None))         # no universe series to compare
        self.assertEqual((c["state"], c["value"]), ("BLOCKED", "BE"))

    def test_historical_series_are_never_replaced_by_current_ones(self):
        class RealReplay:
            name, manifest, _meta, reference = "replay:real", {"kind": "real"}, {}, None
        c = R.series_info(RealReplay(), self.MEMBER, parse_ist("2026-11-27 12:00"), RC, ["EQ"])
        self.assertEqual((c["state"], c["status"]), ("UNKNOWN", "unknown"))
        self.assertIn("never applied to a past session", c["detail"])

        class WithReference(RealReplay):
            reference = object()
        self.assertIsNone(R.series_info(WithReference(), self.MEMBER, NOON, RC, ["EQ"]))   # reference decides

        class Live:
            name, manifest, _meta, series_master = "upstox", None, {}, None
        c = R.series_info(Live(), self.MEMBER, parse_ist("2026-12-03 10:00"), RC, ["EQ"])
        self.assertEqual(c["state"], "UNKNOWN")                       # member's series is not used live


# ------------------------------------------------------------------ corporate actions

def dbar(d, o, c, v=1000):
    return DailyBar(date.fromisoformat(d), o, max(o, c), min(o, c), c, v, 0.0, True)


DATES = ["2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26"]
TODAY = date(2026, 11, 27)


def decl(*events, cov=("2026-11-01", "2026-11-30")):
    return {"complete": True, "coverage": list(cov), "events": list(events)}


class CorporateActionTests(unittest.TestCase):
    def test_unresolved_types_and_unverified_factors_block(self):
        for e in ({"ex_date": "2026-11-24", "type": "demerger", "factor": 0.9, "verified": True, "source": "x"},
                  {"ex_date": "2026-11-24", "type": "rights"},
                  {"ex_date": "2026-11-24", "type": "dividend"},
                  {"ex_date": "2026-11-24", "type": "split", "factor": 0.5, "verified": False, "source": "x"},
                  {"ex_date": "2026-11-24", "type": "split", "verified": True, "source": "x"}):
            res = CA.resolve(decl(e), "src", None, DATES, TODAY)
            self.assertEqual(res["status"], CA.UNRESOLVED, e)
            self.assertEqual(CA.control(res)["state"], "BLOCKED")
            self.assertEqual(res["price_basis"], "unadjusted")
            self.assertEqual(res["factors"], {})

    def test_no_source_or_partial_coverage_is_unknown(self):
        self.assertEqual(CA.resolve(None, "none", None, DATES, TODAY)["status"], CA.UNKNOWN)
        res = CA.resolve(decl(cov=("2026-11-23", "2026-11-30")), "src", None, DATES, TODAY)
        self.assertEqual(res["status"], CA.UNKNOWN)
        self.assertEqual(CA.control(res)["status"], "unknown")
        res = CA.resolve(dict(decl(), complete=False), "src", None, DATES, TODAY)
        self.assertEqual(res["status"], CA.UNKNOWN)

    def test_events_outside_the_window_do_not_matter(self):
        e = {"ex_date": "2026-11-20", "type": "demerger"}          # on the first window day: all bars after
        self.assertEqual(CA.resolve(decl(e), "src", None, DATES, TODAY)["status"], CA.NO_EVENT)
        e = {"ex_date": "2026-11-30", "type": "demerger"}          # after today
        self.assertEqual(CA.resolve(decl(e), "src", None, DATES, TODAY)["status"], CA.NO_EVENT)

    def test_supported_event_uses_only_its_verified_factor(self):
        bonus = {"ex_date": "2026-11-25", "type": "bonus", "factor": 0.5, "verified": True, "source": "fixture"}
        res = CA.resolve(decl(bonus), "src", None, DATES, TODAY)
        self.assertEqual(res["status"], CA.ADJUSTED)
        self.assertEqual(res["factors"], {"2026-11-20": 0.5, "2026-11-23": 0.5, "2026-11-24": 0.5})
        bars = [dbar("2026-11-24", 200.0, 200.0, 1000), dbar("2026-11-25", 100.0, 101.0, 2000)]
        adj = CA.adjust_daily(bars, res)
        self.assertEqual((adj[0].close, adj[0].volume), (100.0, 2000))
        self.assertIs(adj[1], bars[1])                              # on/after the ex-date: untouched
        self.assertEqual(bars[0].close, 200.0)                       # originals never modified
        self.assertEqual(CA.check_gaps(res, adj, 101.0, TODAY)["status"], CA.ADJUSTED)
        self.assertEqual(CA.control(res)["state"], "VERIFIED")

    def test_unexplained_jump_is_a_suspected_event(self):
        bars = [dbar("2026-11-24", 200.0, 200.0), dbar("2026-11-25", 100.0, 101.0)]
        res = CA.check_gaps(CA.resolve(decl(), "src", None, DATES, TODAY), bars, None, TODAY)
        self.assertEqual(res["status"], CA.UNRESOLVED)
        self.assertIn("2026-11-25: open 100.00 vs previous close 200.00 (-50.0%)", res["detail"])
        res2 = CA.check_gaps(res, bars, None, TODAY)                 # idempotent
        self.assertEqual(res2["suspected"], res["suspected"])
        ok = CA.check_gaps(CA.resolve(decl(), "src", None, DATES, TODAY),
                           [dbar("2026-11-24", 100.0, 100.0), dbar("2026-11-25", 119.0, 120.0)], 121.0, TODAY)
        self.assertEqual(ok["status"], CA.NO_EVENT)                  # within the 20 % band
        gap_today = CA.check_gaps(CA.resolve(decl(), "src", None, DATES, TODAY),
                                  [dbar("2026-11-26", 100.0, 100.0)], 75.0, TODAY)
        self.assertEqual(gap_today["status"], CA.UNRESOLVED)


# ------------------------------------------------------------------ the scan pipeline

class PipelineTests(unittest.TestCase):
    """A synthetic dataset whose manifest is edited the way a real source would differ."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        S.generate(cls.tmp / "base", "base", 7, END, CAL)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def dataset(self, name, edit):
        root = self.tmp / name
        if not root.exists():
            shutil.copytree(self.tmp / "base", root)
            man = json.loads((root / "manifest.json").read_text())
            for i in man["instruments"]:
                edit(i)
            (root / "manifest.json").write_text(json.dumps(man, indent=1, sort_keys=True) + "\n")
        rp = ReplayProvider.open(root)
        members = [{"symbol": i["symbol"], "series": i["series"], "instrument_key": i["instrument_key"]}
                   for i in rp.manifest["instruments"]]
        return SC.run_scan(members, rp.cache, rp, NOON, CAL, CFG), root

    def by(self, rep):
        return {r["symbol"]: r for r in rep["stocks"]}

    def test_baseline_candidates_and_both_decisions_recorded(self):
        rep, _ = self.dataset("baseline", lambda i: None)
        self.assertEqual([r["symbol"] for r in rep["long_candidates"]], ["SYN-REVERSAL", "SYN-TREND-UP"])
        self.assertIn("SYN-TREND-DOWN", [r["symbol"] for r in rep["short_candidates"]])
        for e in rep["excluded"]:
            self.assertIn("status", e["long_eligibility"])
            self.assertIn("status", e["short_eligibility"])
        be = next(e for e in rep["excluded"] if e["symbol"] == "SYN-SERIES-BE")
        self.assertEqual({f["check"] for f in be["long_eligibility"]["failed"]}, {"series", "mis"})

    def test_unknown_mis_blocks_every_candidate(self):
        rep, _ = self.dataset("no-mis", lambda i: i["restrictions"].pop("mis"))
        self.assertEqual((rep["long_candidates"], rep["short_candidates"]), ([], []))
        up = self.by(rep)["SYN-TREND-UP"]
        self.assertEqual(up["classification"]["classification"], SC.TRENDING_UP)   # analysis unchanged
        f = next(x for x in up["side_eligibility"]["long"]["failed"] if x["check"] == "mis")
        self.assertEqual(f["state"], "UNKNOWN")
        self.assertIn("synthetic dataset manifest", f["source"])
        self.assertTrue(any("not eligible: mis unknown" in t for t in up["reasons"]))

    def test_unknown_short_selling_blocks_shorts_only(self):
        rep, _ = self.dataset("no-short", lambda i: i["restrictions"].pop("short_selling"))
        self.assertEqual([r["symbol"] for r in rep["long_candidates"]], ["SYN-REVERSAL", "SYN-TREND-UP"])
        self.assertEqual(rep["short_candidates"], [])
        down = self.by(rep)["SYN-TREND-DOWN"]
        self.assertIn("trading_eligibility", down["exclusion_stages"])
        self.assertTrue(any(t.startswith("short not eligible: short_selling UNKNOWN") for t in down["reasons"]))
        self.assertEqual(down["side_eligibility"]["long"]["status"], "eligible")

    def test_unknown_surveillance_fails_closed(self):
        rep, _ = self.dataset("no-surv", lambda i: i["restrictions"].pop("surveillance"))
        self.assertEqual((rep["long_candidates"], rep["short_candidates"]), ([], []))

    def test_older_dataset_without_declarations_fails_closed(self):
        rep, _ = self.dataset("legacy", lambda i: (i.pop("restrictions"), i.pop("corporate_actions")))
        self.assertEqual((rep["long_candidates"], rep["short_candidates"]), ([], []))
        up = self.by(rep)["SYN-TREND-UP"]
        failed = {f["check"]: f for f in up["side_eligibility"]["long"]["failed"]}
        self.assertEqual(set(failed), {"mis", "corporate_actions", "surveillance"})
        self.assertIn("older generator", failed["corporate_actions"]["source"])

    def test_unresolved_corporate_action_blocks_and_is_not_ranked(self):
        def demerge(i):
            if i["symbol"] == "SYN-TREND-UP":
                i["corporate_actions"]["events"] = [{"ex_date": "2026-11-20", "type": "demerger"}]
        rep, _ = self.dataset("demerger", demerge)
        up = self.by(rep)["SYN-TREND-UP"]
        self.assertEqual(up["price"]["status"], "corporate_action_unresolved")
        self.assertIsNone(up["price"]["change_pct"])
        self.assertNotIn("SYN-TREND-UP", [g["symbol"] for g in rep["top_gainers"]])
        self.assertNotIn("SYN-TREND-UP", [r["symbol"] for r in rep["long_candidates"]])
        f = next(x for x in up["side_eligibility"]["long"]["failed"] if x["check"] == "corporate_actions")
        self.assertEqual(f["state"], "BLOCKED")
        self.assertIn("demerger on 2026-11-20: unsupported type", f["reason"])
        self.assertEqual(up["price_basis"], "unadjusted")

    def test_declared_split_that_prices_do_not_show_stays_blocked_and_cache_is_untouched(self):
        def split(i):
            if i["symbol"] == "SYN-TREND-UP":
                i["corporate_actions"]["events"] = [{"ex_date": "2026-11-20", "type": "split", "factor": 0.5,
                                                     "verified": True, "source": "fixture"}]
        root = self.tmp / "split"
        before = None
        rep, root = self.dataset("split", split)
        files = sorted(p for p in root.rglob("*.json") if p.name != "manifest.json")
        before = {p: p.read_bytes() for p in files}
        rep, _ = self.dataset("split", split)
        up = self.by(rep)["SYN-TREND-UP"]
        self.assertEqual(up["corporate_actions"]["status"], CA.UNRESOLVED)   # halving leaves a -50 % jump
        self.assertEqual(up["price_basis"], "adjusted in memory (cache unchanged)")
        self.assertIn("suspected", up["corporate_actions"]["detail"])
        self.assertEqual(before, {p: p.read_bytes() for p in files})
        self.assertNotIn("SYN-TREND-UP", [r["symbol"] for r in rep["long_candidates"]])

    def test_rejection_reasons_are_preserved_in_the_audit_file(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            shutil.copytree(ROOT / "config", tmp / "config")
            run("synthetic", "generate", "--name", "r", "--seed", "7", "--end", "2026-11-27", root=tmp)
            ds = tmp / "data" / "synthetic" / "r"
            man = json.loads((ds / "manifest.json").read_text())
            for i in man["instruments"]:
                i["restrictions"].pop("short_selling")
            (ds / "manifest.json").write_text(json.dumps(man, indent=1, sort_keys=True) + "\n")
            code, out = run("scan", "--replay", str(ds), "--now", "2026-11-27 12:00", root=tmp)
            self.assertIn(code, (0, 1), out)
            audit = json.loads(Path(out["data"]["audit_file"]).read_text())
            down = next(e for e in audit["excluded"] if e["symbol"] == "SYN-TREND-DOWN")
            self.assertEqual(down["long_eligibility"]["status"], "eligible")
            f = down["short_eligibility"]["failed"][0]
            self.assertEqual((f["check"], f["state"]), ("short_selling", "UNKNOWN"))
            self.assertTrue(f["source"] and f["as_of"] and f["reason"])
            self.assertTrue(any("short not eligible" in t for t in down["reasons"]))
            self.assertEqual(out["data"]["summary"]["short_candidates"], 0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class LiveStillBlockedTests(unittest.TestCase):
    def test_live_scan_is_still_refused(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            shutil.copytree(ROOT / "config", tmp / "config")
            code, out = run("scan", "--now", "2026-12-03 12:00", root=tmp)
            self.assertEqual(code, 2)
            self.assertIn("live scanning is blocked", out["errors"][0])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
