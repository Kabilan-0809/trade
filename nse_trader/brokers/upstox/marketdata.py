"""Upstox implementation of MarketDataProvider (REST, read-only).

Endpoints (official docs, read 2026-12-02):
  GET /v2/user/profile                                   token check
  GET /v2/market/status/{exchange}                       exchange status
  GET /v2/market-quote/quotes?instrument_key=a,b         full quote, max 500 keys
  GET /v3/historical-candle/intraday/{key}/minutes/{n}   today's candles
  GET /v3/historical-candle/{key}/minutes/{n}/{to}/{from}
      minute data from Jan 2022; <=15-minute intervals: 1 month per request,
      >15 minutes: 1 quarter per request.
  GET /v3/historical-candle/{key}/days/1/{to}/{from}
      daily bars from Jan 2000, up to 1 decade per request (docs). Row format as
      for minutes: [timestamp, open, high, low, close, volume, oi]; the
      timestamp is expected to be midnight IST of the trading day.
      NOT verified live (needs a token): row timestamp form, whether today's
      unfinished bar is included, and whether `close` is NSE's official close.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from ...clock import IST
from ...marketdata.models import Candle, DailyBar, Health, Quote
from ...marketdata.provider import MarketDataProvider, ProviderError
from .client import STATIC_IP_REQUIRED, UpstoxClient, path_key

MAX_QUOTE_KEYS = 500
MINUTE_DATA_FLOOR = date(2022, 1, 1)
DAILY_DATA_FLOOR = date(2000, 1, 1)
DAILY_WINDOW_DAYS = 3650
TOKEN_EXPIRY = time(3, 30)


def token_expiry(now: datetime) -> datetime:
    """A token valid now expires at the next 03:30 IST (documented rule)."""
    now = now.astimezone(IST)
    t = datetime.combine(now.date(), TOKEN_EXPIRY, IST)
    return t if now < t else t + timedelta(days=1)


def _epoch_ms(value) -> datetime | None:
    if value in (None, "", 0, "0"):
        return None
    try:
        return datetime.fromtimestamp(int(value) / 1000, IST)
    except (TypeError, ValueError, OverflowError):
        return None


def _num(value):
    return None if value is None else float(value)


def parse_candles(raw: list, interval_minutes: int, now: datetime) -> list[Candle]:
    """[ts, o, h, l, c, volume, oi] rows -> Candles, oldest first, deduplicated."""
    by_start: dict[datetime, Candle] = {}
    for row in raw or []:
        start = datetime.fromisoformat(row[0]).astimezone(IST)
        c = Candle(
            start=start, open=float(row[1]), high=float(row[2]), low=float(row[3]),
            close=float(row[4]), volume=int(row[5]),
            oi=float(row[6]) if len(row) > 6 and row[6] is not None else 0.0,
            interval_minutes=interval_minutes,
            complete=start + timedelta(minutes=interval_minutes) <= now,
        )
        by_start[start] = c
    return [by_start[k] for k in sorted(by_start)]


def parse_daily(raw: list, now: datetime) -> list[DailyBar]:
    """[ts, o, h, l, c, volume, oi] rows -> DailyBars, oldest first, de-duplicated.
    Fails closed if a timestamp is not midnight IST (an unverified assumption)."""
    by_day: dict[date, DailyBar] = {}
    today = now.astimezone(IST).date()
    for row in raw or []:
        ts = datetime.fromisoformat(row[0]).astimezone(IST)
        if ts.time() != time(0, 0):
            raise ProviderError(f"Upstox daily candle timestamp {row[0]!r} is not midnight IST; "
                                "daily format differs from the documented assumption")
        d = ts.date()
        by_day[d] = DailyBar(
            day=d, open=float(row[1]), high=float(row[2]), low=float(row[3]),
            close=float(row[4]), volume=int(row[5]),
            oi=float(row[6]) if len(row) > 6 and row[6] is not None else 0.0,
            complete=d < today,
        )
    return [by_day[k] for k in sorted(by_day)]


def history_windows(from_date: date, to_date: date, interval_minutes: int) -> list[tuple[date, date]]:
    """Split a date range into request-sized windows (oldest first)."""
    span = 28 if interval_minutes <= 15 else 89   # conservative "1 month" / "1 quarter"
    windows, start = [], from_date
    while start <= to_date:
        end = min(to_date, start + timedelta(days=span - 1))
        windows.append((start, end))
        start = end + timedelta(days=1)
    return windows


class UpstoxMarketData(MarketDataProvider):
    name = "upstox"

    def __init__(self, client: UpstoxClient):
        self.client = client

    def health(self, now: datetime) -> Health:
        """Token and exchange status via the market-status endpoint (a market-data
        API); account status via the profile endpoint, which an account with a
        static-IP restriction only answers from that IP (UDAPI1221): that case is
        reported as skipped, because market data does not depend on it."""
        h = Health(self.name, token_expires_at=token_expiry(now))
        try:
            st = self.client.get("/v2/market/status/NSE") or {}
        except ProviderError as e:
            h.add("token", False, str(e))
            return h
        h.add("token", True, "token accepted by the market-data API")
        h.add("exchange_status", True, f"NSE {st.get('status')}")
        try:
            profile = self.client.get("/v2/user/profile") or {}
            active = bool(profile.get("is_active"))
            h.add("account", active, "account active" if active else "account reports is_active=false")
        except ProviderError as e:
            if getattr(e, "code", None) == STATIC_IP_REQUIRED:
                h.add("account", True, "skipped: the profile API is restricted to the account's static IP "
                                       "(UDAPI1221); market data is not affected")
            else:
                h.add("account", False, str(e))
        return h

    def quotes(self, instrument_keys: list[str], now: datetime) -> dict[str, Quote]:
        out: dict[str, Quote] = {}
        for i in range(0, len(instrument_keys), MAX_QUOTE_KEYS):
            chunk = instrument_keys[i:i + MAX_QUOTE_KEYS]
            data = self.client.get("/v2/market-quote/quotes",
                                   {"instrument_key": ",".join(chunk)}) or {}
            for item in data.values():
                key = item.get("instrument_token")
                if not key or item.get("last_price") is None:
                    continue
                out[key] = Quote(
                    instrument_key=key, symbol=item.get("symbol"),
                    last_price=float(item["last_price"]),
                    last_trade_time=_epoch_ms(item.get("last_trade_time")),
                    volume=item.get("volume"), ohlc=item.get("ohlc") or {},
                    net_change=_num(item.get("net_change")),
                    lower_circuit=_num(item.get("lower_circuit_limit")),
                    upper_circuit=_num(item.get("upper_circuit_limit")),
                    received_at=now,
                )
        return out

    def intraday_candles(self, instrument_key: str, interval_minutes: int,
                         now: datetime) -> list[Candle]:
        _check_interval(interval_minutes)
        data = self.client.get(
            f"/v3/historical-candle/intraday/{path_key(instrument_key)}/minutes/{interval_minutes}"
        ) or {}
        return parse_candles(data.get("candles"), interval_minutes, now)

    def candle_rows(self, instrument_key: str, unit: str, interval: int,
                    to_date: date, from_date: date) -> list:
        """Exactly one V3 historical-candle request; the raw rows as Upstox returned
        them (not parsed, sorted or de-duplicated). Used by the parsers below and by
        the data-qualification pilot, which must see duplicates and offsets."""
        if unit not in ("minutes", "days"):
            raise ProviderError("unit must be minutes or days")
        if unit == "minutes":
            _check_interval(interval)
        elif interval != 1:
            raise ProviderError("days interval must be 1")
        if from_date > to_date:
            raise ProviderError("from_date is after to_date")
        data = self.client.get(
            f"/v3/historical-candle/{path_key(instrument_key)}/{unit}/{interval}/"
            f"{to_date.isoformat()}/{from_date.isoformat()}"
        ) or {}
        return list(data.get("candles") or [])

    def historical_candles(self, instrument_key: str, interval_minutes: int,
                           from_date: date, to_date: date, now: datetime) -> list[Candle]:
        _check_interval(interval_minutes)
        if from_date > to_date:
            raise ProviderError("from_date is after to_date")
        if from_date < MINUTE_DATA_FLOOR:
            raise ProviderError("Upstox minute candles start in January 2022")
        rows: list = []
        for start, end in history_windows(from_date, to_date, interval_minutes):
            rows.extend(self.candle_rows(instrument_key, "minutes", interval_minutes, end, start))
        return parse_candles(rows, interval_minutes, now)

    def daily_candles(self, instrument_key: str, from_date: date, to_date: date,
                      now: datetime) -> list[DailyBar]:
        if from_date > to_date:
            raise ProviderError("from_date is after to_date")
        if from_date < DAILY_DATA_FLOOR:
            raise ProviderError("Upstox daily candles start in January 2000")
        rows: list = []
        for start, end in daily_windows(from_date, to_date):
            rows.extend(self.candle_rows(instrument_key, "days", 1, end, start))
        return parse_daily(rows, now)


def daily_windows(from_date: date, to_date: date) -> list[tuple[date, date]]:
    """Request-sized windows for daily bars (<= DAILY_WINDOW_DAYS each, oldest first)."""
    out, start = [], from_date
    while start <= to_date:
        end = min(to_date, start + timedelta(days=DAILY_WINDOW_DAYS - 1))
        out.append((start, end))
        start = end + timedelta(days=1)
    return out


def _check_interval(n: int) -> None:
    if not 1 <= n <= 300:
        raise ProviderError("interval must be 1-300 minutes")

