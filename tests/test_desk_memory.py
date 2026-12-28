"""AI desk contract, append-only memory and fail-closed eligibility. Offline."""
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from nse_trader.clock import IST
from nse_trader.desk import contract as C
from nse_trader.desk import eligibility as EL
from nse_trader.desk import memory as M
from nse_trader.live import thresholds as T
from nse_trader.reference.permissions import Registry
from tests.desk_fixtures import enter, simple
from tests.paper_test_config import REAL_PAPER, make_folder

NOW = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
REVIEW = {f: "x" for f in M.REVIEW_FIELDS} | {"cause": "normal_uncertainty"}
RULES = {"min_price": 50, "min_avg_daily_traded_value": 1e7}
POLICY = {"circuit_room_pct": 1.0}
PREV = date(2026, 12, 28)
COLS = T.load_current(REAL_PAPER, "ai_desk")["doc"]["eligibility"]["surveillance"]["columns"]
HEAD = "Symbol,Name,GSM,Long Term ASM,Short Term ASM,ESM"
OTHERS = ["L1,x,100,4,100,100", "S1,x,100,100,2,100", "G1,x,0,100,100,100", "E1,x,100,100,100,1"]
DAILY = {"current": True, "avg_traded_value_20d": 5e8}


def trade(i, net=10.0, label="PAPER (simulated)", book="intraday"):
    return {"id": i, "closed_at": NOW.isoformat(), "book": book, "symbol": "AAA", "label": label, "net_pnl": net,
            "r_multiple": net / 100}


class ContractTests(unittest.TestCase):
    def test_valid(self):
        for d in (enter(), enter(kind="breakout", level=1000.0), enter(target=None, exit_plan="trail by hand"),
                  simple("wait", None), simple("exit"), simple("modify", stop=5.0), simple("cancel", plan_id="D")):
            self.assertEqual(C.validate(d), [], d)

    def test_every_reasoning_field_is_required(self):
        for f in ("setup", "attention", "why_now", "entry", "stop", "expires_at", "thesis", "alternatives", "reason",
                  "change_mind", "market_context", "evidence", "symbol", "book"):
            d = enter()
            del d[f]
            self.assertTrue(C.validate(d), f)
        for f in C.THESIS:
            d = enter()
            del d["thesis"][f]
            self.assertTrue(C.validate(d), f)

    def test_bad_values(self):
        for d in (None, [], {}, {"action": "sell"}, enter(stop=float("nan")), enter(stop=True), enter(max_price=-1),
                  enter(quantity=5), enter(target=1000.0), enter(kind="breakout"), simple("modify"),
                  enter(kind="breakout", level=1002.0)):
            self.assertTrue(C.validate(d), d)


class MemoryTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.m = M.Memory(Path(t.name) / "m.db")
        self.addCleanup(self.m.close)

    def test_append_only(self):
        d = self.m.add_decision(enter(), now=NOW)
        self.m.add_result(d, "accepted", {}, now=NOW)
        for sql in ("UPDATE decisions SET doc='{}'", "DELETE FROM decisions", "DELETE FROM results"):
            with self.assertRaises(sqlite3.DatabaseError):
                self.m.db.execute(sql)
        self.assertEqual(self.m.decisions(symbol=enter()["symbol"])[0]["results"][0]["status"], "accepted")

    def test_evidence_must_be_fresh_and_for_the_stock(self):
        a = self.m.add_evidence("stock", {"x": 1}, now=NOW, symbol="AAA")
        k = self.m.add_evidence("market", {"x": 1}, now=NOW)

        def bad(ids, sym="AAA", t=NOW):
            return self.m.evidence_problems(ids, symbol=sym, now=t, max_age_minutes=15, need_stock=True)
        self.assertEqual(bad([a, k]), [])
        self.assertTrue(bad([k]))
        self.assertTrue(bad([a], "BBB"))
        self.assertTrue(bad([a], t=NOW + timedelta(minutes=16)))
        self.assertTrue(bad([a, "E-none"]))

    def test_trade_once_review_once_lessons_need_reviews(self):
        self.assertTrue(self.m.add_trade(trade("D1")))
        self.assertFalse(self.m.add_trade(trade("D1", 999.0)))
        self.assertEqual(self.m.trades()[0]["net_pnl"], 10.0)
        with self.assertRaises(M.MemoryError_):
            self.m.add_note("lesson", "x", now=NOW, book="intraday", refs=["D1"])
        with self.assertRaises(M.MemoryError_):
            self.m.add_review("D1", dict(REVIEW, cause="luck"), now=NOW)
        self.m.add_review("D1", REVIEW, now=NOW)
        with self.assertRaises(M.MemoryError_):
            self.m.add_review("D1", REVIEW, now=NOW)
        self.m.add_note("lesson", "x", now=NOW, book="intraday", refs=["D1"])
        self.assertEqual(self.m.trades(unreviewed=True), [])

    def test_performance_keeps_books_and_synthetic_apart(self):
        for t in (trade("1"), trade("2", -30.0), trade("3", 500.0, label="SYNTHETIC"), trade("4", 70.0, book="swing")):
            self.m.add_trade(t)
        p = self.m.performance("intraday")["by_setup"]["all"]
        self.assertEqual((p["trades"], p["wins"], p["net_pnl"], p["mean_r"]), (2, 1, -20.0, -0.1))
        self.assertIn("too small", p["sample"])


class EligibilityTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.rt = Path(t.name)

    def instruments(self, day="2026-12-29", **kw):
        row = {c: ["VERIFIED", ""] for c in ("series", "security_type", "mis", "suspension")}
        row["circuit"] = {"lower": 90.0, "upper": 110.0, "derivatives": False}
        row.update(kw)
        EL._write(EL.folder(self.rt) / f"instruments-{day}.json", {"day": day, "rows": {"AAA": row}})

    def registry(self, **uses):
        u = {"automated_retrieval": True, "local_storage": True, "personal_backtesting": False, "redistribution": False,
             "paper_trading": True, **uses}
        return Registry.from_records([{
            "permission_id": "p", "licensor": "TEST", "basis": "licence", "datasets": [EL.DATASET], "coverage_from": None,
            "coverage_to": None, "uses": {k: v for k, v in u.items() if v is not None},
            "post_expiry_use": {k: None for k in ("local_storage", "personal_backtesting", "redistribution")},
            "granted_on": "2026-12-01", "valid_from": "2026-12-01", "expires_on": "2027-01-31",
            "evidence": {"kind": "other", "description": "synthetic test record", "sha256": "0" * 64, "file": None},
            "recorded_at": "2026-12-01T10:00:00+05:30", "recorded_by": "user", "revoked": None}], self.rt)

    def lists(self, aaa="100,100,100,100", name="REG1_IND281226.csv", rows=None, head=HEAD, **kw):
        f = self.rt / "desk" / "surveillance-inbox" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("\n".join([head] + (rows if rows is not None else [f"AAA,x,{aaa}"] + OTHERS)), encoding="utf-8")
        a = dict(permission_id="p", registry=self.registry(), columns=COLS, universe={"AAA"}, min_coverage_pct=98.0,
                 previous_session=PREV, now=NOW)
        a.update(kw)
        if a.pop("by_hand", False):
            return EL.import_surveillance(self.rt, f, automated=False, **a)
        return EL.pick_up(self.rt, **a)

    def assess(self, now=NOW, price=100.0, daily=DAILY, symbol="AAA"):
        return EL.Evidence(self.rt).assess(symbol, book="intraday", price=price, daily=daily, rules=RULES, policy=POLICY,
                                           now=now)

    def test_all_evidence_verified(self):
        self.instruments()
        self.lists()
        self.assertEqual(self.assess()["failures"], [])

    def test_every_gap_refuses(self):
        self.assertFalse(self.assess()["eligible"])                             # nothing at all
        self.instruments()
        self.assertIn("surveillance", self.assess()["failures"][0])             # U2: lists missing
        self.lists()
        self.assertFalse(self.assess(now=NOW + timedelta(days=1))["eligible"])  # yesterday's evidence
        self.assertFalse(self.assess(price=None)["eligible"])
        self.assertFalse(self.assess(price=109.5)["eligible"])                  # near the upper limit
        self.assertFalse(self.assess(daily=None)["eligible"])
        self.assertFalse(self.assess(daily=dict(DAILY, current=False))["eligible"])
        self.assertFalse(self.assess(symbol="BBB")["eligible"])
        for kw in ({"mis": ["UNKNOWN", ""]}, {"suspension": ["BLOCKED", ""]}, {"series": ["STALE", ""]},
                   {"circuit": {"lower": 90.0, "upper": 110.0, "derivatives": True}},
                   {"circuit": {"lower": 90.0, "upper": 110.0, "derivatives": None}},
                   {"circuit": {"lower": None, "upper": 110.0, "derivatives": False}}):
            self.instruments(**kw)
            self.assertFalse(self.assess()["eligible"], kw)

    def test_each_measure_blocks(self):
        self.instruments()
        for v, m in (("0,100,100,100", "GSM"), ("100,1,100,100", "ASM-LT"), ("100,100,1,100", "ASM-ST"),
                     ("100,100,100,2", "ESM")):
            self.lists(v)
            self.assertIn(m, self.assess()["failures"][0])

    def test_stock_missing_from_the_file_is_unknown_not_clean(self):
        self.instruments()
        self.lists(universe={"AAA", "NEW"}, min_coverage_pct=50.0)
        EL._write(EL.folder(self.rt) / "instruments-2026-12-29.json", {"day": "2026-12-29", "rows": {
            "NEW": {**{c: ["VERIFIED", ""] for c in ("series", "security_type", "mis", "suspension")},
                    "circuit": {"lower": 90.0, "upper": 110.0, "derivatives": False}}}})
        self.assertIn("surveillance UNKNOWN", self.assess(symbol="NEW")["failures"][0])

    def test_old_format_evidence_is_not_accepted(self):
        self.instruments()
        EL._write(EL.folder(self.rt) / "surveillance-2026-12-29.json", {"day": "2026-12-29", "lists": {}})
        self.assertFalse(self.assess()["eligible"])

    def test_needs_a_recorded_permission(self):
        bad = [dict(permission_id=None), dict(permission_id="other"), dict(registry=self.registry(paper_trading=None)),
               dict(registry=self.registry(local_storage=False)), dict(registry=self.registry(automated_retrieval=False)),
               dict(now=NOW.replace(year=2027, month=2, day=26), previous_session=PREV)]
        for kw in bad:
            with self.assertRaises(EL.EvidenceError):
                self.lists(**kw)
        self.assertEqual(self.lists(by_hand=True, registry=self.registry(automated_retrieval=False))["automated"], False)
        self.assertFalse((EL.folder(self.rt) / "surveillance-2027-02-26.json").exists())

    def test_incomplete_or_strange_files_are_refused_whole(self):
        for kw in (dict(name="REG1_IND271226.csv"), dict(name="REG1_IND301226.csv"), dict(name="gsm.csv"),
                   dict(rows=OTHERS), dict(rows=["AAA,x,100,100,100,100"]), dict(rows=[]), dict(aaa="7,100,100,100"),
                   dict(aaa=",100,100,100"), dict(aaa="100,100,100"), dict(head=HEAD.replace("ESM", "Other")),
                   dict(head=HEAD + ",GSM"), dict(universe=set()),
                   dict(rows=["AAA,x,100,100,100,100", "AAA,x,1,100,100,100"] + OTHERS)):
            for f in (self.rt / "desk").rglob("*.csv"):
                f.unlink()
            with self.assertRaises(EL.EvidenceError, msg=str(kw)):
                self.lists(**kw)
        self.assertFalse(EL.folder(self.rt).exists())

    def test_an_older_file_never_replaces_a_newer_one(self):
        self.lists(name="REG1_IND291226.csv")
        with self.assertRaisesRegex(EL.EvidenceError, "newer"):
            self.lists(by_hand=True)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.f = make_folder(Path(t.name))

    def test_change_writes_a_locked_new_version_and_keeps_the_old(self):
        r = T.new_version(self.f, "ai_desk", {"books.intraday.max_entries_per_day": 4}, "fewer trades", NOW.isoformat())
        self.assertEqual((r["ref"], r["doc"]["books"]["intraday"]["max_entries_per_day"]), ("ai_desk@3", 4))
        self.assertEqual(T.load(self.f, "ai_desk", 2)["doc"]["books"]["intraday"]["max_entries_per_day"], 6)
        self.assertEqual(r["doc"]["change"]["values"][0], {"path": "books.intraday.max_entries_per_day", "from": 6,
                                                           "to": 4})

    def test_bad_changes_write_nothing(self):
        for c, why in (({"books.swing.enabled": True}, "x"), ({"books.intraday.max_entries_per_day": 0}, "x"),
                       ({"books.intraday.max_entries_per_day": 2.5}, "x"), ({"radar.typo": 1}, "x"), ({"radar": 1}, "x"),
                       ({"books.intraday.square_off": "15:40"}, "x"), ({"radar.reversal.min_drawdown_pct": "a"}, "x"),
                       ({}, "x"), ({"radar.reversal.min_drawdown_pct": 20}, " ")):
            with self.assertRaises(T.PaperConfigError, msg=str(c)):
                T.new_version(self.f, "ai_desk", c, why, NOW.isoformat())
        self.assertEqual(T.load_current(self.f, "ai_desk")["ref"], "ai_desk@2")
        self.assertFalse((self.f / "ai_desk.v3.json").exists())

    def test_every_provisional_value_has_a_reason(self):
        d = T.load_current(REAL_PAPER, "ai_desk")["doc"]
        self.assertTrue(all(len(w) > 20 for w in d["provisional"].values()))


if __name__ == "__main__":
    unittest.main()
