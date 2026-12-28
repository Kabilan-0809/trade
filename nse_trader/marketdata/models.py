"""Normalised market-data records. Every datetime is timezone-aware IST."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


@dataclass(frozen=True)
class Candle:
    start: datetime          # candle start time, IST
    open: float
    high: float
    low: float
    close: float
    volume: int
    oi: float
    interval_minutes: int
    complete: bool           # False while the candle is still forming

    @property
    def end(self) -> datetime:
        return self.start + timedelta(minutes=self.interval_minutes)

    def is_sane(self) -> bool:
        return (
            self.low <= min(self.open, self.close)
            and self.high >= max(self.open, self.close)
            and self.low > 0
            and self.volume >= 0
        )

    def to_dict(self) -> dict:
        return {
            "start": _iso(self.start), "open": self.open, "high": self.high,
            "low": self.low, "close": self.close, "volume": self.volume,
            "oi": self.oi, "complete": self.complete,
        }


@dataclass(frozen=True)
class DailyBar:
    """One trading day as the provider reports it. Whether `close` equals NSE's
    official closing price (a weighted average of the last 30 minutes) depends on
    the provider and is recorded as an assumption, not guaranteed."""
    day: date
    open: float
    high: float
    low: float
    close: float
    volume: int
    oi: float
    complete: bool           # False for the current (unfinished) day

    def is_sane(self) -> bool:
        return (
            self.low <= min(self.open, self.close)
            and self.high >= max(self.open, self.close)
            and self.low > 0
            and self.volume >= 0
        )

    def to_dict(self) -> dict:
        return {"date": self.day.isoformat(), "open": self.open, "high": self.high,
                "low": self.low, "close": self.close, "volume": self.volume,
                "oi": self.oi, "complete": self.complete}


@dataclass(frozen=True)
class Quote:
    instrument_key: str
    symbol: str | None
    last_price: float
    last_trade_time: datetime | None   # IST
    volume: int | None
    ohlc: dict                          # as reported by the provider (today's session)
    net_change: float | None
    lower_circuit: float | None
    upper_circuit: float | None
    received_at: datetime              # IST, when we received it

    def to_dict(self) -> dict:
        return {
            "instrument_key": self.instrument_key, "symbol": self.symbol,
            "last_price": self.last_price,
            "last_trade_time": _iso(self.last_trade_time),
            "volume": self.volume, "ohlc": self.ohlc, "net_change": self.net_change,
            "lower_circuit": self.lower_circuit, "upper_circuit": self.upper_circuit,
            "received_at": _iso(self.received_at),
        }


@dataclass
class Health:
    provider: str
    healthy: bool = True
    checks: list[dict] = field(default_factory=list)
    token_expires_at: datetime | None = None    # exact time, when known
    token_type: str | None = None
    token_expiry: str | None = None             # ISO time, date, or "UNKNOWN"

    def add(self, name: str, ok: bool, detail: str) -> None:
        self.checks.append({"check": name, "ok": ok, "detail": detail})
        self.healthy = self.healthy and ok

    def to_dict(self) -> dict:
        return {
            "provider": self.provider, "healthy": self.healthy,
            "checks": self.checks, "token_expires_at": _iso(self.token_expires_at),
            "token_type": self.token_type, "token_expiry": self.token_expiry,
        }


@dataclass(frozen=True)
class DepthLevel:
    """One order-book level from a live feed (price, quantity); prices in INR."""
    bid_price: float | None
    bid_qty: int | None
    ask_price: float | None
    ask_qty: int | None


@dataclass(frozen=True)
class FeedTick:
    """One normalised live-feed update for one instrument (broker-neutral; built by brokers/<broker>/feed.py).
    mode: "ltpc" (ltp, ltt, ltq, cp only) or "full" (adds vtt, depth and the provider's 1-minute candle).
    t_recv is the local receipt time (IST, offset-corrected by the caller); t_exch fields come from the message.
    i1: the provider's own 1-minute candle for the minute it names (complete=False: it may still change)."""
    key: str
    mode: str
    t_recv: datetime
    ltp: float | None = None
    ltt: datetime | None = None        # last trade time (exchange)
    ltq: int | None = None             # last trade quantity
    cp: float | None = None            # previous close as sent by the feed
    vtt: int | None = None             # cumulative traded volume today (full mode)
    i1: Candle | None = None
    depth: tuple = ()                  # tuple[DepthLevel, ...], best level first (full mode)
    msg_ts: datetime | None = None     # message timestamp (which field dates depth is open question Q14)
