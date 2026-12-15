"""Stage 4: interval classification, data quality, eligibility, audit, and
identical rules for live and replay. Offline only (synthetic or hand-built data)."""

import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from nse_trader import synthetic as S
from nse_trader import window as W
from nse_trader.clock import IST, Calendar, parse_ist
from nse_trader.config import ConfigError, Paths, load_scanner_settings
from nse_trader.marketdata.history import HistoryCache
from nse_trader.marketdata.models import Candle, DailyBar, Quote
from nse_trader.marketdata.provenance import ProvenanceError
from nse_trader.marketdata.replay import ReplayProvider
from nse_trader.scanner import assess as A
from nse_trader.scanner import eligibility as E
from nse_trader.scanner import quality as Q

from tests.test_cli import ROOT, run
from tests.test_window import CAL, LiveLike, day_bars

CFG, _ = load_scanner_settings(Paths(ROOT))
D = date(2026, 11, 27)
END = D


def at(hhmm, d=D):
    return parse_ist(f"{d.isoformat()} {hhmm}")


def bar(hhmm, o=100, h=101, l=99, c=100.5, v=1000, complete=True, interval=5):
    hh, mm = map(int, hhmm.split(":"))
    return Candle(datetime(D.year, D.month, D.day, hh, mm, tzinfo=IST), o, h, l, c, v, 0.0, interval, complete)


def quote(ltt=None, price=100.0, lo=80.0, up=120.0, now=None):
    return Quote("K", "X", price, ltt, 1000, {}, 0.0, lo, up, now or at("09:40"))



def same_rules_view(result: dict) -> dict:
    """Stage 1.3: live and replay apply the same rules, but the series, MIS and
    corporate-action evidence comes from source-specific places (live: instrument
    file; replay: point-in-time reference / dataset manifest), and every check names
    its source. Compare everything else; those three must fail closed on both sides."""
    te = result["trading_eligibility"]
    return {"data_quality": result["data_quality"], "status": te["status"],
            "checks": [{k: v for k, v in c.items() if k not in ("source", "as_of")}
                       for c in te["checks"] if c["check"] not in ("series", "mis", "corporate_actions")],
            "source_specific_failed": sorted(c["check"] for c in te["checks"]
                                             if c["check"] in ("series", "mis", "corporate_actions") and c["status"] != "pass"),
            "candidate_ready": result["candidate_ready"]}

class ClassifyTests(unittest.TestCase):
    def kinds(self, bars, now="09:40", q=None, emits=None):
        return Q.classify_intervals(bars, at(now), 5, q, emits)

    def test_present_bars(self):
        r = self.kinds([bar("09:15"), bar("09:20", 100, 100, 100, 100, 0),     # flat, zero volume
                        bar("09:25", 100, 101, 99, 100, 0),                      # moved without volume
                        bar("09:30", 100, 99, 98, 100)])                         # high < open
        self.assertEqual(r["intervals"], {"no_trade": ["09:20"], "invalid_ohlc": ["09:25", "09:30"],
                                          "unknown": ["09:35"]})
        self.assertIn("not flat", r["evidence"]["09:25"])
        self.assertEqual(r["counts"]["traded"], 1)

    def test_absent_bar_needs_evidence(self):
        bars = [bar("09:15"), bar("09:25")]                                     # 09:20 absent
        self.assertEqual(self.kinds(bars, "09:30")["intervals"], {"unknown": ["09:20"]})
        self.assertEqual(self.kinds(bars, "09:30", emits=True)["intervals"],
                         {"missing_provider_data": ["09:20"]})
        self.assertEqual(self.kinds(bars, "09:30", emits=False)["intervals"], {"no_trade": ["09:20"]})
        # a trade inside the absent interval proves missing data even if the source omits empty bars
        q = quote(ltt=at("09:22"))
        r = self.kinds(bars, "09:30", q=q, emits=False)
        self.assertEqual(r["intervals"], {"missing_provider_data": ["09:20"]})
        self.assertIn("09:22:00", r["evidence"]["09:20"])

    def test_returned_bars_ignore_source_declaration(self):
        """The declaration never changes how a returned bar is classified."""
        bars = [bar("09:15"),
                bar("09:20", 100, 100, 100, 100, 0),            # flat, zero volume
                bar("09:25", 100, 100.5, 100, 100, 0),          # zero volume with a price range
                bar("09:30", 100, 99, 98, 100, 0)]              # zero volume, high < open
        for emits in (True, False, None):
            r = self.kinds(bars, "09:35", emits=emits)
            self.assertEqual(r["intervals"], {"no_trade": ["09:20"], "invalid_ohlc": ["09:25", "09:30"]}, emits)
            self.assertEqual(r["counts"]["traded"], 1)

    def test_absent_bar_with_upstox_declaration_is_missing_never_no_trade(self):
        bars = [bar("09:15"), bar("09:20", 100, 100, 100, 100, 0), bar("09:30")]   # 09:25 absent
        r = self.kinds(bars, "09:35", emits=True)
        self.assertEqual(r["intervals"], {"no_trade": ["09:20"], "missing_provider_data": ["09:25"]})
        self.assertIn("missing data", r["evidence"]["09:25"])
        self.assertEqual(self.kinds(bars, "09:35", emits=None)["intervals"],
                         {"no_trade": ["09:20"], "unknown": ["09:25"]})

    def test_incomplete_offgrid_and_duplicates(self):
        bars = [bar("09:15"), bar("09:20", complete=False), bar("09:25"), bar("09:22"), bar("09:15")]
        r = self.kinds(bars, "09:30")
        self.assertEqual(r["counts"]["incomplete_excluded"], 1)
        self.assertEqual(r["incomplete_excluded"], ["09:20"])
        self.assertIn("09:22 (off-grid/duplicate)", r["intervals"]["invalid_ohlc"])
        self.assertIn("09:15 (off-grid/duplicate)", r["intervals"]["invalid_ohlc"])
        self.assertEqual(r["intervals"]["unknown"], ["09:20"])     # forming bar never counts as data

    def test_no_forward_fill(self):
        bars = [bar("09:15")]
        before = list(bars)
        self.kinds(bars, "10:00", emits=True)
        self.assertEqual(bars, before)


def win(bars_today, status="complete", sessions=None, day_status="trading_day", problems=()):
    return {"bars": bars_today, "interval_minutes": 5, "status": status, "problems": list(problems),
            "sessions": sessions or [], "today": {"day_status": day_status}}


class AssessQualityTests(unittest.TestCase):
    def full(self, n):
        return [bar(f"{9 + (15 + 5 * i) // 60:02d}:{(15 + 5 * i) % 60:02d}") for i in range(n)]

    def test_ok_and_stale_quote(self):
        bars = self.full(5)                                     # 09:15..09:35 done at 09:40
        ok = Q.assess(win(bars), quote(at("09:39:50")), at("09:40"), "open", CFG["quality"], None)
        self.assertEqual((ok["status"], ok["failed"]), ("ok", []))
        stale = Q.assess(win(bars), quote(at("09:30")), at("09:40"), "open", CFG["quality"], None)
        self.assertEqual(stale["status"], "stale_quote")
        chk = next(c for c in stale["checks"] if c["check"] == "quote")
        self.assertEqual((chk["status"], chk["age_seconds"]), ("fail", 600))
        closed = Q.assess(win(bars), None, at("09:40"), "closed", CFG["quality"], None)
        self.assertEqual(closed["status"], "ok")

    def test_no_data_history_calendar_and_priority(self):
        r = Q.assess(win([]), None, at("09:40"), "open", CFG["quality"], None)
        self.assertEqual(r["status"], "no_data")
        self.assertEqual(r["failed"], ["no_data", "stale_quote", "unknown_intervals"])
        r = Q.assess(win(self.full(5), status="incomplete", problems=["2026-11-25: not_cached"]),
                     quote(at("09:39")), at("09:40"), "open", CFG["quality"], None)
        self.assertEqual(r["status"], "insufficient_history")
        r = Q.assess(win(self.full(5), sessions=[{"date": "2026-11-26", "status": "invalid"}]),
                     quote(at("09:39")), at("09:40"), "open", CFG["quality"], None)
        self.assertEqual(r["status"], "invalid_ohlc")
        r = Q.assess(win(self.full(5), day_status="calendar_unverified"), quote(at("09:39")),
                     at("09:40"), "open", CFG["quality"], None)
        self.assertEqual(r["status"], "calendar_unverified")

    def test_declared_source_keeps_fail_closed_quality(self):
        bars = self.full(5)
        bars[1] = bar("09:20", 100, 100, 100, 100, 0)          # flat zero-volume bar: fine
        ok = Q.assess(win(bars), quote(at("09:39")), at("09:40"), "open", CFG["quality"], True)
        self.assertEqual(ok["status"], "ok")
        self.assertEqual(ok["intervals"]["counts"]["no_trade"], 1)
        absent = [b for i, b in enumerate(bars) if i != 3]     # 09:30 absent
        r = Q.assess(win(absent), quote(at("09:39")), at("09:40"), "open", CFG["quality"], True)
        self.assertEqual(r["status"], "missing_provider_data")
        ranged = list(bars)
        ranged[2] = bar("09:25", 100, 101, 100, 100, 0)        # zero volume with a price range
        r = Q.assess(win(ranged), quote(at("09:39")), at("09:40"), "open", CFG["quality"], True)
        self.assertEqual(r["status"], "invalid_ohlc")

    def test_unknown_tolerance_configurable(self):
        bars = self.full(5)
        del bars[2]
        cfg = dict(CFG["quality"], max_unknown_intervals=1)
        self.assertEqual(Q.assess(win(bars), quote(at("09:39")), at("09:40"), "open", cfg, None)["status"], "ok")
        self.assertEqual(Q.assess(win(bars), quote(at("09:39")), at("09:40"), "open", CFG["quality"],
                                  None)["status"], "unknown_intervals")


def daily(days, price=100.0, volume=1_000_000):
    bars = [DailyBar(d, price, price + 2, price - 1, price + 1, volume, 0.0, True) for d in days]
    return {"bars": bars, "expected": [d.isoformat() for d in days]}


DAYS = [date(2026, 10, 1) + timedelta(days=i) for i in range(20)]


class EligibilityTests(unittest.TestCase):
    member = {"symbol": "X", "series": "EQ", "instrument_key": "K"}

    def run_e(self, member=None, today=(), dly=None, q=None, counts=None, now="10:00", **over):
        cfg = dict(CFG["eligibility"], **over)
        return E.assess(member or self.member, list(today), dly or daily(DAYS), q,
                        counts or {"expected": 9, "no_trade": 0}, at(now), cfg)

    def check(self, res, name):
        return next(c for c in res["checks"] if c["check"] == name)

    def test_liquid_stock_eligible_and_values_by_hand(self):
        today = [bar("09:15", 100, 102, 98, 101, 50_000), bar("09:20", 101, 103, 100, 102, 60_000)]
        r = self.run_e(today=today, q=quote(price=102.0), dly=daily(DAYS, 300.0, 1_000_000))
        self.assertEqual((r["status"], r["failed"]), ("eligible", []))
        # daily typical price (302+299+301)/3 = 300.6667 x 1,000,000
        self.assertAlmostEqual(self.check(r, "avg_daily_traded_value")["value"], 300_666_666.67, places=2)
        # today: (102+98+101)/3*50000 + (103+100+102)/3*60000 = 5,016,666.67 + 6,100,000
        self.assertAlmostEqual(self.check(r, "current_traded_value")["value"], 11_116_666.67, places=2)

    def test_series_be_rr_kept_with_reason(self):
        for series, words in (("BE", "trade-to-trade"), ("RR", "REIT")):
            r = self.run_e(member=dict(self.member, series=series), q=quote())
            self.assertEqual(r["status"], "ineligible")
            c = self.check(r, "series")
            self.assertEqual((c["status"], c["value"]), ("fail", series))
            self.assertIn(words, c["detail"])
        self.assertIn("unknown", self.check(self.run_e(member=dict(self.member, series=None)), "series")["detail"])

    def test_thresholds_and_boundaries(self):
        r = self.run_e(q=quote(price=50.0), dly=daily(DAYS, 300.0))
        self.assertEqual(self.check(r, "min_price")["status"], "pass")          # equal passes
        r = self.run_e(q=quote(price=49.95))
        c = self.check(r, "min_price")
        self.assertEqual((c["status"], c["value"], c["threshold"]), ("fail", 49.95, 50.0))
        r = self.run_e(q=quote(), counts={"expected": 10, "no_trade": 2})
        self.assertEqual(self.check(r, "no_trade_fraction")["status"], "pass")  # 0.2 passes
        r = self.run_e(q=quote(), counts={"expected": 10, "no_trade": 3})
        self.assertEqual(self.check(r, "no_trade_fraction")["status"], "fail")
        r = self.run_e(q=quote(), dly=daily(DAYS, 100.0, 50_000))
        self.assertEqual(self.check(r, "avg_daily_volume")["status"], "fail")
        self.assertEqual(self.check(r, "avg_daily_traded_value")["status"], "fail")

    def test_unknowns_fail_closed(self):
        d = daily(DAYS)
        d["bars"] = d["bars"][:-1]                                               # one day missing
        r = self.run_e(dly=d, q=quote(), now="09:40")
        self.assertEqual(self.check(r, "avg_daily_traded_value")["status"], "unknown")
        self.assertIn(DAYS[-1].isoformat(), self.check(r, "avg_daily_volume")["detail"])
        self.assertEqual(self.check(r, "current_traded_value")["status"], "unknown")   # before 09:45
        self.assertEqual(self.check(self.run_e(), "min_price")["status"], "unknown")   # no price at all
        self.assertEqual(r["status"], "ineligible")

    def test_circuit(self):
        self.assertEqual(self.check(self.run_e(q=quote(price=119.5)), "circuit")["status"], "fail")
        self.assertEqual(self.check(self.run_e(q=quote(price=80.3)), "circuit")["status"], "fail")
        self.assertEqual(self.check(self.run_e(q=quote(price=110)), "circuit")["status"], "pass")
        no_band = quote(lo=None, up=None)
        self.assertEqual(self.check(self.run_e(q=no_band), "circuit")["status"], "fail")
        r = self.run_e(q=no_band, today=[bar("09:15", v=10**6)], dly=daily(DAYS, 300.0),
                       require_circuit_data=False)
        self.assertEqual(self.check(r, "circuit")["status"], "not_required")
        self.assertNotIn("circuit", r["failed"])

    def test_every_failure_has_value_threshold_detail(self):
        r = self.run_e(member=dict(self.member, series="BE"), q=quote(price=10.0, lo=8.0, up=12.0),
                       dly=daily(DAYS, 10.0, 10), counts={"expected": 10, "no_trade": 9})
        for c in r["checks"]:
            if c["status"] != "pass":
                self.assertTrue(c["detail"])
                self.assertIn("threshold", c)
        self.assertEqual(set(r["failed"]), {"series", "min_price", "avg_daily_traded_value",
                                            "avg_daily_volume", "current_traded_value",
                                            "no_trade_fraction"})


class SyntheticDatasetTests(unittest.TestCase):
    EXPECT = {   # symbol: (data quality, eligibility, failed eligibility checks)
        "SYN-NORMAL": ("ok", "eligible", []),
        "SYN-TREND-UP": ("ok", "eligible", []),
        "SYN-LOW-LIQUIDITY": ("ok", "ineligible", ["current_traded_value", "no_trade_fraction"]),
        "SYN-MISSING-BARS": ("missing_provider_data", "eligible", []),
        "SYN-STALE": ("missing_provider_data", "eligible", []),
        "SYN-INVALID-OHLC": ("invalid_ohlc", "eligible", []),
        "SYN-ILLIQUID": ("ok", "ineligible", ["min_price", "avg_daily_traded_value",
                                              "avg_daily_volume", "current_traded_value"]),
        "SYN-SERIES-BE": ("ok", "ineligible", ["series", "mis"]),   # no MIS by construction (v4)
        "SYN-SERIES-RR": ("ok", "ineligible", ["series", "mis"]),   # no MIS by construction (v4)
        "SYN-UPPER-CIRCUIT": ("ok", "ineligible", ["circuit"]),
    }

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        S.generate(cls.tmp / "ds", "ds", 7, END, CAL)
        cls.rp = ReplayProvider.open(cls.tmp / "ds")
        members = [{"symbol": i["symbol"], "series": i["series"], "instrument_key": i["instrument_key"]}
                   for i in cls.rp.manifest["instruments"]]
        cls.report = A.assess_members(members, cls.rp.cache, cls.rp, at("12:00"), CAL, CFG)
        cls.by = {r["symbol"]: r for r in cls.report["results"]}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_expected_outcomes(self):
        for sym, (dq, el, failed) in self.EXPECT.items():
            r = self.by[sym]
            self.assertEqual((r["data_quality"]["status"], r["trading_eligibility"]["status"],
                              r["trading_eligibility"]["failed"]), (dq, el, failed), sym)
            self.assertEqual(r["candidate_ready"], dq == "ok" and el == "eligible", sym)
        self.assertIn("stale_quote", self.by["SYN-STALE"]["data_quality"]["failed"])

    def test_zero_volume_intervals_are_no_trade_not_missing(self):
        iv = self.by["SYN-LOW-LIQUIDITY"]["data_quality"]["intervals"]["counts"]
        self.assertGreater(iv["no_trade"], 5)
        self.assertEqual((iv["missing_provider_data"], iv["unknown"]), (0, 0))

    def test_missing_bars_named_with_evidence(self):
        dq = self.by["SYN-MISSING-BARS"]["data_quality"]
        missing = dq["intervals"]["intervals"]["missing_provider_data"]
        self.assertTrue(1 <= len(missing) <= 3)
        self.assertIn("emits zero-volume bars", dq["intervals"]["evidence"][missing[0]])

    def test_same_source_without_declared_behaviour_gives_unknown(self):
        man = dict(self.rp.manifest)
        man.pop("source_behaviour")
        man["provenance"] = dict(man["provenance"], declarations={"emits_zero_volume_bars": None})
        rp = ReplayProvider(self.rp.cache, man)
        m = [{"symbol": "SYN-MISSING-BARS", "series": "EQ", "instrument_key": S.key_for("missing_bars")}]
        r = A.assess_members(m, rp.cache, rp, at("12:00"), CAL, CFG)["results"][0]
        self.assertEqual(r["data_quality"]["status"], "unknown_intervals")
        self.assertEqual(r["data_quality"]["intervals"]["counts"]["missing_provider_data"], 0)


class SameRulesTests(unittest.TestCase):
    def test_live_and_replay_identical(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            key = "NSE_EQ|INE002A01018"
            now = parse_ist("2026-11-27 11:00")
            member = [{"symbol": "RELIANCE", "series": "EQ", "instrument_key": key}]
            today = day_bars(D, n=21)
            q = Quote(key, "RELIANCE", today[-1].close, now - timedelta(seconds=20), 1, {}, 1.0, 80.0, 130.0, now)

            class Live(LiveLike):
                def quotes(self, keys, n):
                    return {key: q}

            cache = HistoryCache(tmp / "h", "real")
            W.prepare(Live(today), cache, [key], now, CAL, CFG)
            live = A.assess_members(member, cache, Live(today), now, CAL, CFG)

            class Replay(ReplayProvider):
                def quotes(self, keys, n):
                    return {key: q}
            rcache = HistoryCache(tmp / "r", "real")
            W.prepare(Live(today), rcache, [key], now, CAL, CFG)
            rcache.merge(key, 5, {D: day_bars(D)}, "upstox", parse_ist("2026-11-28 00:00"), CAL)
            # the replay reads the declaration that prepare recorded in the dataset manifest
            replay = A.assess_members(member, rcache, Replay.open(tmp / "r"), now, CAL, CFG)
            self.assertIs(live["emits_zero_volume_bars"], True)
            self.assertEqual((live["declaration_source"], replay["declaration_source"]),
                             ("config:upstox", "manifest"))
            lv, rv = same_rules_view(live["results"][0]), same_rules_view(replay["results"][0])
            self.assertEqual(lv, rv)
            self.assertEqual(lv["source_specific_failed"], ["corporate_actions", "mis", "series"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ConfigAndCliTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "config", self.root / "config")
        doc = {"years": {"2026": {"status": "provider", "holidays": {"2026-11-24": "x", "2026-11-10": "y"}}}}
        (self.root / "config" / "nse_holidays.json").write_text(json.dumps(doc))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_invalid_config_rejected(self):
        example = json.loads((ROOT / "config" / "scanner.example.json").read_text())
        for section, key, bad in (("eligibility", "max_no_trade_fraction", 1.5),
                                  ("eligibility", "current_value_check_from", "8:00"),
                                  ("eligibility", "daily_lookback_sessions", 31),
                                  ("quality", "provider_emits_zero_volume_bars", "yes"),
                                  ("quality", "provider_emits_zero_volume_bars", True),
                                  ("quality", "provider_emits_zero_volume_bars", {"upstox": "yes"}),
                                  ("eligibility", "allowed_series", "EQ")):
            doc = dict(example, **{section: dict(example[section], **{key: bad})})
            (self.root / "config" / "scanner.json").write_text(json.dumps(doc))
            with self.assertRaises(ConfigError, msg=key):
                load_scanner_settings(Paths(self.root))

    def test_cli_replay_universe_with_audit(self):
        run("synthetic", "generate", "--name", "q", "--seed", "7", "--end", "2026-11-27",
            "--scenarios", "normal,series_rr", root=self.root)
        ds = str(self.root / "data" / "synthetic" / "q")
        code, out = run("quality", "--universe", "--replay", ds, "--now", "2026-11-27 12:00", "--brief",
                        root=self.root)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["data"]["summary"]["candidate_ready"], 1)
        audit = json.loads(Path(out["data"]["audit_file"]).read_text())
        rr = next(r for r in audit["results"] if r["symbol"] == "SYN-SERIES-RR")
        self.assertEqual(rr["trading_eligibility"]["failed"], ["series", "mis"])   # RR: no MIS by construction
        self.assertTrue(any(c["status"] == "pass" for c in rr["trading_eligibility"]["checks"]))  # full audit
        brief = next(r for r in out["data"]["results"] if r["symbol"] == "SYN-SERIES-RR")
        self.assertTrue(all(c["status"] != "pass" for c in brief["trading_eligibility"]["checks"]))

    def test_live_universe_refused(self):
        code, out = run("quality", "--universe", root=self.root)
        self.assertEqual(code, 2)
        self.assertIn("--replay", out["errors"][0])


if __name__ == "__main__":
    unittest.main()


class SourceDeclarationTests(unittest.TestCase):
    class Named:
        def __init__(self, name, manifest=None):
            self.name, self.manifest = name, manifest

    def test_config_declares_upstox_only(self):
        self.assertEqual(CFG["quality"]["provider_emits_zero_volume_bars"], {"upstox": True})
        self.assertIs(A.emits_zero_volume_bars(self.Named("upstox"), CFG), True)
        for other in ("replay:real", "replay:synthetic", "some_other_broker", "Upstox"):
            self.assertIsNone(A.emits_zero_volume_bars(self.Named(other), CFG), other)

    def test_recorded_provenance_wins_and_replays_never_read_config(self):
        p = self.Named("upstox")
        p.provenance = {"declarations": {"emits_zero_volume_bars": False}}
        self.assertEqual(A.declaration(p, CFG), (False, "manifest"))
        cfg = dict(CFG, quality=dict(CFG["quality"], provider_emits_zero_volume_bars={"replay:real": True}))
        self.assertEqual(A.declaration(self.Named("replay:real"), cfg),
                         (None, "none (replay without provenance)"))

    def test_null_config_is_unknown_for_every_provider(self):
        cfg = dict(CFG, quality=dict(CFG["quality"], provider_emits_zero_volume_bars=None))
        self.assertIsNone(A.emits_zero_volume_bars(self.Named("upstox"), cfg))

    def test_real_replay_without_manifest_is_refused(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            with self.assertRaises(ProvenanceError):
                ReplayProvider.open(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
