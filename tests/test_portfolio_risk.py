"""Phase 4: portfolio accounting, sizing, the deterministic risk manager, allocation,
daily loss, kill switch, restart-safe state and reconciliation. SYNTHETIC inputs only."""

from __future__ import annotations

import copy
import inspect
import json
import random
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from nse_trader.config import Paths
from nse_trader.marketdata.models import Candle
from nse_trader.portfolio import book as B
from nse_trader.portfolio import risk as K
from nse_trader.portfolio import store as ST
from nse_trader.strategy import spec as S
from tests.strategy_fixtures import TODAY, at
from tests.test_strategy_phase3 import BASE, REAL

PORT = BASE["portfolio@2"]["doc"]
T = at(TODAY, 11, 0)
STRATS = ["momentum_continuation", "vwap_reversal"]


def port(**limits):
    p = copy.deepcopy(PORT)
    p["limits"].update(limits)
    return p


def prior(vol=1_000_000, n=5, t=T, key_bar_volume=None):
    out = [Candle(t - timedelta(minutes=n - i), 100, 100, 100, 100, vol, 0.0, 1, True) for i in range(n)]
    if key_bar_volume is not None:      # the entry bar itself (must be ignored)
        out.append(Candle(t, 100, 100, 100, 100, key_bar_volume, 0.0, 1, True))
    return out


def signal(key, side="long", eligible=True, trad="ASSUMED", el=True, failures=None):
    s = {"signal": True, "side": side, "key": key, "tradability": trad, "labels": [], "entry_at": T,
         "execution_uncertainties": []}
    if el:
        s["eligibility"] = {"side": side, "eligible": eligible, "failures": failures or []}
    return s


def cand(key, *, side="long", price=100.0, stop=None, rank=1, strategy="momentum_continuation", **sigkw):
    stop = stop if stop is not None else (price - 2.5 if side == "long" else price + 2.5)
    return {"intent_id": K.intent_id(strategy, key, T), "strategy": strategy, "key": key, "symbol": key.split("|")[1],
            "side": side, "reference_price": price, "stop": stop, "rank": rank, "entry_at": T,
            "signal": signal(key, side, **sigkw)}


def mkbook(mode="historical", capital=1_000_000.0, strategies=STRATS):
    b = B.new_book(book_id="t1", mode=mode, strategies=strategies, initial_capital=capital,
                   metadata={"test": True}, created_at=at(TODAY, 9, 0))
    B.start_day(b, TODAY, at(TODAY, 9, 0))
    return b


def hold(b, key, side="long", qty=100, price=100.0, stop=None, strategy="momentum_continuation"):
    stop = stop if stop is not None else (price - 2.5 if side == "long" else price + 2.5)
    return B.open_position(b, intent_id=f"x|{key}", key=key, symbol=key.split("|")[1], side=side,
                           strategy=strategy, qty=qty, fill={"price": price, "raw_price": price, "time": T},
                           stop=stop, target=None, charges={"total": 0.0}, at=T, tradability="ASSUMED", labels=[])


def decide(b, c, p=PORT, kill=False, bars=None, reserved=()):
    return K.evaluate_entry(b, c, portfolio=p, now=T, kill_switch=kill, prior_1m=bars if bars is not None else prior(),
                            reserved=reserved)


class SizingTests(unittest.TestCase):
    def test_01_quantity_from_risk_budget_and_stop_distance(self):
        d = decide(mkbook(), cand("S|AAA", price=100.0, stop=97.5))
        self.assertTrue(d["accepted"], d["reasons"])
        self.assertEqual(d["qty"], 1000)               # floor(1,000,000 x 0.25 % / 2.5)
        self.assertEqual(d["binding"], "risk_budget")
        s = decide(mkbook(), cand("S|BBB", side="short", price=200.0, stop=203.0))
        self.assertEqual(s["qty"], 833)                # floor(2500 / 3)

    def test_02_insufficient_capital(self):
        p = port(max_gross_exposure_pct=200.0)
        d = decide(mkbook(), cand("S|BIG", price=5000.0, stop=4999.0), p=p)
        self.assertEqual((d["qty"], d["binding"]), (200, "insufficient_capital"))   # 1x equity, no leverage
        # 3,000 capital: gross (200 %) still allows 1 share, capital (1x) allows 0
        z = decide(mkbook(capital=3000.0), cand("S|BIG", price=5000.0, stop=4999.0), p=p)
        self.assertFalse(z["accepted"])
        self.assertEqual(z["constraints"]["gross_exposure_limit"], 1)
        self.assertIn("insufficient_capital", z["reasons"][0])

    def test_03_gross_exposure_limit(self):
        d = decide(mkbook(), cand("S|AAA", price=100.0, stop=99.9), p=port(max_gross_exposure_pct=50.0))
        self.assertEqual((d["qty"], d["binding"]), (5000, "gross_exposure_limit"))
        b = mkbook()
        hold(b, "S|H1", qty=9990, price=100.0, stop=99.99)       # 999,000 notional: 1,000 headroom
        h = decide(b, cand("S|AAA", price=100.0, stop=99.9))
        self.assertEqual(h["qty"], 10)
        self.assertIn(h["binding"], ("gross_exposure_limit", "insufficient_capital"))
        b2 = mkbook()
        hold(b2, "S|H2", qty=10000, price=100.0, stop=99.99)     # fully used
        z = decide(b2, cand("S|AAA", price=100.0, stop=99.9))
        self.assertFalse(z["accepted"])
        self.assertIn(z["binding"], ("gross_exposure_limit", "insufficient_capital"))

    def test_10_liquidity_cap_on_prior_bars_only(self):
        d = decide(mkbook(), cand("S|AAA"), bars=prior(vol=2000, key_bar_volume=10_000_000))
        self.assertEqual((d["qty"], d["binding"]), (200, "liquidity_cap"))   # 10 % of mean 2,000
        self.assertEqual(len(d["inputs"]["liquidity"]["bars"]), 5)
        few = decide(mkbook(), cand("S|AAA"), bars=prior(n=3))
        self.assertFalse(few["accepted"])
        self.assertIn("liquidity_unmeasurable", few["reasons"][0])
        tiny = decide(mkbook(), cand("S|AAA"), bars=prior(vol=5))
        self.assertFalse(tiny["accepted"])
        self.assertIn("liquidity_cap", tiny["reasons"][0])


class LimitTests(unittest.TestCase):
    def test_04_max_position_count(self):
        b = mkbook()
        for i, side in enumerate(["long", "long", "long", "short", "short"]):
            hold(b, f"S|P{i}", side=side, qty=10)
        d = decide(b, cand("S|NEW", side="short"))
        self.assertFalse(d["accepted"])
        self.assertTrue(any("max_open_positions" in r for r in d["reasons"]))

    def test_05_long_and_short_limits(self):
        b = mkbook()
        for i in range(3):
            hold(b, f"S|L{i}", qty=10)
        self.assertTrue(any("max_long_positions" in r for r in decide(b, cand("S|NEWL"))["reasons"]))
        self.assertTrue(decide(b, cand("S|NEWS", side="short"))["accepted"])
        b2 = mkbook()
        for i in range(3):
            hold(b2, f"S|S{i}", side="short", qty=10)
        self.assertTrue(any("max_short_positions" in r for r in decide(b2, cand("S|NS", side="short"))["reasons"]))

    def test_06_combined_open_risk(self):
        b = mkbook()
        hold(b, "S|R1", qty=3600, price=100.0, stop=97.5)          # open risk 9,000 of 10,000
        d = decide(b, cand("S|AAA", price=100.0, stop=97.5))
        self.assertEqual((d["qty"], d["binding"]), (400, "open_risk_limit"))
        hold(b, "S|R2", qty=400, price=100.0, stop=97.5)           # now 10,000
        z = decide(b, cand("S|BBB", price=100.0, stop=97.5))
        self.assertFalse(z["accepted"])
        self.assertIn("open_risk_limit", z["reasons"][0])

    def test_07_daily_loss_limit(self):
        b = mkbook()
        hold(b, "S|D1", qty=1000, price=100.0, stop=90.0)
        B.set_marks(b, {"S|D1": {"price": 95.0, "time": T.isoformat()}})   # -5,000: below the 10,000 limit
        self.assertFalse(B.check_daily_loss(b, PORT["limits"]["max_daily_loss_pct"], T)["breached"])
        B.set_marks(b, {"S|D1": {"price": 90.0, "time": T.isoformat()}})   # -10,000 = 1 %
        r = B.check_daily_loss(b, PORT["limits"]["max_daily_loss_pct"], T)
        self.assertTrue(r["breached"])
        d = decide(b, cand("S|AAA"))
        self.assertTrue(any("daily_loss_limit" in x for x in d["reasons"]))
        B.close_position(b, key="S|D1", fill={"price": 90.0, "raw_price": 90.0, "time": T}, reason="stop",
                         charges={"total": 0.0}, at=T)
        self.assertTrue(any("daily_loss_limit" in x for x in decide(b, cand("S|AAA"))["reasons"]))   # stays halted
        nxt = TODAY + timedelta(days=1)
        B.start_day(b, nxt, at(nxt, 9, 0))
        self.assertEqual(b["day_start_equity"], 990_000.0)
        self.assertEqual(B.active_halts(b), [])

    def test_unmarked_positions_fail_closed(self):
        b = mkbook()
        hold(b, "S|U1")
        b["marks"].pop("S|U1")
        d = decide(b, cand("S|AAA"))
        self.assertTrue(any("not marked" in x for x in d["reasons"]))
        self.assertIsNone(B.check_daily_loss(b, 1.0, T)["breached"])

    def test_08_duplicate_stock_positions(self):
        b = mkbook()
        hold(b, "S|DUP")
        d = decide(b, cand("S|DUP", strategy="vwap_reversal"))
        self.assertTrue(any("duplicate_position" in x for x in d["reasons"]))
        r = K.allocate(mkbook(), [cand("S|TWO", rank=1), cand("S|TWO", rank=1, strategy="vwap_reversal")],
                       portfolio=PORT, now=T, kill_switch=False, prior_1m_by_key={"S|TWO": prior()})
        self.assertEqual(len(r["accepted"]), 1)
        self.assertTrue(any("duplicate_position" in x for x in r["rejected"][0]["reasons"]))

    def test_09_no_pyramiding(self):
        b = mkbook()
        hold(b, "S|PY")
        with self.assertRaises(B.BookError):
            hold(b, "S|PY")
        self.assertFalse(decide(b, cand("S|PY"))["accepted"])
        bad = copy.deepcopy(PORT)
        bad["limits"]["pyramiding"] = True
        with self.assertRaises(S.SpecError):
            S.validate_portfolio(bad)

    def test_duplicate_intent_across_restart(self):
        b = mkbook()
        c = cand("S|INT")
        B.open_position(b, intent_id=c["intent_id"], key="S|INT", symbol="INT", side="long",
                        strategy="momentum_continuation", qty=10, fill={"price": 100.0, "raw_price": 100.0, "time": T},
                        stop=97.5, target=None, charges={"total": 0.0}, at=T, tradability="ASSUMED", labels=[])
        B.close_position(b, key="S|INT", fill={"price": 101.0, "raw_price": 101.0, "time": T}, reason="target",
                         charges={"total": 0.0}, at=T)
        self.assertTrue(any("duplicate_intent" in x for x in decide(b, c)["reasons"]))


class EligibilityGateTests(unittest.TestCase):
    def test_11_missing_eligibility(self):
        d = decide(mkbook(), cand("S|AAA", el=False))
        self.assertTrue(any("missing_eligibility" in x for x in d["reasons"]))
        c = cand("S|AAA")
        c["signal"]["signal"] = False
        self.assertTrue(any("missing_or_invalid_signal" in x for x in decide(mkbook(), c)["reasons"]))
        c = cand("S|AAA")
        c.pop("signal")
        self.assertFalse(decide(mkbook(), c)["accepted"])

    def test_12_missing_short_eligibility(self):
        d = decide(mkbook(), cand("S|SHT", side="short", eligible=False,
                                  failures=["short_selling UNKNOWN: no dated short-selling eligibility evidence"]))
        self.assertFalse(d["accepted"])
        self.assertTrue(d["reasons"][0].startswith("missing_short_eligibility"))
        wrong = cand("S|SHT", side="short")
        wrong["signal"]["eligibility"]["side"] = "long"
        self.assertFalse(decide(mkbook(), wrong)["accepted"])

    def test_paper_needs_verified_tradability(self):
        p = mkbook(mode="paper")
        self.assertTrue(any("VERIFIED" in x for x in decide(p, cand("S|AAA", trad="ASSUMED"))["reasons"]))
        self.assertTrue(decide(p, cand("S|AAA", trad="VERIFIED"))["accepted"])

    def test_no_live_book_and_no_override(self):
        with self.assertRaises(B.BookError):
            B.new_book(book_id="x", mode="live", strategies=STRATS, initial_capital=1.0, metadata={},
                       created_at=T)
        params = set(inspect.signature(K.evaluate_entry).parameters)
        self.assertFalse({p for p in params if "override" in p or "bypass" in p or "force" in p})
        with self.assertRaises(TypeError):
            K.evaluate_entry(mkbook(), cand("S|AAA"), portfolio=PORT, now=T, kill_switch=False, prior_1m=prior(),
                             override=True)
        bad = copy.deepcopy(PORT)
        bad["limits"]["disable_daily_loss"] = True
        with self.assertRaises(S.SpecError):
            S.validate_portfolio(bad)

    def test_strategy_not_in_book(self):
        b = mkbook(strategies=["vwap_reversal"])
        self.assertTrue(any("does not trade" in x for x in decide(b, cand("S|AAA"))["reasons"]))


class KillSwitchTests(unittest.TestCase):
    def test_13_kill_switch(self):
        b = mkbook()
        hold(b, "S|K1")
        d = decide(b, cand("S|AAA"), kill=True)
        self.assertFalse(d["accepted"])
        self.assertIn("kill_switch_active", d["reasons"][0])
        B.close_position(b, key="S|K1", fill={"price": 99.0, "raw_price": 99.0, "time": T}, reason="square_off",
                         charges={"total": 0.0}, at=T)                  # exits still work
        tmp = Path(tempfile.mkdtemp())
        try:
            paths = Paths(tmp)
            self.assertFalse(K.kill_switch_active(paths))
            paths.runtime.mkdir()
            paths.kill_switch.write_text("stop", encoding="utf-8")
            self.assertTrue(K.kill_switch_active(paths))
            self.assertTrue(paths.kill_switch.exists())                    # never deleted by the engine
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class RestartAndReconcileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_14_restart_with_existing_positions(self):
        b = mkbook(mode="paper")
        c = cand("S|RS", trad="VERIFIED")
        B.open_position(b, intent_id=c["intent_id"], key="S|RS", symbol="RS", side="long",
                        strategy="momentum_continuation", qty=50, fill={"price": 100.0, "raw_price": 100.0, "time": T},
                        stop=97.5, target=105.0, charges={"total": 12.5}, at=T, tradability="VERIFIED", labels=[])
        path = ST.save(b, self.root)
        again = ST.load(path)
        self.assertEqual(again, json.loads(json.dumps(b)))
        self.assertEqual(again["positions"]["S|RS"]["qty"], 50)
        self.assertAlmostEqual(B.equity(again), 1_000_000.0 - 12.5)
        self.assertTrue(any("duplicate" in x for x in decide(again, c)["reasons"]))
        self.assertEqual(ST.list_books(self.root), [("paper", path)])

    def test_tampered_or_corrupt_state_refused(self):
        b = mkbook()
        hold(b, "S|TP")
        path = ST.save(b, self.root)
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["book"]["positions"]["S|TP"]["qty"] = 999
        path.write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaisesRegex(B.BookError, "checksum"):
            ST.load(path)
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(B.BookError):
            ST.load(path)
        with self.assertRaises(B.BookError):
            ST.book_path(self.root, "paper", "../escape")

    def test_15_reconciliation_mismatch(self):
        b = mkbook()
        hold(b, "S|RC", qty=100)
        r = B.reconcile(b, [{"key": "S|RC", "side": "long", "qty": 90}], T, "paper fill ledger")
        self.assertFalse(r["ok"])
        self.assertEqual(r["mismatches"], [{"key": "S|RC", "book": ("long", 100), "source": ("long", 90)}])
        self.assertEqual(b["positions"]["S|RC"]["qty"], 100)          # never silently rewritten
        self.assertTrue(any("reconciliation_mismatch" in x for x in decide(b, cand("S|AAA"))["reasons"]))
        extra = B.reconcile(b, [{"key": "S|RC", "side": "long", "qty": 100}, {"key": "S|GHOST", "side": "short",
                                                                               "qty": 5}], T, "ledger")
        self.assertFalse(extra["ok"])
        ok = B.reconcile(b, [{"key": "S|RC", "side": "long", "qty": 100}], T, "ledger")
        self.assertTrue(ok["ok"])
        self.assertTrue(decide(b, cand("S|AAA"))["accepted"])

    def test_day_change_with_open_positions_refused(self):
        b = mkbook()
        hold(b, "S|OV")
        with self.assertRaises(B.BookError):
            B.start_day(b, TODAY + timedelta(days=1), T)


class AllocationTests(unittest.TestCase):
    def batch(self):
        # each wants 2,500 / 0.5 = 5,000 shares x 100 = 500,000 notional
        return [cand(f"S|C{i}", price=100.0, stop=99.5, rank=r) for i, r in ((1, 2), (2, 1), (3, 3))]

    def run_alloc(self, cands, b=None):
        return K.allocate(b or mkbook(), cands, portfolio=PORT, now=T, kill_switch=False,
                          prior_1m_by_key={c["key"]: prior() for c in cands})

    def test_16_simultaneous_signals_compete_for_capital(self):
        r = self.run_alloc(self.batch())
        self.assertEqual([d["symbol"] for d in r["accepted"]], ["C2", "C1"])     # ranks 1 and 2
        self.assertEqual([d["qty"] for d in r["accepted"]], [5000, 5000])
        self.assertEqual(r["rejected"][0]["symbol"], "C3")
        self.assertIn(r["rejected"][0]["binding"], ("gross_exposure_limit", "insufficient_capital"))
        self.assertEqual(r["order"], [K.intent_id("momentum_continuation", f"S|C{i}", T) for i in (2, 1, 3)])

    def test_17_deterministic_allocation_order(self):
        base = self.run_alloc(self.batch())
        for seed in range(5):
            c = self.batch()
            random.Random(seed).shuffle(c)
            self.assertEqual(self.run_alloc(c), base)
        tie = [cand("S|ZZ", rank=1), cand("S|AA", rank=1), cand("S|MM", rank=1, strategy="vwap_reversal")]
        order = [c["symbol"] for c in K.allocation_order(tie)]
        self.assertEqual(order, ["AA", "ZZ", "MM"])        # rank, then strategy id, then symbol
        with self.assertRaises(ValueError):
            K.allocation_order([dict(cand("S|NR"), rank=None)])

    def test_allocation_does_not_mutate_book(self):
        b = mkbook()
        before = json.dumps(b, sort_keys=True)
        self.run_alloc(self.batch(), b)
        self.assertEqual(before, json.dumps(b, sort_keys=True))

    def test_slot_limits_inside_one_batch(self):
        c = [cand(f"S|L{i}", price=100.0, stop=95.0, rank=i + 1) for i in range(5)]
        r = self.run_alloc(c)
        self.assertEqual(len(r["accepted"]), 3)            # max_long_positions 3
        self.assertTrue(all(any("max_long_positions" in x for x in d["reasons"]) for d in r["rejected"]))


class AccountingTests(unittest.TestCase):
    def test_pnl_costs_and_equity(self):
        b = mkbook()
        B.open_position(b, intent_id="i1", key="S|AC", symbol="AC", side="short", strategy="vwap_reversal", qty=10,
                        fill={"price": 200.0, "raw_price": 200.1, "time": T}, stop=205.0, target=190.0,
                        charges={"total": 5.0}, at=T, tradability="ASSUMED", labels=["L"])
        B.set_marks(b, {"S|AC": {"price": 195.0, "time": T.isoformat()}})
        self.assertAlmostEqual(B.equity(b), 1_000_000 - 5 + 50)
        self.assertAlmostEqual(B.open_risk(b), 50.0)
        self.assertAlmostEqual(B.notional(b), 1950.0)
        tr = B.close_position(b, key="S|AC", fill={"price": 190.0, "raw_price": 190.0, "time": T}, reason="target",
                              charges={"total": 6.0}, at=T)
        self.assertEqual((tr["gross_pnl"], tr["costs"], tr["net_pnl"]), (100.0, 11.0, 89.0))
        self.assertAlmostEqual(B.equity(b), 1_000_089.0)
        self.assertEqual([e["kind"] for e in b["events"]], ["start_day", "open", "close"])


if __name__ == "__main__":
    unittest.main()
