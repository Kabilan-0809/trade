"""One command for a complete observe-only market day. Entries stay blocked throughout; no confirmation is needed.

    python tools/observe_session.py

09:00 prepare; before 09:15 start the engine; 10:30 and 13:30 planned disconnects; 11:45 the engine process is killed
without warning and restarted 15 seconds later; after 15:31 every candle is compared with Upstox and a verdict is
written. An unplanned stop of the engine is restarted and stays visible in the report. The PC is kept awake while this
runs (nothing is changed in Windows settings). Keep the window open. Ctrl+C stops everything.
"""
from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import time
from datetime import datetime, time as T
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nse_trader.clock import TRADING_DAY, Calendar, now_ist     # noqa: E402
from nse_trader.config import project_paths                     # noqa: E402

DROPS, KILL_AT, RESTART_AFTER, END = ("10:30", "13:30"), T(11, 45), 15, T(15, 31)
MAX_UNPLANNED = 5


def say(x: str) -> None:
    print(f"{now_ist():%H:%M:%S} {x}", flush=True)


def desk(*args) -> tuple[int, dict]:
    p = subprocess.run([sys.executable, "-m", "nse_trader", *args], cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8")
    try:
        return p.returncode, json.loads(p.stdout)
    except ValueError:
        return p.returncode or 2, {"errors": [p.stderr[-500:]], "data": {}}


def start_command(now: datetime, recover: bool) -> list[str]:
    cmd = [sys.executable, "-m", "nse_trader", "desk", "start", "--observe"] + (["--recover"] if recover else [])
    for d in DROPS:
        if d > f"{now:%H:%M}":
            cmd += ["--drop-at", d]
    return cmd


def wait_until(t: T) -> None:
    while now_ist().time() < t:
        time.sleep(1)


def main() -> int:
    now = now_ist()
    st = Calendar.load(project_paths().holidays).day_status(now.date())
    if st != TRADING_DAY:
        say(f"{now.date()} is {st}: nothing to observe")
        return 1
    if now.time() >= T(15, 0):
        say("too late today: start before 09:00 on a trading day")
        return 1
    code, h = desk("md-health")
    exp = str((h.get("data") or {}).get("token_expiry"))
    if code == 2 or h.get("errors"):
        say(f"Upstox is not usable: {h.get('errors')}")
        return 2
    try:
        if datetime.fromisoformat(exp).tzinfo and datetime.fromisoformat(exp) < datetime.combine(now.date(), END, now.tzinfo):
            say(f"the token expires at {exp}, before the close: set a new one after 03:30, then start again")
            return 2
    except ValueError:
        pass                                                    # ANALYTICS token: only a date, or unknown
    if now.time() > T(9, 10):
        say("started late: the report will say that part of the session was not observed")
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)    # awake until this process ends
    say("waiting for 09:00")
    wait_until(T(9, 0))
    proc, log, killed, unplanned = None, None, now_ist().time() >= KILL_AT, 0
    prep = subprocess.Popen([sys.executable, "-m", "nse_trader", "desk", "prepare"], cwd=ROOT,
                            stdout=open(ROOT / "runtime" / "desk-prepare.log", "w"), stderr=subprocess.STDOUT)
    try:
        log = open(ROOT / "runtime" / "desk-observe.log", "a", encoding="utf-8")
        proc = subprocess.Popen(start_command(now_ist(), False), cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        say("engine started, entries blocked")
        while now_ist().time() < END:
            time.sleep(1)
            t = now_ist().time()
            if not killed and t >= KILL_AT:
                killed = True
                say("recovery test: killing the engine")
                proc.kill()
                proc.wait()
                time.sleep(RESTART_AFTER)
            elif proc.poll() is not None and t < T(15, 30):
                unplanned += 1
                say(f"the engine stopped by itself (exit {proc.returncode}); see runtime/desk-observe.log")
                if unplanned > MAX_UNPLANNED:
                    break
                time.sleep(RESTART_AFTER)
            else:
                continue
            proc = subprocess.Popen(start_command(now_ist(), True), cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            say("engine restarted with --recover")
        try:
            proc.wait(120)
        except subprocess.TimeoutExpired:
            pass
        say(f"session over ({unplanned} unplanned stops); comparing candles with Upstox, a few minutes")
        return subprocess.run([sys.executable, "tools/desk_validation.py", "--day", str(now.date()), "--fetch"],
                              cwd=ROOT).returncode
    except KeyboardInterrupt:
        say("stopped by the user")
        return 1
    finally:
        for p in (proc, prep):
            if p is not None and p.poll() is None:
                p.kill()
        if log:
            log.close()


if __name__ == "__main__":
    sys.exit(main())
