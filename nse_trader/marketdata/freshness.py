"""Stale-data and gap detection. Pure functions over normalised models.

Rule: during the open session, data that is older than allowed is reported
"stale"; callers that make trading decisions must treat stale as no data.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from ..clock import CLOSE, IST, OPEN
from .models import Candle, Quote


def quote_freshness(quote: Quote, now: datetime, phase: str, max_age_seconds: int) -> dict:
    if quote.last_trade_time is None:
        return {"status": "no_timestamp", "age_seconds": None}
    age = int((now - quote.last_trade_time).total_seconds())
    if phase != "open":
        return {"status": "market_not_open", "age_seconds": age}
    status = "fresh" if age <= max_age_seconds else "stale"
    return {"status": status, "age_seconds": age}


def expected_starts(day_now: datetime, interval_minutes: int) -> list[datetime]:
    """Start times of every candle that should be complete by `day_now` today."""
    now = day_now.astimezone(IST)
    open_dt = datetime.combine(now.date(), OPEN, IST)
    close_dt = datetime.combine(now.date(), CLOSE, IST)
    step = timedelta(minutes=interval_minutes)
    starts, t = [], open_dt
    while t + step <= min(now, close_dt):
        starts.append(t)
        t += step
    return starts


def candle_freshness(candles: list[Candle], interval_minutes: int, now: datetime,
                     phase: str, grace_seconds: int) -> dict:
    """Compare today's complete candles with what the clock says should exist."""
    complete = [c for c in candles if c.complete and c.start.date() == now.date()]
    expected = expected_starts(now, interval_minutes)
    have = {c.start for c in complete}
    missing = [t for t in expected if t not in have]
    insane = [c.start for c in complete if not c.is_sane()]
    last = complete[-1].start if complete else None
    result = {
        "expected_complete": len(expected),
        "have_complete": len(complete),
        "missing_starts": [t.strftime("%H:%M") for t in missing],
        "insane_starts": [t.strftime("%H:%M") for t in insane],
        "last_complete_start": last.strftime("%H:%M") if last else None,
    }
    if phase != "open":
        result["status"] = "market_not_open"
        return result
    if not expected:
        result["status"] = "fresh"   # first candle not closed yet
        return result
    newest_expected = expected[-1]
    overdue = (now - (newest_expected + timedelta(minutes=interval_minutes))).total_seconds()
    if (last is None or last < newest_expected) and overdue > grace_seconds:
        result["status"] = "stale"
    else:
        result["status"] = "fresh"
    return result
