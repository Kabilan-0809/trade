"""Swing book stage 1: durable ledger, delivery costs, corporate actions, overnight risk. Offline."""
import json
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from fractions import Fraction
from pathlib import Path

from nse_trader.brokers.upstox.corporate import corporate_actions
from nse_trader.clock import IST
from nse_trader.live import thresholds as T
from nse_trader.marketdata.provider import ProviderError
from nse_trader.swing import corporate as CA
from nse_trader.swing import risk as R
from nse_trader.swing.costs import delivery_charges
from nse_trader.swing.ledger import Ledger, LedgerError
from tests.paper_test_config import REAL_PAPER

CFG = T.load_current(REAL_PAPER, "swing_book")["doc"]
SCHED = CFG["delivery_costs"]
D1, D2, D3 = date(2026, 12, 28), date(2026, 12, 29), date(2026, 12, 30)
LIM = {"capital": 500000.0, "max_positions": 3, "risk_per_trade_pct": 1.0, "max_open_risk_pct": 3.0, "gap_pct": 10.0,
       "max_gap_loss_per_stock_pct": 2.0, "max_gap_loss_total_pct": 6.0, "max_exposure_pct": 60.0}


def t(d, h=10):
    return datetime(d.year, d.month, d.day, h, tzinfo=IST)


def act(name, ratio=None, amount=None, day=D2):
    return {"name": name, "ex_date": day, "ratio": ratio, "amount": amount}


class CostTests(unittest.TestCase):
    def test_delivery_differs_from_intraday(self):
        b = delivery_charges("buy", 100, 1000.0, D2, SCHED)["parts"]
        s = delivery_charges("sell", 100, 1000.0, D2, SCHED)["parts"]
        self.assertAlmostEqual(b["stt"], 100.0)
        self.assertAlmostEqual(s["stt"], 100.0)                     # both sides
        self.assertAlmostEqual(b["stamp_duty"], 15.0)
        self.assertEqual((s["stamp_duty"], b["depository"], s["depository"]), (0.0, 0.0, 20.0))
        self.assertAlmostEqual(s["gst"], 0.18 * (20 + 3.07 + 0.1 + 0.1 + 20))
        self.assertEqual(delivery_charges("sell", 1, 1000.0, D2, SCHED, first_sale_today=False)["parts"]["depository"], 0)

    def test_no_schedule_no_guess(self):
        with self.assertRaises(ValueError):
            delivery_charges("buy", 1, 1.0, date(2025, 1, 1), SCHED)


class CorporateTests(unittest.TestCase):
    def go(self, seen, actions, stored=1000.0):
        return CA.assess(stored_close=stored, provider_prev_close=seen, actions=actions, day=D2, tolerance_pct=1.0)

    def test_confirmed_readings(self):
        self.assertEqual(self.go(1002.0, [])["state"], CA.OK)
        self.assertEqual(self.go(500.0, [act("Bonus", "1:1")])["factor"], 2)
        self.assertEqual(self.go(100.0, [act("Split", "1:10")])["factor"], 10)
        self.assertEqual(self.go(100.0, [act("Split", "10:1")])["factor"], 10)
        self.assertEqual(self.go(333.4, [act("Bonus", "2:1")])["factor"], 3)
        self.assertEqual(self.go(666.7, [act("Bonus", "1:2")])["factor"], Fraction(3, 2))
        for seen in (1000.0, 950.0):                                 # provider close unadjusted or adjusted
            self.assertEqual(self.go(seen, [act("Dividend", amount=50.0)])["dividend_per_share"], 50.0)

    def test_everything_unclear_freezes(self):
        for seen, a in ((None, []), (1000.0, None), (700.0, []), (1000.0, [act("Bonus", "1:1")]), (420.0, [act("Bonus", "1:1")]),
                        (500.0, [act("Bonus", "x")]), (500.0, [act("Bonus", None)]), (1000.0, [act("Rights", "1:5")]),
                        (1000.0, [act("Demerger")]), (1000.0, [act("Dividend")]),
                        (250.0, [act("Bonus", "1:1"), act("Split", "1:2")]), (500.0, [act("Bonus", "1:1", day=D3)])):
            self.assertEqual(self.go(seen, a)["state"], CA.FREEZE, (seen, a))

    def test_adapter(self):
        class C:
            def __init__(self, d): self.d = d
            def get(self, path): self.path = path; return self.d
        c = C([{"name": "Dividend", "expiry_date": "14 Aug 2025", "amount": 5.5, "ratio": None, "event_details": []}])
        self.assertEqual(corporate_actions(c, "INE002A01018"),
                         [{"name": "Dividend", "ex_date": date(2025, 8, 14), "amount": 5.5, "ratio": None}])
        for bad in (None, {}, [{"name": "Split"}], [{"name": "Split", "expiry_date": "2025-08-14"}]):
            with self.assertRaises(ProviderError):
                corporate_actions(C(bad), "INE002A01018")
        with self.assertRaises(ProviderError):
            corporate_actions(c, "../x")


class LedgerTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "swing" / "book.db"
        self.b = self.open()
        self.b.fund(500000.0, t(D1, 9))
        self.b.open_session(D1, previous_session=date(2026, 12, 24), prev_closes={}, actions={}, tolerance_pct=1, at=t(D1, 9))
        self.b.buy("D-1", "AAA", 101, 1000.0, stop=950.0, target=1200.0, at=t(D1))

    def open(self):
        b = Ledger(self.path, SCHED)
        self.addCleanup(b.close)
        return b

    def next(self, seen=1010.0, actions=(), close=True):
        if close:
            self.b.close_session({"AAA": 1010.0}, t(D1, 16))
        return self.b.open_session(D2, previous_session=D1, prev_closes={"AAA": seen}, actions={"AAA": list(actions)},
                                   tolerance_pct=1.0, at=t(D2, 9))

    def test_position_survives_restart_and_days(self):
        self.next()
        b = self.open()                                              # a new process
        self.assertEqual({k: v for k, v in b.state.items()}, self.b.state)
        self.assertEqual(b.state["positions"]["AAA"]["qty"], 101)
        x = b.sell("AAA", 101, 1050.0, "target", t(D2))
        buy = delivery_charges("buy", 101, 1000.0, D1, SCHED)["total"]
        sell = delivery_charges("sell", 101, 1050.0, D2, SCHED)["total"]
        self.assertAlmostEqual(x["net"], 101 * 50.0 - buy - sell)
        self.assertAlmostEqual(b.state["cash"], 500000.0 + x["net"])
        self.assertAlmostEqual(x["r_multiple"], x["net"] / (101 * 50.0))

    def test_depository_charge_once_a_day(self):
        self.next()
        self.b.sell("AAA", 50, 1050.0, "x", t(D2))
        c = self.b.state["costs"]
        self.b.sell("AAA", 51, 1050.0, "x", t(D2))
        self.assertAlmostEqual(self.b.state["costs"] - c,
                               delivery_charges("sell", 51, 1050.0, D2, SCHED, first_sale_today=False)["total"])

    def test_bonus_keeps_value_and_risk(self):
        before = self.b.state["positions"]["AAA"]
        cash = self.b.state["cash"]
        r = self.next(505.0, [act("Bonus", "1:1")])
        p = self.b.state["positions"]["AAA"]
        self.assertEqual((r["AAA"]["state"], p["qty"], p["entry"], p["stop"], p["target"], p["close"]),
                         ("adjust", 202, 500.0, 475.0, 600.0, 505.0))
        self.assertAlmostEqual(p["qty"] * p["entry"], before["qty"] * before["entry"])
        self.assertEqual(self.b.state["cash"], cash)
        self.assertAlmostEqual(self.b.sell("AAA", 202, 475.0, "stop", t(D2))["gross"], -101 * 50.0)

    def test_fraction_paid_in_cash(self):
        cash = self.b.state["cash"]
        self.next(1010.0 / 1.5, [act("Bonus", "1:2")])
        self.assertEqual(self.b.state["positions"]["AAA"]["qty"], 151)
        self.assertAlmostEqual(self.b.state["cash"] - cash, 0.5 * 1010.0 / 1.5)

    def test_dividend_counts_in_the_result(self):
        self.next(1010.0, [act("Dividend", amount=10.0)])
        x = self.b.sell("AAA", 101, 1000.0, "x", t(D2))
        self.assertAlmostEqual(x["dividends"], 1010.0)
        self.assertAlmostEqual(self.b.state["cash"], 500000.0 + x["net"])

    def test_frozen_position_accepts_nothing_until_the_user_resolves_it(self):
        self.next(505.0)                                             # halved without a known action
        self.assertIn("no corporate action explains", self.b.state["positions"]["AAA"]["frozen"])
        for f in (lambda: self.b.sell("AAA", 101, 500.0, "stop", t(D2)), lambda: self.b.raise_stop("AAA", 960.0, t(D2))):
            with self.assertRaises(LedgerError):
                f()
        self.b.resolve("AAA", qty=202, entry=500.0, stop=475.0, target=600.0, close=505.0, note="2-for-1", at=t(D2))
        self.assertAlmostEqual(self.b.state["positions"]["AAA"]["initial_stop"], 475.0)
        self.b.sell("AAA", 202, 505.0, "x", t(D2))

    def test_missed_session_freezes(self):
        self.next(close=False)
        self.assertIn("sessions were missed", self.b.state["positions"]["AAA"]["frozen"])

    def test_refusals_write_nothing(self):
        n = self.b._n
        for f in (lambda: self.b.fund(1.0, t(D1)), lambda: self.b.buy("D-2", "AAA", 1, 1000.0, stop=1, target=None, at=t(D1)),
                  lambda: self.b.buy("D-1", "BBB", 1, 1000.0, stop=1, target=None, at=t(D1)),
                  lambda: self.b.buy("D-3", "BBB", 10**6, 1000.0, stop=1, target=None, at=t(D1)),
                  lambda: self.b.buy("D-3", "BBB", 1, 1000.0, stop=1001, target=None, at=t(D1)),
                  lambda: self.b.buy("D-3", "BBB", 1, 1000.0, stop=1, target=None, at=t(D2)),
                  lambda: self.b.sell("AAA", 102, 1000.0, "x", t(D1)), lambda: self.b.sell("ZZZ", 1, 1.0, "x", t(D1)),
                  lambda: self.b.raise_stop("AAA", 940.0, t(D1)), lambda: self.b.close_session({}, t(D1)),
                  lambda: self.b.open_session(D1, previous_session=D1, prev_closes={}, actions={}, tolerance_pct=1, at=t(D1))):
            with self.assertRaises(LedgerError):
                f()
        self.assertEqual(self.b._n, n)
        self.assertEqual(self.open().state, self.b.state)

    def test_tampering_is_detected(self):
        with self.assertRaises(sqlite3.DatabaseError):
            self.b.db.execute("DELETE FROM events")
        db = sqlite3.connect(self.path)
        db.execute("DROP TRIGGER no_UPDATE")
        db.execute("UPDATE events SET data=? WHERE seq=1", (json.dumps({"amount": 9e9}),))
        db.commit()
        db.close()
        with self.assertRaisesRegex(LedgerError, "damaged"):
            Ledger(self.path, SCHED)


class RiskTests(unittest.TestCase):
    def state(self, pos=(), cash=500000.0):
        P = {s: {"qty": q, "close": c, "stop": st, "frozen": fr} for s, q, c, st, fr in pos}
        return {"positions": P, "cash": cash, "equity": cash + sum(p["qty"] * p["close"] for p in P.values())}

    def test_real_config_can_never_size_a_trade(self):
        r = R.size(self.state(), price=1000.0, stop=950.0, limits=CFG["limits"])
        self.assertEqual(r["quantity"], 0)
        self.assertIn("not set by the user", r["reasons"][0])
        self.assertFalse(CFG["enabled"])
        with self.assertRaises(T.PaperConfigError):
            T.validate_swing_book(dict(CFG, enabled=True))

    def test_tight_stop_is_limited_by_the_overnight_gap(self):
        wide = R.size(self.state(), price=1000.0, stop=900.0, limits=LIM)
        tight = R.size(self.state(), price=1000.0, stop=995.0, limits=LIM)
        self.assertEqual((wide["quantity"], wide["limited_by"]), (50, "risk_per_trade_pct"))
        self.assertEqual((tight["quantity"], tight["limited_by"]), (100, "max_gap_loss_per_stock_pct"))

    def test_other_holdings_count(self):
        r = R.size(self.state([("A", 280, 1000.0, 999.0, None)], 220000.0), price=1000.0, stop=990.0, limits=LIM)
        self.assertEqual((r["quantity"], r["limited_by"]), (20, "max_gap_loss_total_pct"))
        for pos in ([("A", 1, 1.0, 0.5, "waiting")], [(x, 1, 1.0, 0.5, None) for x in "ABC"]):
            self.assertEqual(R.size(self.state(pos), price=1000.0, stop=990.0, limits=LIM)["quantity"], 0)


if __name__ == "__main__":
    unittest.main()
