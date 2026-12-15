"""Corporate-action safety guard. Pure and deterministic; never changes cached prices.

A stock's calculations (daily averages, previous close, % change, indicators) use a
window of past sessions. A corporate action whose ex-date falls inside that window
mixes pre- and post-event prices. This module decides, per stock and session:

  no_event    a declaration that covers the whole window lists no event in it,
              and no unexplained price jump exists                 -> VERIFIED, passes
  adjusted    every event in the window is a SUPPORTED type with a verified factor;
              the window is adjusted IN MEMORY only                -> VERIFIED, passes
  unresolved  an event of an unsupported type (demerger, rights, dividend, merger,
              ...), a supported event without a verified factor, or an
              unexplained price jump (a suspected event)           -> BLOCKED, fails
  unknown     no declaration covers the window                     -> UNKNOWN, fails

SUPPORTED types and the factor convention (as published by NSE, e.g. NSE MCP
`adjustmentFactor`): split and bonus. An adjusted price is price x factor and an
adjusted volume is volume / factor, for every bar dated before the ex-date
(1:1 bonus = 0.5, 5:1 split = 0.2). Factors are only ever taken from a declared,
verified event: none is computed, guessed or inferred from prices.

The suspected-event check compares each session's open with the previous
session's close (after any adjustment). A move beyond `max_unexplained_gap_pct`
(default 20 %, the widest NSE fixed price band) is treated as an unexplained
corporate action. Stocks with derivatives can legitimately move more; they are
blocked too (fail closed).

Sources of declarations: a synthetic dataset's manifest (by construction). No
source exists for real NSE data in the project (SYSTEM_CAPABILITIES 5.6), so
real data is `unknown`.
"""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import date

SUPPORTED = frozenset({"split", "bonus"})
NO_EVENT, ADJUSTED, UNRESOLVED, UNKNOWN = "no_event", "adjusted", "unresolved", "unknown"
STATE = {NO_EVENT: "VERIFIED", ADJUSTED: "VERIFIED", UNRESOLVED: "BLOCKED", UNKNOWN: "UNKNOWN"}
DEFAULT_MAX_GAP_PCT = 20.0


def declaration(provider, key: str) -> tuple[dict | None, str, str | None]:
    """(declaration or None, source, as_of). Only a synthetic replay manifest declares
    corporate actions today; everything else has no source."""
    meta = getattr(provider, "_meta", {}).get(key) if key else None
    manifest = getattr(provider, "manifest", None) or {}
    if meta is not None and manifest.get("kind") == "synthetic":
        decl = meta.get("corporate_actions")
        src = f"synthetic dataset manifest {manifest.get('name')} (generator v{manifest.get('generator_version')})"
        if decl is None:
            return None, src + ": no corporate-action declaration (older generator)", manifest.get("generated_as_of")
        return decl, src, manifest.get("generated_as_of")
    if getattr(provider, "name", "").startswith("replay"):
        return None, "none: no corporate-action source for real NSE data", None
    return None, "none: no corporate-action source for live data", None


def _event_problem(e: dict) -> str | None:
    t = str(e.get("type") or "").lower()
    if t not in SUPPORTED:
        return f"{t or 'untyped'} on {e.get('ex_date')}: unsupported type (not adjustable)"
    f = e.get("factor")
    if not isinstance(f, (int, float)) or isinstance(f, bool) or not math.isfinite(f) or f <= 0 or f == 1:
        return f"{t} on {e.get('ex_date')}: no usable adjustment factor"
    if e.get("verified") is not True or not e.get("source"):
        return f"{t} on {e.get('ex_date')}: factor {f} is not verified from a recorded source"
    return None


def resolve(decl: dict | None, source: str, as_of: str | None, window_dates: list[str],
            today: date) -> dict:
    """Decide from the declaration alone (price jumps are checked by `check_gaps`).
    `window_dates`: ISO dates of the past sessions the calculations use."""
    out = {"status": UNKNOWN, "source": source, "as_of": as_of, "events": [], "problems": [],
           "factors": {}, "suspected": [], "price_basis": "unadjusted"}
    first = min(window_dates) if window_dates else today.isoformat()
    if decl is None:
        out["detail"] = f"no corporate-action declaration covers {first}..{today}: {source}"
        return out
    cov = decl.get("coverage") or [None, None]
    if not (decl.get("complete") is True and cov[0] and cov[1] and cov[0] <= first and cov[1] >= today.isoformat()):
        out["detail"] = (f"declaration covers {cov[0]}..{cov[1]} (complete: {decl.get('complete')}), "
                         f"not the whole window {first}..{today}")
        return out
    events = sorted((e for e in decl.get("events") or []
                     if isinstance(e, dict) and first < str(e.get("ex_date")) <= today.isoformat()),
                    key=lambda e: str(e["ex_date"]))
    out["events"] = events
    out["problems"] = [p for p in (_event_problem(e) for e in events) if p]
    if out["problems"]:
        out.update(status=UNRESOLVED, detail="unresolved corporate action in the window: " + "; ".join(out["problems"]))
        return out
    if not events:
        out.update(status=NO_EVENT, detail=f"no corporate action between {first} and {today} ({source})")
        return out
    # factor for a bar dated d = product of the factors of events with d < ex_date
    out["factors"] = {d: math.prod(e["factor"] for e in events if d < e["ex_date"]) for d in window_dates}
    out["factors"] = {d: f for d, f in out["factors"].items() if f != 1}
    out.update(status=ADJUSTED, price_basis="adjusted in memory (cache unchanged)",
               detail="adjusted for " + ", ".join(f"{e['type']} {e['ex_date']} x{e['factor']} ({e['source']})"
                                                  for e in events))
    return out


def _adj(bar, f: float):
    return replace(bar, open=bar.open * f, high=bar.high * f, low=bar.low * f, close=bar.close * f,
                   volume=int(round(bar.volume / f)))


def adjust_daily(bars: list, res: dict) -> list:
    if res["status"] != ADJUSTED:
        return list(bars)
    return [_adj(b, res["factors"][b.day.isoformat()]) if b.day.isoformat() in res["factors"] else b for b in bars]


def adjust_candles(bars: list, res: dict) -> list:
    if res["status"] != ADJUSTED:
        return list(bars)
    return [_adj(b, res["factors"][b.start.date().isoformat()]) if b.start.date().isoformat() in res["factors"]
            else b for b in bars]


def check_gaps(res: dict, daily_bars: list, today_open: float | None, today: date,
               max_gap_pct: float = DEFAULT_MAX_GAP_PCT) -> dict:
    """Unexplained jumps between consecutive sessions (after adjustment) make the
    result `unresolved`. `daily_bars` must already be adjusted when res is `adjusted`."""
    out = dict(res, suspected=list(res["suspected"]))
    seq = sorted(daily_bars, key=lambda b: b.day)
    pairs = [(seq[i - 1].close, seq[i].open, seq[i].day.isoformat()) for i in range(1, len(seq))]
    if seq and today_open is not None:
        pairs.append((seq[-1].close, today_open, today.isoformat()))
    lim = max_gap_pct / 100.0
    for prev, opened, d in pairs:
        if prev and prev > 0 and abs(opened / prev - 1) > lim:
            msg = (f"{d}: open {opened:.2f} vs previous close {prev:.2f} "
                   f"({(opened / prev - 1) * 100:+.1f}%) exceeds {max_gap_pct:g}% "
                   "with no verified event explaining it")
            if msg not in out["suspected"]:          # checking twice never duplicates
                out["suspected"].append(msg)
    if out["suspected"] and out["status"] != UNRESOLVED:
        out.update(status=UNRESOLVED,        # price_basis stays what was actually applied
                   detail="suspected unresolved corporate action: " + "; ".join(out["suspected"]))
    return out


def control(res: dict) -> dict:
    """The eligibility check record."""
    ok = res["status"] in (NO_EVENT, ADJUSTED)
    return {"check": "corporate_actions", "status": "pass" if ok else ("unknown" if res["status"] == UNKNOWN else "fail"),
            "state": STATE[res["status"]], "detail": res.get("detail", ""), "value": res["status"],
            "threshold": None, "source": res["source"], "as_of": res["as_of"],
            "price_basis": res["price_basis"]}
