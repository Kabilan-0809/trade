"""P1 (docs/PAPER_TRADING_DESIGN.md 5.3): Simulator.ingest() + run(until) streaming must give a state identical
to one batch run over the same arrival-ordered feed. SYNTHETIC fixtures and preset synthetic worlds only.

Streaming harness: bar i of an instrument becomes known at the latest start among its bars 0..i (a bar is
never known before the bars that arrived ahead of it); at each minute m the bars known at m are ingested and
the simulator runs to m."""

from __future__ import annotations

import json
import unittest
from datetime import timedelta

from nse_trader.backtest import engine as BE
from nse_trader.backtest.data import preset_world
from nse_trader.marketdata.models import Candle
from nse_trader.simulator import engine as E
from nse_trader.simulator.signals import ScriptedSignals
from tests.sim_fixtures import REAL, drop, flat, mom_signal, rev_signal, setbar, shift, sim, t
from tests.test_lsrr_simulator import A as LA, lsig, lsim

ONE = timedelta(minutes=1)


def dump(st: dict) -> str:
    return json.dumps(E._js(st), sort_keys=True)


def known_minute(bars: list[Candle], i: int, grid: list):
    first, last = grid[0], grid[-1]
    m = max(b.start for b in bars[: i + 1])
    return min(max(m, first), last)


def empty_like(s: E.Simulator) -> E.Simulator:
    """The same simulator with no bars yet (the run state built in __init__ never depends on the bars)."""
    full = s.data.bars_1m
    s.data.bars_1m = {k: [] for k in full}
    s.good, s.faults = E.validate_feed(s.data, s.cfg["session_last_bar"])
    s.starts = {k: list(v) for k, v in s.good.items()}
    return s, full


def stream(s: E.Simulator) -> dict:
    s, full = empty_like(s)
    by_minute = {}
    for key, lst in full.items():
        for i, b in enumerate(lst):
            by_minute.setdefault(known_minute(lst, i, s.minutes), {}).setdefault(key, []).append(b)
    for m in s.minutes:
        if m in by_minute:
            s.ingest(by_minute[m])
        s.run(until=m)
    return s.run()


class StreamedEqualsBatchFixtures(unittest.TestCase):
    def check(self, make):
        batch = make().run()
        streamed = stream(make())
        self.assertEqual(batch["status"], "completed")
        self.assertEqual(dump(streamed), dump(batch))
        return batch

    def test_concurrent_positions_session(self):
        keys = ["SYN|K1", "SYN|K2", "SYN|K3", "SYN|K4", "SYN|K5", "SYN|K6"]
        bars = {keys[0]: setbar(flat(), "10:52", high=102.6), keys[1]: setbar(flat(200.0), "11:05", high=203.0),
                keys[2]: setbar(flat(), "10:55", low=98.0), keys[3]: drop(flat(), "11:00"), keys[4]: flat(),
                keys[5]: shift(flat(300.0), "13:20", 294.0)}
        sigs = [mom_signal(keys[0], t("10:30"), rank=1),
                mom_signal(keys[1], t("10:30"), side="short", close=200.0, atr=2.0, rank=2),
                mom_signal(keys[2], t("10:30"), rank=3), rev_signal(keys[3], t("10:30")),
                mom_signal(keys[4], t("10:35"), rank=1),
                mom_signal(keys[5], t("13:00"), side="short", close=300.0, atr=2.0)]
        st = self.check(lambda: sim(bars, sigs))
        self.assertTrue([e for e in st["events"] if e["type"] == "exit_fill"])

    def test_missing_bars_zero_volume_and_unresolved(self):
        a, b = "SYN|AAA", "SYN|BBB"
        bars = {a: setbar(drop(flat(), "10:35", "15:10", "15:11", "15:12", "15:13", "15:14", "15:15"), "10:40", volume=0),
                b: [x for x in flat() if x.start < t("10:33")]}        # no bars after 10:32: exit never fills
        sigs = [mom_signal(a, t("10:30")), mom_signal(b, t("10:30"), rank=2)]
        st = self.check(lambda: sim(bars, sigs))
        self.assertTrue(st["unresolved"])

    def test_data_faults_in_arrival_order(self):
        a = "SYN|AAA"
        base = flat()
        i = next(n for n, x in enumerate(base) if x.start == t("11:00"))
        bad = [x if x.start != t("11:30") else Candle(x.start, 100, 99, 101, 100, 10, 0.0, 1, True) for x in base]
        # out of order: 11:00 arrives after 11:01 (known at 11:01); invalid OHLC at 11:30; identical duplicate in order
        arrived = bad[:i] + [bad[i + 1], bad[i]] + bad[i + 2:]
        j = next(n for n, x in enumerate(arrived) if x.start == t("12:00"))
        arrived = arrived[: j + 1] + [arrived[j]] + arrived[j + 1:]
        st = self.check(lambda: sim({a: arrived}, [mom_signal(a, t("13:00"))]))
        kinds = {e["reason"].split(":")[0] for e in st["events"] if e["type"] == "data_fault"}
        self.assertTrue({"out_of_order", "invalid_ohlc", "duplicate_identical"} <= kinds)

    def test_kill_switch(self):
        a = "SYN|AAA"
        self.check(lambda: sim({a: flat()}, [mom_signal(a, t("10:30")), mom_signal(a, t("12:00"))],
                               kill=lambda x: t("11:00") <= x < t("13:00")))

    def test_lsrr_trailing_stop_session(self):
        bars = {LA: shift(shift(flat(1000.0), "10:10", 1006.0), "10:30", 1003.0)}
        st = self.check(lambda: lsim(bars, [lsig(LA, t("10:00"), close=1000.0)]))
        self.assertTrue([e for e in st["events"] if e["type"] == "stop_updated"])


class StreamedEqualsBatchPresets(unittest.TestCase):
    """Real strategy modules (momentum, reversal, LSRR v2) over the preset synthetic worlds, every patterned
    session, built exactly as the backtester builds them."""

    def sessions(self, world, strategies, slippage="base"):
        days = world.sessions()[20:]
        cfg = BE.BacktestConfig(run_id="p1-stream", mode="synthetic", strategies=strategies, start=days[0].isoformat(),
                                end=days[-1].isoformat(), slippage=slippage, circuit="exploratory",
                                liquidity="strict")
        bt = BE.Backtest(cfg, world, folder=REAL)
        return bt, days

    def run_world(self, name, strategies):
        world = preset_world(name)
        bt, days = self.sessions(world, strategies)
        ch = bt.st["chains"][0]
        signals = 0
        for day in days:
            sb, _, _ = bt._sim(ch, day, None)
            batch = sb.run()
            ss, _, _ = bt._sim(ch, day, None)
            streamed = stream(ss)
            self.assertEqual(dump(streamed), dump(batch), f"{name} {strategies} {day}")
            signals += len([e for e in batch["events"] if e["type"] == "signal_accepted"])
        return signals

    def test_momentum(self):
        self.assertGreater(self.run_world("demo", ["momentum_continuation"]), 0)

    def test_reversal(self):
        self.run_world("demo", ["vwap_reversal"])

    def test_both_shared_and_short_evidence(self):
        self.run_world("demo_short_evidence", ["momentum_continuation", "vwap_reversal"])

    def test_lsrr_v2(self):
        self.run_world("demo", ["lsrr"])


class IngestGuards(unittest.TestCase):
    def setUp(self):
        self.a = "SYN|AAA"
        self.s, self.full = empty_like(sim({self.a: flat()}, [mom_signal(self.a, t("10:30"))]))

    def bars_until(self, hhmm):
        return [b for b in self.full[self.a] if b.start <= t(hhmm)]

    def test_unknown_key_refused(self):
        with self.assertRaisesRegex(E.SimulatorError, "not an instrument"):
            self.s.ingest({"SYN|ZZZ": self.bars_until("09:15")})

    def test_future_bar_refused_with_known_at(self):
        with self.assertRaisesRegex(E.SimulatorError, "lookahead"):
            self.s.ingest({self.a: self.bars_until("09:20")}, known_at=t("09:20"))
        self.assertEqual(self.s.data.bars_1m[self.a], [])
        r = self.s.ingest({self.a: self.bars_until("09:20")}, known_at=t("09:21"))
        self.assertEqual(r["accepted"], 6)

    def test_retroactive_bar_refused_and_state_untouched(self):
        self.s.ingest({self.a: [b for b in self.bars_until("10:00") if b.start != t("09:40")]})
        self.s.run(until=t("10:00"))
        before = dump(self.s.st), list(self.s.data.bars_1m[self.a])
        late = next(b for b in self.full[self.a] if b.start == t("09:40"))
        with self.assertRaisesRegex(E.SimulatorError, "already processed"):
            self.s.ingest({self.a: [late]})
        self.assertEqual((dump(self.s.st), list(self.s.data.bars_1m[self.a])), before)

    def test_revised_past_bar_refused(self):
        self.s.ingest({self.a: self.bars_until("10:00")})
        self.s.run(until=t("10:00"))
        old = next(b for b in self.full[self.a] if b.start == t("09:50"))
        revised = Candle(old.start, old.open, old.high + 1, old.low, old.close, old.volume, 0.0, 1, True)
        with self.assertRaisesRegex(E.SimulatorError, "already processed"):
            self.s.ingest({self.a: [revised]})

    def test_completed_run_refuses(self):
        self.s.ingest({self.a: self.full[self.a]})
        self.s.run()
        with self.assertRaisesRegex(E.SimulatorError, "completed"):
            self.s.ingest({self.a: []})

    def test_scripted_source_unchanged(self):
        self.assertIsInstance(self.s.source, ScriptedSignals)


if __name__ == "__main__":
    unittest.main()
