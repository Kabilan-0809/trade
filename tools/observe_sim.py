"""Rehearsal of the unattended day with SYNTHETIC data: python tools/observe_day.py simulate [--crash]

Real: Task Scheduler, encrypted token hand-over (a made-up token), supervisor, desk engine, WebSocket client, planned
disconnects, killed engine and recovery, validation, summary. Simulated: the Upstox server (on this PC), its REST answers,
the preparation, and the clock, which runs at normal speed from 15:25:30 of a trading day so that the real closing time is
reached after 5.5 minutes. Everything is written to its own folder runtime/observe-sim/<run>/; nothing touches the real
runtime. As only a few minutes are observed, two tests must fail for that reason alone, and the driver checks exactly that.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import shutil
import socket
import sys
import time
from datetime import date, datetime, time as T, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

import win_support as W                                         # noqa: E402
import nse_trader.clock as clock                                # noqa: E402

REAL_NOW = clock.now_ist
BEGIN = T(15, 25, 30)
ME = str(Path(__file__).resolve())


class Sim:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        c = json.loads((self.root / "sim.json").read_text(encoding="utf-8"))
        self.day, self.offset = date.fromisoformat(c["day"]), timedelta(seconds=c["offset_seconds"])
        self.port, self.task, self.sha = c["port"], c["task"], c["token_sha256"]
        os.environ["NSE_TRADER_ROOT"] = str(self.root)

    def now(self) -> datetime:
        return REAL_NOW() + self.offset

    def patch_clock(self) -> None:
        """Before any other project module is imported: they take now_ist from here."""
        assert "nse_trader.__main__" not in sys.modules and "observe_session" not in sys.modules
        clock.now_ist = self.now

    def plan(self):
        import observe_session as O
        me = [sys.executable.replace("pythonw.exe", "python.exe"), ME, str(self.root)]
        return O.Plan(drops=("15:27", "15:29"), kill_at=T(15, 28, 5), restart_after=5.0, prepare_at=T(0, 0),
                      engine_by=T(15, 25, 50), late_after=T(23, 0), too_late=T(23, 0), report_retries=(),
                      cli=me + ["cli"], validate=me + ["validate"])

    def token_ok(self) -> bool:
        return hashlib.sha256(os.environ.get("UPSTOX_ACCESS_TOKEN", "").encode()).hexdigest() == self.sha

    def start_server(self, logs: Path) -> None:
        import observe_session as O
        O.spawn([sys.executable.replace("pythonw.exe", "python.exe"), ME, str(self.root), "server"],
                open(logs / "server.log", "a", encoding="utf-8"))
        for _ in range(80):
            if f"[{os.getpid()}] simulated" in (logs / "server.log").read_text(encoding="utf-8"):
                return
            time.sleep(0.25)
        raise RuntimeError("the simulated server did not start")


# ------------------------------------------------------------------ synthetic market: one fixed candle per stock and minute

def candle(key: str, minute: datetime) -> tuple[float, float, float, float, int]:
    h = hashlib.sha256(f"{key}|{minute:%H:%M}".encode()).digest()
    base = 100.0 + int.from_bytes(hashlib.sha256(key.encode()).digest()[:2], "big") % 2000
    o, c = (round(base + (x - 128) * 0.05, 2) for x in h[:2])
    return o, round(max(o, c) + h[2] * 0.01, 2), round(min(o, c) - h[3] * 0.01, 2), c, 100 + h[4]


def frame(keys: list[str], now: datetime, kind: int) -> bytes:
    from nse_trader.brokers.upstox import feed as F
    ms = lambda t: int(t.timestamp() * 1000)                    # noqa: E731
    r = F.messages()["FeedResponse"]()
    r.type, r.currentTs = kind, ms(now)
    m = now.replace(second=0, microsecond=0)
    for k in keys:
        cur, ff = candle(k, m), r.feeds[k].fullFeed
        x = ff.indexFF if "INDEX" in k else ff.marketFF
        x.ltpc.ltp, x.ltpc.ltt, x.ltpc.cp = cur[3], max(ms(now) - 50, ms(m)), 100.0      # never the last minute
        if "INDEX" not in k:
            x.ltpc.ltq = 1
            q = x.marketLevel.bidAskQuote.add()
            q.bidP, q.bidQ, q.askP, q.askQ = cur[3] - 0.05, 100, cur[3], 100
        for s in (m - timedelta(minutes=1), m):
            b = x.marketOHLC.ohlc.add()
            b.interval, b.ts = "I1", ms(s)
            b.open, b.high, b.low, b.close, b.vol = candle(k, s)
    return r.SerializeToString()


async def _serve(sim: Sim) -> None:
    from websockets.asyncio.server import serve
    from websockets.exceptions import ConnectionClosed
    from nse_trader.brokers.upstox import feed as F

    async def client(ws):
        keys: list[str] = []

        async def read():
            async for x in ws:
                new = json.loads(x)["data"]["instrumentKeys"]
                keys.extend(new)
                await ws.send(frame(new, sim.now(), 0))
        info = F.messages()["FeedResponse"]()
        en = info.DESCRIPTOR.fields_by_name["marketInfo"].message_type.fields_by_name["segmentStatus"].message_type \
            .fields_by_name["value"].enum_type.values_by_name
        info.type, info.currentTs = 2, int(sim.now().timestamp() * 1000)
        info.marketInfo.segmentStatus["NSE_EQ"] = en["NORMAL_OPEN"].number
        try:
            await ws.send(info.SerializeToString())
            task = asyncio.create_task(read())
            while not task.done():
                if keys:
                    await ws.send(frame(keys, sim.now(), 1))
                await asyncio.sleep(1.0)
        except ConnectionClosed:
            pass
    async with serve(client, "127.0.0.1", sim.port, max_size=2 ** 24):
        print(f"[{os.getppid()}] simulated Upstox feed is listening on this PC only", flush=True)
        await asyncio.Future()


# ------------------------------------------------------------------ child processes: the real commands on synthetic services

def child(sim: Sim, what: str, args: list[str]) -> int:
    sim.patch_clock()
    if what == "server":
        asyncio.run(_serve(sim))
    if what == "cli" and args[0] == "md-health":
        ok = sim.token_ok()
        print(json.dumps({"errors": [], "data": {"healthy": ok, "token_expiry": "UNKNOWN", "checks": [
            {"check": "token", "ok": ok, "detail": "simulated"}]}}))
        return 0 if ok else 1
    if what == "cli" and args[:2] == ["desk", "prepare"]:
        print("simulated preparation")
        return 0
    if what == "cli":
        assert args[:3] == ["desk", "start", "--observe"], args  # nothing else can be reached from here
        from nse_trader import __main__ as M
        from nse_trader.brokers.upstox import feed as F

        def authorize(client):
            if not sim.token_ok():
                raise F.FeedError("the hand-over delivered another token")
            return f"ws://127.0.0.1:{sim.port}"
        F.authorize = authorize
        return M.main(args)
    if what == "validate":
        import desk_validation as V
        import feed_validation as FV
        V.ROOT, FV.FEED = sim.root, sim.root / "runtime" / "live" / "feed"
        grid = [datetime.combine(sim.day, T(9, 15), clock.IST) + timedelta(minutes=i) for i in range(375)]
        FV._rest_fetch = lambda: lambda k: [[m.isoformat(), *candle(k, m), 0] for m in grid]
        return V.main(args)
    return 2


# ------------------------------------------------------------------ driver

def make(crash: bool) -> Sim:
    now = REAL_NOW()
    day, cal = now.date(), clock.Calendar.load(ROOT / "config" / "nse_holidays.json")
    while cal.day_status(day) != clock.TRADING_DAY:
        day -= timedelta(days=1)
    root = ROOT / "runtime" / "observe-sim" / f"{now:%Y%m%d-%H%M%S}{'-crash' if crash else ''}"
    for x in ("config", "data/universe"):
        shutil.copytree(ROOT / x, root / x, ignore=shutil.ignore_patterns("data_permissions.json", "settings.json"))
    (root / "data" / "instruments").mkdir(parents=True)
    shutil.copy2(ROOT / "data" / "instruments" / "NSE.json.gz", root / "data" / "instruments")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    token = "SIMULATED-" + secrets.token_urlsafe(40)
    os.environ["UPSTOX_ACCESS_TOKEN"] = token                    # replaces a real one in this process and its children
    for k in ("UPSTOX_TOKEN_TYPE", "UPSTOX_TOKEN_EXPIRES_ON"):
        os.environ.pop(k, None)
    off = (datetime.combine(day, BEGIN, clock.IST) - REAL_NOW()).total_seconds()
    (root / "sim.json").write_text(json.dumps({"day": str(day), "offset_seconds": off, "port": port, "task":
        f"NSE Trader simulation {root.name}", "token_sha256": hashlib.sha256(token.encode()).hexdigest()}), encoding="utf-8")
    return Sim(root)


def judge(sim: Sim, state: dict, rep: dict | None, crash: bool) -> list[str]:
    """What went wrong in the rehearsal; empty when the workflow did exactly what it must."""
    bad, t = [], (rep or {}).get("tests", {})
    if state.get("phase") != "finished" or not t:
        return [f"the workflow ended as {state.get('phase')}: {state.get('result')}"]
    want = {"reconnects": "PASS", "engine_recovery": "PASS", "data_freshness": "PASS", "engine_stability": "FAIL" if crash else "PASS",
            "no_entries": "PASS", "feed_continuity": "FAIL", "candle_accuracy": "FAIL"}
    for k, v in want.items():
        if t[k]["result"] != v:
            bad.append(f"{k}: {t[k]['result']}, expected {v}: {t[k]['problems']}")
    for k, ok in (("feed_continuity", ("only ",)), ("candle_accuracy", ("only ",)), ("engine_stability", ("2 engine restarts",))):
        extra = [p for p in t[k]["problems"] if not p.startswith(ok)]          # no other reason than the short duration
        if extra:
            bad.append(f"{k}: {extra}")
    c = t["candle_accuracy"]
    if not c["compared"] or c["ohlc_equal_pct"] != 100.0 or c["volume_equal_pct"] != 100.0:
        bad.append(f"candles do not match: {c}")
    if t["engine_stability"]["engine_restarts"] != 1 + crash:
        bad.append(f"{t['engine_stability']['engine_restarts']} engine restarts, expected {1 + crash}")
    drops = sum(o["planned"] for o in t["reconnects"]["disconnects"])
    if drops != 2:
        bad.append(f"{drops} planned disconnects, expected 2")
    if crash != any("started again" in n for n in state.get("notes") or []):
        bad.append("the restart of the workflow is not reported correctly")
    if (sim.root / "runtime" / "observe-day" / "token.dpapi").exists():
        bad.append("the encrypted token was not deleted")
    if W.task_exists(sim.task):
        bad.append("the task was not removed")
    tok = os.environ["UPSTOX_ACCESS_TOKEN"].encode()
    leak = [str(p.relative_to(sim.root)) for p in sim.root.rglob("*") if p.is_file() and tok in p.read_bytes()]
    if leak:
        bad.append(f"the token was written to {leak}")
    return bad


def drive(crash: bool = False) -> int:
    sim = make(crash)
    sim.patch_clock()
    import observe_day as D
    O, paths = D.modules()
    d = D.folder(paths) / str(sim.day)
    print(f"SIMULATION, synthetic data, about 7 minutes. Folder: {sim.root}", flush=True)
    s = D.launch(O, paths, task=sim.task, extra=f' --sim "{sim.root}"', every=1, until=datetime.now() + timedelta(minutes=20))
    first, end = s["pid"], time.monotonic() + 780
    print(f"started by Task Scheduler as process {first}", flush=True)
    try:
        while time.monotonic() < end:
            time.sleep(2)
            s = D.read_state(d) or s
            if crash and sim.now().time() >= T(15, 28, 20):
                import subprocess
                subprocess.run(["taskkill", "/f", "/pid", str(first)], capture_output=True)       # not its children
                print("killed the workflow; Task Scheduler must start it again", flush=True)
                crash = None                                      # once
            if s.get("phase") in D.DONE:
                break
        time.sleep(3)
        rep = d.parents[1] / "desk" / "validation" / str(sim.day) / "report.json"
        bad = judge(sim, s, json.loads(rep.read_text(encoding="utf-8")) if rep.exists() else None, crash is None)
    finally:
        W.end_task(sim.task)
        W.delete_task(sim.task)
        (D.folder(paths) / "token.dpapi").unlink(missing_ok=True)
    print((d / "workflow.log").read_text(encoding="utf-8") if (d / "workflow.log").exists() else "no log")
    print((d / "SUMMARY.md").read_text(encoding="utf-8") if (d / "SUMMARY.md").exists() else "no summary")
    print("SIMULATION " + ("PASSED: the workflow did what it must. The FAIL lines above are expected: only a few minutes were "
                           "observed" + (", and an unplanned engine restart must fail the day." if crash is None else ".") if not bad else "FAILED:\n  " + "\n  ".join(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(child(Sim(Path(sys.argv[1])), sys.argv[2], sys.argv[3:]))
