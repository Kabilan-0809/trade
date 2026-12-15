"""Deterministic SYNTHETIC 5-minute and 1-minute bars for strategy tests (not market data)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from nse_trader.clock import IST
from nse_trader.marketdata.models import Candle

PRIOR_DAYS = [date(2026, 11, d) for d in (16, 17, 18, 19, 20, 23, 24, 25, 26, 27)]
TODAY = date(2026, 11, 30)


def at(d: date, hh: int, mm: int) -> datetime:
    return datetime.combine(d, time(hh, mm), IST)


def bar(start: datetime, o: float, h: float, l: float, c: float, v: int, minutes: int = 5) -> Candle:
    return Candle(start, o, h, l, c, v, 0.0, minutes, True)


def flat_session(d: date, base: float, vol: int = 1000) -> list[Candle]:
    """75 bars oscillating +/-0.2 around `base`, constant volume."""
    out, t = [], at(d, 9, 15)
    for i in range(75):
        c = base + (0.2 if i % 2 else -0.2)
        o = base - (0.2 if i % 2 else -0.2)
        out.append(bar(t, o, max(o, c) + 0.1, min(o, c) - 0.1, c, vol))
        t += timedelta(minutes=5)
    return out


def history(base: float = 100.0, vol: int = 1000) -> list[Candle]:
    out = []
    for d in PRIOR_DAYS:
        out += flat_session(d, base, vol)
    return out


def today_from_closes(closes: list[float], vol: int = 2000, spread: float = 0.1,
                      first_open: float | None = None) -> list[Candle]:
    out, t = [], at(TODAY, 9, 15)
    prev = first_open if first_open is not None else closes[0]
    for c in closes:
        o = prev
        out.append(bar(t, o, max(o, c) + spread, min(o, c) - spread, c, vol))
        prev = c
        t += timedelta(minutes=5)
    return out


def prev_session_1m(d: date, close_range: tuple[float, float]) -> list[Candle]:
    """1-minute bars 15:00-15:29 of day d spanning close_range."""
    lo, hi = close_range
    out, t = [], at(d, 15, 0)
    for i in range(30):
        p = lo + (hi - lo) * (i % 2)
        out.append(bar(t, p, max(lo, p), min(hi, p), p, 500, minutes=1))
        t += timedelta(minutes=1)
    return out
