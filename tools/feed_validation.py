"""P3 live-session validation report (observation only; reads files, optionally reads Upstox REST).

    python tools/feed_validation.py --day 2026-12-23            # feed health + candle completeness / finalisation
    python tools/feed_validation.py --day 2026-12-23 --fetch    # + compare live final candles with Upstox's
                                                                 #   intraday 1-minute REST candles (token from env)

Reads runtime/live/feed/{status.json, health-DAY.jsonl, candles-DAY.jsonl}. Refuses (exit 2, nothing written) when
status.json belongs to another day, or to a run that failed, never came UP, received nothing or has not finished.
Writes runtime/live/feed/validation-DAY/report.json (and, with --fetch, the raw REST rows it compared against).
Nothing is adjusted: every difference, duplicate and missing minute is counted and listed.

Minute classes per instrument (grid 09:15-15:29):
- final;
- unavailable_by_design: 15:29 with its provider candle received. A minute is final only when the next minute's I1
  arrives, and 15:30 is outside the session grid, so 15:29 always reaches the S1 deadline unfinalised;
- unavailable_feed_down: decided while the connection was not UP (no reconstruction while a safety limit is active);
- unavailable_missing: no usable provider candle by the deadline while UP: genuinely missing data;
- unavailable_restart: undecided when the engine was killed or restarted; never reconstructed;
- not_observed: no record (before the feed started, or while or after it was stopped).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nse_trader.clock import IST, now_ist                     # noqa: E402
from nse_trader.live import candles as CB                      # noqa: E402

FEED = ROOT / "runtime" / "live" / "feed"
EPS = 1e-6
BY_DESIGN = "unavailable_by_design"
NOTES = {
    BY_DESIGN: "expected: 15:29 can never be finalised from the feed (finalisation needs the next minute's I1 and "
               "15:30 is outside the session grid), so it is unavailable for every instrument whose 15:29 I1 arrived",
    "unavailable_feed_down": "decided while the connection was not UP: not a data fault of the provider",
    "unavailable_missing": "no usable provider candle by the 20 s deadline while UP: genuinely missing live data",
    "unavailable_restart": "undecided when the engine was restarted (never reconstructed): not a data fault of the provider",
    "not_observed": "no record: before the feed started, or while or after it was stopped",
}


def _rows(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []


def _q(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0}
    xs = sorted(xs)
    pick = lambda p: xs[min(len(xs) - 1, int(p * (len(xs) - 1) + 0.5))]
    return {"n": len(xs), "min": round(xs[0], 3), "p50": round(pick(0.5), 3), "p95": round(pick(0.95), 3),
            "p99": round(pick(0.99), 3), "max": round(xs[-1], 3), "mean": round(statistics.fmean(xs), 3)}


def status_problems(status: dict | None, day: date) -> list[str]:
    """Why this status.json must not be analysed as `day`'s session (empty list = usable)."""
    if not status:
        return ["runtime/live/feed/status.json is absent or unreadable"]
    out = []
    if status.get("day") != day.isoformat():
        out.append(f"status.json belongs to {status.get('day')!r}, not {day.isoformat()}")
    if status.get("outcome") not in ("completed", "interrupted"):
        out.append(f"feed run outcome {status.get('outcome')!r}: failed, still running or never finished")
    if not status.get("ever_up"):
        out.append("the feed never reached UP")
    if not status.get("frames"):
        out.append("no frames were received")
    return out


def universe(status: dict) -> dict:
    u = dict(status.get("universe") or {})
    if u.get("fetched_at") and status.get("started_at"):
        age = datetime.fromisoformat(status["started_at"]) - datetime.fromisoformat(u["fetched_at"])
        u["age_days_at_feed_start"] = round(age.total_seconds() / 86400, 2)
    return u


def health(day: date) -> dict:
    h = _rows(FEED / f"health-{day}.jsonl")
    sess = [r for r in h if "09:15" <= r["minute"][11:16] <= "15:29"]
    return {
        "minutes_logged": len(h), "session_minutes_logged": len(sess),
        "first": h[0]["minute"] if h else None, "last": h[-1]["minute"] if h else None,
        "session_minutes_not_up": [r["minute"][11:16] for r in sess if r["status"] != "UP"],
        "status_counts": dict(Counter(r["status"] for r in h)),
        "nse_eq_status_seen": sorted({r.get("nse_eq") for r in h if r.get("nse_eq")}),
        "frames_per_minute": _q([r.get("frames", 0) for r in sess]),
        "trade_ticks_per_minute": _q([r.get("trade_ticks", 0) for r in sess]),
        "never_received_max": max((r.get("never_received", 0) for r in sess), default=None),
        "feed_stale_no_message_60s": _q([r.get("no_message_60s", 0) for r in sess]),
        "inactive_no_trade_60s": _q([r.get("no_trade_60s", 0) for r in sess]),
        "no_trade_today_last": sess[-1].get("no_trade_today") if sess else None,
        "reconnects_last": h[-1]["reconnects"] if h else None,
        "decode_errors_last": h[-1]["decode_errors"] if h else None,
        "note": "no_message_60s = feed staleness (receipt time); no_trade_60s = inactivity (exchange trade time)",
    }


def classify(r: dict, last_minute: str) -> str:
    if r["kind"] != CB.UNAVAILABLE:
        return r["kind"]
    if r["minute"] == last_minute and r.get("detail", "").startswith("provider candle received but not final"):
        return BY_DESIGN
    if "safety limit is active" in r.get("detail", ""):
        return "unavailable_feed_down"
    if r.get("detail", "").startswith("restart:"):
        return "unavailable_restart"
    return "unavailable_missing"


def candles(day: date, keys: set[str]) -> tuple[dict, dict, dict]:
    rows = _rows(FEED / f"candles-{day}.jsonl")
    grid = [m.isoformat(timespec="milliseconds") for m in CB.grid(day)]
    by, cls = defaultdict(dict), defaultdict(dict)
    kinds, delays, late, conflict, dup_live = Counter(), [], [], [], []
    for r in rows:
        kinds[r["kind"]] += 1
        if r["kind"] in (CB.LATE, CB.CONFLICT):
            (late if r["kind"] == CB.LATE else conflict).append(
                {k: r.get(k) for k in ("key", "minute", "decided_at", "detail")})
            continue
        if r["minute"] in cls[r["key"]]:
            dup_live.append([r["key"], r["minute"]])               # a minute decided twice: counted, first kept
            continue
        cls[r["key"]][r["minute"]] = classify(r, grid[-1])
        if r["kind"] == CB.FINAL:
            by[r["key"]][r["minute"]] = r
            end = datetime.fromisoformat(r["minute"]) + timedelta(minutes=1)
            delays.append((datetime.fromisoformat(r["decided_at"]) - end).total_seconds())
    classes = Counter()
    missing_by_minute = Counter()
    for k in keys:
        for m in grid:
            c = cls[k].get(m, "not_observed")
            classes[c] += 1
            if c == "unavailable_missing":
                missing_by_minute[m[11:16]] += 1
    finals = {k: len(by[k]) for k in keys}
    out = {"rows": len(rows), "kinds": dict(kinds), "minute_classes": dict(classes), "notes": NOTES,
           "finalisation_delay_after_minute_end_s": _q(delays),
           "source": dict(Counter(r["source"] for v in by.values() for r in v.values())),
           "validation": dict(Counter(r["validation"] for v in by.values() for r in v.values())),
           "instruments_all_but_1529_final": sum(1 for k in keys if finals[k] >= len(grid) - 1),
           "instruments_with_no_final": sorted(k for k in keys if finals[k] == 0),
           "final_per_instrument": _q(list(finals.values())),
           "genuinely_missing_by_minute": dict(sorted(missing_by_minute.items())),
           "live_minutes_decided_twice": dup_live[:50], "live_minutes_decided_twice_count": len(dup_live),
           "late": late[:200], "late_count": len(late), "conflicts_revised_after_final": conflict}
    return out, by, cls


def _rest_fetch():
    from nse_trader.brokers.upstox.client import UpstoxClient, path_key
    client = UpstoxClient.from_env()
    return lambda k: list((client.get(f"/v3/historical-candle/intraday/{path_key(k)}/minutes/1") or {})
                          .get("candles") or [])


def compare(day: date, by: dict, cls: dict, keys: list[str], outdir: Path, fetch=None) -> dict:
    """Live final candles vs the raw REST rows (fetch(key) -> [[ts, o, h, l, c, v, oi], ...]). Duplicate REST rows
    for one minute are reported: identical duplicates are compared once; conflicting ones are not compared."""
    fetch = fetch or _rest_fetch()
    raw, res, errors = {}, Counter(), {}
    examples, vol_diff = defaultdict(list), []
    for k in keys:
        try:
            rows = fetch(k)
        except Exception as e:                                  # recorded, never hidden
            errors[k] = f"{type(e).__name__}: {e}"[:200]
            continue
        raw[k] = rows
        grouped = defaultdict(list)
        for row in rows:
            start = datetime.fromisoformat(row[0]).astimezone(IST)
            if start.date() == day:
                grouped[start.isoformat(timespec="milliseconds")].append(tuple(row[1:6]))
        hist, conflicting = {}, set()
        for m, vs in grouped.items():
            if len(vs) > 1:
                same = len(set(vs)) == 1
                res["rest_duplicate_identical" if same else "rest_duplicate_conflicting"] += 1
                examples["rest_duplicates"].append([k, m[11:16], len(vs), "identical" if same else [list(v) for v in vs]])
                if not same:
                    conflicting.add(m)                          # never pick one silently
                    continue
            hist[m] = vs[0]
        live = by.get(k, {})
        for m in sorted(set(hist) | set(live)):
            if m in conflicting:
                res["not_compared_rest_conflict"] += 1
                continue
            h, l = hist.get(m), live.get(m)
            if h is None:
                res["live_only"] += 1
                examples["live_only"].append([k, m[11:16]])
                continue
            if l is None:
                why = cls.get(k, {}).get(m, "not_observed")
                res[f"rest_only_live_{why}"] += 1
                if why == "unavailable_missing":
                    examples["rest_only_live_missing"].append([k, m[11:16]])
                continue
            res["compared"] += 1
            o, hi, lo, c, v = h
            px = all(abs(float(a) - b) <= EPS for a, b in ((o, l["open"]), (hi, l["high"]), (lo, l["low"]),
                                                            (c, l["close"])))
            vol = int(v) == l["volume"]
            res["ohlc_equal" if px else "ohlc_differs"] += 1
            res["volume_equal" if vol else "volume_differs"] += 1
            if px and vol:
                res["identical"] += 1
            if not px:
                examples["ohlc_differs"].append([k, m[11:16], [o, hi, lo, c],
                                                 [l["open"], l["high"], l["low"], l["close"]]])
            if not vol:
                vol_diff.append(l["volume"] - int(v))
                examples["volume_differs"].append([k, m[11:16], int(v), l["volume"]])
    (outdir / "historical_intraday_1m_raw.json").write_text(json.dumps(raw), encoding="utf-8")
    return {"instruments_requested": len(keys), "fetch_errors": errors, "counts": dict(res),
            "volume_difference_live_minus_rest": _q([float(x) for x in vol_diff]),
            "examples": {k: v[:50] for k, v in examples.items()}}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", required=True)
    ap.add_argument("--fetch", action="store_true")
    a = ap.parse_args(argv)
    day = date.fromisoformat(a.day)
    try:
        status = json.loads((FEED / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = None
    problems = status_problems(status, day)
    if problems:
        print(json.dumps({"ok": False, "day": str(day), "refused": problems}, indent=1))
        return 2
    keys = sorted(r["key"] for r in status.get("rows", []))
    outdir = FEED / f"validation-{day}"
    outdir.mkdir(parents=True, exist_ok=True)
    cand, by, cls = candles(day, set(keys))
    report = {"day": str(day), "generated_at": now_ist().isoformat(timespec="seconds"), "label": "LIVE (real session)",
              "status_at_end": {k: status.get(k) for k in ("status", "outcome", "started_at", "updated_at",
                                                           "subscribed", "with_data", "frames", "decode_errors",
                                                           "reconnects", "history", "unknown_keys", "candles")},
              "universe": universe(status), "health": health(day), "candles": cand}
    if a.fetch:
        report["historical_comparison"] = compare(day, by, cls, keys, outdir)
    (outdir / "report.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "candles"} | {"candles": {
        k: v for k, v in cand.items() if k not in ("late", "genuinely_missing_by_minute")}}, indent=1,
        default=str)[:20000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
