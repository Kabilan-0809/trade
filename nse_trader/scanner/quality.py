"""Per-stock data quality. Pure, deterministic, identical for live and replay.

Today's expected grid intervals (09:15 up to the last interval that must be
complete at `now`) are each classified, using evidence only:

  traded               bar present, volume > 0, valid OHLC
  no_trade             bar present with volume 0 and O=H=L=C (the provider says
                       nothing traded), or bar absent and the source is KNOWN to
                       omit bars without trades
  invalid_ohlc         bar present but invalid OHLC/volume, off-grid, or volume 0
                       while the price moved
  missing_provider_data bar absent, and either the quote's last trade lies inside
                       that interval, or the source is KNOWN to emit zero-volume
                       bars (so an absent bar cannot be a no-trade interval)
  unknown              bar absent without evidence either way
Forming/future bars are "incomplete": excluded and counted, never used.
Nothing is forward-filled or manufactured.

data_quality_status (first failing check wins):
  invalid_ohlc > no_data > missing_provider_data > stale_quote > unknown_intervals
  > insufficient_history > calendar_unverified > ok
It says nothing about whether a stock may be traded (see eligibility.py).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from ..clock import CALENDAR_UNVERIFIED, TRADING_DAY
from ..indicators import expected_today_end, grid_starts
from ..marketdata.freshness import quote_freshness
from ..marketdata.models import Candle, Quote

TRADED, NO_TRADE, INVALID, MISSING, UNKNOWN = (
    "traded", "no_trade", "invalid_ohlc", "missing_provider_data", "unknown")
INTERVAL_KINDS = (TRADED, NO_TRADE, INVALID, MISSING, UNKNOWN)

OK = "ok"
STATUS_PRIORITY = ("invalid_ohlc", "no_data", "missing_provider_data", "stale_quote",
                   "unknown_intervals", "insufficient_history", "calendar_unverified")
PASS, FAIL, INFO = "pass", "fail", "info"

DEFAULTS = {"quote_max_age_seconds": 60, "max_missing_intervals": 0,
            "max_unknown_intervals": 0, "provider_emits_zero_volume_bars": None}


def classify_intervals(today_bars: list[Candle], now: datetime, interval: int,
                       quote: Quote | None, emits_zero_volume_bars: bool | None) -> dict:
    """Classify every expected interval of today. Returns counts and details."""
    step = timedelta(minutes=interval)
    today = now.date()
    expected = grid_starts(today, interval, expected_today_end(now, interval))
    grid = set(expected)
    completed: dict[datetime, Candle] = {}
    incomplete, off_grid = [], []
    for b in today_bars:
        if b.start.date() != today:
            continue
        if not (b.complete and b.start + step <= now):
            incomplete.append(b.start.strftime("%H:%M"))
        elif b.start not in grid or b.interval_minutes != interval or b.start in completed:
            off_grid.append(b.start.strftime("%H:%M"))
        else:
            completed[b.start] = b
    ltt = quote.last_trade_time if quote else None
    details: dict[str, list[str]] = {k: [] for k in INTERVAL_KINDS}
    evidence: dict[str, str] = {}
    for t in expected:
        label = t.strftime("%H:%M")
        b = completed.get(t)
        if b is not None:
            if not b.is_sane():
                kind = INVALID
            elif b.volume == 0:
                kind = NO_TRADE if b.open == b.high == b.low == b.close else INVALID
                if kind == INVALID:
                    evidence[label] = "volume 0 but price range is not flat"
            else:
                kind = TRADED
        elif ltt is not None and t <= ltt < t + step:
            kind = MISSING
            evidence[label] = f"quote last trade {ltt:%H:%M:%S} is inside this interval"
        elif emits_zero_volume_bars is True:
            kind = MISSING
            evidence[label] = "source emits zero-volume bars, so an absent bar is missing data"
        elif emits_zero_volume_bars is False:
            kind = NO_TRADE
            evidence[label] = "source omits bars without trades"
        else:
            kind = UNKNOWN
        details[kind].append(label)
    details[INVALID] += [f"{x} (off-grid/duplicate)" for x in off_grid]
    counts = {k: len(v) for k, v in details.items()}
    counts["expected"] = len(expected)
    counts["incomplete_excluded"] = len(incomplete)
    return {"counts": counts, "intervals": {k: v for k, v in details.items() if v and k != TRADED},
            "incomplete_excluded": incomplete, "evidence": evidence}


def assess(window: dict, quote: Quote | None, now: datetime, phase: str, cfg: dict,
           emits_zero_volume_bars: bool | None) -> dict:
    """data_quality for one stock. `window` is window.build(...) output."""
    c = dict(DEFAULTS, **(cfg or {}))
    interval = window.get("interval_minutes", 5)
    today_date = now.date()
    today_bars = [b for b in window["bars"] if b.start.date() == today_date]
    checks: list[dict] = []
    failures: list[str] = []

    def check(name, ok, detail, status_on_fail=None, info=False, **values):
        state = INFO if info else (PASS if ok else FAIL)
        checks.append({"check": name, "status": state, "detail": detail, **values})
        if state == FAIL and status_on_fail:
            failures.append(status_on_fail)

    day_status = window["today"]["day_status"]
    if day_status == CALENDAR_UNVERIFIED:
        check("calendar", False, "today's calendar status is unverified", "calendar_unverified")
    elif day_status != TRADING_DAY:
        check("calendar", True, f"today is a {day_status}: no session expected", info=True)
    else:
        check("calendar", True, "regular trading day")

    past_invalid = [s["date"] for s in window["sessions"] if s["status"] == "invalid"]
    check("history_ohlc", not past_invalid,
          f"invalid past session(s): {', '.join(past_invalid)}" if past_invalid else "past sessions valid",
          "invalid_ohlc")
    check("history_window", window["status"] == "complete",
          "; ".join(window["problems"]) or "all lookback sessions complete", "insufficient_history")

    iv = classify_intervals(today_bars, now, interval, quote, emits_zero_volume_bars)
    n = iv["counts"]
    check("today_ohlc", n[INVALID] == 0,
          f"{n[INVALID]} invalid interval(s): {', '.join(iv['intervals'].get(INVALID, []))}"
          if n[INVALID] else "no invalid bars", "invalid_ohlc", count=n[INVALID])
    if n["expected"] and n[TRADED] + n[NO_TRADE] + n[INVALID] == 0 and quote is None:
        check("today_data", False, f"none of {n['expected']} expected interval(s) has data "
                                   "and there is no quote", "no_data")
    check("missing_provider_data", n[MISSING] <= c["max_missing_intervals"],
          f"{n[MISSING]} interval(s) missing (max {c['max_missing_intervals']}): "
          f"{', '.join(iv['intervals'].get(MISSING, []))}" if n[MISSING] else "none",
          "missing_provider_data", count=n[MISSING])
    check("unknown_intervals", n[UNKNOWN] <= c["max_unknown_intervals"],
          f"{n[UNKNOWN]} absent interval(s) without evidence of no trading or of missing data "
          f"(max {c['max_unknown_intervals']}): {', '.join(iv['intervals'].get(UNKNOWN, []))}"
          if n[UNKNOWN] else "none", "unknown_intervals", count=n[UNKNOWN])
    check("no_trade_intervals", True, f"{n[NO_TRADE]} no-trade interval(s)", info=True, count=n[NO_TRADE])
    check("incomplete_candles", True, f"{n['incomplete_excluded']} forming/future candle(s) excluded",
          info=True, count=n["incomplete_excluded"])

    if phase == "open":
        if quote is None:
            check("quote", False, "no quote during the open session", "stale_quote")
        else:
            fr = quote_freshness(quote, now, phase, c["quote_max_age_seconds"])
            check("quote", fr["status"] == "fresh",
                  f"quote {fr['status']}, age {fr['age_seconds']} s (max {c['quote_max_age_seconds']})",
                  "stale_quote", age_seconds=fr["age_seconds"])
    else:
        check("quote", True, f"market phase {phase}: quote freshness not applicable", info=True)

    status = next((s for s in STATUS_PRIORITY if s in failures), OK)
    return {"status": status, "failed": sorted(set(failures), key=STATUS_PRIORITY.index),
            "checks": checks, "intervals": iv,
            "evidence_source": {"emits_zero_volume_bars": emits_zero_volume_bars,
                                "quote_last_trade_time": quote.last_trade_time.isoformat(timespec="seconds")
                                if quote and quote.last_trade_time else None}}
