"""Verdict on one observe-only market session of the desk engine. Reads files; with --fetch also Upstox REST candles.

    python tools/desk_validation.py --day 2026-12-29 [--fetch]

Each test is PASS, FAIL or NOT TESTED with its numbers. The day counts as validated only when every test is PASS.
The limits below are provisional acceptance values, not exchange or provider guarantees; they are printed in the report.
This validates the data path and the engine. It says nothing about any trading decision, and it never enables entries.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

import feed_validation as FV                                   # noqa: E402
from nse_trader.live import journal as J                       # noqa: E402

LIMITS = {
    "unplanned_minutes_not_up_max": 0, "session_minutes_logged_min": 373, "decode_errors_max": 0,
    "stocks_never_received_max": 5, "missing_candles_pct_max": 0.5, "ohlc_equal_pct_min": 99.9,
    "volume_equal_pct_min": 99.0, "rest_compared_min": 100000, "reconnect_seconds_max": 60.0,
    "delay_p50_seconds_max": 1.0, "delay_p99_seconds_max": 3.0, "recovery_seconds_max": 120.0,
    "stall_ms_max": 2000.0, "cycle_p99_ms_max": 500.0, "engine_restarts_max": 1}      # 1: the planned recovery test
ENTRY_EVENTS = {"plan_created", "plan_triggered", "order_created", "fill", "fill_partial", "position_opened"}


def _t(x: dict) -> datetime:
    return datetime.fromisoformat(x["at"])


def verdict(problems: list[str], tested: bool = True, **numbers) -> dict:
    return {"result": "NOT TESTED" if not tested else "FAIL" if problems else "PASS", "problems": problems, **numbers}


def outages(rows: list[dict]) -> list[dict]:
    """Every loss of an established connection: {"from", "seconds" until UP again or None, "planned", "restart"}."""
    out, cur, planned, was_up = [], None, None, False
    for r in rows:
        if r["event"] == "planned_drop":
            planned = _t(r)
        elif r["event"] == "start" and was_up:                  # the process died without a DOWN record
            cur = {"from": r["last_seen"], "planned": False, "restart": True, "seconds": None}
            out.append(cur)
            was_up = False
        elif r["event"] == "state" and r["status"] == "UP":
            if cur is not None:
                cur["seconds"] = round((_t(r) - datetime.fromisoformat(cur["from"])).total_seconds(), 1)
                cur = None
            was_up = True
        elif r["event"] == "state" and r["status"] == "DOWN" and was_up:
            cur = {"from": r["at"], "planned": planned is not None and (_t(r) - planned).total_seconds() < 5,
                   "restart": False, "seconds": None}
            out.append(cur)
            was_up = False
        elif r["event"] == "state" and r["status"] == "STOPPED":
            was_up = False
    return out


def judge(rows: list[dict], health: dict, candles: dict, compared: dict | None, journals: list[Path]) -> dict:
    """rows: the engine's quality log (validation/<day>.jsonl). health / candles / compared: tools/feed_validation.py."""
    L = LIMITS
    last = None
    for r in rows:                                              # a killed process leaves no record of its end
        if r["event"] == "start":
            r["last_seen"] = last
        last = r["at"]
    in_session = lambda at: "09:15" <= at[11:16] < "15:30"      # noqa: E731  rehearsals outside market hours prove nothing
    outs = [o for o in outages(rows) if o["from"] and in_session(o["from"])]
    mins = [r for r in rows if r["event"] == "minute" and "09:16" <= r["at"][11:16] <= "15:29"]
    planned = {o["from"][11:16] for o in outs if o["planned"] or o["restart"]}
    excused = set()
    for p in planned:                                           # the minute of a test and the two after it
        h, m = int(p[:2]), int(p[3:])
        excused |= {f"{(h * 60 + m + i) // 60:02d}:{(h * 60 + m + i) % 60:02d}" for i in range(3)}
    out = {}
    bad_min = [m for m in health["session_minutes_not_up"] if m not in excused]
    unplanned = [o for o in outs if not o["planned"] and not o["restart"]]
    pr = []
    if len(bad_min) > L["unplanned_minutes_not_up_max"]:
        pr.append(f"minutes not connected outside the planned tests: {', '.join(bad_min[:20])}")
    if unplanned:
        pr.append(f"{len(unplanned)} unplanned disconnect(s)")
    if health["session_minutes_logged"] < L["session_minutes_logged_min"]:
        pr.append(f"only {health['session_minutes_logged']} of 375 session minutes were observed")
    if (health["decode_errors_last"] or 0) > L["decode_errors_max"]:
        pr.append(f"{health['decode_errors_last']} messages could not be decoded")
    if (health["never_received_max"] or 0) > L["stocks_never_received_max"]:
        pr.append(f"up to {health['never_received_max']} instruments never received")
    out["feed_continuity"] = verdict(pr, health["session_minutes_logged"] > 0, minutes=health["session_minutes_logged"],
                                     unplanned_disconnects=unplanned)

    c = candles["minute_classes"]
    seen = c.get("final", 0) + c.get("unavailable_missing", 0)
    miss = 100.0 * c.get("unavailable_missing", 0) / seen if seen else None
    pr, n = [], (compared or {}).get("counts", {})
    if miss is not None and miss > L["missing_candles_pct_max"]:
        pr.append(f"{miss:.2f} % of candles were missing while connected")
    if candles["conflicts_revised_after_final"]:
        pr.append(f"{len(candles['conflicts_revised_after_final'])} final candles were revised by the provider")
    done, pct = n.get("compared", 0), {}
    if done:
        pct = {"ohlc_equal_pct": round(100.0 * n.get("ohlc_equal", 0) / done, 3),
               "volume_equal_pct": round(100.0 * n.get("volume_equal", 0) / done, 3)}
        pr += [f"{k} {v} is below {L[k + '_min']}" for k, v in pct.items() if v < L[k + "_min"]]
        if done < L["rest_compared_min"]:
            pr.append(f"only {done} candles were compared")
    out["candle_accuracy"] = verdict(pr, bool(done) or bool(pr), compared=done, **pct,
                                     missing_pct=None if miss is None else round(miss, 3))

    drops = [o for o in outs if not o["restart"]]
    pr = [f"{o['from'][11:19]}: " + ("never reconnected" if o["seconds"] is None else f"{o['seconds']} s") for o in drops
          if o["seconds"] is None or o["seconds"] > L["reconnect_seconds_max"]]
    out["reconnects"] = verdict(pr, bool(drops), disconnects=drops)

    live = [r for r in mins if r["messages"]]
    worst = {k: max((r[k] for r in live), default=None) for k in ("delay_p50", "delay_p99")}
    within = sorted(100.0 * r["quotes_within_1s"] / r["stocks_quoted"] for r in live if r["stocks_quoted"])
    pr = [f"worst minute {k} {v} s exceeds {L[k + '_seconds_max']} s" for k, v in worst.items()
          if v is not None and v > L[k + "_seconds_max"]]
    out["data_freshness"] = verdict(pr, bool(live), **worst, stocks_quoted_within_1s_pct_median=round(
        within[len(within) // 2], 1) if within else None, note="the last figure is measured, not judged: a holding whose "
        "quote is older than 1 s (S3) counts as unvalued and blocks new entries meanwhile")

    back = [r for r in rows if r["event"] == "start" and r["recovered"] and in_session(r["at"])]
    rs = [o for o in outs if o["restart"]]
    pr = [f"after the restart at {r['at'][11:19]}: {r['emergency']}" for r in back if r["emergency"]]
    pr += [f"entries were not blocked after the restart at {r['at'][11:19]}" for r in back
           if not set(r["blocks"]) - {"OBSERVE_ONLY", "FEED_DOWN", "S4", "S7"}]
    pr += [f"live data back after {o['seconds']} s" for o in rs if o["seconds"] is None or
           o["seconds"] > L["recovery_seconds_max"]]
    if len(rs) > len(back):
        pr.append("a restart did not recover the interrupted session")
    out["engine_recovery"] = verdict(pr, bool(back and rs), restarts=rs, note="no position existed: protecting a real open "
                                     "paper position across a restart is tested offline only")

    pr = []
    if any(r["emergency"] for r in mins):
        pr.append("the engine entered the emergency state")
    if any(r["problems"] for r in mins):
        pr.append(f"{max(r['problems'] for r in mins)} internal reporting problems (see status.json)")
    speed = {k: max((r[k] or 0 for r in mins), default=None) for k in ("stall_max_ms", "cycle_p99_ms")}
    if mins and speed["stall_max_ms"] > L["stall_ms_max"]:
        pr.append(f"the engine paused for {speed['stall_max_ms']} ms")
    if mins and speed["cycle_p99_ms"] > L["cycle_p99_ms_max"]:
        pr.append(f"engine cycle {speed['cycle_p99_ms']} ms")
    if len(back) > L["engine_restarts_max"]:                    # also one that died before it was connected again
        pr.append(f"{len(back)} engine restarts, only {L['engine_restarts_max']} is planned")
    out["engine_stability"] = verdict(pr, bool(mins), **speed, engine_restarts=len(back), memory_gb_max=max((r["memory_gb"] or 0 for r in mins),
                                                                                default=None))
    pr = []
    for p in journals:
        v = J.verify(p)
        if not v["ok"]:
            pr.append(f"{p.parent.name}: journal chain broken: {v['problem']}")
        n_ = sum(r["event"] in ENTRY_EVENTS for r in J.read(p)["records"])
        if n_:
            pr.append(f"{p.parent.name}: {n_} plan, order or position records")
    if any(r["event"] == "start" and not r["observe"] for r in rows):
        pr.append("the engine was also started for trading today")
    out["no_entries"] = verdict(pr, bool(journals), journals=len(journals))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", required=True)
    ap.add_argument("--fetch", action="store_true", help="compare every final candle with Upstox REST (after 15:30)")
    a = ap.parse_args(argv)
    day, desk = date.fromisoformat(a.day), ROOT / "runtime" / "desk"
    rows = FV._rows(desk / "validation" / f"{day}.jsonl")
    try:
        status = json.loads((FV.FEED / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = None
    problems = FV.status_problems(status, day) + ([] if rows else ["the desk engine left no quality log for this day"])
    if problems:
        print(json.dumps({"ok": False, "day": str(day), "refused": problems}, indent=1))
        return 2
    keys = sorted(r["key"] for r in status["rows"])
    cand, by, cls = FV.candles(day, set(keys))
    outdir = desk / "validation" / str(day)
    outdir.mkdir(parents=True, exist_ok=True)
    comp = FV.compare(day, by, cls, keys, outdir) if a.fetch else None
    tests = judge(rows, FV.health(day), cand, comp, sorted((desk / "sessions").glob(f"{day}-observe-*/journal.jsonl")))
    ok = all(t["result"] == "PASS" for t in tests.values())
    rep = {"day": str(day), "validated": ok, "tests": tests, "limits_provisional": LIMITS, "candles": cand,
           "comparison": comp, "health": FV.health(day)}
    (outdir / "report.json").write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
    print(json.dumps({"day": str(day), "validated": ok, "tests": tests, "report": str(outdir / "report.json")}, indent=1,
                     default=str))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
