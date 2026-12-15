"""Stage 5: ranking, trend classification, candidate lists, scan audit, live block.
Offline only: hand-built values and seeded synthetic datasets."""

import json
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from nse_trader import indicators as I
from nse_trader import synthetic as S
from nse_trader.clock import parse_ist
from nse_trader.config import ConfigError, Paths, load_scanner_settings
from nse_trader.marketdata.models import Quote
from nse_trader.marketdata.replay import ReplayProvider
from nse_trader.scanner import scan as SC

from tests.test_cli import ROOT, run
from tests.test_window import CAL, LiveLike, day_bars

CFG, _ = load_scanner_settings(Paths(ROOT))
SCAN = CFG["scan"]
END = date(2026, 11, 27)
NOON = parse_ist("2026-11-27 12:00")


def vals(**over):
    """A clean up-trend: every rule passes with margin."""
    v = {"ema_fast": 102.0, "ema_slow": 100.0, "vwap": 101.0, "atr": 2.0, "er": 0.6,
         "slope": 0.5, "crossings": 0.0, "close": 103.0}
    v.update(over)
    return v


def mirror(v):
    return dict(v, ema_fast=200 - v["ema_fast"], ema_slow=200 - v["ema_slow"], vwap=200 - v["vwap"],
                close=200 - v["close"], slope=-v["slope"])


class ClassifyTests(unittest.TestCase):
    def failed(self, res, side):
        return [r["rule"] for r in res["rules_" + side] if not r["pass"]]

    def test_up_down_and_mirror(self):
        up = SC.classify(vals(), SCAN)
        self.assertEqual(up["classification"], SC.TRENDING_UP)
        self.assertEqual(up["ema_separation_atr"], 1.0)                      # (102-100)/2
        down = SC.classify(mirror(vals()), SCAN)
        self.assertEqual(down["classification"], SC.TRENDING_DOWN)
        self.assertIn("trending down", down["reasons"][0])

    def test_each_rule_alone_breaks_the_trend(self):
        cases = {"ema_direction": vals(ema_fast=99.0),
                 "price_vs_vwap": vals(close=101.0),                         # equal is not above
                 "ema_slow_slope": vals(slope=0.0),                          # flat is not rising
                 "ema_separation_atr": vals(ema_fast=100.58),                # 0.29 ATR
                 "efficiency_ratio": vals(er=0.2999),
                 "vwap_crossings": vals(crossings=3.0)}
        for rule, v in cases.items():
            res = SC.classify(v, SCAN)
            self.assertEqual(res["classification"], SC.SIDEWAYS, rule)
            self.assertIn(rule, self.failed(res, "up"), rule)
            self.assertTrue(res["reasons"][0].startswith("not trending up"))
        self.assertIn("(choppy)", SC.classify(vals(crossings=3.0), SCAN)["reasons"][0])

    def test_boundaries_pass(self):
        res = SC.classify(vals(ema_fast=101.5, atr=5.0, er=0.3, crossings=2.0), SCAN)  # 1.5 = 0.3 x 5 ATR
        self.assertEqual(res["classification"], SC.TRENDING_UP, res["reasons"])

    def test_thresholds_from_config(self):
        strict = dict(SCAN, min_efficiency_ratio=0.7)
        self.assertEqual(SC.classify(vals(), strict)["classification"], SC.SIDEWAYS)
        loose = dict(SCAN, max_vwap_crossings=5)
        self.assertEqual(SC.classify(vals(crossings=4.0), loose)["classification"], SC.TRENDING_UP)

    def test_zero_atr_never_confirms_separation_by_division(self):
        res = SC.classify(vals(atr=0.0), SCAN)
        self.assertIsNone(res["ema_separation_atr"])


class MomentumTests(unittest.TestCase):
    rv = I.Indicator("relative_volume", I.VALID, value=1.5)

    def test_long_short_and_boundaries(self):
        self.assertEqual(SC.momentum(SC.TRENDING_UP, 1.2, self.rv, SCAN)["side"], SC.LONG)   # 1.5 passes
        self.assertEqual(SC.momentum(SC.TRENDING_DOWN, -1.2, self.rv, SCAN)["side"], SC.SHORT)
        low = I.Indicator("relative_volume", I.VALID, value=1.49)
        self.assertIsNone(SC.momentum(SC.TRENDING_UP, 1.2, low, SCAN)["side"])

    def test_direction_must_agree(self):
        for cls, chg in ((SC.TRENDING_UP, -0.5), (SC.TRENDING_UP, 0.0), (SC.TRENDING_DOWN, 0.5),
                         (SC.TRENDING_DOWN, 0.0), (SC.TRENDING_UP, None)):
            m = SC.momentum(cls, chg, self.rv, SCAN)
            self.assertIsNone(m["side"], (cls, chg))
            self.assertFalse(m["rules"][0]["pass"])

    def test_invalid_rvol_and_sideways(self):
        bad = I.Indicator("relative_volume", I.INSUFFICIENT, detail="9 usable prior session(s)")
        m = SC.momentum(SC.TRENDING_UP, 1.0, bad, SCAN)
        self.assertIsNone(m["side"])
        self.assertIn("insufficient_history", m["reasons"][1])
        self.assertIsNone(SC.momentum(SC.SIDEWAYS, 3.0, self.rv, SCAN)["side"])


def q(price, ltt=NOON):
    return Quote("K", "X", price, ltt, 1, {}, 0.0, None, None, NOON)


class RankingTests(unittest.TestCase):
    def rows(self, items):
        return [{"symbol": s, "instrument_key": "K|" + s, "change_pct": c} for s, c in items]

    def test_deterministic_with_ties_and_order_independent(self):
        items = [("BBB", 2.0), ("AAA", 2.0), ("CCC", 5.0), ("DDD", -1.0), ("EEE", -1.0),
                 ("FFF", 0.0), ("GGG", None)]
        g, l = SC.rank(self.rows(items), 10)
        self.assertEqual([r["symbol"] for r in g], ["CCC", "AAA", "BBB"])
        self.assertEqual([r["symbol"] for r in l], ["DDD", "EEE"])               # 0 and None excluded
        g2, l2 = SC.rank(self.rows(list(reversed(items))), 10)
        self.assertEqual((g, l), (g2, l2))
        g, _ = SC.rank(self.rows(items), 2)
        self.assertEqual(len(g), 2)

    def test_price_change(self):
        prev = {"status": "ok", "value": 200.0, "date": "2026-11-26"}
        r = SC.price_change(q(210.0), prev, NOON, "open", 60)
        self.assertEqual((r["status"], r["change"], r["change_pct"]), ("ok", 10.0, 5.0))
        self.assertEqual(SC.price_change(None, prev, NOON, "open", 60)["status"], "no_quote")
        stale = q(210.0, NOON - timedelta(minutes=5))
        self.assertEqual(SC.price_change(stale, prev, NOON, "open", 60)["status"], "stale_quote")
        self.assertEqual(SC.price_change(stale, prev, NOON, "closed", 60)["status"], "ok")
        missing = {"status": "not_previous_session", "value": None, "detail": "x"}
        self.assertEqual(SC.price_change(q(210.0), missing, NOON, "open", 60)["status"], "no_previous_close")


class SyntheticScanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        S.generate(cls.tmp / "ds", "ds", 7, END, CAL)
        cls.rp = ReplayProvider.open(cls.tmp / "ds")
        cls.members = [{"symbol": i["symbol"], "series": i["series"], "instrument_key": i["instrument_key"]}
                       for i in cls.rp.manifest["instruments"]]
        cls.rep = SC.run_scan(cls.members, cls.rp.cache, cls.rp, NOON, CAL, CFG)
        cls.by = {r["symbol"]: r for r in cls.rep["stocks"]}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def syms(self, lst):
        return [r["symbol"] for r in self.rep[lst]]

    def test_trending_candidates(self):
        # the reversal scenario is still rising at 12:00 (it turns at 12:35)
        self.assertEqual(self.syms("long_candidates"), ["SYN-REVERSAL", "SYN-TREND-UP"])
        self.assertIn("SYN-TREND-DOWN", self.syms("short_candidates"))
        self.assertIn("SYN-TREND-UP", self.syms("trending_up"))
        self.assertIn("SYN-TREND-DOWN", self.syms("trending_down"))

    def test_sideways_is_choppy(self):
        r = self.by["SYN-SIDEWAYS"]
        self.assertEqual(r["classification"]["classification"], SC.SIDEWAYS)
        self.assertEqual(r["exclusion_stages"], ["classification"])
        self.assertIn("SYN-SIDEWAYS", self.syms("sideways"))
        self.assertTrue(any("(choppy)" in t for t in r["reasons"]))

    def test_volatile_trend_without_volume_is_not_a_candidate(self):
        r = self.by["SYN-HIGH-VOLATILITY"]
        self.assertIsNone(r.get("candidate"))
        self.assertEqual(r["exclusion_stages"], ["momentum"])
        self.assertTrue(any(t.startswith("relative volume") and "<" in t for t in r["reasons"]))

    def test_gaps(self):
        self.assertIn("SYN-GAP-UP", [g["symbol"] for g in self.rep["top_gainers"]])
        self.assertIsNone(self.by["SYN-GAP-UP"].get("candidate"))       # big gap, no confirmed trend
        self.assertEqual(self.rep["top_losers"][0]["symbol"], "SYN-GAP-DOWN")
        self.assertIn("SYN-GAP-DOWN", self.syms("short_candidates"))

    def test_top_gainer_is_not_automatically_a_candidate(self):
        top = self.rep["top_gainers"][0]
        self.assertEqual((top["symbol"], top["rank"]), ("SYN-UPPER-CIRCUIT", 1))
        self.assertIsNone(top["candidate"])
        self.assertIn("circuit", top["not_a_candidate_reason"])
        lc = self.by["SYN-LOWER-CIRCUIT"]
        self.assertIn("trading_eligibility", lc["exclusion_stages"])
        self.assertIsNone(lc.get("candidate"))
        gainers = [g for g in self.rep["top_gainers"] if g["candidate"]]
        self.assertLess(len(gainers), len(self.rep["top_gainers"]))

    def test_illiquid_and_series_excluded_by_eligibility(self):
        for sym, word in (("SYN-ILLIQUID", "min_price"), ("SYN-SERIES-BE", "BE series"),
                          ("SYN-SERIES-RR", "REIT")):
            r = self.by[sym]
            self.assertIn("trading_eligibility", r["exclusion_stages"], sym)
            self.assertIsNone(r.get("candidate"), sym)
            self.assertTrue(any(word in t for t in r["reasons"]), sym)
        # RR trends down in this seed but is still not a short candidate
        self.assertEqual(self.by["SYN-SERIES-RR"]["classification"]["classification"], SC.TRENDING_DOWN)

    def test_invalid_and_missing_data_never_classified(self):
        for sym, status in (("SYN-INVALID-OHLC", "invalid_ohlc"), ("SYN-MISSING-BARS", "missing_provider_data"),
                            ("SYN-STALE", "missing_provider_data")):
            r = self.by[sym]
            self.assertEqual(r["data_quality"]["status"], status, sym)
            self.assertIn("data_quality", r["exclusion_stages"], sym)
            self.assertNotIn("classification", r, sym)
        self.assertIn("ranking", self.by["SYN-STALE"]["exclusion_stages"])     # stale quote: not ranked
        self.assertNotIn("SYN-STALE", [g["symbol"] for g in self.rep["top_gainers"] + self.rep["top_losers"]])

    def test_candidate_records_are_complete(self):
        names = set(SC.required_indicators(CFG["indicators"]).values()) | {"relative_volume"}
        for c in self.rep["long_candidates"] + self.rep["short_candidates"]:
            self.assertTrue(names <= set(c["indicators"]))
            self.assertEqual({v["status"] for v in c["indicators"].values()}, {"valid"})
            self.assertEqual(c["data_quality"]["status"], "ok")
            self.assertEqual(c["trading_eligibility"]["status"], "eligible")
            self.assertTrue(all(ch["status"] in ("pass", "not_required")
                                for ch in c["trading_eligibility"]["checks"]))
            self.assertTrue(all(r["pass"] for r in c["momentum"]["rules"]))
            self.assertGreaterEqual(len(c["reasons"]), 4)
            self.assertEqual([x["check"] for x in c["restrictions"]], ["mis", "surveillance"])
            self.assertEqual({x["state"] for x in c["restrictions"]}, {"VERIFIED"})
            self.assertTrue(all("synthetic dataset manifest" in x["source"] for x in c["restrictions"]))
            side = c["side_eligibility"][c["candidate"]]
            self.assertEqual((side["status"], side["failed"]), ("eligible", []))
            self.assertEqual(c["corporate_actions"]["status"], "no_event")
            self.assertLessEqual(c["indicators"]["vwap"]["as_of_bar"], "2026-11-27T11:55+05:30")
        for c in self.rep["short_candidates"]:
            self.assertEqual((c["short_selling"]["check"], c["short_selling"]["state"]),
                             ("short_selling", "VERIFIED"))
        self.assertNotIn("short_selling", self.rep["long_candidates"][0])

    def test_every_non_candidate_is_excluded_with_reasons(self):
        cands = {r["symbol"] for r in self.rep["long_candidates"] + self.rep["short_candidates"]}
        excl = {e["symbol"]: e for e in self.rep["excluded"]}
        self.assertEqual(set(excl) | cands, set(self.by))
        self.assertFalse(set(excl) & cands)
        for e in excl.values():
            self.assertTrue(e["stages"] and e["reasons"], e["symbol"])

    def test_degraded_when_too_much_bad_data(self):
        self.assertEqual(self.rep["status"], "degraded")                     # 3 of 16 > 10%
        self.assertFalse(self.rep["entries_allowed"])
        loose = dict(CFG, scan=dict(SCAN, max_unusable_fraction=0.2))
        rep = SC.run_scan(self.members, self.rp.cache, self.rp, NOON, CAL, loose)
        self.assertEqual((rep["status"], rep["entries_allowed"]), ("ok", True))

    def test_deterministic_and_input_order_independent(self):
        again = SC.run_scan(list(reversed(self.members)), self.rp.cache, self.rp, NOON, CAL, CFG)
        dump = lambda r: json.dumps(r, sort_keys=True, default=str)           # noqa: E731
        self.assertEqual(dump(self.rep), dump(again))

    def test_zero_candidates_is_valid(self):
        subset = [m for m in self.members if m["symbol"] in ("SYN-NORMAL", "SYN-SIDEWAYS")]
        rep = SC.run_scan(subset, self.rp.cache, self.rp, NOON, CAL, CFG)
        self.assertEqual((rep["status"], rep["long_candidates"], rep["short_candidates"]), ("ok", [], []))
        self.assertEqual(rep["summary"]["excluded"], 2)

    def test_shortlist_limits_stage_two(self):
        cfg = dict(CFG, scan=dict(SCAN, shortlist_per_side=1))
        rep = SC.run_scan(self.members, self.rp.cache, self.rp, NOON, CAL, cfg)
        assessed = {r["symbol"] for r in rep["stocks"] if "data_quality" in r}
        self.assertEqual(assessed, {"SYN-UPPER-CIRCUIT", "SYN-GAP-DOWN"})
        trend_up = next(r for r in rep["stocks"] if r["symbol"] == "SYN-TREND-UP")
        self.assertEqual(trend_up["exclusion_stages"], ["shortlist"])

    def test_before_trend_rules_can_be_evaluated(self):
        rep = SC.run_scan(self.members, self.rp.cache, self.rp, parse_ist("2026-11-27 09:40"), CAL, CFG)
        self.assertEqual((rep["long_candidates"], rep["short_candidates"]), ([], []))
        r = next(x for x in rep["stocks"] if x["symbol"] == "SYN-TREND-UP")
        self.assertIn("indicators", r["exclusion_stages"])
        self.assertTrue(any("insufficient_history" in t for t in r["reasons"]))

    def test_live_provider_refused(self):
        live = LiveLike(day_bars(END))
        with self.assertRaisesRegex(SC.ScanError, "blocked"):
            SC.run_scan(self.members[:1], self.rp.cache, live, NOON, CAL, CFG)


class ConfigAndCliTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "config", self.root / "config")
        doc = {"years": {"2026": {"status": "provider", "holidays": {"2026-11-24": "x", "2026-11-10": "y"}}}}
        (self.root / "config" / "nse_holidays.json").write_text(json.dumps(doc))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_invalid_scan_config_rejected(self):
        example = json.loads((ROOT / "config" / "scanner.example.json").read_text())
        for key, bad in (("top_n", 0), ("min_efficiency_ratio", -0.1), ("max_vwap_crossings", 1.5),
                         ("max_unusable_fraction", 2), ("shortlist_per_side", 0),
                         ("min_relative_volume", "1.5")):
            doc = dict(example, scan=dict(example["scan"], **{key: bad}))
            (self.root / "config" / "scanner.json").write_text(json.dumps(doc))
            with self.assertRaises(ConfigError, msg=key):
                load_scanner_settings(Paths(self.root))
        doc = {k: v for k, v in example.items() if k != "scan"}
        (self.root / "config" / "scanner.json").write_text(json.dumps(doc))
        with self.assertRaises(ConfigError):
            load_scanner_settings(Paths(self.root))

    def test_live_scan_blocked(self):
        code, out = run("scan", "--now", "2026-11-27 12:00", root=self.root)
        self.assertEqual(code, 2)
        self.assertIn("blocked", out["errors"][0])

    def test_replay_scan_audit_is_reproducible(self):
        run("synthetic", "generate", "--name", "s", "--seed", "7", "--end", "2026-11-27",
            "--scenarios", "trend_up,sideways,series_be", root=self.root)
        ds = str(self.root / "data" / "synthetic" / "s")
        code, out = run("scan", "--replay", ds, "--now", "2026-11-27 12:00", root=self.root)
        self.assertEqual(code, 0, out)
        d = out["data"]
        self.assertEqual([c["symbol"] for c in d["long_candidates"]], ["SYN-TREND-UP"])
        self.assertNotIn("stocks", d)
        self.assertIn("SYNTHETIC DATA: not NSE market data", out["warnings"])
        audit = json.loads(Path(d["audit_file"]).read_text())
        cfg, _ = load_scanner_settings(Paths(self.root))
        self.assertEqual((audit["config"], audit["config_version"]), (cfg, cfg["version"]))
        self.assertEqual(audit["config_sha256"], SC.config_hash(cfg))
        self.assertEqual((audit["dataset"]["seed"], audit["dataset"]["kind"]), (7, "synthetic"))
        self.assertEqual(len(audit["stocks"]), 3)
        code2, out2 = run("scan", "--replay", ds, "--now", "2026-11-27 12:00", "--full", root=self.root)
        self.assertEqual(out2["data"]["stocks"], json.loads(json.dumps(audit["stocks"])))
        code3, out3 = run("scan", "--replay", ds, "--now", "2026-11-27 12:00", "--symbols", "SYN-SIDEWAYS",
                          root=self.root)
        self.assertEqual((code3, out3["data"]["summary"]["stocks"]), (0, 1))


if __name__ == "__main__":
    unittest.main()
