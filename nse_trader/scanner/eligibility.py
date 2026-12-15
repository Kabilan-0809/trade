"""Trading eligibility for ordinary intraday equity candidates. Pure, deterministic.

Separate from data quality: perfect data does not make a stock eligible, and
eligibility is evaluated even when data quality fails (each check that lacks
its inputs reports "unknown", which counts as not passed: fail closed).

Checks (every one recorded with value, threshold and detail):
  series                  allowed series only (EQ). BE = trade-to-trade (delivery
                          only), RR = REIT units: kept in the universe, excluded here
  instrument_key          mapped to a broker key
  min_price               last price >= min_price
  avg_daily_traded_value  mean of typical price x volume over the last N complete
                          daily sessions (all N required)
  avg_daily_volume        mean volume over the same N sessions
  current_traded_value    sum of typical price x volume of today's completed bars,
                          evaluated from `current_value_check_from` (unknown before)
  no_trade_fraction       share of today's expected intervals with no trades
  circuit                 last price not within circuit_proximity_pct of a band;
                          unknown band fails when require_circuit_data is true
These are research thresholds, not validated values.

`reference` (replay with --reference only; reference/limits.resolve output):
the session's point-in-time record supplies the series and the circuit limit
instead of the member's current series and the quote's band. An unknown
reference series is `unknown` (not passed); an unknown reference limit is
treated exactly like a missing band.

`series_check` (Stage 1.3, scanner/restrictions.series_info): without a
reference, the series comes from a verified source instead of the member
record: live = the fresh Upstox instrument file cross-checked with the
universe; synthetic replay = the dataset's own manifest; real replay without a
reference = unknown (today's series is never applied to a past session).
`extra_checks` (MIS, corporate actions) are common to both sides and appended.
Every check carries `source` and `as_of` (the evidence and its time).
"""

from __future__ import annotations

import math
from datetime import datetime, time

from ..marketdata.models import Candle, DailyBar, Quote
from .quality import NO_TRADE

ELIGIBLE, INELIGIBLE = "eligible", "ineligible"
PASS, FAIL, UNKNOWN, NOT_REQUIRED = "pass", "fail", "unknown", "not_required"

SERIES_REASONS = {
    "BE": "BE series: trade-to-trade segment, delivery only, no intraday trading",
    "RR": "RR series: REIT units, not an ordinary equity share",
}

DEFAULTS = {
    "allowed_series": ["EQ"], "min_price": 50.0, "daily_lookback_sessions": 20,
    "min_avg_daily_traded_value": 200_000_000.0, "min_avg_daily_volume": 100_000,
    "min_current_traded_value": 10_000_000.0, "current_value_check_from": "09:45",
    "max_no_trade_fraction": 0.2, "require_circuit_data": True, "circuit_proximity_pct": 0.5,
}


def _evidence(checks: list[dict], member: dict, daily: dict, quote: Quote | None, now: datetime,
              price_source: str) -> None:
    """Fill `source` / `as_of` where a check has none yet."""
    q_time = None
    if quote is not None:
        q_time = (quote.last_trade_time or quote.received_at)
        q_time = q_time.isoformat(timespec="seconds") if q_time else None
    expected = daily.get("expected") or []
    by_check = {
        "series": ("member record", None),
        "instrument_key": ("universe / dataset mapping", None),
        "min_price": (price_source if quote else "today's completed bars", q_time or now.isoformat(timespec="minutes")),
        "avg_daily_traded_value": ("daily bars (history cache)", expected[-1] if expected else None),
        "avg_daily_volume": ("daily bars (history cache)", expected[-1] if expected else None),
        "current_traded_value": ("today's completed intraday bars", now.isoformat(timespec="minutes")),
        "no_trade_fraction": ("today's intraday intervals", now.isoformat(timespec="minutes")),
        "circuit": (f"{price_source} circuit fields", q_time),
    }
    for c in checks:
        src, at = by_check.get(c["check"], (None, None))
        c.setdefault("source", src)
        c.setdefault("as_of", at)


def _tp_value(b) -> float:
    return (b.high + b.low + b.close) / 3.0 * b.volume


def assess(member: dict, today_bars: list[Candle], daily: dict, quote: Quote | None,
           intervals: dict, now: datetime, cfg: dict, reference: dict | None = None,
           series_check: dict | None = None, extra_checks: list[dict] | None = None,
           price_source: str = "quote") -> dict:
    """`member`: {symbol, series, instrument_key}; `daily`: window.daily_window() output
    with an extra "expected" list of the last N expected session dates (ISO);
    `intervals`: quality.classify_intervals() counts."""
    c = dict(DEFAULTS, **(cfg or {}))
    checks: list[dict] = []

    def add(name, state, detail, value=None, threshold=None):
        checks.append({"check": name, "status": state, "detail": detail,
                       "value": value, "threshold": threshold})

    series = (member.get("series") or "").upper()
    if reference is not None and reference["series"] is None:
        add("series", UNKNOWN, f"series unknown for {reference['session_date']}: "
            f"{reference['record_status']} ({reference['detail']})", None, c["allowed_series"])
    elif reference is not None and reference["series"].upper() not in c["allowed_series"]:
        rs = reference["series"].upper()
        add("series", FAIL, SERIES_REASONS.get(rs, f"series {rs} not allowed") +
            f" (reference {reference['dataset_id']} {reference['session_date']})", rs, c["allowed_series"])
    elif reference is not None:
        rs = reference["series"].upper()
        add("series", PASS, f"series {rs} (reference {reference['dataset_id']} "
            f"{reference['session_date']})", rs, c["allowed_series"])
    elif series_check is not None:
        checks.append(dict(series_check, threshold=c["allowed_series"]))
    elif series in c["allowed_series"]:
        add("series", PASS, f"series {series}", series, c["allowed_series"])
    else:
        add("series", FAIL, SERIES_REASONS.get(series, f"series {series or 'unknown'} not allowed"),
            series or None, c["allowed_series"])
    if reference is not None:
        checks[-1].update(source=f"reference {reference['dataset_id']}", as_of=reference["session_date"])

    add("instrument_key", PASS if member.get("instrument_key") else FAIL,
        "mapped" if member.get("instrument_key") else "no broker instrument key")

    step_ok = [b for b in today_bars if b.complete]
    price = quote.last_price if quote else (step_ok[-1].close if step_ok else None)
    if price is None:
        add("min_price", UNKNOWN, "no price available", None, c["min_price"])
    else:
        add("min_price", PASS if price >= c["min_price"] else FAIL,
            f"last price {price:.2f}", round(price, 2), c["min_price"])

    n = c["daily_lookback_sessions"]
    expected = daily.get("expected", [])[-n:]
    by_day = {b.day.isoformat(): b for b in daily.get("bars", [])}
    missing = [d for d in expected if d not in by_day]
    if len(expected) < n or missing:
        why = f"{len(expected)} of {n} sessions expected" if len(expected) < n else \
            f"missing daily bars: {', '.join(missing[:5])}"
        add("avg_daily_traded_value", UNKNOWN, why, None, c["min_avg_daily_traded_value"])
        add("avg_daily_volume", UNKNOWN, why, None, c["min_avg_daily_volume"])
    else:
        bars = [by_day[d] for d in expected]
        atv = math.fsum(_tp_value(b) for b in bars) / n
        avol = math.fsum(b.volume for b in bars) / n
        add("avg_daily_traded_value", PASS if atv >= c["min_avg_daily_traded_value"] else FAIL,
            f"mean over {n} sessions {expected[0]}..{expected[-1]}", round(atv, 2),
            c["min_avg_daily_traded_value"])
        add("avg_daily_volume", PASS if avol >= c["min_avg_daily_volume"] else FAIL,
            f"mean over {n} sessions", round(avol, 2), c["min_avg_daily_volume"])

    hh, mm = map(int, c["current_value_check_from"].split(":"))
    if now.time() < time(hh, mm):
        add("current_traded_value", UNKNOWN,
            f"not evaluated before {c['current_value_check_from']}", None, c["min_current_traded_value"])
    else:
        ctv = math.fsum(_tp_value(b) for b in step_ok)
        add("current_traded_value", PASS if ctv >= c["min_current_traded_value"] else FAIL,
            f"{len(step_ok)} completed bar(s) today", round(ctv, 2), c["min_current_traded_value"])

    exp = intervals.get("expected", 0)
    if exp == 0:
        add("no_trade_fraction", UNKNOWN, "no expected interval yet", None, c["max_no_trade_fraction"])
    else:
        frac = intervals.get(NO_TRADE, 0) / exp
        add("no_trade_fraction", PASS if frac <= c["max_no_trade_fraction"] else FAIL,
            f"{intervals.get(NO_TRADE, 0)} of {exp} interval(s) without trades",
            round(frac, 4), c["max_no_trade_fraction"])

    if reference is not None:
        rc = reference["circuit"]
        lo, up = rc["lower"], rc["upper"]
    else:
        lo, up = (quote.lower_circuit, quote.upper_circuit) if quote else (None, None)
    if reference is not None and (lo is None or up is None):
        if c["require_circuit_data"]:
            add("circuit", FAIL, f"circuit limit unknown (required): {rc['reason']}: {rc['detail']}")
        else:
            add("circuit", NOT_REQUIRED, f"circuit limit unknown; not required by config: {rc['reason']}")
    elif price is None or lo is None or up is None:
        if c["require_circuit_data"]:
            add("circuit", FAIL, "circuit band unknown (required)")
        else:
            add("circuit", NOT_REQUIRED, "circuit band unknown; not required by config")
    else:
        tol = c["circuit_proximity_pct"] / 100.0
        if price >= up * (1 - tol):
            add("circuit", FAIL, f"at/near upper circuit {up}", round(price, 2), up)
        elif price <= lo * (1 + tol):
            add("circuit", FAIL, f"at/near lower circuit {lo}", round(price, 2), lo)
        else:
            add("circuit", PASS, f"inside band {lo}-{up}", round(price, 2), [lo, up])
    if reference is not None:
        checks[-1].update(basis=rc["basis"], reason=rc["reason"], source=f"reference {reference['dataset_id']}",
                          as_of=reference["session_date"])
    checks.extend(dict(x) for x in (extra_checks or []))
    _evidence(checks, member, daily, quote, now, price_source)

    not_passed = [x["check"] for x in checks if x["status"] not in (PASS, NOT_REQUIRED)]
    return {"status": ELIGIBLE if not not_passed else INELIGIBLE,
            "failed": not_passed, "checks": checks}
