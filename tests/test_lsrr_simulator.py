"""LSRR inside the existing simulator (SYNTHETIC 1-minute sessions; scripted and strategy-generated decisions).

Proves: execution@3 entry strictly after T; the trailing stop reaches the simulator through the optional
stop-update hook, is applied only from the next bar, never moves back, never passes the target; gaps,
stop/target conflicts, partial fills (never loosening), short symmetry, square-off; mixed runs refused.
"""

from __future__ import annotations

import unittest
from datetime import timedelta

from nse_trader.backtest import engine as BE
from nse_trader.execution import fills as F
from nse_trader.marketdata.models import Candle
from nse_trader.simulator import engine as E
from nse_trader.simulator.signals import ScriptedSignals, StrategySignals
from nse_trader.strategy import lsrr as L
from nse_trader.strategy import spec as S
from tests.sim_fixtures import BASE, DAY, REAL, REFS, drop, events, flat, mom_signal, setbar, t
from tests.strategy_fixtures import history
from tests.test_strategy_phase3 import prev_ok, unknown_el

A = "SYNTH|LSRRA"
LREFS = S.run_refs(REAL, BASE, ["lsrr"])
SPEC = BASE[LREFS["lsrr"]]["doc"]
BPS = BASE["execution@3"]["doc"]["slippage_scenarios"]["base"]["bps_per_side"]      # 2 bp per side


def lsig(key: str, T, side: str = "long", close: float = 1000.0, rank: int = 1, tick: float = 0.05) -> dict:
    return {"strategy": "lsrr", "version": 1, "symbol": key.split("|")[1], "key": key, "decision_time": T,
            "side": side, "signal": True, "signal_bar_close": close, "rank": rank, "tradability": "ASSUMED",
            "eligibility": {"side": side, "eligible": True, "failures": [], "tradability": "ASSUMED"},
            "labels": ["SYNTHETIC scripted decision"], "execution_uncertainties": [], "rules": [],
            "exit_plan": {"initial_stop_pct": 0.5, "target_pct": 2.0, "trail_step_pct": 0.1, "tick": tick,
                          "tick_source": "assumed", "atr": 2.0}}


def lsim(bars: dict, signals: list, *, source=None, history_5m=None, refs=None, strategies=("lsrr",)):
    data = E.SessionData(day=DAY, bars_1m=bars, symbols={k: k.split("|")[1] for k in bars},
                         dataset_id="synthetic-fixture-v1", history_5m=history_5m or {})
    return E.Simulator(data=data, baselines=BASE, refs=refs or LREFS, source=source or ScriptedSignals(signals),
                       kill_switch=lambda x: False, run_id="lsrr-t1", mode="synthetic", slippage_scenario="base",
                       circuit_scenario="exploratory", strategies=list(strategies))


def fill_px(raw: float, side: str = "long") -> float:
    return F.adverse(raw, "buy" if side == "long" else "sell", BPS)


def trail(entry: float, fav: float, side: str = "long") -> float:
    tgt = L.plan_exits(lsig(A, t("10:00"), side), entry)["target"]
    return L.trailing_stop(side=side, entry_price=entry, favourable=fav, target=tgt, tick=0.05,
                           initial_stop_pct=0.5, trail_step_pct=0.1)


T10 = t("10:00")


class Execution3EntryTests(unittest.TestCase):
    def test_entry_strictly_after_decision_time(self):
        bars = setbar(flat(1000.0), "10:00", open=1001.0, high=1001.05, low=999.95)
        st = lsim({A: bars}, [lsig(A, T10)]).run(until=t("10:10"))
        en = events(st, "entry_fill")[0]
        self.assertEqual((en["at"][11:16], en["raw_price"]), ("10:01", 1000.0))     # never the 10:00 open
        self.assertIn("not verified live execution", en["reason"])
        self.assertEqual(st["entries"][en["signal_ref"]]["window_end"][11:16], "10:06")
        self.assertIn(E.EXEC3_LABEL, st["metadata"]["labels"])
        self.assertEqual(st["metadata"]["execution_model"]["entry_fill"], "next_1m_open_after_decision")

    def test_missing_bars_shift_entry_and_window_expires(self):
        st = lsim({A: drop(flat(1000.0), "10:01")}, [lsig(A, T10)]).run(until=t("10:10"))
        self.assertEqual(events(st, "entry_fill")[0]["at"][11:16], "10:02")
        st2 = lsim({A: drop(flat(1000.0), "10:01", "10:02", "10:03", "10:04", "10:05")},
                   [lsig(A, T10)]).run(until=t("10:10"))
        self.assertEqual(events(st2, "entry_fill"), [])
        self.assertEqual(list(st2["entries"].values())[0]["state"], "expired_unfilled")

    def test_initial_stop_and_target_from_actual_fill(self):
        st = lsim({A: flat(1000.0)}, [lsig(A, T10)]).run(until=t("10:01"))
        pos = st["book"]["positions"][A]
        p = fill_px(1000.0)                                                         # 1000.2 (slippage included)
        self.assertAlmostEqual(pos["entry_price"], p)
        self.assertEqual((pos["stop"], pos["target"]), (L.floor_tick(p * 0.995, 0.05), L.ceil_tick(p * 1.02, 0.05)))
        self.assertEqual((pos["stop"], pos["target"]), (995.15, 1020.25))


class TrailingInSimulatorTests(unittest.TestCase):
    def run_long(self, bars, until="15:29"):
        return lsim({A: bars}, [lsig(A, T10)]).run(until=t(until))

    def test_exact_progression_reaches_simulator(self):
        p = fill_px(1000.0)
        highs = {"10:02": 1001.3, "10:03": 1002.25, "10:04": 1001.0, "10:05": 1006.3}
        bars = flat(1000.0)
        for hh, h in highs.items():
            bars = setbar(bars, hh, high=h)
        st = self.run_long(bars, "10:05")
        ups = events(st, "stop_updated")
        fav, want = 0.0, []
        for hh in ("10:01", "10:02", "10:03", "10:04", "10:05"):
            fav = max(fav, highs.get(hh, 1000.05))
            want.append(trail(p, fav))
        dedup = [w for i, w in enumerate(want) if w > (want[i - 1] if i else 995.15)]
        self.assertEqual([e["stop_to"] for e in ups], dedup)
        self.assertEqual([e["at"][11:16] for e in ups], ["10:02", "10:03", "10:05"])
        self.assertEqual(st["book"]["positions"][A]["stop"], dedup[-1])
        self.assertTrue(all("active from the bar starting" in e["reason"] for e in ups))
        # exact table at the 1000.2 fill: 10 bp steps from the high (1001.3 -> 10 bp -> -40 bp ...)
        self.assertEqual(dedup, [996.15, 997.15, 1001.2])    # 1000.2 x (1 - 0.004 / - 0.003 / + 0.001), floored
        # the last stop (from the 10:05 high) lies above the later price: the 10:06 open gaps through it
        tr = self.run_long(bars, "10:10")["book"]["closed"][0]
        self.assertEqual((tr["exit_reason"], tr["exit_time"][11:16], tr["exit_raw_price"]), ("stop_gap", "10:06", 1000.0))

    def test_stop_never_moves_back(self):
        bars = setbar(setbar(flat(1000.0), "10:02", high=1005.0), "10:03", high=1000.5, low=1000.3)
        st = self.run_long(bars, "10:30")
        ups = events(st, "stop_updated")
        self.assertEqual(len(ups), 1)
        self.assertEqual(st["book"]["positions"][A]["stop"], ups[0]["stop_to"])

    def test_same_candle_cannot_trigger_new_stop_next_bar_can(self):
        p = fill_px(1000.0)
        bars = setbar(flat(1000.0), "10:02", high=1006.0, low=999.0)   # new stop ~1000.15 > this bar's low
        new = trail(p, 1006.0)
        self.assertGreater(new, 999.0)
        st = self.run_long(bars, "10:02")
        self.assertEqual(events(st, "exit_fill"), [])                  # 10:02 did not trigger its own stop
        self.assertEqual(st["book"]["positions"][A]["stop"], new)
        bars2 = setbar(bars, "10:03", open=new + 0.5, high=new + 0.6, low=new - 0.5, close=new)
        st2 = self.run_long(bars2, "10:05")
        tr = st2["book"]["closed"][0]
        self.assertEqual((tr["exit_reason"], tr["exit_time"][11:16], tr["exit_raw_price"]), ("stop", "10:03", new))

    def test_gap_through_updated_stop_fills_at_open(self):
        p = fill_px(1000.0)
        new = trail(p, 1006.0)
        bars = setbar(setbar(flat(1000.0), "10:02", high=1006.0), "10:03", open=new - 2, high=new - 1.9,
                      low=new - 2.5, close=new - 2)
        st = self.run_long(bars, "10:05")
        tr = st["book"]["closed"][0]
        self.assertEqual((tr["exit_reason"], tr["exit_time"][11:16], tr["exit_raw_price"]), ("stop_gap", "10:03", new - 2))

    def test_fixed_target_and_stop_first_conflict(self):
        st = self.run_long(setbar(flat(1000.0), "10:03", high=1021.0), "10:10")
        tr = st["book"]["closed"][0]
        self.assertEqual((tr["exit_reason"], tr["exit_raw_price"]), ("target", 1020.25))
        st2 = self.run_long(setbar(flat(1000.0), "10:03", high=1021.0, low=990.0), "10:10")
        self.assertEqual(st2["book"]["closed"][0]["exit_reason"], "stop_same_bar_as_target")

    def test_stop_stays_below_target(self):
        # high exactly at the target (a limit fills only on trade-through): +2 % excursion -> stop +1.5 %
        p = fill_px(1000.0)
        bars = setbar(flat(1000.0), "10:02", high=1020.25)
        st = self.run_long(bars, "10:02")
        pos = st["book"]["positions"][A]
        self.assertEqual(pos["stop"], trail(p, 1020.25))
        self.assertEqual(pos["stop"], L.floor_tick(p * 1.015, 0.05))
        self.assertLess(pos["stop"], pos["target"])

    def test_short_side_symmetry(self):
        p = fill_px(1000.0, "short")                                    # 999.8
        bars = setbar(flat(1000.0), "10:02", low=993.7)
        st = lsim({A: bars}, [lsig(A, T10, "short")]).run(until=t("10:02"))
        pos = st["book"]["positions"][A]
        self.assertEqual((pos["stop"], pos["target"]), (trail(p, 993.7, "short"), L.floor_tick(p * 0.98, 0.05)))
        self.assertEqual(events(st, "stop_updated")[0]["stop_from"], L.ceil_tick(p * 1.005, 0.05))
        new = trail(p, 993.7, "short")
        bars2 = setbar(bars, "10:03", open=new - 0.5, low=new - 0.6, high=new + 0.5, close=new)
        tr = lsim({A: bars2}, [lsig(A, T10, "short")]).run(until=t("10:06"))["book"]["closed"][0]
        self.assertEqual((tr["exit_reason"], tr["exit_time"][11:16], tr["exit_raw_price"]), ("stop", "10:03", new))

    def test_partial_entry_fill_never_loosens_stop(self):
        bars = flat(1000.0, vol=5000)
        bars = setbar(bars, "10:01", volume=0)                         # first eligible bar not executable
        bars = setbar(bars, "10:02", high=1004.0)                      # trail after the first (partial) fill
        bars = setbar(bars, "10:03", open=999.0, high=999.5, low=998.9, close=999.0)   # continuation cheaper
        st = lsim({A: bars}, [lsig(A, T10)]).run(until=t("10:03"))
        f = events(st, "entry_fill", "entry_fill_continued")
        self.assertEqual([e["at"][11:16] for e in f], ["10:02", "10:03"])
        trailed = events(st, "stop_updated")[0]["stop_to"]
        pos = st["book"]["positions"][A]
        replanned = L.plan_exits(lsig(A, T10), pos["entry_price"])["stop"]
        self.assertLess(replanned, trailed)                             # the re-plan alone would loosen it
        self.assertEqual(pos["stop"], trailed)                          # ... but the stop was kept
        self.assertEqual(f[1]["stop"], trailed)

    def test_square_off_and_no_overnight(self):
        st = lsim({A: flat(1000.0)}, [lsig(A, T10)]).run()
        tr = st["book"]["closed"][0]
        self.assertEqual((tr["exit_reason"], tr["exit_time"][11:16]), ("square_off", "15:10"))
        self.assertEqual(st["book"]["positions"], {})


class ZeroVolumeTrailingTests(unittest.TestCase):
    """Audit C1: a zero-volume bar never contributes its high / low to the trailing-stop excursion."""

    def ups(self, st):
        return [(e["at"][11:16], e["stop_from"], e["stop_to"]) for e in events(st, "stop_updated")]

    def test_long_zero_volume_high_does_not_tighten(self):
        bars = setbar(flat(1000.0), "10:02", high=1006.0, volume=0)
        st = lsim({A: bars}, [lsig(A, T10)]).run(until=t("10:05"))
        self.assertEqual(self.ups(st), [])
        self.assertEqual(events(st, "stop_update_rejected"), [])
        self.assertEqual(st["book"]["positions"][A]["stop"], 995.15)          # the initial stop, unchanged

    def test_short_zero_volume_low_does_not_tighten(self):
        bars = setbar(flat(1000.0), "10:02", low=994.0, volume=0)
        st = lsim({A: bars}, [lsig(A, T10, "short")]).run(until=t("10:05"))
        self.assertEqual(self.ups(st), [])
        p = fill_px(1000.0, "short")
        self.assertEqual(st["book"]["positions"][A]["stop"], L.ceil_tick(p * 1.005, 0.05))

    def test_zero_volume_current_bar_causes_no_update_then_valid_bar_updates(self):
        p = fill_px(1000.0)
        # 10:02 traded with high 1002.3 (+20 bp -> update at 10:02); 10:03 zero volume with a huge high: no update;
        # 10:04 traded with high 1003.3 (+30 bp): updates from the traded excursion only, active from 10:05
        bars = setbar(flat(1000.0), "10:02", high=1002.3)
        bars = setbar(bars, "10:03", high=1015.0, volume=0)
        bars = setbar(bars, "10:04", high=1003.3)
        st = lsim({A: bars}, [lsig(A, T10)]).run(until=t("10:06"))
        want1, want2 = trail(p, 1002.3), trail(p, 1003.3)
        self.assertEqual(self.ups(st), [("10:02", 995.15, want1), ("10:04", want1, want2)])
        self.assertEqual([e["reason"][-5:] for e in events(st, "stop_updated")], ["10:03", "10:05"])
        self.assertNotIn("10:03", [e["at"][11:16] for e in events(st, "stop_updated", "stop_update_rejected")])

    def test_earlier_valid_excursion_kept_across_zero_volume_bar(self):
        p = fill_px(1000.0)
        bars = setbar(flat(1000.0), "10:02", high=1004.3)                 # traded: +40 bp
        bars = setbar(bars, "10:03", high=1000.05, low=999.5, volume=0)   # zero volume, no new information
        bars = setbar(bars, "10:04", high=1001.0)                         # traded, below the 10:02 high
        st = lsim({A: bars}, [lsig(A, T10)]).run(until=t("10:06"))
        self.assertEqual(self.ups(st), [("10:02", 995.15, trail(p, 1004.3))])
        self.assertEqual(st["book"]["positions"][A]["stop"], trail(p, 1004.3))   # the 10:02 excursion is not lost

    def test_ordering_unchanged_with_zero_volume_bars(self):
        p = fill_px(1000.0)
        new = trail(p, 1006.0)
        # updated at 10:02 (traded); a zero-volume 10:03 below the new stop neither exits nor moves it;
        # the traded 10:04 trading through the stop exits at the stop (next-bar activation preserved)
        bars = setbar(flat(1000.0), "10:02", high=1006.0, low=999.9)
        bars = setbar(bars, "10:03", open=new + 0.5, high=new + 0.6, low=new - 3, close=new, volume=0)
        bars = setbar(bars, "10:04", open=new + 0.5, high=new + 0.6, low=new - 0.5, close=new)
        st = lsim({A: bars}, [lsig(A, T10)]).run(until=t("10:06"))
        self.assertEqual(self.ups(st), [("10:02", 995.15, new)])
        tr = st["book"]["closed"][0]
        self.assertEqual((tr["exit_reason"], tr["exit_time"][11:16], tr["exit_raw_price"]), ("stop", "10:04", new))
        # same bar: a traded bar through the target exits at the target before any stop update
        st2 = lsim({A: setbar(flat(1000.0), "10:02", high=1021.0, low=999.9)}, [lsig(A, T10)]).run(until=t("10:05"))
        self.assertEqual(self.ups(st2), [])
        self.assertEqual(st2["book"]["closed"][0]["exit_reason"], "target")

    def test_update_stop_ignores_zero_volume_bars_directly(self):
        dec = {"exit_plan": {"tick": 0.05}}
        mk = lambda hh, h, v: Candle(t(hh), 1000.0, h, 999.0, 1000.0, v, 0.0, 1, True)   # noqa: E731
        self.assertIsNone(L.update_stop(side="long", entry_price=1000.0, current_stop=995.0, target=1020.0,
                                        bars_1m=[mk("10:01", 1009.0, 0)], decision=dec, spec=SPEC))
        self.assertEqual(L.update_stop(side="long", entry_price=1000.0, current_stop=995.0, target=1020.0,
                                       bars_1m=[mk("10:01", 1009.0, 0), mk("10:02", 1002.0, 10)], decision=dec,
                                       spec=SPEC), 997.0)


class EndToEndStrategyTests(unittest.TestCase):
    def test_generated_signal_trails_in_simulator(self):
        one, s = [], t("09:15")
        while s <= t("15:29"):
            px = 100.0
            o, h, lo, c = px, px + 0.05, px - 0.05, px
            if s == t("09:22"):
                lo = 99.4                                              # the 09:20 5-minute bar sweeps PDL 99.7
            if s == t("09:27"):
                h = 100.6                                              # favourable move after the entry
            one.append(Candle(s, o, h, lo, c, 400, 0.0, 1, True))
            s += timedelta(minutes=1)
        src = StrategySignals(strategies={"lsrr": SPEC}, common=BASE[LREFS["common"]]["doc"], mode="historical",
                              prev_by_key={A: prev_ok()}, eligibility_by_key={A: unknown_el()},
                              circuit_scenario="exploratory")
        st = lsim({A: one}, [], source=src, history_5m={A: history()}).run(until=t("09:40"))
        acc = events(st, "signal_accepted")
        self.assertEqual(acc[0]["at"][11:16], "09:25")
        en = events(st, "entry_fill")[0]
        self.assertEqual(en["at"][11:16], "09:26")                     # strictly after T = 09:25
        up = events(st, "stop_updated")
        self.assertEqual(up[0]["at"][11:16], "09:27")
        p = en["price"]
        self.assertEqual(up[0]["stop_to"], L.trailing_stop(side="long", entry_price=p, favourable=100.6,
                                                           target=L.ceil_tick(p * 1.02, 0.05), tick=0.05,
                                                           initial_stop_pct=0.5, trail_step_pct=0.1))


class MixedRunRefusalTests(unittest.TestCase):
    def test_simulator_refuses_mixed_runs(self):
        with self.assertRaises(E.SimulatorError):
            lsim({A: flat()}, [], strategies=("lsrr", "vwap_reversal"))
        with self.assertRaises(E.SimulatorError):
            lsim({A: flat()}, [], refs=dict(LREFS, execution="execution@2"))
        with self.assertRaises(E.SimulatorError):
            lsim({A: flat()}, [], refs=dict(REFS, execution="execution@3"), strategies=("momentum_continuation",))

    def test_backtest_refuses_mixed_runs_and_uses_execution3(self):
        with self.assertRaises(BE.BacktestError):
            BE.resolve(BE.BacktestConfig(run_id="mix", strategies=["lsrr", "momentum_continuation"]), REAL)
        res = BE.resolve(BE.BacktestConfig(run_id="solo", strategies=["lsrr"]), REAL)
        self.assertEqual((res["refs"]["execution"], res["refs"]["lsrr"]), ("execution@3", "lsrr@2"))

    def test_execution2_entry_unchanged(self):
        from tests.sim_fixtures import sim
        st = sim({"SYNTH|M": flat()}, [mom_signal("SYNTH|M", T10)]).run(until=t("10:05"))
        self.assertEqual(events(st, "entry_fill")[0]["at"][11:16], "10:00")


if __name__ == "__main__":
    unittest.main()
