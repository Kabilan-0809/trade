"""Phase 5: deterministic event-driven execution simulator. SYNTHETIC fixtures only."""

from __future__ import annotations

import dataclasses
import json
import shutil
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from nse_trader.execution import costs as CO
from nse_trader.execution.fills import adverse
from nse_trader.marketdata.models import Candle
from nse_trader.portfolio import book as B
from nse_trader.simulator import engine as E
from nse_trader.simulator.signals import ScriptedSignals, StrategySignals, View
from tests.sim_fixtures import BASE, REFS, DAY, drop, events, flat, mom_signal, rev_signal, setbar, shift, sim, t
from tests.strategy_fixtures import history, today_from_closes
from tests.test_strategy_phase3 import RISE, prev_ok, unknown_el

A, Bk, Ck, Dk = "SYN|AAA", "SYN|BBB", "SYN|CCC", "SYN|DDD"
EXEC = BASE[REFS["execution"]]["doc"]
BPS = 2.0                                   # base scenario


def dump(st):
    return json.dumps(st, sort_keys=True)


def fills(st, key=None):
    return events(st, "entry_fill", "entry_fill_continued", "exit_fill", "exit_fill_continued", key=key)


def vol_from(bars, hhmm, v):
    return [dataclasses.replace(b, volume=v) if b.start >= t(hhmm) else b for b in bars]


class EntryExitTests(unittest.TestCase):
    def test_01_normal_entry_and_exit(self):
        bars = setbar(setbar(flat(), "10:30", open=100.5, high=100.55), "10:45", high=103.0)
        st = sim({A: bars}, [mom_signal(A, t("10:30"))]).run()
        en, ex = events(st, "entry_fill")[0], events(st, "exit_fill")[0]
        self.assertEqual(en["at"], t("10:30").isoformat(timespec="minutes"))
        self.assertEqual(en["raw_price"], 100.5)                       # the 10:30 open, never the signal close 100
        self.assertAlmostEqual(en["price"], adverse(100.5, "buy", BPS))
        self.assertEqual(en["signal_price"], 100.0)
        self.assertEqual((en["requested_qty"], en["executed_qty"], en["remaining_qty"]), (2083, 2083, 0))
        self.assertEqual(ex["reason"].split(" ")[0], "target")
        tr = st["book"]["closed"][0]
        self.assertAlmostEqual(tr["net_pnl"], tr["gross_pnl"] - tr["costs"])
        self.assertAlmostEqual(tr["costs"], en["costs"] + ex["costs"])
        self.assertEqual(st["book"]["positions"], {})
        self.assertEqual(st["status"], "completed")

    def test_02_long_stop(self):
        st = sim({A: setbar(flat(), "10:50", low=98.7)}, [mom_signal(A, t("10:30"))]).run()
        ex = events(st, "exit_fill")[0]
        stop = adverse(100.0, "buy", BPS) - 1.2
        self.assertEqual((ex["at"][11:16], ex["raw_price"]), ("10:50", stop))
        self.assertAlmostEqual(ex["price"], adverse(stop, "sell", BPS))
        self.assertLess(ex["price"], stop)                              # a stop never guarantees its price
        self.assertTrue(ex["reason"].startswith("stop"))

    def test_03_short_stop(self):
        st = sim({A: setbar(flat(), "10:50", high=101.3)}, [mom_signal(A, t("10:30"), side="short")]).run()
        ex = events(st, "exit_fill")[0]
        stop = adverse(100.0, "sell", BPS) + 1.2
        self.assertEqual(ex["raw_price"], stop)
        self.assertAlmostEqual(ex["price"], adverse(stop, "buy", BPS))
        self.assertGreater(ex["price"], stop)

    def test_04_long_target(self):
        st = sim({A: setbar(flat(), "10:50", high=102.5)}, [mom_signal(A, t("10:30"))]).run()
        ex = events(st, "exit_fill")[0]
        target = adverse(100.0, "buy", BPS) + 2.4
        self.assertEqual((ex["price"], ex["slippage_bps"]), (target, 0.0))
        nothing = sim({A: setbar(flat(), "10:50", high=102.42, close=102.4)}, [mom_signal(A, t("10:30"))]).run()
        self.assertFalse(any(e["reason"].startswith("target") for e in events(nothing, "exit_fill")))  # touch is not through

    def test_05_short_target(self):
        st = sim({A: setbar(flat(), "10:50", low=97.5)}, [mom_signal(A, t("10:30"), side="short")]).run()
        ex = events(st, "exit_fill")[0]
        self.assertAlmostEqual(ex["price"], adverse(100.0, "sell", BPS) - 2.4)
        self.assertTrue(ex["reason"].startswith("target"))

    def test_06_stop_and_target_same_candle(self):
        st = sim({A: setbar(flat(), "10:50", low=98.7, high=102.6)}, [mom_signal(A, t("10:30"))]).run()
        ex = events(st, "exit_fill")[0]
        self.assertTrue(ex["reason"].startswith("stop_same_bar_as_target"))
        self.assertAlmostEqual(ex["price"], adverse(adverse(100.0, "buy", BPS) - 1.2, "sell", BPS))

    def test_07_long_stop_gap_through(self):
        st = sim({A: setbar(flat(), "10:50", open=98.0, high=98.1, low=97.9, close=98.0)},
                 [mom_signal(A, t("10:30"))]).run()
        ex = events(st, "exit_fill")[0]
        self.assertEqual((ex["step"], ex["raw_price"]), ("opening_gaps_and_pending_exits", 98.0))
        self.assertAlmostEqual(ex["price"], adverse(98.0, "sell", BPS))   # open with adverse sell-side slippage
        self.assertTrue(ex["reason"].startswith("stop_gap"))

    def test_08_short_stop_gap_through(self):
        st = sim({A: setbar(flat(), "10:50", open=102.0, high=102.1, low=101.9, close=102.0)},
                 [mom_signal(A, t("10:30"), side="short")]).run()
        ex = events(st, "exit_fill")[0]
        self.assertEqual(ex["raw_price"], 102.0)
        self.assertAlmostEqual(ex["price"], adverse(102.0, "buy", BPS))   # adverse buy-side slippage
        self.assertTrue(ex["reason"].startswith("stop_gap"))

    def test_09_gap_through_target(self):
        st = sim({A: setbar(flat(), "10:50", open=103.0, high=103.1, low=102.9, close=103.0)},
                 [mom_signal(A, t("10:30"))]).run()
        ex = events(st, "exit_fill")[0]
        self.assertEqual(ex["step"], "opening_gaps_and_pending_exits")
        self.assertEqual(ex["price"], adverse(100.0, "buy", BPS) + 2.4)   # at the target, no improvement
        self.assertIn("opened beyond the target", ex["reason"])

    def test_entry_never_at_signal_candle_close(self):
        bars = setbar(setbar(flat(), "10:29", close=100.0), "10:30", open=101.0, high=101.05, low=100.95, close=101.0)
        st = sim({A: bars}, [mom_signal(A, t("10:30"))]).run(until=t("10:30"))
        en = events(st, "entry_fill")[0]
        self.assertEqual(en["raw_price"], 101.0)
        self.assertNotEqual(en["price"], 100.0)
        self.assertEqual(events(st, "signal_accepted")[0]["at"], en["at"])   # decided at 10:30, after 10:29 closed


class PartialAndLiquidityTests(unittest.TestCase):
    def test_10_partial_entry_fill(self):
        bars = setbar(flat(vol=10_000), "10:30", volume=0)
        st = sim({A: bars}, [mom_signal(A, t("10:30"))]).run()
        sch = events(st, "entry_scheduled")[0]
        self.assertEqual(sch["requested_qty"], 1000)
        self.assertEqual(len(events(st, "entry_bar_not_executable")), 1)          # zero volume at 10:30
        f = events(st, "entry_fill", "entry_fill_continued")
        self.assertEqual([(e["at"][11:16], e["executed_qty"], e["remaining_qty"]) for e in f],
                         [("10:31", 800, 200), ("10:32", 200, 0)])
        o = st["entries"][sch["signal_ref"]]
        self.assertEqual((o["state"], o["filled_qty"]), ("filled", 1000))
        self.assertEqual(st["book"]["closed"][0]["entry_fills"][1]["qty"], 200)

    def test_10b_partial_entry_unfilled_remainder(self):
        bars = drop(setbar(flat(vol=10_000), "10:30", volume=0), "10:32", "10:33", "10:34")
        st = sim({A: bars}, [mom_signal(A, t("10:30"))]).run(until=t("10:40"))
        o = list(st["entries"].values())[0]
        self.assertEqual((o["state"], o["filled_qty"], o["unfilled_qty"]), ("partial_expired", 800, 200))
        self.assertEqual(st["book"]["positions"][A]["qty"], 800)
        self.assertIn("unfilled 200", events(st, "entry_expired")[0]["reason"])

    def test_11_partial_exit_fill(self):
        bars = setbar(vol_from(flat(), "10:40", 5_000), "10:50", low=98.7)
        st = sim({A: bars}, [mom_signal(A, t("10:30"))]).run()
        ex = events(st, "exit_fill", "exit_fill_continued")
        self.assertEqual([(e["at"][11:16], e["executed_qty"], e["remaining_qty"]) for e in ex],
                         [("10:50", 500, 1583), ("10:51", 500, 1083), ("10:52", 500, 583), ("10:53", 500, 83),
                          ("10:54", 83, 0)])
        self.assertTrue(ex[0]["reason"].startswith("stop"))
        self.assertAlmostEqual(ex[1]["price"], adverse(100.0, "sell", BPS))   # remainder at the next open
        for e in ex:                                                          # costs on executed shares only
            want = CO.order_charges("sell", e["executed_qty"], e["price"], DAY, EXEC, REFS["execution"],
                                    BASE[REFS["execution"]]["sha256"])["total"]
            self.assertAlmostEqual(e["costs"], want)
        self.assertEqual(sum(tr["qty"] for tr in st["book"]["closed"]), 2083)
        self.assertEqual(st["book"]["positions"], {})

    def test_12_liquidity_capped_order(self):
        st = sim({A: flat(vol=10_000)}, [mom_signal(A, t("10:30"))]).run(until=t("10:30"))
        sch = events(st, "entry_scheduled")[0]
        self.assertEqual(sch["requested_qty"], 1000)                          # 10 % of mean 10,000
        self.assertIn("liquidity_cap", sch["risk_decision"])
        self.assertEqual(events(st, "entry_fill")[0]["executed_qty"], 1000)


class MissingDataTests(unittest.TestCase):
    def test_13_missing_entry_bar(self):
        st = sim({A: drop(flat(), "10:30")}, [mom_signal(A, t("10:30"))]).run(until=t("10:35"))
        self.assertEqual(events(st, "entry_bar_missing")[0]["at"][11:16], "10:30")
        en = events(st, "entry_fill")[0]
        self.assertEqual(en["at"][11:16], "10:31")
        self.assertEqual(st["entries"][en["signal_ref"]]["fills"][0]["delay_minutes"], 1)
        none = sim({A: drop(flat(), "10:30", "10:31", "10:32", "10:33", "10:34")},
                   [mom_signal(A, t("10:30"))]).run()
        self.assertEqual(fills(none), [])
        self.assertEqual(list(none["entries"].values())[0]["state"], "expired_unfilled")
        self.assertEqual(none["book"]["positions"], {})

    def test_14_15_missing_exit_bar_and_pending_retry(self):
        bars = drop(flat(), "11:30", "11:31")
        s = sim({A: bars}, [mom_signal(A, t("10:30"))])
        st = s.run(until=t("11:31"))
        self.assertEqual(events(st, "exit_scheduled")[0]["at"][11:16], "11:30")
        self.assertEqual([e["at"][11:16] for e in events(st, "exit_bar_missing")], ["11:30", "11:31"])
        self.assertIn(A, st["book"]["positions"])                              # not closed without a fill
        self.assertEqual((st["exits"][A]["state"], st["exits"][A]["retries"]), ("pending", 2))
        st = s.run()
        ex = events(st, "exit_fill")[0]
        self.assertEqual((ex["at"][11:16], ex["reason"].split(" ")[0]), ("11:32", "time_exit"))
        self.assertEqual(st["exit_history"][0]["retries"], 2)

    def test_missing_5m_bar(self):
        st = sim({A: drop(flat(), "10:27")}, [mom_signal(A, t("10:30"))]).run(until=t("10:35"))
        self.assertIn("5-minute bar 10:25 missing or incomplete", events(st, "signal_rejected")[0]["reason"])
        self.assertEqual(fills(st), [])

    def test_stale_data(self):
        bars = [b for b in flat() if b.start < t("10:20")]
        st = sim({A: bars}, [mom_signal(A, t("10:30"))]).run()
        self.assertIn("stale data", events(st, "signal_rejected")[0]["reason"])

    def test_duplicates_out_of_order_invalid_ohlc(self):
        base = flat()
        i = next(n for n, b in enumerate(base) if b.start == t("10:10"))
        same = base[:i + 1] + [base[i]] + base[i + 1:]
        st = sim({A: same}, [mom_signal(A, t("10:30"))]).run(until=t("10:30"))
        self.assertEqual(events(st, "data_fault")[0]["reason"].split(":")[0], "duplicate_identical")
        self.assertEqual(len(events(st, "entry_fill")), 1)                     # agreeing duplicate does not block
        conflict = base[:i + 1] + [dataclasses.replace(base[i], close=100.04)] + base[i + 1:]
        swapped = base[:i] + [base[i + 1], base[i]] + base[i + 2:]
        invalid = setbar(base, "10:12", high=90.0)
        for bars, kind in ((conflict, "duplicate_conflicting"), (swapped, "out_of_order"), (invalid, "invalid_ohlc")):
            st = sim({A: bars}, [mom_signal(A, t("10:30"))]).run(until=t("10:30"))
            self.assertTrue(any(e["reason"].startswith(kind) for e in events(st, "data_fault")), kind)
            self.assertIn("data fault", events(st, "signal_rejected")[0]["reason"])   # new entries fail closed
            self.assertEqual(fills(st), [])
        st = sim({A: swapped}, []).run(until=t("10:30"))
        self.assertEqual(events(st, "data_fault")[0]["at"][11:16], "10:11")    # known when it arrived

    def test_zero_volume_exit_bar_not_filled(self):
        bars = setbar(flat(), "11:30", volume=0)
        st = sim({A: bars}, [mom_signal(A, t("10:30"))]).run()
        self.assertEqual(events(st, "exit_bar_not_executable")[0]["at"][11:16], "11:30")
        self.assertEqual(events(st, "exit_fill")[0]["at"][11:16], "11:31")


class TimeExitTests(unittest.TestCase):
    def test_16_momentum_time_exit(self):
        bars = setbar(setbar(flat(), "11:29", close=101.0, high=101.05), "11:30", open=100.5, high=100.55, low=100.45,
                      close=100.5)
        st = sim({A: bars}, [mom_signal(A, t("10:30"))]).run()
        sch, ex = events(st, "exit_scheduled")[0], events(st, "exit_fill")[0]
        self.assertEqual((sch["at"][11:16], ex["at"][11:16]), ("11:30", "11:30"))
        self.assertIn("12 bars held", sch["reason"])
        self.assertEqual(ex["raw_price"], 100.5)                               # next open, not the 11:29 close
        self.assertAlmostEqual(ex["price"], adverse(100.5, "sell", BPS))

    def test_17_reversal_time_exit(self):
        st = sim({A: flat()}, [rev_signal(A, t("10:30"))]).run()
        sch, ex = events(st, "exit_scheduled")[0], events(st, "exit_fill")[0]
        self.assertEqual((sch["at"][11:16], ex["at"][11:16]), ("11:00", "11:00"))
        self.assertIn("6 bars held", sch["reason"])
        pos = st["book"]["closed"][0]
        self.assertEqual((pos["stop"], pos["target"]), (98.0, 103.0))         # swing stop, VWAP frozen at T

    def test_18_mandatory_square_off(self):
        bars = setbar(setbar(flat(), "15:09", close=101.0, high=101.05), "15:10", open=100.6, high=100.65,
                      low=100.55, close=100.6)
        st = sim({A: bars}, [mom_signal(A, t("14:25"))]).run()
        sch, ex = events(st, "exit_scheduled")[0], events(st, "exit_fill")[0]
        self.assertTrue(sch["reason"].startswith("square_off known at 15:10"))
        self.assertEqual((ex["at"][11:16], ex["raw_price"]), ("15:10", 100.6))
        self.assertEqual(st["unresolved"], [])

    def test_19_missing_square_off_bars_unresolved(self):
        late = [f"15:{m:02d}" for m in range(10, 30)]
        st = sim({A: drop(flat(), *late)}, [mom_signal(A, t("14:25"))]).run()
        self.assertEqual(events(st, "exit_fill"), [])
        self.assertIn(A, st["book"]["positions"])                              # never fabricated
        u = st["unresolved"][0]
        self.assertEqual((u["key"], u["qty"], u["pending_exit"]["state"], u["pending_exit"]["retries"]),
                         (A, 2083, "unresolved", 20))
        self.assertEqual(events(st, "unresolved_position")[0]["position_state"], "unresolved")
        with self.assertRaises(B.BookError):
            B.start_day(st["book"], DAY + timedelta(days=1), t("09:00"))     # cannot roll over silently

    def test_no_entries_after_cutoff(self):
        st = sim({A: flat()}, [mom_signal(A, t("14:30"))]).run()
        self.assertIn("entry cutoff 14:30", events(st, "signal_rejected")[0]["reason"])
        late = drop(flat(), "14:25", "14:26", "14:27", "14:28", "14:29")
        st = sim({A: late}, [mom_signal(A, t("14:25"))]).run()
        self.assertEqual(fills(st), [])
        self.assertEqual(list(st["entries"].values())[0]["state"], "expired_unfilled")


class RiskIntegrationTests(unittest.TestCase):
    def test_20_daily_loss_limit_during_replay(self):
        bars = {A: setbar(flat(), "10:50", open=95.0, high=95.05, low=94.95, close=95.0)
                if False else shift(flat(), "10:50", 95.0), Bk: flat()}
        st = sim(bars, [mom_signal(A, t("10:30")), mom_signal(Bk, t("11:00"))]).run()
        self.assertEqual(events(st, "daily_loss_halt")[0]["at"][11:16], "10:50")
        rej = events(st, "entry_rejected", key=Bk)[0]
        self.assertIn("daily_loss_limit", rej["reason"])
        self.assertEqual(events(st, "entry_fill", key=Bk), [])

    def test_21_kill_switch_during_open_position(self):
        bars = {A: setbar(flat(), "10:50", high=102.6), Bk: flat()}
        st = sim(bars, [mom_signal(A, t("10:30")), mom_signal(Bk, t("10:45"))],
                 kill=lambda x: x >= t("10:40")).run()
        self.assertEqual(events(st, "kill_switch_on")[0]["at"][11:16], "10:40")
        self.assertIn("kill_switch_active", events(st, "entry_rejected", key=Bk)[0]["reason"])
        self.assertTrue(events(st, "exit_fill", key=A)[0]["reason"].startswith("target"))   # exits continue

    def test_22_multiple_positions_exit_simultaneously(self):
        keys = [A, Bk, Ck]
        bars = {k: setbar(flat(), "11:00", low=98.0) for k in keys}
        st = sim(bars, [mom_signal(k, t("10:30"), rank=i + 1) for i, k in enumerate(keys)]).run()
        ex = events(st, "exit_fill")
        self.assertEqual([(e["at"][11:16], e["key"]) for e in ex], [("11:00", k) for k in keys])
        self.assertEqual(st["book"]["positions"], {})

    def test_position_limits_and_eligibility(self):
        keys = [A, Bk, Ck, Dk]
        bars = {k: flat() for k in keys}
        sigs = [mom_signal(k, t("10:30"), rank=i + 1) for i, k in enumerate(keys)]
        st = sim(bars, sigs).run(until=t("10:30"))
        self.assertEqual(len(events(st, "entry_scheduled")), 3)
        self.assertIn("max_long_positions", events(st, "entry_rejected", key=Dk)[0]["reason"])
        sh = sim({A: flat()}, [mom_signal(A, t("10:30"), side="short", eligible=False,
                                          failures=["short_selling UNKNOWN: no dated evidence"])]).run()
        self.assertIn("missing_short_eligibility", events(sh, "entry_rejected")[0]["reason"])
        self.assertEqual(fills(sh), [])

    def test_paper_needs_verified_and_live_refused(self):
        st = sim({A: flat()}, [mom_signal(A, t("10:30"))], mode="paper").run(until=t("10:30"))
        self.assertIn("VERIFIED", events(st, "entry_rejected")[0]["reason"])
        ok = sim({A: flat()}, [mom_signal(A, t("10:30"), tradability="VERIFIED")], mode="paper").run(until=t("10:30"))
        self.assertEqual(len(events(ok, "entry_fill")), 1)
        self.assertEqual(ok["data_label"], "PAPER (simulated)")
        with self.assertRaises(E.SimulatorError):
            sim({A: flat()}, [], mode="live")


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def resume_equals_full(self, bars, sigs, stop_at):
        full = sim(bars, sigs).run()
        part = sim(bars, sigs).run(until=stop_at)
        path = E.save_run(part, self.root)
        again = E.load_run(path)
        resumed = sim(bars, sigs, state=again).run()
        self.assertEqual(dump(resumed), dump(full))
        return E.load_run(path)                     # the checkpoint as saved (resuming mutates `again`)

    def test_23_restart_with_pending_exit(self):
        bars = {A: setbar(vol_from(flat(), "10:40", 5_000), "10:50", low=98.7)}
        saved = self.resume_equals_full(bars, [mom_signal(A, t("10:30"))], t("10:51"))
        self.assertEqual((saved["exits"][A]["state"], saved["exits"][A]["remaining_qty"]), ("partial", 1083))

    def test_24_restart_with_partial_fill(self):
        bars = {A: setbar(flat(vol=10_000), "10:30", volume=0)}
        saved = self.resume_equals_full(bars, [mom_signal(A, t("10:30"))], t("10:31"))
        o = list(saved["entries"].values())[0]
        self.assertEqual((o["state"], o["filled_qty"], o["remaining_qty"]), ("partial", 800, 200))

    def test_restart_refuses_tampered_or_foreign_state(self):
        part = sim({A: flat()}, [mom_signal(A, t("10:30"))]).run(until=t("10:40"))
        path = E.save_run(part, self.root)
        with self.assertRaises(E.SimulatorError):
            sim({A: flat()}, [], dataset_id="another-fixture", state=E.load_run(path))
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["run"]["book"]["positions"][A]["qty"] = 1
        path.write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaisesRegex(B.BookError, "checksum"):
            E.load_run(path)


class ReproducibilityTests(unittest.TestCase):
    def test_25_deterministic_replay(self):
        bars = {A: setbar(flat(), "10:50", low=98.7), Bk: setbar(flat(), "11:10", high=102.6), Ck: flat()}
        sigs = [mom_signal(A, t("10:30")), mom_signal(Bk, t("10:30"), rank=2), rev_signal(Ck, t("10:45"))]
        one = sim(bars, sigs).run()
        two = sim(dict(reversed(list(bars.items()))), list(reversed(sigs))).run()
        self.assertEqual(dump(one), dump(two))
        md = one["metadata"]
        for k in ("dataset_id", "simulator", "execution_model", "strategy_versions", "specs", "cost_model",
                  "slippage_scenario"):
            self.assertIn(k, md)
        self.assertEqual(md["simulator"]["version"], E.SIMULATOR_VERSION)
        self.assertEqual(md["cost_model"]["sha256"], BASE[REFS["execution"]]["sha256"])
        self.assertEqual((one["started_at"][11:16], one["ended_at"][11:16]), ("09:15", "15:30"))

    def test_26_no_lookahead(self):
        seen = []

        class Spy(ScriptedSignals):
            def decide(self, view: View):
                ends = [b.end for bs in view.bars_1m.values() for b in bs]
                ends5 = [b.end for bs in view.bars_5m.values() for b in bs]
                seen.append((view.t, max(ends), max(ends5)))
                return super().decide(view)

        sigs = [mom_signal(A, t("10:30"))]
        bars = flat()
        st = sim({A: bars}, [], source=Spy(sigs)).run()
        self.assertTrue(seen and all(e1 <= tt and e5 <= tt for tt, e1, e5 in seen))
        crash = shift(bars, "11:00", 50.0)                                  # change only the future
        st2 = sim({A: crash}, [], source=Spy(sigs)).run()
        before = [e for e in st["events"] if e["at"] < t("11:00").isoformat(timespec="minutes")]
        before2 = [e for e in st2["events"] if e["at"] < t("11:00").isoformat(timespec="minutes")]
        self.assertEqual(before, before2)

        class Cheat(ScriptedSignals):
            def decide(self, view):
                return [dict(mom_signal(A, view.t + timedelta(minutes=5)))]
        with self.assertRaises(E.SimulatorError):
            sim({A: bars}, [], source=Cheat([])).run()

    def test_27_no_fabricated_fills(self):
        holes = [f"{h}:{m:02d}" for h, m in ((10, 30), (10, 51), (11, 30), (11, 31))]
        bars = {A: drop(setbar(vol_from(flat(), "10:40", 5_000), "10:50", low=98.7), *holes),
                Bk: drop(flat(), *[f"15:{m:02d}" for m in range(10, 30)])}
        st = sim(bars, [mom_signal(A, t("10:30")), mom_signal(Bk, t("14:25"))]).run()
        by_min = {k: {b.start.isoformat(timespec="minutes"): b for b in v} for k, v in bars.items()}
        self.assertTrue(fills(st))
        for e in fills(st):
            bar = by_min[e["key"]].get(e["at"])
            self.assertIsNotNone(bar, e)
            self.assertGreater(bar.volume, 0)
            self.assertTrue(bar.low - 1e-9 <= e["raw_price"] <= bar.high + 1e-9 or e["raw_price"] == bar.open, e)
        self.assertEqual(st["unresolved"][0]["key"], Bk)


class SessionTests(unittest.TestCase):
    def test_full_synthetic_session_concurrent_positions(self):
        keys = ["SYN|K1", "SYN|K2", "SYN|K3", "SYN|K4", "SYN|K5", "SYN|K6"]
        bars = {keys[0]: setbar(flat(), "10:52", high=102.6),               # long target
                keys[1]: setbar(flat(200.0), "11:05", high=203.0),          # short stop (high through)
                keys[2]: setbar(vol_from(flat(), "10:40", 5_000), "10:55", low=98.0),   # long stop, partial exit
                keys[3]: drop(flat(), "11:00"),                              # reversal time exit delayed a bar
                keys[4]: flat(),                                             # rejected: max longs
                keys[5]: shift(flat(300.0), "13:20", 294.0)}                  # short target via gap (target 295.14)
        sigs = [mom_signal(keys[0], t("10:30"), rank=1), mom_signal(keys[1], t("10:30"), side="short", close=200.0,
                                                                     atr=2.0, rank=2),
                mom_signal(keys[2], t("10:30"), rank=3), rev_signal(keys[3], t("10:30")),
                mom_signal(keys[4], t("10:35"), rank=1),
                mom_signal(keys[5], t("13:00"), side="short", close=300.0, atr=2.0)]
        s = sim(bars, sigs)
        lim = BASE[REFS["portfolio"]]["doc"]["limits"]
        for m in s.minutes:
            st = s.run(until=m)
            c = B.counts(st["book"])
            self.assertLessEqual(c["open"], lim["max_open_positions"])
            self.assertLessEqual(c["long"], lim["max_long_positions"])
            self.assertLessEqual(c["short"], lim["max_short_positions"])
            # no tolerance: the configured limits against the CURRENT equity (after every charge paid),
            # at actual fill prices; cost-aware pre-trade sizing keeps this session inside them
            eq = B.equity(st["book"])
            self.assertLessEqual(B.open_risk(st["book"]), eq * lim["max_open_risk_pct"] / 100)
            self.assertLessEqual(B.notional(st["book"]), eq * lim["max_gross_exposure_pct"] / 100)
        st = s.run()
        self.assertEqual(st["status"], "completed")
        self.assertEqual(st["book"]["positions"], {})
        reasons = {e["key"]: e["reason"].split(" ")[0] for e in events(st, "exit_fill")}
        self.assertEqual(reasons[keys[0]], "target")
        self.assertTrue(reasons[keys[1]].startswith("stop"))
        self.assertTrue(reasons[keys[2]].startswith("stop"))
        self.assertEqual(reasons[keys[3]], "time_exit")
        self.assertEqual(reasons[keys[5]], "target")
        self.assertIn("max_long_positions", events(st, "entry_rejected", key=keys[4])[0]["reason"])
        bk = st["book"]
        self.assertAlmostEqual(B.equity(bk), bk["initial_capital"] + sum(tr["net_pnl"] for tr in bk["closed"]))
        self.assertAlmostEqual(bk["costs_paid"], sum(e["costs"] for e in fills(st)))
        summ = E.summary(st)
        self.assertEqual(summ["totals"]["fills"], len(fills(st)))
        self.assertEqual(summ["unresolved"], [])
        # allocation and the revalidation at the open size the same way (slipped reference, cost projection),
        # so no order is cut at the open; every fill passed the post-fill check without a breach
        self.assertEqual(summ["partial_fills"], [])
        self.assertEqual(summ["risk_breaches"], [])
        self.assertEqual(len(st["risk_checks"]), len(fills(st)))
        self.assertTrue(all(c["breaches"] == [] for c in st["risk_checks"]))
        peak = max(c["open_risk"] / c["equity"] for c in st["risk_checks"])
        self.assertLessEqual(peak, lim["max_open_risk_pct"] / 100)

    def test_real_strategy_session(self):
        """The real momentum module decides on 5-minute bars derived from 1-minute bars."""
        five = today_from_closes(RISE + [RISE[-1]] * 51, first_open=100.0)
        one = []
        for b in five:
            one.append(Candle(b.start, b.open, b.high, b.low, b.close, b.volume // 5, 0.0, 1, True))
            for k in range(1, 5):
                one.append(Candle(b.start + timedelta(minutes=k), b.close, b.close, b.close, b.close, b.volume // 5,
                                  0.0, 1, True))
        key = "SYNTH|TEST1"
        src = StrategySignals(strategies={"momentum_continuation": BASE[REFS["momentum_continuation"]]["doc"]},
                              common=BASE[REFS["common"]]["doc"], mode="historical", prev_by_key={key: prev_ok()},
                              eligibility_by_key={key: unknown_el()}, circuit_scenario="exploratory")
        st = sim({key: one}, [], source=src, history_5m={key: history()},
                 strategies=["momentum_continuation"]).run()
        acc = events(st, "signal_accepted")
        self.assertEqual(acc[0]["at"][11:16], "10:20")
        en = events(st, "entry_fill")[0]
        self.assertEqual(en["at"][11:16], "10:20")
        bar1020 = next(b for b in one if b.start == t("10:20"))
        self.assertEqual(en["raw_price"], bar1020.open)
        self.assertIn("liquidity_cap", events(st, "entry_scheduled")[0]["risk_decision"])
        self.assertTrue(events(st, "exit_fill"))
        self.assertEqual(st["book"]["positions"], {})
        self.assertEqual(dump(st), dump(sim({key: one}, [], source=src, history_5m={key: history()},
                                            strategies=["momentum_continuation"]).run()))


class SimulatorSpecTests(unittest.TestCase):
    def test_config_cannot_change_event_order_or_disable_controls(self):
        import copy
        from nse_trader.strategy import spec as S
        doc = BASE[REFS["simulator"]]["doc"]
        S.validate_simulator(copy.deepcopy(doc))
        for path, value in (("event_order", list(reversed(doc["event_order"]))), ("partial_fills", False),
                            ("fill_capacity", "execution_bar_volume"), ("zero_volume_bar", "fill"),
                            ("data_fault_policy", "ignore"), ("entry_window_minutes", 30),
                            ("max_stale_minutes", 0), ("default_liquidity_scenario", "exploratory"),
                            ("liquidity_scenarios", {"strict": {"insufficient_volume_evidence": "fill_remaining"},
                                                     "exploratory": doc["liquidity_scenarios"]["exploratory"]}),
                            ("liquidity_scenarios", {"strict": doc["liquidity_scenarios"]["strict"],
                                                     "exploratory": {"insufficient_volume_evidence": "unlimited",
                                                                     "min_evidence_bars": 1}}),
                            ("pre_trade_cost_projection", False), ("session_end", "square_off_at_last_close"),
                            ("session_continuation_policy", "carry_positions"),
                            ("post_fill_risk_check", dict(doc["post_fill_risk_check"], on_breach="log_only")),
                            ("exit_capacity_unmeasurable", "fill_remaining_labelled")):
            bad = copy.deepcopy(doc)
            bad[path] = value
            with self.assertRaises(S.SpecError, msg=path):
                S.validate_simulator(bad)
        bad = copy.deepcopy(doc)
        bad["allow_live"] = True
        with self.assertRaises(S.SpecError):
            S.validate_simulator(bad)


if __name__ == "__main__":
    unittest.main()
