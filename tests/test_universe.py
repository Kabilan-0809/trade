"""Nifty 500 universe: parsing, validation, ISIN mapping, persistence, CLI.

Offline only. The fixture uses real ISINs (valid check digits) in the exact
column layout of NSE's ind_nifty500list.csv, as observed live 2026-12-03.
"""

import gzip
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from nse_trader import universe as U
from nse_trader.brokers.upstox import instruments
from nse_trader.clock import parse_ist
from nse_trader.config import ConfigError, Paths, load_scanner_settings

from tests.test_cli import ROOT, run

NOW = parse_ist("2026-12-03 08:00")

MEMBERS = [
    ("360 ONE WAM Ltd.", "Financial Services", "360ONE", "EQ", "INE466L01038"),
    ("Reliance Industries Ltd.", "Oil Gas & Consumable Fuels", "RELIANCE", "EQ", "INE002A01018"),
    ("Mahindra & Mahindra Ltd.", "Automobile and Auto Components", "M&M", "EQ", "INE101A01026"),
    ("Bajaj Auto Ltd.", "Automobile and Auto Components", "BAJAJ-AUTO", "EQ", "INE917I01010"),
    ("Infosys Ltd.", "Information Technology", "INFY", "EQ", "INE009A01021"),
    ("eClerx Services Ltd.", "Services", "ECLERX", "EQ", "INE738I01010"),
]
CFG = {"index": "NIFTY500", "expected_count": 6, "min_count": 5, "max_count": 7,
       "max_unmapped": 1, "max_age_days": 35}


def csv_bytes(rows=MEMBERS, header="Company Name,Industry,Symbol,Series,ISIN Code", bom=True):
    lines = [header] + [",".join(f'"{v}"' if "," in v else v for v in r) for r in rows]
    text = "\r\n".join(lines) + "\r\n"
    return (("﻿" if bom else "") + text).encode("utf-8")


def isin_map(rows=MEMBERS, drop=()):
    return {r[4]: (f"NSE_EQ|{r[4]}", r[2]) for r in rows if r[2] not in drop}


class IsinTests(unittest.TestCase):
    def test_valid_and_invalid(self):
        for good in ("INE002A01018", "INE466L01038", "US0378331005"):
            self.assertTrue(U.isin_valid(good), good)
        for bad in ("INE002A01019", "INE002A0101", "ine002a01018", "", "IN!002A01018"):
            self.assertFalse(U.isin_valid(bad), bad)


class ParseTests(unittest.TestCase):
    def test_parses_bom_crlf_and_blank_lines(self):
        raw = csv_bytes() + b"\r\n,,,,\r\n"
        members, warnings = U.parse_csv(raw)
        self.assertEqual([m["symbol"] for m in members][:3], ["360ONE", "RELIANCE", "M&M"])
        self.assertEqual(members[1]["isin"], "INE002A01018")
        self.assertEqual(warnings, [])

    def test_header_spacing_and_case_tolerated(self):
        raw = csv_bytes(header=" company name ,INDUSTRY,Symbol, Series ,ISIN code", bom=False)
        self.assertEqual(len(U.parse_csv(raw)[0]), 6)

    def test_missing_column_rejected(self):
        with self.assertRaisesRegex(U.UniverseError, "isin code"):
            U.parse_csv(b"Company Name,Industry,Symbol,Series\nA,B,C,EQ\n")

    def test_bad_isin_duplicate_and_empty_symbol_rejected(self):
        rows = MEMBERS + [("Dup", "X", "INFY", "EQ", "INE009A01021"),
                          ("Bad", "X", "BAD", "EQ", "INE000000000"),
                          ("Nameless", "X", "", "EQ", "INE062A01020")]
        with self.assertRaises(U.UniverseError) as ctx:
            U.parse_csv(csv_bytes(rows))
        msg = str(ctx.exception)
        for part in ("duplicate symbol INFY", "duplicate ISIN INE009A01021",
                     "invalid ISIN 'INE000000000'", "empty symbol"):
            self.assertIn(part, msg)

    def test_non_eq_series_warns(self):
        rows = MEMBERS[:5] + [("eClerx", "Services", "ECLERX", "BE", "INE738I01010")]
        _, warnings = U.parse_csv(csv_bytes(rows))
        self.assertEqual(warnings, ["ECLERX: series 'BE' (not EQ)"])

    def test_not_utf8_rejected(self):
        with self.assertRaises(U.UniverseError):
            U.parse_csv(b"\xff\xfe\x00bad")


class CountAndMappingTests(unittest.TestCase):
    def test_count_bounds(self):
        self.assertEqual(U.check_count(6, CFG), [])
        self.assertEqual(U.check_count(5, CFG), ["5 constituents (expected 6)"])
        with self.assertRaises(U.UniverseError):
            U.check_count(4, CFG)

    def test_mapping_by_isin_with_symbol_mismatch_warning(self):
        members, _ = U.parse_csv(csv_bytes())
        m = isin_map()
        m["INE009A01021"] = ("NSE_EQ|INE009A01021", "INFOSYS")   # renamed at broker
        out, unmapped, warnings = U.map_keys(members, m, max_unmapped=0)
        self.assertEqual(unmapped, [])
        self.assertEqual(out[1]["instrument_key"], "NSE_EQ|INE002A01018")
        self.assertEqual(warnings, ["INFY: broker lists ISIN INE009A01021 as 'INFOSYS'"])

    def test_unmapped_allowed_up_to_limit(self):
        members, _ = U.parse_csv(csv_bytes())
        out, unmapped, warnings = U.map_keys(members, isin_map(drop={"ECLERX"}), 1)
        self.assertEqual(unmapped, ["ECLERX"])
        self.assertIsNone(out[-1]["instrument_key"])
        self.assertIn("no instrument key for: ECLERX", warnings)
        with self.assertRaisesRegex(U.UniverseError, "instrument master"):
            U.map_keys(members, isin_map(drop={"ECLERX", "INFY"}), 1)

    def test_upstox_keys_by_isin_prefers_eq_and_ignores_other_segments(self):
        rows = [
            {"segment": "NSE_EQ", "instrument_type": "BE", "isin": "INE002A01018",
             "instrument_key": "NSE_EQ|BE", "trading_symbol": "RELIANCE"},
            {"segment": "NSE_EQ", "instrument_type": "EQ", "isin": "INE002A01018",
             "instrument_key": "NSE_EQ|INE002A01018", "trading_symbol": "RELIANCE"},
            {"segment": "NSE_EQ", "instrument_type": "BE", "isin": "INE002A01018",
             "instrument_key": "NSE_EQ|BE2", "trading_symbol": "RELIANCE"},
            {"segment": "NSE_FO", "isin": "INE009A01021", "instrument_key": "NSE_FO|1",
             "trading_symbol": "INFY FUT"},
        ]
        self.assertEqual(instruments.keys_by_isin(rows),
                         {"INE002A01018": ("NSE_EQ|INE002A01018", "RELIANCE")})


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_build_save_load_roundtrip(self):
        raw = csv_bytes()
        snap = U.build_snapshot(raw, "test", NOW, isin_map(), CFG)
        self.assertEqual((snap["count"], snap["mapped"]), (6, 6))
        self.assertEqual(snap["fetched_at"], "2026-12-03T08:00:00+05:30")
        self.assertEqual(len(snap["sha256"]), 64)
        U.save(snap, raw, self.dir)
        self.assertEqual(U.load(self.dir), snap)
        self.assertEqual((self.dir / U.RAW_FILE).read_bytes(), raw)
        self.assertEqual(list(self.dir.glob("*.tmp")), [])

    def test_rejected_file_keeps_previous_universe(self):
        good = U.build_snapshot(csv_bytes(), "test", NOW, isin_map(), CFG)
        U.save(good, csv_bytes(), self.dir)
        with self.assertRaises(U.UniverseError):
            U.build_snapshot(csv_bytes(MEMBERS[:2]), "test", NOW, isin_map(), CFG)
        self.assertEqual(U.load(self.dir)["count"], 6)

    def test_load_missing_or_corrupt(self):
        with self.assertRaisesRegex(U.UniverseError, "universe refresh"):
            U.load(self.dir)
        (self.dir / U.SNAPSHOT_FILE).write_text('{"index": "NIFTY500"}')
        with self.assertRaisesRegex(U.UniverseError, "lacks"):
            U.load(self.dir)

    def test_age(self):
        snap = {"fetched_at": "2026-12-03T08:00:00+05:30"}
        self.assertEqual(U.age(snap, parse_ist("2027-01-07 08:00"), 35)["status"], "fresh")
        self.assertEqual(U.age(snap, parse_ist("2027-01-07 08:01"), 35)["status"], "stale")
        self.assertEqual(U.age(snap, parse_ist("2026-12-02 08:00"), 35)["status"], "from_future")


class FetchTests(unittest.TestCase):
    """Per-source permission gating is tested in tests/test_permissions.py."""

    @staticmethod
    def permitted(*urls):
        return [{"id": u, "url": u, "automated_retrieval": "permitted", "detail": "fixture"}
                for u in urls]

    def test_falls_back_to_second_source(self):
        calls = []

        def get(url):
            calls.append(url)
            if url == "a":
                raise TimeoutError("timed out")
            return b"data"
        self.assertEqual(U.fetch(self.permitted("a", "b"), get), (b"data", "b"))
        self.assertEqual(calls, ["a", "b"])

    def test_all_sources_fail(self):
        def get(url):
            raise OSError("refused")
        with self.assertRaisesRegex(U.UniverseError, "universe import"):
            U.fetch(self.permitted("a", "b"), get)

    def test_official_sources(self):
        self.assertTrue(all(s["url"].endswith("/ind_nifty500list.csv") for s in U.SOURCES))


class ScannerConfigTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "config").mkdir()
        self.paths = Paths(self.root)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_example_config_valid(self):
        cfg, _ = load_scanner_settings(Paths(ROOT))
        self.assertEqual(cfg["universe"]["expected_count"], 500)
        self.assertRegex(cfg["version"], r"^\d+\.\d+\.\d+$")

    def test_invalid_configs_rejected(self):
        bad = [
            {"universe": CFG},                                        # no version
            {"version": "1", "universe": dict(CFG, max_age_days=-1)},
            {"version": "1", "universe": dict(CFG, min_count=8)},
            {"version": "1", "universe": dict(CFG, expected_count=True)},
        ]
        for doc in bad:
            self.paths.scanner_settings.write_text(json.dumps(doc))
            with self.assertRaises(ConfigError, msg=doc):
                load_scanner_settings(self.paths)


class UniverseCliTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "config", self.root / "config")
        example = json.loads((ROOT / "config" / "scanner.example.json").read_text())
        (self.root / "config" / "scanner.json").write_text(
            json.dumps(dict(example, version="test-1", universe=CFG)))
        inst = self.root / "data" / "instruments" / "NSE.json.gz"
        inst.parent.mkdir(parents=True)
        rows = [{"segment": "NSE_EQ", "instrument_type": "EQ", "isin": r[4],
                 "instrument_key": f"NSE_EQ|{r[4]}", "trading_symbol": r[2]} for r in MEMBERS]
        with gzip.open(inst, "wt", encoding="utf-8") as fh:
            json.dump(rows, fh)
        self.csv = self.root / "ind_nifty500list.csv"
        self.csv.write_bytes(csv_bytes())

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_import_then_show(self):
        code, out = run("universe", "import", "--file", str(self.csv),
                        "--now", "2026-12-03 08:00", root=self.root)
        self.assertEqual(code, 0, out)
        self.assertEqual((out["data"]["count"], out["data"]["mapped"]), (6, 6))
        self.assertEqual(out["data"]["source"], "file:ind_nifty500list.csv")
        self.assertEqual(out["data"]["config_version"], "test-1")

        code, out = run("universe", "show", "--symbols", "m&m,NOPE",
                        "--now", "2026-12-04 08:00", root=self.root)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["data"]["age"]["status"], "fresh")
        self.assertEqual(out["data"]["members"][0]["instrument_key"], "NSE_EQ|INE101A01026")
        self.assertTrue(any("NOPE" in w for w in out["warnings"]))

        code, out = run("universe", "show", "--now", "2027-02-01 08:00", root=self.root)
        self.assertEqual(code, 1)
        self.assertEqual(out["data"]["age"]["status"], "stale")

    def test_show_without_universe_is_error(self):
        code, out = run("universe", "show", root=self.root)
        self.assertEqual(code, 2)
        self.assertIn("universe refresh", out["errors"][0])

    def test_import_needs_file_and_instrument_master(self):
        code, out = run("universe", "import", root=self.root)
        self.assertEqual(code, 2)
        (self.root / "data" / "instruments" / "NSE.json.gz").unlink()
        code, out = run("universe", "import", "--file", str(self.csv), root=self.root)
        self.assertEqual(code, 2)
        self.assertIn("instruments refresh", out["errors"][0])


if __name__ == "__main__":
    unittest.main()
