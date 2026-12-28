"""U3 / U6 (2026-12-20): execution@4 (paper quote execution, spread + configured additional slippage) and
lsrr@3 (= lsrr@2 except the execution reference). Historical specs and runs are unchanged. SYNTHETIC quotes."""
import copy
import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from nse_trader.clock import IST
from nse_trader.execution import quote_fills as Q
from nse_trader.live import market_state as MS
from nse_trader.marketdata.models import DepthLevel, FeedTick
from nse_trader.simulator import engine as E
from nse_trader.simulator.signals import ScriptedSignals
from nse_trader.strategy import spec as S
from tests.sim_fixtures import BASE, DAY, REAL, flat

E4 = BASE["execution@4"]
S3 = {"quote_must_arrive_after_order": True, "require_valid_book": True, "quote_max_age_seconds": 1.0,
      "max_wait_after_order_seconds": 5.0}


def qualified(bid=1000.0, ask=1000.5):
    t0 = datetime(2026, 12, 21, 10, 5, tzinfo=IST)
    tk = FeedTick(key="NSE_EQ|SYNTH", mode="full", t_recv=t0 + timedelta(seconds=1), ltt=t0 + timedelta(seconds=0.8),
                  depth=(DepthLevel(bid, 50, ask, 40),))
    return MS.qualify(tk, t_order=t0, now=tk.t_recv, s3=S3, tick_size=0.05)


def fill(action, q=None, ex=None, qty=10):
    return Q.quote_fill(action=action, qty=qty, qualified=q or qualified(), execution=ex or E4["doc"],
                        ex_ref="execution@4", ex_sha=E4["sha256"], day=date(2026, 12, 21))


class SpecTests(unittest.TestCase):
    def test_execution4_locked_with_u6_value(self):
        d = E4["doc"]
        self.assertEqual(d["entry_fill"], "quote_after_order")
        self.assertEqual(d["price_reference"], {"buy": "best_ask", "sell": "best_bid"})
        self.assertEqual(d["additional_slippage"]["bps_per_side"], 1.0)
        self.assertIs(d["additional_slippage"]["verified"], False)
        self.assertEqual(d["cost_schedule"], BASE["execution@3"]["doc"]["cost_schedule"])

    def test_slippage_is_configurable_and_validated(self):
        for bps in (0.0, 2.5):
            d = copy.deepcopy(E4["doc"]); d["additional_slippage"]["bps_per_side"] = bps
            S.validate_execution(d)
        bad = [("additional_slippage", "bps_per_side", -1), ("additional_slippage", "verified", True),
               ("price_reference", "buy", "best_bid"), (None, "no_qualifying_quote_no_fill", False),
               (None, "passed_bar_open_never_used", False), (None, "exit_never_abandoned", False),
               (None, "quote_qualification", "none")]
        for sect, k, v in bad:
            d = copy.deepcopy(E4["doc"])
            (d[sect] if sect else d)[k] = v
            with self.assertRaises(S.SpecError, msg=(sect, k)):
                S.validate_execution(d)

    def test_lsrr3_differs_from_lsrr2_only_in_execution_ref(self):
        v2, v3 = BASE["lsrr@2"]["doc"], BASE["lsrr@3"]["doc"]
        diff = {k for k in set(v2) | set(v3) if v2.get(k) != v3.get(k)}
        self.assertEqual(diff, {"version", "description", "requires_execution"})
        self.assertEqual((v2["requires_execution"], v3["requires_execution"]), ("execution@3", "execution@4"))

    def test_execution_refs_are_version_bound(self):
        for ref, wrong in (("lsrr@2", "execution@4"), ("lsrr@3", "execution@3")):
            d = copy.deepcopy(BASE[ref]["doc"]); d["requires_execution"] = wrong
            with self.assertRaises(S.SpecError):
                S.validate("lsrr", d) if hasattr(S, "validate") else S._validate_lsrr(d, None)

    def test_historical_resolution_unchanged(self):
        refs = S.run_refs(REAL, BASE, ["lsrr"])
        self.assertEqual((refs["lsrr"], refs["execution"]), ("lsrr@2", "execution@3"))
        self.assertEqual(S.current_refs(REAL, BASE)["execution"], "execution@2")

    def test_lsrr3_refused_for_bar_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "s"
            shutil.copytree(REAL, f)
            lock = json.loads((f / S.LOCK_FILE).read_text(encoding="utf-8"))
            lock["current"]["lsrr"] = 3
            (f / S.LOCK_FILE).write_text(json.dumps(lock), encoding="utf-8")
            b = S.load_baselines(f)
            with self.assertRaises(S.SpecError):
                S.run_refs(f, b, ["lsrr"])

    def test_bar_simulator_refuses_quote_execution(self):
        refs = dict(S.run_refs(REAL, BASE, ["lsrr"]), lsrr="lsrr@3", execution="execution@4")
        data = E.SessionData(day=DAY, bars_1m={"NSE_EQ|A": flat()}, symbols={"NSE_EQ|A": "A"},
                             dataset_id="synthetic-fixture-v1", history_5m={})
        with self.assertRaises(E.SimulatorError):
            E.Simulator(data=data, baselines=BASE, refs=refs, source=ScriptedSignals([]), kill_switch=lambda x: False,
                        run_id="x", mode="synthetic", slippage_scenario="base", circuit_scenario="exploratory",
                        strategies=["lsrr"])


class QuoteFillTests(unittest.TestCase):
    def test_buy_at_ask_plus_1bp_sell_at_bid_minus_1bp(self):
        b, s = fill("buy"), fill("sell")
        self.assertAlmostEqual(b["price"], 1000.5 * 1.0001, places=9)
        self.assertAlmostEqual(s["price"], 1000.0 * 0.9999, places=9)
        self.assertEqual((b["quote"]["reference"], s["quote"]["reference"]), ("best_ask", "best_bid"))

    def test_spread_and_slippage_recorded_separately(self):
        b = fill("buy", qty=10)
        self.assertAlmostEqual(b["spread_cost"]["per_share"], 0.25)
        self.assertAlmostEqual(b["spread_cost"]["amount"], 2.5)
        self.assertAlmostEqual(b["spread_cost"]["bps_of_mid"], 0.25 / 1000.25 * 1e4)
        self.assertAlmostEqual(b["additional_slippage"]["per_share"], 1000.5 * 1e-4)
        self.assertEqual(b["additional_slippage"]["bps"], 1.0)
        self.assertAlmostEqual(b["price"], b["quote"]["quoted_price"] + b["additional_slippage"]["per_share"])
        self.assertIn("ADDITIONAL SLIPPAGE ASSUMED", b["labels"])
        self.assertGreater(b["charges"]["total"], 0)

    def test_configured_value_is_used(self):
        d = copy.deepcopy(E4["doc"]); d["additional_slippage"]["bps_per_side"] = 3.0
        self.assertAlmostEqual(fill("buy", ex=d)["price"], 1000.5 * 1.0003, places=9)

    def test_refusals(self):
        with self.assertRaises(Q.QuoteFillError):
            fill("buy", q=dict(qualified(), ok=False, reasons=["old"]))
        with self.assertRaises(Q.QuoteFillError):
            Q.quote_fill(action="buy", qty=1, qualified=qualified(), execution=BASE["execution@3"]["doc"],
                         ex_ref="execution@3", ex_sha="x", day=date(2026, 12, 21))
        with self.assertRaises(Q.QuoteFillError):
            fill("buy", qty=0)


if __name__ == "__main__":
    unittest.main()
