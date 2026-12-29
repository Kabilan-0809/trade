"""The one engine process: live feed in, paper desk protected, requests answered, one market snapshot a minute.

Engine is network-free and clock-free (every method takes `now`), so tests drive it directly. run_live() connects it
to the Upstox feed. An exception on any protective path becomes a recorded fault (emergency), never a silent stop.

runtime/desk/: engine.lock, status.json, snapshot.json, inbox/, outbox/, memory.db, eligibility/, daily-<day>.json,
sessions/<day>/ (journal.jsonl, checkpoint.json: the source of truth). Feed files stay in runtime/live/feed/.
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import sys
import time as clock_time
from collections import Counter
from datetime import datetime, time, timedelta
from pathlib import Path

from ..clock import IST
from ..live import market_state as MS
from ..live import observe as O
from ..live import thresholds as T
from . import facts as X
from . import ipc
from .eligibility import Evidence
from .memory import Memory
from .session import DeskSession

OPEN, CLOSE, FINISH = time(9, 15), time(15, 30), time(15, 31)
STALE_SECONDS, SLICE = 10.0, 40


class EngineError(RuntimeError):
    pass


def lock(root: Path):
    """An operating-system file lock: released when the process ends, however it ends."""
    root.mkdir(parents=True, exist_ok=True)
    fh = open(root / "engine.lock", "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise EngineError("another desk engine is running") from None
    return fh


def resources(root: Path) -> dict:
    """S9 inputs in GB; a value that cannot be measured is None (and blocks entries)."""
    out = {"free_disk": shutil.disk_usage(root).free / 1e9, "free_ram": None, "engine_memory": None}
    if sys.platform != "win32":
        return out

    class Mem(ctypes.Structure):
        _fields_ = [("n", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(f"v{i}", ctypes.c_ulonglong) for i in range(7)]

    class Proc(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("faults", ctypes.c_ulong)] + [(f"v{i}", ctypes.c_size_t) for i in range(8)]
    m, p = Mem(), Proc()
    m.n, p.cb = ctypes.sizeof(m), ctypes.sizeof(p)
    k = ctypes.windll.kernel32
    if k.GlobalMemoryStatusEx(ctypes.byref(m)):
        out["free_ram"] = m.v1 / 1e9
    k.GetCurrentProcess.restype = ctypes.c_void_p
    k.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
    if k.K32GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.byref(p), p.cb):
        out["engine_memory"] = p.v1 / 1e9                 # working set
    return out


class Engine:
    def __init__(self, *, root: Path, feed_dir: Path, instruments: dict, sectors: dict, ticks: dict, rules: dict,
                 policy: dict, safety: dict, now: datetime, session: dict, observe: bool, universe: dict | None = None,
                 token_problem=lambda now: None, measure=resources, drop_at: list[datetime] = ()):
        """instruments: key -> {"symbol", "kind"}. session: extra DeskSession arguments (mode, folders, paths, carry).
        drop_at: observe only; times at which the connection is cut on purpose to test the real reconnect."""
        if drop_at and not observe:
            raise EngineError("planned disconnects are for observation only")
        self.root, self.observe, self.safety = Path(root), observe, safety
        self.sectors, self.token_problem, self.measure = sectors, token_problem, measure
        self.inst, self.symbols = instruments, {k: v["symbol"] for k, v in instruments.items()}
        eq = {k for k, v in instruments.items() if v["kind"] == "equity"}
        self.daily, self._daily_stamp = {}, None
        self.evidence = Evidence(self.root.parent)
        self.day = now.date()

        def eligible(symbol, price, at):
            return self.evidence.assess(symbol, book="intraday", price=price, daily=self.daily.get(symbol), rules=rules,
                                        policy=policy["eligibility"], now=at)
        self.memory = Memory(self.root / "memory.db")
        self.obs = O.Observer(instruments=instruments, day=self.day, own_candles=False, out_dir=feed_dir,
                              deadline_seconds=safety["S1"]["candle_final_deadline_seconds"], universe=universe)
        self.obs.started_at = now                        # earlier minutes are counted, not written one by one: that
                                                         # paused a late start or a recovery for seconds
        self.desk = DeskSession(day=self.day, symbols=self.symbols, equities=eq, eligibility=eligible, start=now,
                                tick_size_by_key=ticks, **session)
        self.desk.connection(False, now)                 # nothing is trusted before the first connection
        if observe:
            self.desk._block("OBSERVE_ONLY", "the engine was started to observe: no entries", now)
        self.desk.condition("S4", True, "clock offset not measured yet", now)
        self.lags: list[float] = []
        self.snapshot, self._job, self._minute, self._saved = None, None, None, 0
        self.errors: Counter = Counter()
        self.stopping: str | None = None
        self.drop_at = sorted(drop_at)
        self.whole_day = "resume" not in session and now.time() <= OPEN
        self.cycle_ms, self.stall_ms, self._last_tick = [], 0.0, None
        self._load_daily()
        self._report("quality log", self._log, "start", now, observe=observe, recovered="resume" in session,
                     journal=str(session["journal_path"]), blocks=sorted(self.desk.entry_blocks()),
                     emergency=self.desk.emergency)

    # ------------------------------------------------------------------ quality record (tools/desk_validation.py)

    def _log(self, event: str, now: datetime, **data) -> None:
        p = self.root / "validation" / f"{self.day}.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"event": event, "at": now.isoformat(), "pid": os.getpid(), **data}, default=str) + "\n")

    def _quality(self, now: datetime, lag: list[float], res: dict) -> None:
        """One line a minute. quote_age: by the older of message and last trade time, the S3 rule for valuing a holding."""
        ages = []
        for k in self.desk.equities:
            t = self.desk.market.latest.get(k)
            if t is not None and t.ltt is not None and t.depth:
                ages.append((now - min(t.msg_ts or t.t_recv, t.ltt)).total_seconds())
        ages.sort()
        at = lambda xs, q: round(xs[int(q * (len(xs) - 1))], 3) if xs else None      # noqa: E731
        lag, cyc = sorted(lag), sorted(self.cycle_ms)
        self._log("minute", now, feed=self.obs.status, messages=len(lag), delay_min=at(lag, 0), delay_p50=at(lag, .5),
                  delay_p99=at(lag, .99), stocks_quoted=len(ages), quote_age_p50=at(ages, .5), quote_age_p95=at(ages, .95),
                  quotes_within_1s=sum(a <= 1.0 for a in ages), cycle_p99_ms=at(cyc, .99), cycle_max_ms=at(cyc, 1),
                  stall_max_ms=round(self.stall_ms, 1), blocks=sorted(self.desk.entry_blocks()),
                  emergency=self.desk.emergency, memory_gb=res["engine_memory"], problems=sum(self.errors.values()))
        self.cycle_ms, self.stall_ms = [], 0.0

    def planned_drop(self, now: datetime) -> bool:
        """True once for each planned disconnect whose time has come."""
        due = [t for t in self.drop_at if now >= t]
        self.drop_at = [t for t in self.drop_at if now < t]
        if due:
            self._report("quality log", self._log, "planned_drop", now)
        return bool(due)

    def _load_daily(self) -> None:
        p = self.root / f"daily-{self.day}.json"
        st = p.stat().st_mtime_ns if p.exists() else None
        if st is not None and st != self._daily_stamp:
            self.daily, self._daily_stamp = (ipc.read_json(p) or {}).get("stocks", {}), st

    # ------------------------------------------------------------------ feed

    def on_state(self, status: str, reason: str | None, now: datetime) -> None:
        self.desk.connection(status == "UP", now)
        self._report("feed state", self.obs.on_state, status, reason, now)
        self._report("quality log", self._log, "state", now, status=status, reason=reason)

    def on_decoded(self, d: dict, now: datetime) -> None:
        self._report("feed record", self.obs.on_decoded, d, now)
        if d.get("current_ts") is not None and d["type"] != "initial_feed":
            self.lags.append((now - d["current_ts"]).total_seconds())
        snap = d["type"] == "initial_feed"
        for t in d["ticks"]:
            try:
                self.desk.feed(t, now, snapshot=snap)
            except Exception as e:                       # noqa: BLE001 - a protective path failed: emergency, visible
                self._failed("F2", f"feed processing {type(e).__name__}: {e}", now)

    def _failed(self, cls: str, what: str, now: datetime) -> None:
        self.errors[what[:200]] += 1
        if self.desk.emergency is None:
            self.desk.fault(cls, what, now)

    # ------------------------------------------------------------------ time

    def tick(self, now: datetime) -> None:
        """Several times a second: protection first, then requests, then files."""
        t0 = clock_time.perf_counter()
        if self._last_tick is not None:
            self.stall_ms = max(self.stall_ms, (t0 - self._last_tick) * 1000.0)
        self._last_tick = t0
        try:
            self.desk.advance(now)
        except Exception as e:                           # noqa: BLE001
            self._failed("F2", f"protective cycle {type(e).__name__}: {e}", now)
        for what, fn in (("requests", self._requests), ("candle file", self._drain), ("memory", self._save_trades), ("snapshot", self._snapshot_step),
                         ("minute checks", self._minute_checks), ("feed status", self._feed_status)):
            self._report(what, fn, now)
        self.cycle_ms.append((clock_time.perf_counter() - t0) * 1000.0)

    def _report(self, what: str, fn, *args, **kw) -> None:
        """Files and reporting: a failure is counted and shown in the status, and never stops protection."""
        try:
            fn(*args, **kw)
        except Exception as e:                           # noqa: BLE001
            self.errors[f"{what}: {type(e).__name__}: {e}"[:200]] += 1

    def _requests(self, now: datetime) -> None:
        for r in ipc.take(self.root):
            self._report(f"answer {r['id']}", lambda: ipc.answer(self.root, r["id"], self._answer(r, now)))

    def _feed_status(self, now: datetime) -> None:
        self.obs.advance(now)
        if self.obs.write(now):
            ipc.write_json(self.root / "status.json", self.status(now))

    def _drain(self, now: datetime) -> None:
        recs, self.desk.candle_records = self.desk.candle_records, []
        self.obs._candles(recs, now)

    def _save_trades(self, now: datetime) -> None:
        while self._saved < len(self.desk.closed_trades):
            self.memory.add_trade(self.desk.closed_trades[self._saved])       # retried on the next tick if it fails
            self._saved += 1

    def _minute_checks(self, now: datetime) -> None:
        m = now.replace(second=0, microsecond=0)
        if m == self._minute:
            return
        self._minute = m
        self._load_daily()
        s, D = self.safety, self.desk
        lags, self.lags = self.lags, []
        lag = min(lags) if lags else None
        lim = s["S4"]["clock_offset_block_seconds"]
        D.condition("S4", lag is None or abs(lag) > lim, "no live message to measure the clock against" if lag is None
                    else f"smallest receive delay in the last minute {lag:.2f} s (limit {lim} s): this PC's clock is "
                         "off or the engine is behind", now)
        r = self.measure(self.root)
        bad = [k for k, ok in (("free_disk", (r["free_disk"] or 0) >= s["S9"]["free_disk_min_gb"]),
                               ("free_ram", (r["free_ram"] or 0) >= s["S9"]["free_ram_min_gb"]),
                               ("engine_memory", r["engine_memory"] is not None and
                                r["engine_memory"] <= s["S9"]["engine_memory_max_gb"])) if not ok]
        D.condition("S9", bool(bad), f"resources outside the limits: {', '.join(bad)} {r}", now)
        self._report("quality log", self._quality, now, lags, r)
        tp = self.token_problem(now)
        D.condition("S10", tp is not None, str(tp), now)
        seg = (self.obs.market_info or {}).get("segment_status", {}).get("NSE_EQ")
        D.condition("S2_MARKET_STATUS", OPEN <= now.time() < CLOSE and seg != "NORMAL_OPEN",
                    f"the feed reports the NSE equity segment as {seg}", now)

    # ------------------------------------------------------------------ snapshot (sliced: never blocks protection)

    def _snapshot_step(self, now: datetime) -> None:
        if self._job is None:
            if self.snapshot is None or now.replace(second=0, microsecond=0) > self._snap_minute:
                self._snap_minute = now.replace(second=0, microsecond=0)
                self._job = self._build(now)
            else:
                return
        for _ in range(SLICE):
            try:
                next(self._job)
            except StopIteration:
                self._job = None
                return

    def _facts(self, key: str, now: datetime) -> dict:
        return X.stock_facts(self.desk.final[key], self.desk.market.latest.get(key), self.daily.get(self.symbols[key]), now,
                             whole_day=self.whole_day)

    def _build(self, now: datetime):
        rows, idx = {}, {}
        for k, v in self.inst.items():
            (idx if v["kind"] == "index" else rows)[v["symbol"]] = self._facts(k, now)
            yield
        mkt = X.market(rows, self.sectors, idx)
        yield
        rad = X.radar(rows, self.daily, self.sectors, mkt, self.desk.desk["radar"])
        yield
        self.snapshot = {"snapshot_id": f"S{now:%Y%m%d%H%M}", "as_of": now.isoformat(timespec="seconds"),
                         "label": self.desk.journal_label, "feed": self.obs.status,
                         "daily_history": f"{sum(bool(d.get('current')) for d in self.daily.values())} of {len(rows)} "
                                          "stocks current", "market": mkt, "radar": rad, "rows": rows}
        ipc.write_json(self.root / "snapshot.json", self.snapshot)

    # ------------------------------------------------------------------ requests

    def _answer(self, r: dict, now: datetime) -> dict:
        age = (now - datetime.fromisoformat(r["created_at"])).total_seconds()
        if not -2.0 <= age <= ipc.MAX_AGE_SECONDS:
            return {"accepted": False, "reasons": [f"the request was {age:.0f} s old and was not executed"]}
        try:
            if r["kind"] == "act":
                return self.desk.request(r["id"], r["doc"], now)
            if r["kind"] == "preview":
                return self.desk.preview(r["doc"], now)
            if r["kind"] == "portfolio":
                return self.desk.portfolio(now)
            if r["kind"] == "stock":
                return self.stock(str(r["doc"].get("symbol")), now)
            return {"accepted": False, "reasons": [f"unknown request {r['kind']!r}"]}
        except Exception as e:                           # noqa: BLE001
            if r["kind"] == "act":
                self._failed("F3", f"request {r['id']} {type(e).__name__}: {e}", now)
            return {"accepted": False, "error": True, "reasons": [f"{type(e).__name__}: {e}"]}

    def stock(self, symbol: str, now: datetime) -> dict:
        D = self.desk
        key = D.by_symbol.get(symbol)
        if key is None:
            return {"error": True, "reasons": [f"{symbol} is not in this session's universe"]}
        t, bars = D.market.latest.get(key), D.final[key]
        five: dict = {}
        for b in bars:
            m = b.start.replace(minute=b.start.minute // 5 * 5)
            x = five.setdefault(m, [f"{m:%H:%M}", b.open, b.high, b.low, b.close, 0, 0])
            x[2], x[3], x[4], x[5], x[6] = max(x[2], b.high), min(x[3], b.low), b.close, x[5] + b.volume, x[6] + 1
        f = self._facts(key, now)
        out = {"symbol": symbol, "sector": self.sectors.get(symbol), "as_of": now.isoformat(timespec="seconds"),
               "label": D.journal_label, "live": f, "daily": self.daily.get(symbol),
               "quality": {"feed": self.obs.status, "connection_up": D.conn_up,
                           "window_problem": D._window_problem(key, now), "quote_age_s": D.market.age(key, now),
                           "source": "Upstox live feed; daily bars from Upstox history"},
               "depth": [] if t is None else [[d.bid_qty, d.bid_price, d.ask_price, d.ask_qty] for d in t.depth],
               "depth_columns": ["bid_qty", "bid", "ask", "ask_qty"],
               "bars_5m": list(five.values()), "bars_5m_columns": ["start", "open", "high", "low", "close", "volume",
                                                                   "minutes_present"],
               "bars_1m": [[f"{b.start:%H:%M}", b.open, b.high, b.low, b.close, b.volume] for b in bars[-20:]]}
        if key in D.equities:
            out["eligibility"] = D.eligibility(symbol, f["ltp"], now)
            out["tick_size"] = D.ticks.get(key)
        return out

    def status(self, now: datetime) -> dict:
        D = self.desk
        return {"at": now.isoformat(timespec="seconds"), "pid": os.getpid(), "day": self.day.isoformat(),
                "label": D.journal_label, "purpose": "observe" if self.observe else "paper trading",
                "ended": D.ended, "stopping": self.stopping, "feed": self.obs.status, "feed_reason": self.obs.reason,
                "health": D.health()["state"], "entry_blocks": {n: D.blocks.get(n, {}).get("reason", "exit attempts "
                                                                "failing") for n in D.entry_blocks()},
                "emergency": D.emergency, "open_positions": len(D.book["positions"]),
                "waiting_plans": sum(p["state"] == "waiting" for p in D.plans.values()),
                "snapshot_id": (self.snapshot or {}).get("snapshot_id"), "problems": dict(self.errors),
                "stale_messages_ignored": D.stale_ignored,
                "journal": str(D.journal_path)}

    def should_stop(self, now: datetime) -> bool:
        """After the close, or on a STOP file once no position is open (a stop never abandons a position)."""
        if now.date() != self.day or now.time() >= FINISH:
            return True
        if (self.root / "STOP").exists():
            if not self.desk.book["positions"]:
                return True
            self.stopping = "waiting until every position is closed"
        return False

    def finish(self, outcome: str, reason: str | None, now: datetime, *, end_session: bool = True) -> None:
        """end_session False (crash or Ctrl+C with open positions): the session stays recoverable today."""
        if end_session and not self.desk.ended:
            self.desk.end(now)
            self._drain(now)
        self._save_trades(now)
        self.obs.finish(outcome, reason, now)
        self._report("quality log", self._log, "finish", now, outcome=outcome, reason=reason)
        ipc.write_json(self.root / "status.json", dict(self.status(now), stopped=True, outcome=outcome, reason=reason))
        self.memory.close()


def read_status(root: Path, now: datetime) -> dict:
    """Reader side: running only when the status file is fresh."""
    s = ipc.read_json(root / "status.json")
    if s is None:
        return {"running": False, "why": "the desk engine has never run"}
    age = (now - datetime.fromisoformat(s["at"])).total_seconds()
    run = not s.get("stopped") and -2 <= age <= STALE_SECONDS
    return {"running": run, "status_age_s": round(age, 1), **s, **({} if run else {
        "why": "stopped" if s.get("stopped") else "the status file is stale: the engine is not running" + (
            "; its positions are UNPROTECTED" if s.get("open_positions") else "")})}


async def _live(engine: Engine, client, subs: dict, clock, until) -> None:
    import asyncio
    from ..brokers.upstox import feed as F
    s2 = engine.safety["S2"]

    def stop() -> bool:                                  # the feed loop asks this at least once a second
        if engine.obs.status == "UP" and engine.planned_drop(clock()):
            raise ConnectionResetError("planned disconnect (observation test)")
        return engine.should_stop(clock()) or (until is not None and clock() >= until)

    def on_frame(frame: bytes) -> None:
        t = clock()
        try:
            d = F.decode(frame, t)
        except F.FeedDecodeError:
            engine.obs.on_decode_error(t)
            return
        engine.on_decoded(d, t)

    async def ticker() -> None:
        while True:
            engine.tick(clock())
            await asyncio.sleep(0.2)
    task = asyncio.create_task(ticker())
    stream = asyncio.create_task(F.stream(
        authorize_fn=lambda: F.authorize(client), keys=sorted(engine.inst), on_frame=on_frame,
        connect=lambda u: F.ws_connect(u, ping_interval=s2["client_ping_interval_seconds"],
                                       ping_timeout=s2["pong_timeout_seconds"]),
        on_state=lambda s, r: engine.on_state(s, r, clock()), stop=stop, backoff=subs["resubscribe_backoff_seconds"],
        requests_per_second=subs["max_change_requests_per_second"], per_request=subs["max_keys_per_request"]))
    try:
        await asyncio.wait({task, stream}, return_when=asyncio.FIRST_COMPLETED)
        for t in (task, stream):                         # a dead ticker or feed ends the run with its error
            if t.done():
                t.result()
    finally:
        for t in (task, stream):
            t.cancel()
        await asyncio.gather(task, stream, return_exceptions=True)


def run_live(engine: Engine, client, subs: dict, clock, *, minutes: float | None = None) -> dict:
    import asyncio
    from ..brokers.upstox import feed as F
    outcome, why = "completed", None
    try:
        asyncio.run(_live(engine, client, subs, clock, None if minutes is None else clock() + timedelta(minutes=minutes)))
    except KeyboardInterrupt:
        outcome, why = "interrupted", "Ctrl+C"
    except Exception as e:                               # noqa: BLE001 - reported, and the session stays recoverable
        outcome, why = "failed", F.redact(f"{type(e).__name__}: {e}")
    now = clock()
    done = engine.observe or now.time() >= FINISH or (outcome == "completed" and not engine.desk.book["positions"])
    engine.finish(outcome, why, now, end_session=done)
    return {"outcome": outcome, "reason": why, "session_ended": done, "status": engine.status(now)}
