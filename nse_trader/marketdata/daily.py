"""Previous close from daily bars, and a cross-check against the quote.

Two different numbers exist and are NOT assumed to be interchangeable:
- daily_close: the `close` of the provider's daily bar for the previous regular
  session. Whether it equals NSE's official closing price is unverified.
- quote_previous_close: derived from a live quote as last_price - net_change
  (Upstox's net_change is documented as change from the previous close).
`reconcile` compares them and reports a mismatch instead of picking one silently.
"""

from __future__ import annotations

from datetime import date

from ..clock import TRADING_DAY, Calendar
from .models import DailyBar, Quote

OK, MISSING, NOT_PREVIOUS_SESSION, INVALID = "ok", "missing", "not_previous_session", "invalid"
CALENDAR_UNVERIFIED = "calendar_unverified"


def previous_close(bars: list[DailyBar], today: date, cal: Calendar) -> dict:
    """Close of the daily bar for the regular session immediately before `today`.

    Uses only complete bars dated before today (no lookahead). The expected date
    comes from the calendar, never from which bars happen to exist."""
    expected, warnings = cal.regular_sessions_before(today, 1)
    expected_day = expected[0] if expected else None
    past = [b for b in bars if b.complete and b.day < today]
    if not past:
        return {"status": MISSING, "value": None, "date": None, "expected_date": _iso(expected_day),
                "detail": "no complete daily bar before today"}
    last = past[-1]
    result = {"value": None, "date": last.day.isoformat(), "expected_date": _iso(expected_day)}
    if not last.is_sane():
        return dict(result, status=INVALID, detail=f"daily bar {last.day} has invalid OHLC/volume")
    if expected_day is None or last.day != expected_day:
        return dict(result, status=NOT_PREVIOUS_SESSION,
                    detail=f"latest daily bar is {last.day}, previous session is {_iso(expected_day)}")
    status = OK if cal.day_status(expected_day) == TRADING_DAY else CALENDAR_UNVERIFIED
    return dict(result, status=status, value=last.close,
                detail="; ".join(warnings) if warnings else "")


def quote_previous_close(q: Quote) -> float | None:
    if q.net_change is None:
        return None
    return q.last_price - q.net_change


def reconcile(daily_prev: dict, q: Quote | None, tolerance_pct: float = 0.05) -> dict:
    """Compare the daily-bar previous close with the quote-derived one."""
    qp = quote_previous_close(q) if q else None
    dv = daily_prev.get("value")
    if dv is None or qp is None:
        return {"status": "not_comparable", "daily_close": dv, "quote_previous_close": qp}
    diff_pct = abs(dv - qp) / dv * 100.0
    return {"status": "match" if diff_pct <= tolerance_pct else "mismatch",
            "daily_close": dv, "quote_previous_close": qp, "diff_pct": diff_pct,
            "tolerance_pct": tolerance_pct}


def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None
