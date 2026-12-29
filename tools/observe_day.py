"""Unattended observe-only market day on Windows. It never trades and cannot enable entries.

    python tools/observe_day.py start       check this PC, ask for today's Upstox token (hidden), start, confirm
    python tools/observe_day.py status      what is happening now, or how the day ended
    python tools/observe_day.py stop        end it now and remove the token
    python tools/observe_day.py check       only the checks of this PC; no token
    python tools/observe_day.py simulate    rehearse the whole workflow with synthetic data (about 7 minutes)

Windows Task Scheduler runs the day (task "NSE Trader observe-only day"), so it needs neither Claude nor a window.
Should the workflow die, the task starts it again within 5 minutes and it continues the same observation. Windows
removes the task in the evening.

Token: typed into a hidden prompt; checked with Upstox; handed over in runtime/observe-day/token.dpapi, encrypted by
Windows for this user on this PC only, and deleted when the day is over. It is never printed, logged or put on a
command line. Results: runtime/observe-day/<day>/SUMMARY.md and runtime/desk/validation/<day>/report.json.
"""
from __future__ import annotations

import argparse
import faulthandler
import getpass
import json
import os
import re
import shutil
import sys
import threading
import time
from datetime import datetime, time as T, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

import win_support as W                                          # noqa: E402

TASK = "NSE Trader observe-only day"
TOKEN, TYPE, EXPIRES = "UPSTOX_ACCESS_TOKEN", "UPSTOX_TOKEN_TYPE", "UPSTOX_TOKEN_EXPIRES_ON"
DONE = ("finished", "failed", "stopped")
ATTEMPTS = 6                                                     # unexpected errors before the day is given up
_WRITING = threading.RLock()


class GiveUp(Exception):
    """Starting again cannot help."""


def modules():
    """Imported late: the simulation replaces the clock first."""
    import observe_session as O
    from nse_trader.config import project_paths
    return O, project_paths()


def folder(paths) -> Path:
    return paths.runtime / "observe-day"


def write_state(d: Path, **kw) -> dict:
    with _WRITING:
        s = {**(read_state(d) or {}), **kw}
        p = d / "state.json"
        p.with_suffix(".tmp").write_text(json.dumps(s, indent=1), encoding="utf-8")
        for i in range(20):
            try:
                os.replace(p.with_suffix(".tmp"), p)
                break
            except PermissionError:                              # a reader has it open for a moment
                if i == 19:
                    raise
                time.sleep(0.05)
        return s


def alive(s: dict | None, now: datetime) -> bool:
    """The workflow writes its state every 20 seconds."""
    return bool(s) and s.get("phase") not in DONE and \
        (now - datetime.fromisoformat(s["updated_at"])).total_seconds() < 90


def read_state(d: Path) -> dict | None:
    try:
        return json.loads((d / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ token

def clean_token(raw: str) -> str:
    """Only the shape is checked; the content is never interpreted, stored or shown."""
    t = raw.strip().strip("\"'")
    if not re.fullmatch(r"[A-Za-z0-9._~+/=-]{20,}", t):
        raise ValueError("that does not look like a complete token (nothing was stored). Paste it with a right-click or "
                         "Ctrl+Shift+V, then press Enter")
    return t


def store_token(base: Path, env: dict) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    p = base / "token.dpapi"
    p.write_bytes(W.protect(json.dumps({k: env[k] for k in (TOKEN, TYPE, EXPIRES) if env.get(k)})))
    return p


def load_token(base: Path) -> None:
    for k, v in json.loads(W.unprotect((base / "token.dpapi").read_bytes())).items():
        os.environ[k] = v


def without_token(text: str) -> str:
    tok = os.environ.get(TOKEN)
    return text.replace(tok, "<token removed>") if tok else text


def scrub(d: Path) -> list[str]:
    """Last safety net: should the token ever appear in a log of the day, remove it and say so."""
    tok, hit = os.environ.get(TOKEN, "").encode(), []
    for f in d.glob("*") if tok else ():
        if f.is_file() and tok in (raw := f.read_bytes()):
            f.write_bytes(raw.replace(tok, b"<token removed>"))
            hit.append(f.name)
    return hit


# ------------------------------------------------------------------ checks of this PC

def preflight(O, paths, plan) -> list[tuple[str, str, str]]:
    """(OK | WARN | FAIL, what, detail)."""
    from nse_trader.clock import TRADING_DAY, Calendar
    out, now = [], O.now_ist()

    def add(ok, what, good, bad, level="FAIL"):
        out.append(("OK" if ok else level, what, good if ok else bad))
    st = Calendar.load(paths.holidays).day_status(now.date())
    add(st == TRADING_DAY, "trading day", f"{now:%A %d %B %Y}", f"{now.date()} is {st}")
    add(now.time() < plan.too_late, "time", f"{now:%H:%M} IST", f"{now:%H:%M} IST is too late for today")
    if now.time() > plan.late_after:
        add(False, "start", "", "the session has begun: the report cannot be a full pass today", "WARN")
    missing = []
    for m in ("websockets", "google.protobuf"):
        try:
            __import__(m)
        except ImportError:
            missing.append(m)
    add(not missing, "live-feed packages", "installed", f"missing {missing}: python -m pip install --require-hashes -r "
                                                        "requirements-live.txt")
    need = [p for p in (paths.instruments_nse, paths.universe_dir / "nifty500.json") if not p.exists()]
    add(not need, "instrument and universe files", "present", f"missing: {[str(p) for p in need]}")
    gb = shutil.disk_usage(paths.root).free / 1e9
    add(gb >= 5, "disk space", f"{gb:.0f} GB free", f"only {gb:.1f} GB free")
    day = paths.runtime / "desk" / "sessions" / str(now.date())
    from nse_trader.desk import cli as DC
    add(not (day / "journal.jsonl").exists() or DC._ended(day), "paper session", "none is open",
        "a paper-trading session of today was interrupted: recover it first (docs/AI_DESK.md section 5)")
    ac = W.on_mains()
    add(ac is True, "mains power", "plugged in", "not plugged in: connect the charger, on battery Windows may suspend it")
    lid = W.lid_action_on_mains()
    add(lid == 0, "lid", "closing it does nothing", "closing the lid makes this PC sleep: LEAVE IT OPEN", "WARN")
    add(not W.update_restart_pending(), "Windows Update", "no restart is waiting", "a restart is waiting: restart this PC "
        "before starting, otherwise it may restart during the session", "WARN")
    return out


def show(rows) -> bool:
    for level, what, detail in rows:
        print(f"  {level:<5}{what}: {detail}")
    return all(r[0] != "FAIL" for r in rows)


# ------------------------------------------------------------------ start, status, stop (the user's commands)

def launch(O, paths, *, task: str, extra: str = "", every: int = 5, until: datetime | None = None) -> dict:
    """Store the token for the hand-over, register and run the task, and wait until the workflow answers."""
    base, now = folder(paths), O.now_ist()
    d = base / str(now.date())
    d.mkdir(parents=True, exist_ok=True)
    store_token(base, os.environ)
    write_state(d, phase="starting", pid=None, result=None, updated_at=now.isoformat(timespec="seconds"))
    local = datetime.now()
    end = until or local + (datetime.combine(now.date(), T(18, 0), now.tzinfo) - now)
    exe = Path(sys.executable).with_name("pythonw.exe")
    W.end_task(task)                                             # nothing, unless an earlier one hangs
    try:
        W.create_task(task, W.task_xml(command=str(exe if exe.exists() else sys.executable),
                                       arguments=f'"{ROOT / "tools" / "observe_day.py"}" run --day {now.date()}{extra}',
                                       folder=str(ROOT), start=local + timedelta(minutes=1), end=end, every_minutes=every,
                                       user=f"{os.environ['USERDOMAIN']}\\{os.environ['USERNAME']}"), d)
        W.run_task(task)
        for _ in range(60):
            time.sleep(1)
            s = read_state(d) or {}
            if s.get("pid"):
                return s
        raise OSError("the workflow did not answer within 60 seconds")
    except OSError:
        W.end_task(task)
        W.delete_task(task)
        (base / "token.dpapi").unlink(missing_ok=True)
        write_state(d, phase="failed", result="could not be started")
        raise


def cmd_start(a) -> int:
    O, paths = modules()
    plan, base = O.Plan(), folder(paths)
    print("Observe-only market day. No trading; paper entries stay blocked.\n\nChecks:")
    if not W.is_windows() or not show(preflight(O, paths, plan)):
        print("\nNOT STARTED: fix the lines marked FAIL and run this command again.")
        return 2
    old = read_state(base / str(O.now_ist().date()))
    if alive(old, O.now_ist()) and W.task_exists(TASK):
        print("\nAlready running. See: python tools/observe_day.py status   (or: stop)")
        return 1
    if not sys.stdin.isatty():
        print("\nNOT STARTED: run this in your own terminal, so that the token can be typed without being shown.")
        return 2
    try:
        os.environ[TOKEN] = clean_token(getpass.getpass("\nPaste today's Upstox access token (it stays invisible), then Enter: "))
    except (ValueError, EOFError, KeyboardInterrupt) as e:
        print(f"\nNOT STARTED: {e or 'cancelled'}")
        return 2
    bad, _ = O.health(plan)
    if bad:
        print("\nNOT STARTED: Upstox did not accept this:\n  " + "\n  ".join(bad))
        return 2
    print("  OK   Upstox accepts the token and it lasts until after the close")
    try:
        s = launch(O, paths, task=TASK)
    except OSError as e:
        print(f"\nNOT STARTED: {e}\nThe token was removed. Log: {base / str(O.now_ist().date()) / 'workflow.log'}")
        return 2
    print(f"""
STARTED ({s['phase']}). You can close this window and Claude, and lock the screen with Windows+L.
Until about 15:45: leave the PC plugged in, signed in, with the lid open. Do not sign out, sleep or restart.
Tonight:  python tools/observe_day.py status""")
    return 0


def cmd_status(a) -> int:
    O, paths = modules()
    days = sorted(p.name for p in folder(paths).glob("????-??-??") if (p / "state.json").exists())
    if not days:
        print("No observation has been started yet.")
        return 1
    d = folder(paths) / (a.day or days[-1])
    s = read_state(d)
    if s is None:
        print(f"No observation on {a.day}.")
        return 1
    print(f"Day {d.name}: {s['phase']}" + (f": {s['result']}" if s.get("result") else ""))
    if s["phase"] not in DONE:
        from nse_trader.desk import engine as E
        age = (O.now_ist() - datetime.fromisoformat(s["updated_at"])).total_seconds()
        ok = alive(s, O.now_ist())
        print(f"Workflow: {'running' if ok else f'NOT ANSWERING for {age / 60:.0f} minutes'}")
        if not ok:
            print("Windows restarts it within 5 minutes if the PC is awake and you are signed in; otherwise run start again.")
        e = E.read_status(paths.runtime / "desk", O.now_ist())
        print(f"Engine: {'running, feed ' + str(e.get('feed')) if e['running'] else 'not running'}")
    log = d / "workflow.log"
    print("\nLast messages:\n" + "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-12:])
          if log.exists() else "")
    if (d / "SUMMARY.md").exists():
        print(f"\n{(d / 'SUMMARY.md').read_text(encoding='utf-8')}")
    return 0


def cmd_stop(a) -> int:
    O, paths = modules()
    base = folder(paths)
    W.end_task(TASK)                                             # ends the workflow; its process group ends the engine
    gone = W.delete_task(TASK)
    (base / "token.dpapi").unlink(missing_ok=True)
    d = base / str(O.now_ist().date())
    s = read_state(d)
    if s and s.get("phase") not in DONE:
        write_state(d, phase="stopped", result="stopped by the user; no report")
    print("Stopped. The token was removed." if gone else "Nothing was running. No token is stored.")
    return 0


def cmd_check(a) -> int:
    O, paths = modules()
    return 0 if show(preflight(O, paths, O.Plan())) else 2


# ------------------------------------------------------------------ the day itself (run by Task Scheduler)

def summary(day, code: int | None, rep: dict | None, unplanned: int, notes: list[str], sim: bool) -> tuple[str, str]:
    """(one-line result, SUMMARY.md)."""
    if rep is None:
        result = "NO REPORT: " + (notes[-1] if notes else "the day's data could not be validated; see validation.log")
    elif rep["validated"]:
        result = "VALIDATED: all tests passed"
    else:
        bad = [k for k, t in rep["tests"].items() if t["result"] != "PASS"]
        result = f"NOT VALIDATED: {', '.join(bad)}"
    out = [f"# Observe-only day {day}" + (" (SIMULATION, synthetic data)" if sim else ""), "", f"**{result}**", "",
           "No entries were possible. This says nothing about trading results.", ""]
    if rep:
        out += ["| Test | Result | Problems |", "| --- | --- | --- |"]
        out += [f"| {k.replace('_', ' ')} | {t['result']} | {'; '.join(t['problems']) or '-'} |" for k, t in rep["tests"].items()]
        out += ["", f"Unplanned engine stops: {unplanned}. Details: `runtime/desk/validation/{day}/report.json`."]
    if notes:
        out += ["", "Notes:", *(f"- {n}" for n in notes)]
    return result, "\n".join(out) + "\n"


def cmd_run(a) -> int:
    """One supervisor per day; safe to start again at any time."""
    plan, sim = None, None
    if a.sim:
        import observe_sim as SIM
        sim = SIM.Sim(Path(a.sim))
        sim.patch_clock()
        plan = sim.plan()
    O, paths = modules()
    plan, base = plan or O.Plan(), folder(paths)
    d = base / a.day
    d.mkdir(parents=True, exist_ok=True)
    s = read_state(d) or {}
    if s.get("phase") in DONE:
        return 0
    from nse_trader.desk import engine as E
    try:
        held = E.lock(base)
    except E.EngineError:
        return 0                                                 # another supervisor is alive
    log = open(d / "workflow.log", "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = log
    faulthandler.enable(log)
    again, notes = bool(s.get("pid")), list(s.get("notes") or [])
    unplanned, code, rep = 0, None, None

    def phase(p: str) -> None:
        try:
            write_state(d, phase=p, pid=os.getpid(), updated_at=O.now_ist().isoformat(timespec="seconds"), notes=notes)
        except OSError as e:                                     # the display of the state never ends the day
            O.say(f"WARNING: state.json could not be written: {e}")
    try:
        job = W.own_children()                                   # noqa: F841  kept open for the life of the process
        if again:
            notes.append(f"{O.now_ist():%H:%M:%S} the workflow had stopped and was started again")
            O.say("WARNING: " + notes[-1])
        phase("starting")
        stop = threading.Event()

        def beat() -> None:
            while not stop.wait(20):
                try:
                    write_state(d, updated_at=O.now_ist().isoformat(timespec="seconds"))
                except OSError:
                    pass
        try:
            load_token(base)
        except (OSError, ValueError) as e:
            raise GiveUp(f"the token hand-over cannot be read ({type(e).__name__}): run start again") from None
        O.say(f"workflow {os.getpid()} runs; keep-awake request accepted: {W.keep_awake()}")
        if W.on_mains() is False:
            O.say("WARNING: running on battery")
        th = threading.Thread(target=beat, daemon=True)
        th.start()
        if sim:
            sim.start_server(d)
        try:
            if str(O.now_ist().date()) != a.day:
                raise GiveUp(f"the workflow for {a.day} was started on {O.now_ist().date()}")
            if O.now_ist().time() < plan.end:
                bad, _ = O.health(plan)
                if bad:
                    O.say("WARNING: Upstox health check: " + "; ".join(bad) + "; the engine keeps trying")
                    notes.append("Upstox health check at the start failed: " + "; ".join(bad))
                unplanned = O.observe(plan, d, phase)
            phase("writing the report")
            O.say(f"session over ({unplanned} unplanned stops); comparing candles with Upstox")
            code, rep = O.report(plan, d, a.day)
        finally:
            stop.set()
            th.join()
        end = "finished" if rep else "failed"
    except Exception as e:                                       # noqa: BLE001  every failure must end in a written result
        import traceback
        log.write(without_token(traceback.format_exc()))
        notes.append(without_token(f"{O.now_ist():%H:%M:%S} the workflow failed: {type(e).__name__}: {e}"))
        end = "failed"
        if not isinstance(e, GiveUp) and O.now_ist().time() < plan.end and len(notes) < ATTEMPTS:
            O.say("Task Scheduler starts the workflow again within 5 minutes")
            scrub(d)
            phase("starting again")
            return 3                                             # token and task stay; the observation is continued
    hit = scrub(d)
    if hit:
        notes.append(f"the token was found in and removed from {', '.join(hit)}: report this")
    result, text = summary(a.day, code, rep, unplanned, notes, bool(sim))
    (d / "SUMMARY.md").write_text(text, encoding="utf-8")
    O.say(result)
    write_state(d, phase=end, result=result, updated_at=O.now_ist().isoformat(timespec="seconds"), notes=notes)
    (base / "token.dpapi").unlink(missing_ok=True)
    held.close()
    W.delete_task(sim.task if sim else TASK)                     # the running instance is not affected
    return 0 if end == "finished" else 2


def cmd_simulate(a) -> int:
    import observe_sim as SIM
    return SIM.drive(crash=a.crash)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("start", "stop", "check"):
        sub.add_parser(n)
    sub.add_parser("status").add_argument("--day")
    r = sub.add_parser("run", help="used by Task Scheduler")
    r.add_argument("--day", required=True)
    r.add_argument("--sim")
    sub.add_parser("simulate").add_argument("--crash", action="store_true", help="also kill the workflow itself once")
    a = ap.parse_args(argv)
    return globals()["cmd_" + a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
