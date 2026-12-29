"""A complete observe-only market day. Entries stay blocked throughout; no confirmation is needed.

    python tools/observe_session.py          (attended: keep this window open)
    python tools/observe_day.py start        (unattended: asks for the token once, then runs without a window)

09:00 prepare; by 09:08 start the engine; 10:30 and 13:30 planned disconnects; 11:45 the engine process is killed
without warning and restarted 15 seconds later; after 15:31 every candle is compared with Upstox and a verdict is
written. An engine that stops or hangs is restarted and stays visible in the report. If this program itself was
interrupted, running it again continues the same observation. The PC is kept awake while it runs (nothing is changed in
Windows settings).
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, time as T
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

import win_support as W                                         # noqa: E402
from nse_trader.clock import TRADING_DAY, Calendar, now_ist     # noqa: E402
from nse_trader.config import project_paths                     # noqa: E402
from nse_trader.desk import cli as DC                           # noqa: E402
from nse_trader.desk import engine as E                         # noqa: E402

CLI = [sys.executable, "-m", "nse_trader"]


@dataclass(frozen=True)
class Plan:
    """The day. Only the simulation uses other values than these."""
    drops: tuple = ("10:30", "13:30")
    kill_at: T = T(11, 45)
    restart_after: float = 15.0
    prepare_at: T = T(9, 0)
    engine_by: T = T(9, 8)
    late_after: T = T(9, 10)
    too_late: T = T(15, 0)
    close: T = T(15, 30)
    end: T = T(15, 31)
    hang_seconds: float = 120.0
    report_retries: tuple = (300.0, 600.0, 900.0)
    cli: list = field(default_factory=lambda: list(CLI))
    validate: list = field(default_factory=lambda: [sys.executable, "tools/desk_validation.py"])


def say(x: str) -> None:
    print(f"{now_ist():%H:%M:%S} {x}", flush=True)


def spawn(cmd: list[str], out) -> subprocess.Popen:
    return subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                            creationflags=W.NO_WINDOW if W.is_windows() else 0)


def health(plan: Plan, end: T | None = None) -> tuple[list[str], dict]:
    """(problems, data): is the token accepted, and does it last until the end of the day?"""
    p = subprocess.run(plan.cli + ["md-health"], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       encoding="utf-8", creationflags=W.NO_WINDOW if W.is_windows() else 0)
    try:
        r = json.loads(p.stdout)
    except ValueError:
        return [f"the health check did not answer (exit {p.returncode}): {p.stderr.strip()[-200:]}"], {}
    d = r.get("data") or {}
    bad = list(r.get("errors") or [])
    if not d.get("healthy"):
        bad += [f"{c.get('check')}: {c.get('detail')}" for c in d.get("checks") or [] if not c.get("ok")] or \
            ([] if bad else ["Upstox did not report a healthy connection"])
    try:
        exp, now = datetime.fromisoformat(str(d.get("token_expiry"))), now_ist()
        if exp.tzinfo and exp < datetime.combine(now.date(), end or plan.end, now.tzinfo):
            bad.append(f"the token expires at {exp:%d %b %H:%M}, before the close: create a new one after 03:30")
    except ValueError:
        pass                                                    # ANALYTICS token: only a date, or unknown
    return bad, d


def interrupted(day) -> bool:
    """An observation of today that was cut off and can be continued."""
    base = project_paths().runtime / "desk" / "sessions"
    return any((p / "checkpoint.json").exists() and not DC._ended(p) for p in base.glob(f"{day}-observe-*"))


def start_command(now: datetime, recover: bool, plan: Plan = Plan()) -> list[str]:
    cmd = plan.cli + ["desk", "start", "--observe"] + (["--recover"] if recover else [])
    for d in plan.drops:
        if d > f"{now:%H:%M}":
            cmd += ["--drop-at", d]
    return cmd


def _engine_age(now: datetime, pid: int) -> float | None:
    """Seconds since this engine process last wrote its status; None while it has not written any."""
    s = E.read_status(project_paths().runtime / "desk", now)
    return s.get("status_age_s") if s.get("pid") == pid else None


def observe(plan: Plan, logs: Path, on_phase=lambda p: None) -> int:
    """Run (or continue) the engine until the close. Returns the number of unplanned stops."""
    now, prep, prep_log = now_ist(), None, None
    if now.time() < plan.prepare_at:
        on_phase("waiting for 09:00")
        say(f"waiting for {plan.prepare_at:%H:%M}")
        while now_ist().time() < plan.prepare_at:
            time.sleep(1)
    log = open(logs / "engine.log", "a", encoding="utf-8")
    proc = None
    try:
        prep_log = open(logs / "prepare.log", "a", encoding="utf-8")
        prep = spawn(plan.cli + ["desk", "prepare"], prep_log)
        on_phase("preparing")
        while prep.poll() is None and now_ist().time() < plan.engine_by:
            time.sleep(1)
        say("preparation " + ("is still running" if prep.poll() is None else f"finished (exit {prep.returncode}; 1 is "
            "normal while surveillance data is missing)") + ": see prepare.log")
        killed, unplanned, recover = now_ist().time() >= plan.kill_at, 0, interrupted(now.date())
        proc, born = spawn(start_command(now_ist(), recover, plan), log), time.monotonic()
        say("engine started, entries blocked" + (" (continues the interrupted observation)" if recover else ""))
        on_phase("observing")
        hang, beat, fails = 0, time.time(), 0
        while now_ist().time() < plan.end:
            time.sleep(1)
            if time.time() - beat > 30:
                say(f"WARNING: this PC was suspended for about {time.time() - beat:.0f} s")
                hang = 0
            beat, t = time.time(), now_ist().time()
            age = _engine_age(now_ist(), proc.pid)
            hang = hang + 1 if (age is None and time.monotonic() - born > plan.hang_seconds) or (age or 0) > 30 else 0
            wait = plan.restart_after
            if proc.poll() is None and not killed and t >= plan.kill_at:
                killed = True
                say("recovery test: killing the engine")
                proc.kill()
                proc.wait()
            elif proc.poll() is None and hang > plan.hang_seconds:
                unplanned += 1
                say("WARNING: the engine stopped responding: ending it")
                proc.kill()
                proc.wait()
            elif proc.poll() is not None and t < plan.close:
                unplanned += 1
                fails = fails + 1 if time.monotonic() - born < 600 else 1
                wait = min(plan.restart_after * 2 ** (fails - 1), 300.0)
                say(f"WARNING: the engine stopped by itself (exit {proc.returncode}); see engine.log; next try in {wait:.0f} s")
            else:
                continue
            end = time.monotonic() + wait
            while time.monotonic() < end:
                time.sleep(min(1.0, max(0.0, end - time.monotonic())))
            beat, hang = time.time(), 0
            if now_ist().time() >= plan.close:
                continue
            recover = interrupted(now.date())
            proc, born = spawn(start_command(now_ist(), recover, plan), log), time.monotonic()
            say("engine restarted" + (" with --recover" if recover else ""))
        try:
            proc.wait(120)
        except subprocess.TimeoutExpired:
            say("WARNING: the engine did not finish by itself after the close")
        return unplanned
    finally:
        for p in (proc, prep):
            if p is not None and p.poll() is None:
                p.kill()
        log.close()
        if prep_log:
            prep_log.close()


def report(plan: Plan, logs: Path, day) -> tuple[int, dict | None]:
    """(exit code of the validation, its report). Repeated later when Upstox could not be read completely."""
    path, code, rep = project_paths().runtime / "desk" / "validation" / str(day) / "report.json", 2, None
    for wait in (0.0, *plan.report_retries):
        if wait:
            say(f"the report is incomplete: next try in {wait / 60:.0f} minutes")
            time.sleep(wait)
        path.unlink(missing_ok=True)                            # never show an older report as this one
        with open(logs / "validation.log", "a", encoding="utf-8") as f:
            code = spawn(plan.validate + ["--day", str(day), "--fetch"], f).wait()
        try:
            rep = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rep = None
        if rep is not None and not (rep.get("comparison") or {}).get("fetch_errors"):
            break
        if rep is None and code == 2:
            break                                               # refused: the day's own files are unusable
    return code, rep


def main(plan: Plan = Plan()) -> int:
    paths, now = project_paths(), now_ist()
    logs = paths.runtime / "observe-day" / str(now.date())
    logs.mkdir(parents=True, exist_ok=True)
    st = Calendar.load(paths.holidays).day_status(now.date())
    if st != TRADING_DAY:
        say(f"{now.date()} is {st}: nothing to observe")
        return 1
    if now.time() >= plan.too_late:
        say("too late today: start before 09:00 on a trading day")
        return 1
    bad, _ = health(plan)
    if bad:
        say("Upstox is not usable: " + "; ".join(bad))
        return 2
    if now.time() > plan.late_after:
        say("started late: the report will say that part of the session was not observed")
    if W.is_windows():
        W.keep_awake()
    try:
        n = observe(plan, logs)
        say(f"session over ({n} unplanned stops); comparing candles with Upstox, a few minutes")
        code, rep = report(plan, logs, now.date())
        print(json.dumps({k: v["result"] for k, v in rep["tests"].items()} if rep else {"report": "none"}, indent=1))
        return code
    except KeyboardInterrupt:
        say("stopped by the user")
        return 1


if __name__ == "__main__":
    sys.exit(main())
