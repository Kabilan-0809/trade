"""Upstox V3 historical-data qualification (Stage 1.4). A pilot, not readiness.

Requests go through the existing provider (`UpstoxMarketData.candle_rows`, one
V3 request each, raw rows). Everything here that judges the data is pure and
deterministic, so it is tested offline with fixtures:

- `analyse`            per-response structure: timezone offset, duplicates (and
                       whether they conflict), invalid OHLC, zero volume,
                       off-grid / out-of-session bars, sort order, earliest /
                       latest, sessions.
- `session_slots`      the expected 1/5/15-minute slots per session, taken from
                       an index's bars (an index has a value every session); a
                       session with far fewer index bars than the full grid is a
                       short (special) session and only its own slots count.
- `completeness`       expected vs received candles, missing, sessions without
                       data; sessions before the stock's first daily bar do not
                       count (not yet listed).
- `price_gaps`         abnormal jumps: open vs previous close (daily, and the
                       first bar of a session), bar-to-bar inside a session.
- `adjustment_evidence` whether the data is adjusted at a dated corporate
                       action: the ex-date open / previous close ratio is
                       compared with the event's published price factor;
                       events without a factor (dividends, demergers) are only
                       measured, never classified by gap size.
- `raw_value_checks`   exact comparison with independently recorded raw
                       (unadjusted) NSE values.
- `reference_file_summary` schema, counts and Nifty 500 coverage of an
                       instrument file (MIS, suspended).

Nothing is stored except the report (`runtime/qualification/`). Raw candles stay
in memory. No eligibility rule reads anything from here.
"""

from __future__ import annotations

import json
import math
import statistics
import time as _time
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Callable

from .clock import IST
from .marketdata.provider import ProviderError

IST_OFFSET = timedelta(hours=5, minutes=30)
OPEN_MIN, CLOSE_MIN = 9 * 60 + 15, 15 * 60 + 30
DAILY_GAP_PCT = 20.0          # same as the corporate-action guard
INTRADAY_GAP_PCT = 10.0
SHORT_SESSION_FRACTION = 0.9  # index bars below 90 % of the grid = short session
VERDICT_TOLERANCE = 0.15      # |ratio / expected - 1| for adjusted / unadjusted
REPORT_FORMAT = 1


def full_grid(interval: int) -> list[int]:
    return list(range(OPEN_MIN, CLOSE_MIN, interval))


# ---------------------------------------------------------------- per response

def analyse(rows: list, unit: str, interval: int) -> tuple[dict, dict]:
    """(stats, bars). bars: {start datetime IST: (o, h, l, c, v)}, de-duplicated
    (first occurrence kept), sorted. Nothing is repaired or filled."""
    st = {"rows": len(rows), "unparseable": 0, "tz_ok": 0, "tz_bad": 0, "duplicates": 0,
          "duplicates_conflicting": 0, "invalid_ohlc": 0, "invalid_examples": [],
          "zero_volume": 0, "zero_volume_flat": 0, "off_grid": 0, "outside_session": 0}
    seen: dict[datetime, tuple] = {}
    order: list[datetime] = []
    for row in rows or []:
        try:
            ts = datetime.fromisoformat(str(row[0]))
            bar = tuple(float(x) for x in row[1:6])
        except (TypeError, ValueError, IndexError):
            st["unparseable"] += 1
            continue
        if ts.utcoffset() != IST_OFFSET:
            st["tz_bad"] += 1
            if ts.utcoffset() is None:
                continue                      # naive time: cannot be placed safely
        else:
            st["tz_ok"] += 1
        ts = ts.astimezone(IST)
        order.append(ts)
        if ts in seen:
            st["duplicates"] += 1
            if seen[ts] != bar:
                st["duplicates_conflicting"] += 1
            continue
        seen[ts] = bar
        o, h, l, c, v = bar
        if (not all(math.isfinite(x) for x in bar) or l <= 0 or h < max(o, c) or l > min(o, c) or v < 0):
            st["invalid_ohlc"] += 1
            if len(st["invalid_examples"]) < 5:
                st["invalid_examples"].append([ts.isoformat(), *bar])
        if v == 0:
            st["zero_volume"] += 1
            if o == h == l == c:
                st["zero_volume_flat"] += 1
        if unit == "minutes":
            m = ts.hour * 60 + ts.minute
            if ts.second or not OPEN_MIN <= m < CLOSE_MIN:
                st["outside_session"] += 1
            elif (m - OPEN_MIN) % interval:
                st["off_grid"] += 1
        elif ts.time() != time(0, 0):
            st["off_grid"] += 1
    st["order"] = ("empty" if not order else "ascending" if order == sorted(order)
                   else "descending" if order == sorted(order, reverse=True) else "unsorted")
    bars = {k: seen[k] for k in sorted(seen)}
    st["earliest"] = next(iter(bars)).isoformat() if bars else None
    st["latest"] = next(reversed(bars)).isoformat() if bars else None
    st["sessions"] = len({k.date() for k in bars})
    return st, bars


def merge_stats(parts: list[dict]) -> dict:
    """Totals over several responses (one stock, one interval)."""
    out: dict = {}
    for p in parts:
        for k, v in p.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[k] = out.get(k, 0) + v
    times = [p[k] for p in parts for k in ("earliest", "latest") if p.get(k)]
    out["earliest"] = min(times) if times else None
    out["latest"] = max(times) if times else None
    out["orders"] = sorted({p.get("order") for p in parts if p.get("order") not in (None, "empty")})
    return out


# ----------------------------------------------------------- completeness

def session_slots(index_bars: dict, interval: int) -> dict[date, list[int]]:
    """Expected slots per session from an index's intraday bars."""
    by_day: dict[date, list[int]] = {}
    for ts in index_bars:
        m = ts.hour * 60 + ts.minute
        if OPEN_MIN <= m < CLOSE_MIN and (m - OPEN_MIN) % interval == 0:
            by_day.setdefault(ts.date(), []).append(m)
    grid = full_grid(interval)
    out = {}
    for d, slots in sorted(by_day.items()):
        out[d] = grid if len(slots) >= SHORT_SESSION_FRACTION * len(grid) else sorted(slots)
    return out


def completeness(bars: dict, slots: dict[date, list[int]], listed_from: date | None) -> dict:
    have: dict[date, set[int]] = {}
    for ts in bars:
        have.setdefault(ts.date(), set()).add(ts.hour * 60 + ts.minute)
    sessions = [d for d in slots if listed_from is None or d >= listed_from]
    expected = sum(len(slots[d]) for d in sessions)
    received = sum(len(have.get(d, set()) & set(slots[d])) for d in sessions)
    missing_by_day = {d.isoformat(): len(slots[d]) - len(have.get(d, set()) & set(slots[d]))
                      for d in sessions if len(have.get(d, set()) & set(slots[d])) < len(slots[d])}
    return {"sessions_expected": len(sessions),
            "sessions_with_data": sum(1 for d in sessions if have.get(d)),
            "sessions_without_data": [d.isoformat() for d in sessions if not have.get(d)],
            "sessions_not_in_reference": sorted(d.isoformat() for d in have if d not in slots),
            "short_sessions": sorted(d.isoformat() for d in sessions if len(slots[d]) < len(full_grid_for(slots[d]))),
            "expected": expected, "received": received, "missing": expected - received,
            "completeness_pct": round(100.0 * received / expected, 3) if expected else None,
            "missing_by_session": dict(sorted(missing_by_day.items(), key=lambda kv: -kv[1])[:10])}


def full_grid_for(slots: list[int]) -> list[int]:
    """The full grid of the interval implied by a slot list (step between slots)."""
    if len(slots) < 2:
        return slots
    step = min(b - a for a, b in zip(slots, slots[1:]))
    return full_grid(step) if step > 0 else slots


def daily_completeness(bars: dict, reference_days: list[date], listed_from: date | None,
                       last_day: date | None) -> dict:
    have = {ts.date() for ts in bars}
    exp = [d for d in reference_days if (listed_from is None or d >= listed_from)
           and (last_day is None or d <= last_day)]
    missing = [d.isoformat() for d in exp if d not in have]
    return {"sessions_expected": len(exp), "sessions_received": len(exp) - len(missing),
            "missing": len(missing), "missing_dates": missing[:20],
            "sessions_not_in_reference": sorted(d.isoformat() for d in have if d not in set(reference_days))[:20]}


# --------------------------------------------------------------- gaps

def price_gaps(bars: dict, unit: str, daily_limit: float = DAILY_GAP_PCT,
               intraday_limit: float = INTRADAY_GAP_PCT) -> list[dict]:
    out, prev_ts, prev_c = [], None, None
    for ts, (o, h, l, c, v) in bars.items():
        if prev_c and prev_c > 0 and o > 0:
            pct = (o / prev_c - 1) * 100
            new_day = unit == "days" or ts.date() != prev_ts.date()
            lim = daily_limit if new_day else intraday_limit
            if abs(pct) > lim:
                out.append({"at": ts.isoformat(), "kind": "session_open" if new_day else "intraday",
                            "previous_close": prev_c, "open": o, "pct": round(pct, 2)})
        prev_ts, prev_c = ts, c
    return out


# ------------------------------------------------- corporate-action evidence

def _verdict(ratio: float | None, factor: float | None) -> str:
    if ratio is None:
        return "no data"
    if factor is None:
        return "not classifiable by gap (no price factor)"
    if abs(ratio / factor - 1) <= VERDICT_TOLERANCE:
        return "unadjusted"
    if abs(ratio - 1) <= VERDICT_TOLERANCE:
        return "adjusted"
    return "inconclusive"


def _around(bars: dict, ex: date):
    before = [(ts, b) for ts, b in bars.items() if ts.date() < ex]
    on = [(ts, b) for ts, b in bars.items() if ts.date() == ex]
    return (before[-1] if before else None), (on[0] if on else None)


def adjustment_evidence(event: dict, daily: dict, intraday: dict[int, dict]) -> dict:
    ex = date.fromisoformat(event["ex_date"])
    factor = event.get("price_factor")
    out = {k: event.get(k) for k in ("symbol", "type", "ex_date", "ratio", "price_factor", "source")}
    rows = {}
    for label, bars in [("daily", daily)] + [(f"{n}m", b) for n, b in sorted(intraday.items())]:
        prev, first = _around(bars, ex)
        if not prev or not first:
            rows[label] = {"verdict": "no data", "previous": None, "ex_open": None}
            continue
        ratio = first[1][0] / prev[1][3] if prev[1][3] else None
        rows[label] = {"previous": {"at": prev[0].isoformat(), "close": prev[1][3]},
                       "ex_open": {"at": first[0].isoformat(), "open": first[1][0]},
                       "ratio": round(ratio, 4) if ratio else None,
                       "gap_pct": round((ratio - 1) * 100, 2) if ratio else None,
                       "verdict": _verdict(ratio, factor)}
    out["observations"] = rows
    # does the daily bar agree with the intraday bars for the last pre-ex session?
    prev_daily = _around(daily, ex)[0]
    if prev_daily and 1 in intraday:
        day_bars = [b for ts, b in intraday[1].items() if ts.date() == prev_daily[0].date()]
        if day_bars:
            out["pre_ex_daily_vs_1m_last_close"] = round(prev_daily[1][3] / day_bars[-1][3], 4)
    verdicts = {r["verdict"] for r in rows.values() if r["verdict"] != "no data"}
    out["verdict"] = (verdicts.pop() if len(verdicts) == 1 else
                      "no data" if not verdicts else "differs between intervals: " + ", ".join(sorted(verdicts)))
    return out


def raw_value_checks(checks: list[dict], daily_by_symbol: dict[str, dict]) -> list[dict]:
    field = {"open": 0, "high": 1, "low": 2, "close": 3, "volume": 4}
    out = []
    for c in checks:
        bars = daily_by_symbol.get(c["symbol"]) or {}
        d = date.fromisoformat(c["date"])
        got = next((b for ts, b in bars.items() if ts.date() == d), None)
        val = got[field[c["field"]]] if got else None
        out.append(dict(c, upstox=val, equal=None if val is None else abs(val - c["value"]) < 0.005,
                        ratio=None if not val else round(val / c["value"], 4)))
    return out


def aggregate_check(fine: dict, coarse: dict, coarse_interval: int) -> dict:
    """Coarse bars vs the aggregate of the fine (1-minute) bars inside them."""
    groups: dict[datetime, list] = {}
    for ts, b in fine.items():
        m = ts.hour * 60 + ts.minute - OPEN_MIN
        start = ts - timedelta(minutes=m % coarse_interval, seconds=ts.second)
        groups.setdefault(start, []).append(b)
    n = same = 0
    worst = 0.0
    for ts, (o, h, l, c, v) in coarse.items():
        g = groups.get(ts)
        if not g:
            continue
        n += 1
        agg = (g[0][0], max(x[1] for x in g), min(x[2] for x in g), g[-1][3], sum(x[4] for x in g))
        diffs = [abs(a - b) for a, b in zip(agg[:4], (o, h, l, c))]
        if max(diffs) < 0.005 and abs(agg[4] - v) < 0.5:
            same += 1
        else:
            worst = max(worst, max(d / max(o, 1e-9) for d in diffs) * 100)
    return {"compared": n, "identical": same, "different": n - same,
            "worst_price_diff_pct": round(worst, 4)}


def daily_vs_intraday(daily: dict, fine: dict) -> dict:
    """Daily bar vs the session's 1-minute bars (open, high, low, last close, volume)."""
    by_day: dict[date, list] = {}
    for ts, b in fine.items():
        by_day.setdefault(ts.date(), []).append(b)
    res = Counter()
    close_diffs, vol_ratios = [], []
    for ts, (o, h, l, c, v) in daily.items():
        g = by_day.get(ts.date())
        if not g:
            continue
        res["sessions"] += 1
        res["open_equal"] += abs(g[0][0] - o) < 0.005
        res["high_equal"] += abs(max(x[1] for x in g) - h) < 0.005
        res["low_equal"] += abs(min(x[2] for x in g) - l) < 0.005
        res["close_equal_last_1m_close"] += abs(g[-1][3] - c) < 0.005
        close_diffs.append(abs(g[-1][3] / c - 1) * 100 if c else 0.0)
        vs = sum(x[4] for x in g)
        if v:
            vol_ratios.append(vs / v)
    out = dict(res)
    out["close_diff_pct_median"] = round(statistics.median(close_diffs), 4) if close_diffs else None
    out["close_diff_pct_max"] = round(max(close_diffs), 4) if close_diffs else None
    out["volume_1m_sum_over_daily_median"] = round(statistics.median(vol_ratios), 4) if vol_ratios else None
    return out


# ------------------------------------------------------ reference files

def reference_file_summary(rows: list[dict], members: list[dict], bod: dict[str, dict]) -> dict:
    """Schema and coverage of an Upstox instrument file (MIS, suspended, ...).
    `bod`: instrument_key -> {isin, symbol, series} from the BOD file."""
    fields = Counter(k for r in rows for k in r)
    types: dict[str, set] = {}
    for r in rows:
        for k, v in r.items():
            types.setdefault(k, set()).add(type(v).__name__)
    by_key = {r.get("instrument_key"): r for r in rows if r.get("instrument_key")}
    in_file = [m for m in members if m.get("instrument_key") in by_key]
    disagree = []
    for m in in_file:
        r = by_key[m["instrument_key"]]
        b = bod.get(m["instrument_key"]) or {}
        bad = [f for f, mv, rv in (("isin", m.get("isin"), r.get("isin")),
                                   ("symbol", m.get("symbol"), r.get("trading_symbol")),
                                   ("series", m.get("series"), r.get("instrument_type"))) if mv != rv]
        if b and r.get("trading_symbol") != b.get("symbol"):
            bad.append("symbol_vs_bod")
        if bad:
            disagree.append({"symbol": m.get("symbol"), "fields": bad})
    out = {"rows": len(rows), "fields": {k: {"count": n, "types": sorted(types[k])} for k, n in sorted(fields.items())},
           "segments": dict(Counter(r.get("segment") for r in rows)),
           "instrument_types": dict(Counter(r.get("instrument_type") for r in rows).most_common(12)),
           "duplicate_keys": len(rows) - len(by_key),
           "keys_not_in_bod": sum(1 for k in by_key if k not in bod and str(k).startswith("NSE_EQ")),
           "nifty500_members_in_file": len(in_file),
           "nifty500_members_not_in_file": sorted(m.get("symbol") for m in members
                                                  if m.get("instrument_key") not in by_key),
           "nifty500_disagreements": disagree}
    for f in ("intraday_margin", "intraday_leverage"):
        vals = [by_key[m["instrument_key"]].get(f) for m in in_file]
        vals = [v for v in vals if isinstance(v, (int, float))]
        if vals:
            out[f"nifty500_{f}"] = {"min": min(vals), "max": max(vals),
                                    "median": statistics.median(vals),
                                    "distribution": dict(sorted(Counter(vals).items())[:15])}
    return out


# ------------------------------------------------------------- runner

class Requests:
    """One provider call per request, logged (never the token). A range the API
    rejects as too long (UDAPI1148) is recorded and then split in two."""

    def __init__(self, provider, clock: Callable[[], datetime], monotonic=_time.monotonic):
        self.provider, self.clock, self.mono = provider, clock, monotonic
        self.log: list[dict] = []

    def rows(self, key: str, unit: str, interval: int, frm: date, to: date, split: bool = True,
             purpose: str = "") -> list:
        t0 = self.mono()
        rec = {"key": key, "unit": unit, "interval": interval, "from": frm.isoformat(),
               "to": to.isoformat(), "purpose": purpose}
        try:
            rows = self.provider.candle_rows(key, unit, interval, to, frm)
            rec.update(ok=True, rows=len(rows), at=self.clock().isoformat(timespec="seconds"))
        except ProviderError as e:
            rec.update(ok=False, rows=0, code=getattr(e, "code", None), status=getattr(e, "status", None),
                       error=str(e)[:300], at=self.clock().isoformat(timespec="seconds"))
            rows = None
        rec["seconds"] = round(self.mono() - t0, 3)
        self.log.append(rec)
        if rows is None:
            if split and rec.get("code") == "UDAPI1148" and to > frm:
                mid = frm + (to - frm) / 2
                return (self.rows(key, unit, interval, frm, mid, split, purpose + " (split)") +
                        self.rows(key, unit, interval, mid + timedelta(days=1), to, split, purpose + " (split)"))
            return []
        return rows


def _d(s: str) -> date:
    return date.fromisoformat(s)


def select_stocks(plan: dict, members: list[dict], derivatives: set[str], traded_value: dict[str, float]) -> list[dict]:
    """The fixed stocks plus those chosen by rule (computed here, recorded)."""
    by_symbol = {m["symbol"]: m for m in members}
    out = []
    for s in plan["stocks"]:
        m = by_symbol.get(s["symbol"])
        if m is None:
            raise ValueError(f"{s['symbol']} is not in the current universe")
        out.append(dict(m, category=s["category"], selected_by="plan",
                        has_derivatives=m["instrument_key"] in derivatives,
                        traded_value_snapshot=traded_value.get(m["instrument_key"])))
    taken = {s["symbol"] for s in out}
    for rule in plan.get("selected_by_rule", []):
        pool = sorted((traded_value[m["instrument_key"]], m["symbol"], m) for m in members
                      if m["symbol"] not in taken and m.get("series") == rule["series"]
                      and (m["instrument_key"] in derivatives) == rule["derivatives"]
                      and traded_value.get(m["instrument_key"], 0) > 0)
        if rule["rule"] == "lowest_traded_value":
            pick = pool[:rule["count"]]
        elif rule["rule"] == "median_traded_value":
            mid = len(pool) // 2
            pick = pool[mid:mid + rule["count"]]
        else:
            raise ValueError(f"unknown selection rule {rule['rule']}")
        for tv, sym, m in pick:
            taken.add(sym)
            out.append(dict(m, category=rule["category"], selected_by=rule["rule"],
                            has_derivatives=m["instrument_key"] in derivatives,
                            traded_value_snapshot=tv, pool_size=len(pool)))
    return out


def plan_requests(plan: dict, n_stocks: int, daily_windows: int) -> dict:
    per = len(plan["periods"]) * len(plan["intervals_minutes"]) + daily_windows
    ev = sum(len(e["symbols"]) for e in plan.get("event_periods", [])) * len(plan["intervals_minutes"])
    idx = len(plan.get("indices", [])) * (per + len(plan.get("event_periods", [])) * len(plan["intervals_minutes"]))
    probes = (len(plan.get("boundary_probe", {}).get("symbols", [])) + len(plan.get("limit_probes", []))
              + len(plan.get("old_instrument_keys", [])) * 4)
    return {"per_stock": per, "stocks": n_stocks * per, "event_periods": ev, "indices": idx,
            "probes": probes, "quote_snapshot": 2, "total_estimate": n_stocks * per + ev + idx + probes + 2}


def run_pilot(provider, plan: dict, stocks: list[dict], now: datetime, req: Requests,
              daily_windows: list[tuple[date, date]], cached_daily: dict[str, dict] | None = None,
              calendar_days: dict[str, str] | None = None) -> dict:
    """Fetch and judge. `stocks` from select_stocks. Returns the report body."""
    ivs = plan["intervals_minutes"]
    periods = [(p["name"], _d(p["from"]), _d(p["to"])) for p in plan["periods"]]
    ev_periods = [(p["name"], _d(p["from"]), _d(p["to"]), set(p["symbols"])) for p in plan.get("event_periods", [])]
    all_periods = periods + [(n, f, t) for n, f, t, _ in ev_periods]

    def fetch_daily(key, label):
        rows = []
        for f, t in daily_windows:
            rows += req.rows(key, "days", 1, f, t, purpose=f"daily {label}")
        return analyse(rows, "days", 1)

    def fetch_intraday(key, label, plist):
        res = {}
        for n in ivs:
            parts, bars = [], {}
            for name, f, t in plist:
                st, b = analyse(req.rows(key, "minutes", n, f, t, purpose=f"{n}m {name} {label}"), "minutes", n)
                st["period"] = name
                parts.append(st)
                bars.update(b)
            res[n] = (parts, dict(sorted(bars.items())))
        return res

    # session reference: the first index
    indices = {}
    for ix in plan.get("indices", []):
        dst, dbars = fetch_daily(ix["key"], ix["label"])
        intr = fetch_intraday(ix["key"], ix["label"], all_periods)
        indices[ix["label"]] = {"key": ix["key"], "role": ix["role"], "daily": dst, "daily_bars": dbars,
                                "intraday": intr}
    ref = next(iter(indices.values()))
    ref_days = sorted(ts.date() for ts in ref["daily_bars"])
    slots = {n: session_slots(ref["intraday"][n][1], n) for n in ivs}

    daily_by_symbol: dict[str, dict] = {}
    results = []
    for s in stocks:
        key, sym = s["instrument_key"], s["symbol"]
        dst, dbars = fetch_daily(key, sym)
        daily_by_symbol[sym] = dbars
        listed_from = next(iter(dbars)).date() if dbars else None
        plist = periods + [(n, f, t) for n, f, t, syms in ev_periods if sym in syms]
        intr = fetch_intraday(key, sym, plist)
        out = {k: s.get(k) for k in ("symbol", "name", "series", "isin", "instrument_key", "category",
                                     "selected_by", "has_derivatives", "traded_value_snapshot", "pool_size")}
        out["first_daily_bar"] = listed_from.isoformat() if listed_from else None
        out["daily"] = dict(dst, completeness=daily_completeness(dbars, ref_days, listed_from, None),
                            gaps=price_gaps(dbars, "days"))
        out["intraday"] = {}
        for n in ivs:
            parts, bars = intr[n]
            in_scope = {d: v for d, v in slots[n].items()
                        if any(f <= d <= t for _, f, t in plist)}
            out["intraday"][str(n)] = {
                "totals": merge_stats(parts),
                "periods": [{k: p.get(k) for k in ("period", "rows", "earliest", "latest", "sessions",
                                                    "duplicates", "invalid_ohlc", "zero_volume",
                                                    "off_grid", "outside_session", "tz_bad", "order")}
                            for p in parts],
                "periods_with_data": [p["period"] for p in parts if p.get("sessions")],
                "completeness": completeness(bars, in_scope, listed_from),
                "gaps": price_gaps(bars, "minutes")[:20]}
        if 1 in intr:
            for n in ivs:
                if n != 1:
                    out["intraday"][str(n)]["vs_1m_aggregate"] = aggregate_check(intr[1][1], intr[n][1], n)
            out["daily_vs_1m"] = daily_vs_intraday(dbars, intr[1][1])
        events = [e for e in plan.get("events", []) if e["symbol"] == sym]
        out["corporate_actions"] = [adjustment_evidence(e, dbars, {n: intr[n][1] for n in ivs}) for e in events]
        event_days = {e["ex_date"] for e in events}
        out["daily"]["unexplained_gaps"] = [g for g in out["daily"]["gaps"] if g["at"][:10] not in event_days]
        if cached_daily and sym in cached_daily:
            out["refetch_vs_cache"] = refetch_check(cached_daily[sym], dbars)
        out["validation_failures"] = failures(out)
        ok_times = [r["at"] for r in req.log if r["key"] == key and r.get("ok")]
        out["last_successful_request"] = max(ok_times) if ok_times else None
        out["api_errors"] = [r for r in req.log if r["key"] == key and not r.get("ok")]
        results.append(out)

    index_out = {}
    for label, ix in indices.items():
        index_out[label] = {"key": ix["key"], "role": ix["role"], "daily": ix["daily"],
                            "intraday": {str(n): merge_stats(ix["intraday"][n][0]) for n in ivs}}

    probes = run_probes(plan, stocks, req)
    raw = raw_value_checks(plan.get("known_raw_values", []), daily_by_symbol)
    cal_cmp = calendar_check(ref_days, calendar_days or {}, now) if calendar_days else None
    return {"stocks": results, "indices": index_out, "probes": probes, "raw_value_checks": raw,
            "session_reference": {"source": f"Upstox daily bars of {next(iter(indices))} (no verified NSE calendar "
                                            "for 2022-2025; an index has a value every session)",
                                  "daily_sessions": len(ref_days),
                                  "first": ref_days[0].isoformat() if ref_days else None,
                                  "last": ref_days[-1].isoformat() if ref_days else None,
                                  "short_sessions": {str(n): sorted(d.isoformat() for d, v in slots[n].items()
                                                                    if len(v) < len(full_grid(n))) for n in ivs},
                                  "calendar_2026_comparison": cal_cmp},
            "adjustment_summary": adjustment_summary(results, raw)}


def refetch_check(cached: dict, fresh: dict) -> dict:
    same = diff = 0
    examples = []
    for ts, b in cached.items():
        f = next((v for t, v in fresh.items() if t.date() == ts.date()), None)
        if f is None:
            continue
        if all(abs(a - c) < 0.005 for a, c in zip(b, f)):
            same += 1
        else:
            diff += 1
            if len(examples) < 3:
                examples.append({"date": ts.date().isoformat(), "cached": list(b), "now": list(f)})
    return {"compared": same + diff, "identical": same, "different": diff, "examples": examples}


def calendar_check(ref_days: list[date], calendar_days: dict[str, str], now: datetime) -> dict:
    """2026 sessions in the reference vs the project calendar's day status."""
    ref = {d for d in ref_days if d.year == now.year and d < now.date()}
    cal_trading = {date.fromisoformat(d) for d, st in calendar_days.items() if st == "trading_day"
                   and date.fromisoformat(d) < now.date()}
    special = {date.fromisoformat(d) for d, st in calendar_days.items() if st == "special_session"}
    return {"reference_sessions": len(ref), "calendar_trading_days": len(cal_trading),
            "in_reference_not_calendar_trading_day": sorted(d.isoformat() for d in ref - cal_trading),
            "calendar_trading_day_not_in_reference": sorted(d.isoformat() for d in cal_trading - ref),
            "special_sessions_in_reference": sorted(d.isoformat() for d in ref & special)}


def run_probes(plan: dict, stocks: list[dict], req: Requests) -> list[dict]:
    keys = {s["symbol"]: s["instrument_key"] for s in stocks}
    out = []
    bp = plan.get("boundary_probe")
    if bp:
        for sym in bp["symbols"]:
            st, _ = analyse(req.rows(keys[sym], "minutes", bp["interval"], _d(bp["from"]), _d(bp["to"]),
                                     split=False, purpose=f"boundary probe {sym}"), "minutes", bp["interval"])
            out.append({"probe": "before documented minute-data start", "symbol": sym, "from": bp["from"],
                        "to": bp["to"], "interval": bp["interval"], "result": _last(req), "rows": st["rows"],
                        "earliest": st["earliest"], "latest": st["latest"]})
    for p in plan.get("limit_probes", []):
        rows = req.rows(keys[p["symbol"]], p["unit"], p["interval"], _d(p["from"]), _d(p["to"]), split=False,
                        purpose=f"limit probe {p['symbol']}")
        st, _ = analyse(rows, p["unit"], p["interval"])
        out.append({"probe": "request range limit", **p, "result": _last(req), "rows": st["rows"],
                    "earliest": st["earliest"], "latest": st["latest"]})
    for o in plan.get("old_instrument_keys", []):
        until = _d(o["valid_until"])
        for unit, iv, f in (("days", 1, until - timedelta(days=40)), ("minutes", 5, until - timedelta(days=6))):
            rows = req.rows(o["key"], unit, iv, f, until, split=False, purpose=f"old key {o['symbol']}")
            st, _ = analyse(rows, unit, iv)
            cur = req.rows(keys[o["symbol"]], unit, iv, f, until, split=False,
                           purpose=f"current key, pre-change range {o['symbol']}")
            cst, _ = analyse(cur, unit, iv)
            out.append({"probe": "instrument key before an ISIN change", **o, "unit": unit, "interval": iv,
                        "from": f.isoformat(), "to": until.isoformat(),
                        "old_key_result": req.log[-2].get("code") or ("ok" if req.log[-2].get("ok") else "error"),
                        "old_key_rows": st["rows"], "old_key_latest": st["latest"],
                        "current_key_rows": cst["rows"], "current_key_earliest": cst["earliest"]})
    return out


def _last(req: Requests) -> dict:
    r = req.log[-1]
    return {k: r.get(k) for k in ("ok", "code", "status", "error", "rows")}


def failures(s: dict) -> list[str]:
    out = []
    d = s["daily"]
    for k in ("tz_bad", "duplicates", "invalid_ohlc", "off_grid", "unparseable"):
        if d.get(k):
            out.append(f"daily {k}: {d[k]}")
    if d["completeness"]["missing"]:
        out.append(f"daily missing sessions after first bar: {d['completeness']['missing']}")
    if d.get("unexplained_gaps"):
        out.append(f"daily gaps > {DAILY_GAP_PCT:g}% without a listed event: {len(d['unexplained_gaps'])}")
    for n, r in s["intraday"].items():
        t = r["totals"]
        for k in ("tz_bad", "duplicates", "invalid_ohlc", "off_grid", "outside_session", "unparseable"):
            if t.get(k):
                out.append(f"{n}m {k}: {t[k]}")
        c = r["completeness"]
        if c["completeness_pct"] is not None and c["completeness_pct"] < 99.0:
            out.append(f"{n}m completeness {c['completeness_pct']}% ({c['missing']} missing)")
        if c["sessions_without_data"]:
            out.append(f"{n}m sessions without data: {len(c['sessions_without_data'])}")
    for ca in s.get("corporate_actions", []):
        if ca["verdict"].startswith("differs"):
            out.append(f"{ca['type']} {ca['ex_date']}: {ca['verdict']}")
    return out


def adjustment_summary(results: list[dict], raw: list[dict]) -> dict:
    by_type: dict[str, Counter] = {}
    for s in results:
        for ca in s.get("corporate_actions", []):
            by_type.setdefault(ca["type"], Counter())[ca["verdict"]] += 1
    return {"by_event_type": {t: dict(c) for t, c in sorted(by_type.items())},
            "raw_values_equal": sum(1 for r in raw if r["equal"]),
            "raw_values_compared": sum(1 for r in raw if r["equal"] is not None)}


def summary_view(report: dict) -> dict:
    """Compact per-symbol rows for the UI (no calculation in the UI)."""
    rows = []
    for s in report["stocks"]:
        iv = {}
        for n, r in s["intraday"].items():
            c = r["completeness"]
            iv[n] = {"earliest": r["totals"].get("earliest"), "latest": r["totals"].get("latest"),
                     "periods_with_data": r["periods_with_data"], "expected": c["expected"],
                     "received": c["received"], "missing": c["missing"],
                     "completeness_pct": c["completeness_pct"],
                     "zero_volume": r["totals"].get("zero_volume", 0),
                     "duplicates": r["totals"].get("duplicates", 0),
                     "invalid_ohlc": r["totals"].get("invalid_ohlc", 0)}
        rows.append({"symbol": s["symbol"], "category": s["category"], "series": s["series"],
                     "has_derivatives": s["has_derivatives"], "first_daily_bar": s["first_daily_bar"],
                     "daily": {"earliest": s["daily"].get("earliest"), "latest": s["daily"].get("latest"),
                               "sessions": s["daily"].get("sessions"),
                               "missing": s["daily"]["completeness"]["missing"],
                               "unexplained_gaps": len(s["daily"].get("unexplained_gaps", []))},
                     "intraday": iv,
                     "corporate_actions": [{"type": c["type"], "ex_date": c["ex_date"], "verdict": c["verdict"]}
                                           for c in s.get("corporate_actions", [])],
                     "validation_failures": s["validation_failures"],
                     "api_errors": len(s["api_errors"]),
                     "last_successful_request": s["last_successful_request"]})
    return {"stocks": rows}


def write_report(report: dict, folder: Path, now: datetime, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{now:%Y%m%d-%H%M}.json"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    tmp.replace(path)
    return path


def latest_report(folder: Path) -> tuple[dict | None, Path | None]:
    files = sorted(folder.glob("*.json")) if folder.is_dir() else []
    if not files:
        return None, None
    return json.loads(files[-1].read_text(encoding="utf-8")), files[-1]


# ------------------------------------------------- full-download estimate

DOCUMENTED_LIMITS = {"per_second": 50, "per_minute": 500, "per_30_minutes": 2000}   # Upstox standard APIs


def months_between(first: date, last: date) -> int:
    return (last.year - first.year) * 12 + last.month - first.month + 1


def download_estimate(report: dict, n_stocks: int, bytes_per_bar: float, now: datetime,
                      minute_floor: date = date(2022, 1, 1), daily_requests: int = 3) -> dict:
    """Requests, duration at the documented limits, and cache size for a full
    download, from the pilot's own measurements. One request per calendar month
    per minute interval (the pilot's range probes show what a request may span)."""
    months = months_between(minute_floor, now.date())
    per_month = []
    for s in report.get("stocks", []):
        r = s.get("intraday", {}).get("1", {})
        c = r.get("completeness", {})
        n_periods = len([p for p in r.get("periods", [])])
        if c.get("sessions_expected") and n_periods and s.get("first_daily_bar", "9999") < minute_floor.isoformat():
            per_month.append(c["sessions_expected"] / n_periods)
    sessions_per_month = statistics.median(per_month) if per_month else None
    sessions = round(sessions_per_month * months) if sessions_per_month else None
    sustained_per_min = min(DOCUMENTED_LIMITS["per_minute"], DOCUMENTED_LIMITS["per_30_minutes"] / 30)
    options = {}
    for name, ivs in (("1m only", [1]), ("5m + 15m", [5, 15]), ("1m + 5m + 15m", [1, 5, 15])):
        req = n_stocks * (months * len(ivs) + daily_requests)
        bars = n_stocks * sum(len(full_grid(i)) for i in ivs) * sessions if sessions else None
        options[name] = {"requests": req,
                         "minutes_at_documented_limits": round(req / sustained_per_min, 1),
                         "hours_at_documented_limits": round(req / sustained_per_min / 60, 2),
                         "intraday_bars": bars,
                         "cache_gb_uncompressed": round(bars * bytes_per_bar / 1e9, 2) if bars else None}
    return {"stocks": n_stocks, "minute_months": months, "from": minute_floor.isoformat(), "to": now.date().isoformat(),
            "sessions_per_month_measured": sessions_per_month, "sessions_estimate": sessions,
            "bytes_per_bar_measured": round(bytes_per_bar, 1),
            "sustained_requests_per_minute": round(sustained_per_min, 2),
            "binding_limit": "2,000 requests per 30 minutes" if sustained_per_min < DOCUMENTED_LIMITS["per_minute"]
            else "500 requests per minute",
            "daily_requests_per_stock": daily_requests, "options": options,
            "note": "estimate from a 20-stock pilot; sessions per month = median over pilot stocks listed before "
                    "2022 of sampled sessions / sampled months; bytes per bar from the existing history cache file"}
