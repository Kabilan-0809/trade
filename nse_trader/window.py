"""The fixed lookback window, identical for live, replay and backtests.

Window(now) = the `lookback_sessions` regular sessions before today, as listed
by the trading calendar (never inferred from which data exists), read from a
HistoryCache, plus today's completed bars from the provider. Live uses the
real cache + the Upstox provider; replay uses the dataset's cache + the
ReplayProvider. Indicators are computed from this window only.

The window is "complete" only if every expected session is cached with status
complete and the calendar is usable for all of them. Anything else is
reported, never filled.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from . import indicators
from .clock import CALENDAR_UNVERIFIED, TRADING_DAY, Calendar
from .config import ConfigError
from .marketdata import daily
from .marketdata.history import COMPLETE, HistoryCache, group_by_date
from .marketdata.provider import MarketDataProvider, ProviderError

BARS_PER_SESSION_MINUTES = 375


def check_lookback(cfg: dict) -> None:
    """The window must hold enough bars for every indicator to settle."""
    ind, hist = cfg["indicators"], cfg["history"]
    per_session = BARS_PER_SESSION_MINUTES // ind["interval_minutes"]
    tol = ind["seed_weight_tolerance"]
    need = max(ind["ema_slow"] + indicators.settle_bars(2 / (ind["ema_slow"] + 1), tol)
               + ind["ema_slope_bars"],
               ind["ema_fast"] + indicators.settle_bars(2 / (ind["ema_fast"] + 1), tol),
               ind["atr_period"] + 1 + indicators.settle_bars(1 / ind["atr_period"], tol))
    if hist["lookback_sessions"] * per_session < need:
        raise ConfigError(f"history.lookback_sessions={hist['lookback_sessions']} gives "
                          f"{hist['lookback_sessions'] * per_session} bars; indicators need {need}")
    if hist["lookback_sessions"] < ind["rvol_lookback_sessions"]:
        raise ConfigError("history.lookback_sessions must be >= indicators.rvol_lookback_sessions")


def expected_sessions(today: date, cal: Calendar, n: int) -> tuple[list[date], list[str]]:
    days, warnings = cal.regular_sessions_before(today, n)
    return list(reversed(days)), warnings


def build(cache: HistoryCache, provider: MarketDataProvider, key: str, now: datetime,
          cal: Calendar, cfg: dict) -> dict:
    interval = cfg["indicators"]["interval_minutes"]
    n = cfg["history"]["lookback_sessions"]
    today = now.date()
    sessions, warnings = expected_sessions(today, cal, n)
    bars, report = [], []
    for d in sessions:
        b, rec = cache.bars(key, interval, d)
        report.append({"date": d.isoformat(), "status": rec["status"] if rec else "not_cached",
                       "bars": len(b), "calendar": cal.day_status(d),
                       "source": rec["source"] if rec else None})
        bars.extend(b)
    day_status = cal.day_status(today)
    today_bars = []
    if day_status in (TRADING_DAY, CALENDAR_UNVERIFIED):
        step = timedelta(minutes=interval)
        today_bars = [b for b in provider.intraday_candles(key, interval, now)
                      if b.complete and b.start + step <= now]
    complete = (len(sessions) == n and all(r["status"] == COMPLETE for r in report)
                and all(r["calendar"] == TRADING_DAY for r in report))
    problems = [f"{r['date']}: {r['status']}" for r in report if r["status"] != COMPLETE]
    if len(sessions) < n:
        problems.append(f"calendar gave {len(sessions)} of {n} sessions")
    return {
        "bars": bars + today_bars,
        "interval_minutes": interval,
        "status": "complete" if complete else "incomplete",
        "problems": problems,
        "warnings": warnings,
        "sessions": report,
        "today": {"date": today.isoformat(), "day_status": day_status, "bars": len(today_bars)},
    }


def daily_window(cache: HistoryCache, key: str, now: datetime, cal: Calendar, cfg: dict) -> dict:
    """Last `daily_lookback_sessions` daily bars from the cache + previous close."""
    n = cfg["history"]["daily_lookback_sessions"]
    sessions, warnings = expected_sessions(now.date(), cal, n)
    bars, missing = [], []
    for d in sessions:
        b, rec = cache.bars(key, None, d)
        if rec is None or rec["status"] != COMPLETE:
            missing.append(d.isoformat())
        bars.extend(x for x in b if rec and rec["status"] == COMPLETE)
    return {"bars": bars, "missing": missing, "warnings": warnings,
            "expected": [d.isoformat() for d in sessions],
            "previous_close": daily.previous_close(bars, now.date(), cal)}


def prepare(provider: MarketDataProvider, cache: HistoryCache, keys: list[str], now: datetime,
            cal: Calendar, cfg: dict, include_daily: bool = True) -> dict:
    """Fetch past sessions for the fixed window into the cache. Instruments whose
    expected sessions are all complete are skipped (no request). Per-instrument
    errors are reported and do not stop the run."""
    check_lookback(cfg)
    from .marketdata import provenance as P
    decl, decl_from = P.live_declarations(provider.name, cfg)
    prov = P.ensure_real(cache, provider.name, decl, decl_from, now)   # raises ProvenanceError
    interval = cfg["indicators"]["interval_minutes"]
    sessions, warnings = expected_sessions(now.date(), cal, cfg["history"]["lookback_sessions"])
    dsessions, dw = expected_sessions(now.date(), cal, cfg["history"]["daily_lookback_sessions"])
    warnings = sorted(set(warnings + dw))
    results = {}
    if not sessions:
        return {"results": {}, "warnings": warnings + ["no expected sessions"], "provenance": prov}
    for key in keys:
        res = {"intraday": None, "daily": None, "errors": [], "warnings": []}
        try:
            for iv, exp in ((interval, sessions), (None, dsessions if include_daily else [])):
                if not exp:
                    continue
                doc, qw = cache.load_or_quarantine(key, iv, now)
                res["warnings"] += qw
                have = (doc or {}).get("sessions", {})
                if all(have.get(d.isoformat(), {}).get("status") == COMPLETE for d in exp):
                    res["intraday" if iv else "daily"] = "already_complete"
                    continue
                if iv is None:
                    fetched = provider.daily_candles(key, exp[0], exp[-1], now)
                    fetched = [b for b in fetched if b.complete]
                else:
                    fetched = provider.historical_candles(key, iv, exp[0], exp[-1], now)
                rep = cache.merge(key, iv, group_by_date(fetched), provider.name, now, cal, exp)
                res["intraday" if iv else "daily"] = {a: rep.count(a) for a in set(rep.actions.values())}
        except ProviderError as e:
            res["errors"].append(str(e))
        results[key] = res
    return {"results": results, "warnings": warnings, "provenance": prov,
            "sessions": [d.isoformat() for d in sessions],
            "daily_sessions": [d.isoformat() for d in dsessions]}

