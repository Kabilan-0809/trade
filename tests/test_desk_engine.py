"""AI desk engine, file requests, facts and CLI decision path. SYNTHETIC feed, fake clock, no network."""
import json
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from nse_trader.clock import IST
from nse_trader.desk import cli, facts, ipc
from nse_trader.desk import engine as E
from nse_trader.live import thresholds as T
from nse_trader.marketdata.models import Candle, DailyBar, FeedTick
from tests import paper_test_config as PT
from tests.desk_fixtures import D, K, K2, S1, at, enter, simple
from tests.sim_fixtures import REAL
from tests.test_paper_session import candle, quote

SEC = timedelta(seconds=1)
IDX = "NSE_INDEX|Nifty 50"
GOOD = {"free_disk": 100.0, "free_ram": 8.0, "engine_memory": 0.1}


def build(tmp, now, *, observe=False, drop=(), measure=lambda r: GOOD, keys=(K, K2)):
    paper = PT.make_folder(Path(tmp))
    rt = Path(tmp) / "runtime"
    rt.mkdir(exist_ok=True)
    pol = T.load_current(paper, "ai_desk")["doc"]
    kw = dict(mode="A", strategy_folder=REAL, paper_folder=paper, journal_path=Path(tmp) / "s" / "journal.jsonl",
              checkpoint_path=Path(tmp) / "s" / "checkpoint.json", run_id="t", runtime_dir=rt, alert_sinks=[lambda *a: None])
    (Path(tmp) / "s").mkdir(exist_ok=True)
    inst = {k: {"symbol": k.split("|")[1], "kind": "equity"} for k in keys} | {IDX: {"symbol": "NIFTY 50", "kind": "index"}}
    e = E.Engine(root=rt / "desk", feed_dir=Path(tmp) / "feed", instruments=inst, sectors={v["symbol"]: "IT" for v in
                 inst.values()}, ticks={k: 0.05 for k in keys}, rules={"min_price": 50, "min_avg_daily_traded_value": 1e7,
                 "allowed_series": ["EQ"]}, policy=pol, safety=T.load(paper, "paper_thresholds", 1)["doc"]["safety"],
                 now=now, session=kw, observe=observe, measure=measure, drop_at=list(drop))
    e.desk.eligibility = lambda s, p, n: {"eligible": True, "failures": []}
    return e


def frame(ticks, now, kind="live_feed", delay=0.1):
    return {"type": kind, "current_ts": now - timedelta(seconds=delay), "ticks": ticks, "problems": [],
            "market_info": None}


def play(e, first, last, keys=(K, K2), delay=0.1):
    m = at(first)
    while m <= at(last):
        for sec in (0.5, 30.0, 59.5):
            t = m + timedelta(seconds=sec)
            c = candle(m)
            e.on_decoded(frame([FeedTick(key=k, mode="full", t_recv=t, ltp=1000.0, cp=990.0, ltt=t - SEC / 10,
                                         i1=Candle(m, c.open, c.high, c.low, c.close, c.volume, 0.0, 1, False))
                                for k in keys] + [FeedTick(key=IDX, mode="full", t_recv=t, ltp=100.0, cp=101.0,
                                                           ltt=t - SEC / 10)], t, delay=delay), t)
            e.tick(t)
        m += timedelta(minutes=1)
    e.tick(m + 5 * SEC)
    return m + 5 * SEC


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.tmp = t.name

    def engine(self, start="09:58", up=True, **kw):
        e = build(self.tmp, at(start), **kw)
        self.addCleanup(e.memory.close)
        e.obs.market_info = {"segment_status": {"NSE_EQ": "NORMAL_OPEN"}}
        if up:
            e.on_state("UP", None, at(start))
        return e

    def send(self, e, rid, kind, doc, created, now):
        ipc.write_json(e.root / "inbox" / f"{rid}.json", {"id": rid, "kind": kind, "doc": doc,
                                                         "created_at": created.isoformat()})
        e.tick(now)
        return ipc.read_json(e.root / "outbox" / f"{rid}.json")


class EngineTests(Base):
    def test_request_to_closed_trade_in_memory(self):
        e = self.engine()
        now = play(e, "10:00", "10:06")
        r = self.send(e, "D1", "act", enter(), now, now)
        self.assertTrue(r["accepted"], r)
        e.on_decoded(frame([quote(K, now + SEC, bids=((1000.0, 4000),), asks=((1000.05, 4000),))], now + SEC), now + SEC)
        p = self.send(e, "Q1", "portfolio", {}, now + SEC, now + SEC)
        self.assertEqual([x["symbol"] for x in p["positions"]], [S1])
        self.send(e, "D2", "act", simple("exit"), now + 2 * SEC, now + 2 * SEC)
        e.on_decoded(frame([quote(K, now + 3 * SEC, bids=((1001.0, 4000),), asks=((1001.05, 4000),))], now + 3 * SEC),
                     now + 3 * SEC)
        e.tick(now + 4 * SEC)
        t = e.memory.trades()
        self.assertEqual([x["id"] for x in t], ["D1"])
        self.assertEqual(e.memory.performance("intraday")["by_setup"]["all"]["trades"], 0)  # SYNTHETIC never counted
        self.assertEqual(e.errors, {})

    def test_snapshot_and_stock(self):
        e = self.engine()
        now = play(e, "10:00", "10:06")
        s = ipc.read_json(e.root / "snapshot.json")
        self.assertEqual(s["market"]["indices"]["NIFTY 50"]["change_pct"], -0.99)
        self.assertEqual(s["market"]["advancing"], 2)
        self.assertEqual(len(s["radar"]["strong_vs_weak"]["matches"]), 2)
        x = self.send(e, "Q", "stock", {"symbol": S1}, now, now)
        self.assertEqual((x["live"]["ltp"], x["quality"]["window_problem"], len(x["bars_1m"])), (1000.0, None, 6))  # 10:06 is not final yet
        self.assertTrue(self.send(e, "Q2", "stock", {"symbol": "ZZ"}, now, now)["error"])

    def test_stale_request_is_not_executed(self):
        e = self.engine()
        now = play(e, "10:00", "10:06")
        r = self.send(e, "D1", "act", enter(), now - 20 * SEC, now)
        self.assertFalse(r["accepted"])
        self.assertEqual(e.desk.orders, {})

    def test_bad_request_files_do_not_stop_the_engine(self):
        e = self.engine()
        (e.root / "inbox").mkdir(parents=True)
        (e.root / "inbox" / "bad.json").write_text("{", encoding="utf-8")
        e.tick(at("09:59"))
        self.assertTrue((e.root / "inbox" / "bad.bad").exists())
        r = self.send(e, "Z", "act", {"action": "enter", "symbol": ["x"]}, at("09:59"), at("09:59"))
        self.assertFalse(r["accepted"])
        self.assertIsNone(e.desk.emergency)

    def test_no_entries_before_the_first_connection_or_while_observing(self):
        e = self.engine(up=False)
        self.assertFalse(e.desk.can_enter())
        o = build(tempfile.mkdtemp(dir=self.tmp), at("09:58"), observe=True)
        self.addCleanup(o.memory.close)
        o.on_state("UP", None, at("09:58"))
        now = play(o, "10:00", "10:06")
        r = self.send(o, "D1", "act", enter(), now, now)
        self.assertIn("OBSERVE_ONLY", " ".join(r["reasons"]))

    def test_clock_offset_resources_and_segment_block(self):
        e = self.engine()
        play(e, "10:00", "10:02", delay=5.0)
        self.assertIn("S4", e.desk.blocks)
        e.measure = lambda r: dict(GOOD, free_ram=None)
        e.obs.market_info = {"segment_status": {"NSE_EQ": "HALT"}}
        play(e, "10:03", "10:05")
        self.assertNotIn("S4", e.desk.blocks)
        self.assertIn("S9", e.desk.blocks)
        self.assertIn("S2_MARKET_STATUS", e.desk.blocks)

    def test_protection_failure_is_an_emergency_and_reporting_failure_is_not(self):
        e = self.engine()
        with mock.patch.object(e, "_snapshot_step", side_effect=RuntimeError("x")):
            e.tick(at("09:59"))
        self.assertIsNone(e.desk.emergency)
        self.assertTrue(e.errors)
        with mock.patch.object(e.desk, "advance", side_effect=RuntimeError("x")):
            e.tick(at("09:59", 1))
        self.assertIsNotNone(e.desk.emergency)

    def test_file_failures_never_stop_protection(self):
        e = self.engine()
        now = play(e, "10:00", "10:06")
        self.send(e, "D1", "act", enter(), now, now)
        e.on_decoded(frame([quote(K, now + SEC, bids=((1000.0, 4000),), asks=((1000.05, 4000),))], now + SEC), now + SEC)
        with mock.patch.object(E.ipc, "take", side_effect=OSError("disk")), \
                mock.patch.object(E.ipc, "write_json", side_effect=OSError("disk")), \
                mock.patch.object(e.obs, "on_decoded", side_effect=OSError("disk")), \
                mock.patch.object(e.obs, "on_state", side_effect=OSError("disk")):
            t = now + 2 * SEC
            e.on_state("UP", None, t)
            e.on_decoded(frame([FeedTick(key=K, mode="full", t_recv=t, ltp=989.0, ltt=t - SEC / 10)], t), t)
            e.tick(t)
            e.on_decoded(frame([quote(K, t + SEC, bids=((988.9, 4000),), asks=((989.0, 4000),))], t + SEC), t + SEC)
        self.assertEqual(e.desk.book["positions"], {})             # the stop still worked
        self.assertIsNone(e.desk.emergency)
        self.assertTrue(e.errors)

    def test_quality_log_and_planned_drop(self):
        with self.assertRaises(E.EngineError):
            build(tempfile.mkdtemp(dir=self.tmp), at("09:58"), drop=[at("10:01")])
        e = self.engine(observe=True, drop=[at("10:01")])
        self.assertFalse(e.planned_drop(at("10:00")))
        self.assertTrue(e.planned_drop(at("10:01")))
        self.assertFalse(e.planned_drop(at("10:02")))
        play(e, "10:02", "10:04")
        rows = [json.loads(x) for x in (e.root / "validation" / f"{D}.jsonl").read_text().splitlines()]
        self.assertEqual([r["event"] for r in rows][:2], ["start", "state"])
        m = [r for r in rows if r["event"] == "minute"][-1]
        self.assertEqual((m["messages"], m["delay_min"], m["feed"]), (2, 0.1, "UP"))

    def test_day_figures_are_withheld_after_a_late_start(self):
        e = self.engine()                                          # started 09:58
        now = play(e, "10:00", "10:06")
        x = self.send(e, "Q", "stock", {"symbol": S1}, now, now)["live"]
        self.assertIn("partial_day", x)
        self.assertNotIn("vwap", x)
        self.assertEqual(x["missing_minutes"], 45)

    def test_stop_waits_for_open_positions(self):
        e = self.engine()
        now = play(e, "10:00", "10:06")
        self.send(e, "D1", "act", enter(), now, now)
        e.on_decoded(frame([quote(K, now + SEC, bids=((1000.0, 4000),), asks=((1000.05, 4000),))], now + SEC), now + SEC)
        (e.root / "STOP").write_text("x")
        self.assertFalse(e.should_stop(now + 2 * SEC))
        e.desk.book["positions"].clear()
        self.assertTrue(e.should_stop(now + 2 * SEC))

    def test_status_reader_and_lock(self):
        e = self.engine()
        e.tick(at("09:59"))
        e.obs._written = 0.0                                       # the write interval uses the real clock
        e.tick(at("09:59", 30))
        self.assertTrue(E.read_status(e.root, at("09:59", 31))["running"])
        self.assertFalse(E.read_status(e.root, at("10:01"))["running"])
        h = E.lock(e.root)
        with self.assertRaises(E.EngineError):
            E.lock(e.root)
        h.close()
        E.lock(e.root).close()


class CliTests(Base):
    """act: the reasoning is stored first; the engine answers through files."""

    def setUp(self):
        super().setUp()
        self.e = self.engine()
        self.now = play(self.e, "10:00", "10:06")
        root = Path(self.tmp)
        (root / "config").mkdir()
        import shutil
        shutil.copytree(root / "paper", root / "config" / "paper")
        self.paths = SimpleNamespace(runtime=root / "runtime", root=root, kill_switch=root / "runtime" / "KILL")

    def run_cli(self, action, serve=True, **kw):
        got = {}

        def emit(cmd, now, data, warnings, errors, exit_code=None):
            got.update(data=data, errors=errors, code=2 if errors else exit_code or 0)
            return got["code"]
        stop = threading.Event()
        real = ipc.ask

        def ask(root, rid, kind, doc, now, **k):          # the test plays the engine's part between write and read
            th = threading.Timer(0.1, lambda: [ipc.answer(root, r["id"], self.e._answer(r, now))
                                               for r in ipc.take(root)])
            if serve:
                th.start()
            try:
                return real(root, rid, kind, doc, now, timeout=5 if serve else 0.2)
            finally:
                th.join() if serve else None
        self.e.memory.close()                             # SQLite connections stay in their own thread
        with mock.patch.object(cli.ipc, "ask", ask), \
                mock.patch.object(cli.E, "read_status", lambda r, n: {"running": True}):
            cli.run(SimpleNamespace(action=action, **kw), self.now, self.paths, emit, lambda: False)
        stop.set()
        return got

    def file(self, doc):
        p = Path(self.tmp) / "doc.json"
        p.write_text(json.dumps(doc), encoding="utf-8")
        return str(p)

    def test_entry_needs_fresh_stock_evidence_then_is_recorded_and_executed(self):
        r = self.run_cli("act", file=self.file(enter()))
        self.assertEqual((r["code"], r["data"]["recorded"]), (1, False))
        ev = self.run_cli("stock", symbol=S1)["data"]["evidence_id"]
        r = self.run_cli("act", file=self.file(enter(evidence=[ev])))
        self.assertTrue(r["data"]["accepted"], r)
        res = self.run_cli("result", id=r["data"]["decision_id"])["data"]
        self.assertEqual(res["results"][0]["status"], "accepted")
        self.assertEqual(res["decision"]["doc"]["thesis"]["why"], "test")

    def test_wait_is_recorded_without_the_engine(self):
        ev = self.run_cli("stock", symbol=S1)["data"]["evidence_id"]
        r = self.run_cli("act", serve=False, file=self.file(simple("wait", evidence=[ev])))
        self.assertTrue(r["data"]["recorded"])

    def test_unanswered_request_is_withdrawn_and_recorded(self):
        ev = self.run_cli("stock", symbol=S1)["data"]["evidence_id"]
        r = self.run_cli("act", serve=False, file=self.file(enter(evidence=[ev])))
        self.assertEqual(r["data"]["status"], "not_executed")
        self.assertEqual(list((self.e.root / "inbox").glob("*.json")), [])

    def test_user_only_commands_refuse_claude(self):
        r = self.run_cli("surveillance-import", serve=False)
        self.assertIn("only the user", r["errors"][0])
        r = self.run_cli("config", serve=False, set=["radar.reversal.min_drawdown_pct=20"], reason="x")
        self.assertIn("only the user", r["errors"][0])
        r = self.run_cli("config", serve=False, set=None, reason=None)
        self.assertEqual(r["data"]["provisional"]["books.intraday.max_entries_per_day"]["value"], 6)
        r = self.run_cli("start", serve=False, observe=False, recover=False, limit=None, minutes=None, drop_at=None)
        self.assertIn("only the user", r["errors"][0])


class SessionFolderTests(Base):
    """Which session a start continues; it never overwrites or silently restarts one."""

    def args(self, now, **kw):
        root = Path(self.tmp)
        paths = SimpleNamespace(root=PT.REAL_PAPER.parents[1], runtime=root / "runtime")
        return cli.session_arguments(paths, root / "runtime" / "desk", now, **{"observe": False, "recover": False, **kw})

    def run_day(self, ended=True):
        from tests.desk_fixtures import Desk
        folder = Path(self.tmp) / "runtime" / "desk" / "sessions" / D.isoformat()
        folder.mkdir(parents=True)
        d = Desk(self.tmp, journal_path=folder / "journal.jsonl", checkpoint_path=folder / "checkpoint.json", mode="C")
        t = d.filled()
        d.s.request("X", simple("exit"), t + SEC)
        d.quote(t + 2 * SEC)
        if ended:
            d.s.end(at("15:31"))
        return d

    def test_first_day(self):
        kw, _ = self.args(at("09:00"))
        self.assertNotIn("carry", kw)
        with self.assertRaises(ValueError):
            self.args(at("09:00"), recover=True)

    def test_observation_recovers_in_its_own_runtime(self):
        with self.assertRaisesRegex(ValueError, "no interrupted observation"):
            self.args(at("09:00"), observe=True, recover=True)
        kw, _ = self.args(at("09:10"), observe=True)
        self.assertTrue(str(kw["runtime_dir"]).startswith(str(kw["journal_path"].parent)))
        from tests.desk_fixtures import Desk
        d = Desk(self.tmp, mode="C", journal_path=kw["journal_path"], checkpoint_path=kw["checkpoint_path"],
                 runtime_dir=kw["runtime_dir"], run=kw["run_id"])
        d.minutes("10:00", "10:05")                                # then the process is killed
        kw2, _ = self.args(at("10:20"), observe=True, recover=True)
        self.assertEqual(kw2["journal_path"], kw["journal_path"])
        r = Desk(self.tmp, mode="C", start=at("10:20"), journal_path=kw2["journal_path"], run=kw2["run_id"],
                 checkpoint_path=kw2["checkpoint_path"], runtime_dir=kw2["runtime_dir"], resume=kw2["resume"])
        self.assertIsNone(r.s.emergency)
        self.assertFalse(r.s.can_enter())
        self.assertTrue(any(kw2["runtime_dir"].iterdir()))         # the restart fault stays here
        self.assertEqual(list((Path(self.tmp) / "runtime").glob("CRITICAL*")), [])

    def test_interrupted_day_needs_recover(self):
        self.run_day(ended=False)
        with self.assertRaisesRegex(ValueError, "--recover"):
            self.args(at("11:00"))
        with self.assertRaisesRegex(ValueError, "--recover"):
            self.args(at("11:00"), observe=True)
        kw, _ = self.args(at("11:00"), recover=True)
        self.assertTrue(kw["resume"]["operator_initiated"])

    def test_ended_day_is_final_and_next_day_continues_the_capital(self):
        d = self.run_day()
        with self.assertRaisesRegex(ValueError, "already ended"):
            self.args(at("15:40"), recover=True)
        nxt = at("09:00") + timedelta(days=1)
        kw, notes = self.args(nxt)
        self.assertIn(D.isoformat(), notes[0])
        self.assertFalse(kw["preparation"]["checks"]["evidence_loaded"]["ok"])      # keeps an active S11 lock
        self.assertEqual(len(notes), 1, notes)
        from nse_trader.desk.session import DeskSession
        n = DeskSession(day=nxt.date(), symbols=d.s.symbols, equities=set(d.keys), eligibility=lambda *a: {}, start=nxt,
                        tick_size_by_key={}, alert_sinks=[lambda *a: None], **kw)
        from nse_trader.portfolio import book as B
        self.assertAlmostEqual(B.equity(n.book), B.equity(d.s.book), 6)
        self.assertLess(B.equity(n.book), n.port["initial_capital"])      # costs were paid


class FactTests(unittest.TestCase):
    def bars(self, closes, vol=1000):
        d0 = date(2025, 1, 1)
        return [DailyBar(d0 + timedelta(days=i), c, c + 1, c - 1, c, vol, 0.0, True) for i, c in enumerate(closes)]

    def test_daily(self):
        b = self.bars([200.0] * 30 + [200.0 - i for i in range(1, 61)] + [140.0 + i for i in range(1, 21)])
        f = facts.daily_facts(b, b[-1].day)
        self.assertTrue(f["current"])
        self.assertEqual((f["close"], f["high_252d"], f["drawdown_pct"]), (160.0, 201.0, round((160 / 201 - 1) * 100, 2)))
        self.assertTrue(f["higher_low_10d"])
        self.assertEqual(f["avg_volume_20d"], 1000)
        self.assertFalse(facts.daily_facts(b, b[-1].day + timedelta(days=1))["current"])
        self.assertEqual(facts.daily_facts([], D), {"current": False, "sessions": 0})
        self.assertTrue(facts.daily_facts(self.bars([100.0] * 30 + [50.0] * 5), D)["possible_corporate_action"])

    def test_intraday_uses_only_past_bars(self):
        now = at("10:30")
        bars = [candle(at("09:15") + timedelta(minutes=i), o=100.0 + i, v=100 if i < 70 else 500) for i in range(75)]
        t = FeedTick(key=K, mode="full", t_recv=now, ltp=174.0, cp=100.0, ltt=now - SEC)
        f = facts.stock_facts(bars, t, {"avg_volume_20d": 19000, "high_20d": 180.0}, now)
        self.assertEqual(f["return_5m_pct"], round((174 / 169 - 1) * 100, 2))
        self.assertEqual(f["volume_surge"], 5.0)
        self.assertEqual((f["resistance"], f["resistance_is"]), (174.5, "day high"))
        self.assertTrue(f["rising_lows_45m"])
        self.assertEqual(f["volume_vs_20d_avg"], 0.5)
        self.assertEqual(facts.stock_facts([], None, None, now)["ltp"], None)

    def test_reversal_lens_ignores_a_fall_without_a_turn(self):
        cfg = T.load_current(PT.REAL_PAPER, "ai_desk")["doc"]["radar"]
        rows = {s: {"change_pct": 1.0, "ltp": 60.0} for s in ("TURN", "FALL", "OLD")}
        base = {"current": True, "drawdown_pct": -40.0, "up_down_volume_ratio_20d": 1.2, "reclaimed_sma20_in_5d": False}
        daily = {"TURN": dict(base, higher_low_10d=True), "FALL": dict(base, higher_low_10d=False),
                 "OLD": dict(base, higher_low_10d=True, current=False)}
        mkt = facts.market(rows, {}, {})
        r = facts.radar(rows, daily, {}, mkt, cfg)["reversal"]
        self.assertEqual([m["symbol"] for m in r["matches"]], ["TURN"])


if __name__ == "__main__":
    unittest.main()
