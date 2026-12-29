"""PARTIAL connectivity diagnostic during market hours. Observe-only; never a full-day validation.

    python tools/connectivity_check.py [--until 12:54]

Runs in this window: hidden token prompt, the desk engine with entries blocked, one planned disconnect halfway, a clean stop
at --until, a comparison of the received candles with Upstox, a report. Ctrl+C ends it early and still writes the report.

It creates no scheduled task and writes the token to no file: the token exists only in the memory of this program and of
the engine it starts, and is gone when they end. Everything goes to runtime/observe-partial/<time>/, apart from the
records of full days, so it can neither count towards nor spoil one. It refuses to run beside a full-day observation.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, time as T, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

import desk_validation as V                                     # noqa: E402
import feed_validation as FV                                    # noqa: E402
import observe_day as D                                         # noqa: E402
import observe_session as O                                     # noqa: E402
import win_support as W                                         # noqa: E402
from nse_trader.clock import TRADING_DAY, Calendar              # noqa: E402
from nse_trader.config import project_paths                     # noqa: E402
from nse_trader.desk import engine as E                         # noqa: E402

LABEL = "PARTIAL CONNECTIVITY DIAGNOSTIC - NOT A FULL-DAY VALIDATION"
MIN_MINUTES = 5
NOT_ESTABLISHED = [
    "a full session: the opening, the close, and every hour outside the window above",
    "the 11:45 engine kill and recovery, and the second planned disconnect",
    "the unattended path: Task Scheduler, the encrypted token hand-over, the locked screen, the automatic report",
    "the morning preparation (it is not run here)",
    "anything about trading results; entries stay blocked whatever this report says"]


def refusals(paths, now: datetime, until: datetime) -> list[str]:
    out = []
    st = Calendar.load(paths.holidays).day_status(now.date())
    if st != TRADING_DAY:
        out.append(f"{now.date()} is {st}")
    if now.time() < T(9, 16) or until.time() > T(15, 28):
        out.append("this check needs the open market: between 09:16 and 15:28")
    if until - now < timedelta(minutes=MIN_MINUTES):
        out.append(f"less than {MIN_MINUTES} minutes are left until {until:%H:%M}: choose a later --until")
    if W.is_windows() and W.task_exists(D.TASK):
        out.append("the full-day observation is scheduled or running; this check must not run beside it")
    if E.read_status(paths.runtime / "desk", now)["running"]:
        out.append("a desk engine is running")
    return out


def make_root(paths, now: datetime) -> Path:
    """A folder of its own with the configuration and reference files the engine reads."""
    root = paths.runtime / "observe-partial" / f"{now:%Y-%m-%d-%H%M%S}"
    for x in ("config", "data/universe"):
        shutil.copytree(paths.root / x, root / x, ignore=shutil.ignore_patterns("data_permissions.json", "settings.json"))
    (root / "data" / "instruments").mkdir(parents=True)
    shutil.copy2(paths.instruments_nse, root / "data" / "instruments")
    return root


def run_engine(root: Path, until: datetime, drop: datetime, cli: list[str]) -> bool:
    """True when it ended by itself. The engine shares this console, so Ctrl+C lets it finish its files."""
    minutes = (until - O.now_ist()).total_seconds() / 60
    with open(root / "engine.log", "a", encoding="utf-8") as log:
        p = subprocess.Popen(cli + ["desk", "start", "--observe", "--minutes", f"{minutes:.2f}", "--drop-at", f"{drop:%H:%M}"],
                             cwd=ROOT, env={**os.environ, "NSE_TRADER_ROOT": str(root)}, stdin=subprocess.DEVNULL, stdout=log,
                             stderr=subprocess.STDOUT)
        try:
            end = time.monotonic() + minutes * 60 + 60
            while p.poll() is None:                              # short waits: Windows cannot interrupt a long one
                if time.monotonic() > end:
                    raise subprocess.TimeoutExpired(p.args, minutes * 60 + 60)
                time.sleep(0.2)
            return True
        except KeyboardInterrupt:
            O.say("stopping early; the report is still written")
        except subprocess.TimeoutExpired:
            O.say("WARNING: the engine did not stop on time")
        try:
            p.wait(20)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            p.kill()
            p.wait()
        return False


def assess(root: Path, day, fetch=None) -> dict:
    """The full-day tests on what was observed, without their full-day quantities. Results are never called PASS."""
    desk, feed, FV.FEED = root / "runtime" / "desk", FV.FEED, root / "runtime" / "live" / "feed"
    try:
        rows = FV._rows(desk / "validation" / f"{day}.jsonl")
        try:
            status = json.loads((FV.FEED / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            status = None
        why = FV.status_problems(status, day) + ([] if rows else ["the engine left no quality log"])
        if why:
            return {"usable": False, "problems": why, "checks": {}}
        keys = sorted(r["key"] for r in status["rows"])
        cand, by, cls = FV.candles(day, set(keys))
        comp = FV.compare(day, by, cls, keys, root, fetch=fetch)
        health = FV.health(day)
        tests = V.judge(rows, health, cand, comp, sorted((desk / "sessions").glob("*/journal.jsonl")))
        for t in tests.values():
            t["problems"] = [p for p in t["problems"] if not p.startswith("only ")]          # too short by design
            t["result"] = "NOT TESTED" if t["result"] == "NOT TESTED" else "PROBLEM" if t["problems"] else "OK"
        if comp["fetch_errors"]:
            tests["candle_accuracy"]["problems"].append(f"{len(comp['fetch_errors'])} instruments could not be compared")
            tests["candle_accuracy"]["result"] = "PROBLEM"
        elif not comp["counts"].get("compared"):
            tests["candle_accuracy"]["result"] = "NOT TESTED"
        return {"usable": True, "problems": [], "checks": tests, "health": health, "comparison": comp,
                "instruments": len(keys), "received": status.get("with_data"), "frames": status["frames"]}
    finally:
        FV.FEED = feed


def render(rep: dict) -> str:
    out = [f"# {LABEL}", "", f"**{rep['result']}**", "", f"{rep['day']}, {rep['from']} to {rep['to']} IST. Observe-only: no entry "
           "was possible. Upstox market data was read; no order function was used.", ""]
    if rep["checks"]:
        out += [f"Instruments: {rep['received']} of {rep['instruments']} received. Session minutes observed: "
                f"{rep['health']['session_minutes_logged']} of 375.", "", "| Check | In this window | Numbers | Problems |",
                "| --- | --- | --- | --- |"]
        for k, t in rep["checks"].items():
            n = ", ".join(f"{a} {b}" for a, b in t.items() if isinstance(b, (int, float)) and not isinstance(b, bool))
            if k == "reconnects":
                n = ", ".join(f"{o['from'][11:19]} {'planned' if o['planned'] else 'UNPLANNED'}: back after {o['seconds']} s"
                              for o in t["disconnects"])
            out.append(f"| {k.replace('_', ' ')} | {t['result']} | {n or '-'} | {'; '.join(t['problems']) or '-'} |")
    if rep["problems"]:
        out += ["", "Problems:", *(f"- {p}" for p in rep["problems"])]
    return "\n".join(out + ["", "This does not establish:", *(f"- {x}" for x in NOT_ESTABLISHED)]) + "\n"


def diagnose(root: Path, until: datetime, cli: list[str], fetch=None) -> int:
    start = O.now_ist()
    drop = (start + (until - start) / 2).replace(second=0, microsecond=0)
    O.say(f"engine starts, entries blocked; planned disconnect {drop:%H:%M}; stops {until:%H:%M}. Ctrl+C ends it early")
    whole = run_engine(root, until, drop, cli)
    end = O.now_ist()
    O.say("engine stopped; comparing candles with Upstox")
    try:
        got = assess(root, start.date(), fetch)
    except KeyboardInterrupt:
        got = {"usable": False, "problems": ["the comparison was cancelled"], "checks": {}}
    except Exception as e:                                       # noqa: BLE001  always leaves a labelled report
        got = {"usable": False, "problems": [D.without_token(f"{type(e).__name__}: {e}")], "checks": {}}
    bad = [k.replace("_", " ") for k, t in got["checks"].items() if t["result"] == "PROBLEM"]
    if not whole or end < until - timedelta(seconds=30):
        got["problems"].append(f"the engine did not run as planned until {until:%H:%M}: see engine.log")
    result = "PARTIAL: no usable result" if not got["usable"] else \
        f"PARTIAL: problems found ({', '.join(bad) or 'see below'})" if bad or got["problems"] else \
        "PARTIAL: no connectivity problem seen in this window"
    rep = {"label": LABEL, "full_day_validated": False, "result": result, "day": str(start.date()),
           "from": f"{start:%H:%M:%S}", "to": f"{end:%H:%M:%S}", "not_established": NOT_ESTABLISHED, **got}
    (root / "partial_report.json").write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
    (root / "PARTIAL_REPORT.md").write_text(render(rep), encoding="utf-8")
    hit = D.scrub(root)
    if hit:
        O.say(f"WARNING: the token was found in and removed from {', '.join(hit)}: report this")
    print("\n" + render(rep) + f"\nSaved: {root / 'PARTIAL_REPORT.md'}")
    return 0 if result.endswith("window") else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--until", default="12:54", metavar="HH:MM", help="when the engine stops (default 12:54)")
    a = ap.parse_args(argv)
    paths, now = project_paths(), O.now_ist()
    try:
        until = datetime.combine(now.date(), datetime.strptime(a.until, "%H:%M").time(), now.tzinfo)
    except ValueError:
        ap.error("--until needs HH:MM")
    print(LABEL + "\nNo trading; paper entries stay blocked.\n")
    bad = refusals(paths, now, until)
    if not sys.stdin.isatty():
        bad.append("run this in your own terminal, so that the token can be typed without being shown")
    if bad:
        print("NOT STARTED: " + "; ".join(bad))
        return 2
    try:
        os.environ[D.TOKEN] = D.clean_token(getpass.getpass("Paste today's Upstox access token (it stays invisible), then Enter: "))
        problems, _ = O.health(O.Plan(), end=until.time())
        problems += refusals(paths, O.now_ist(), until)          # typing may have taken a while
        if problems:
            print("\nNOT STARTED: " + "; ".join(problems))
            return 2
        print("  OK   Upstox accepts the token")
        if W.is_windows():
            job = W.own_children()                               # noqa: F841  closing the window also ends the engine
            W.keep_awake()
        return diagnose(make_root(paths, now), until, O.CLI)
    except (ValueError, EOFError, KeyboardInterrupt) as e:
        print(f"\nNOT STARTED or cancelled: {e or 'by the user'}")
        return 2
    finally:
        os.environ.pop(D.TOKEN, None)


if __name__ == "__main__":
    sys.exit(main())
