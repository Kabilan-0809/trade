"""Historical data acquisition (Stage 1.5): canonical 1-minute Upstox V3 history
for the current Nifty 500 constituents and supported indices, into a versioned
dataset (nse_trader.marketdata.datasets).

Order of work in a run:
  1. the reference index (Nifty 50) month by month: its sessions define the
     expected sessions and candles of every stock;
  2. the other indices;
  3. stock by stock: one daily "listing probe" request (first available date),
     then one request per month from that date, so a finished stock is usable
     while others are pending.
Resume: units whose latest journal record is "validated" (and whose files
still have the recorded sizes) are skipped. A failed request writes a "failed"
record and no shard, so it is retried by the next run and never counted.

Fail closed: an authentication or static-IP error stops the run; repeated
consecutive failures stop it (circuit breaker); a stop time (default: 10
minutes before a STANDARD token's 03:30 IST expiry; see brokers/upstox/token.py) stops it cleanly between units.
"""

from __future__ import annotations

import math
import statistics
import time as _time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Callable

from .clock import IST, Calendar
from .marketdata.datasets import (PRICE_BASIS, PRICE_BASIS_DETAIL, Dataset, DatasetError,
                                  UnitInput, expected_from_reference, failed_record, missing_in_session,
                                  month_bounds, months_between, store_unit)
from .marketdata import session_rules as SR
from .marketdata.history import COMPLETE, EMPTY, INCOMPLETE, INVALID
from .marketdata.provider import ProviderError

START = date(2022, 1, 1)                       # documented start of Upstox minute data
VERSION_PREFIX = "upstox-v3-1m"
# 80 % of Upstox's 2,000 per 30 minutes (the binding sustained limit), well
# inside 50/s and 500/min.
ACQ_LIMITS = ((1.0, 10), (60.0, 250), (1800.0, 1600))
ACQ_BACKOFF = {"base": 2.0, "factor": 2.0, "cap": 60.0, "max_attempts": 5}
REFERENCE = {"symbol": "NIFTY 50", "instrument_key": "NSE_INDEX|Nifty 50"}
INDICES = [REFERENCE, {"symbol": "NIFTY BANK", "instrument_key": "NSE_INDEX|Nifty Bank"},
           {"symbol": "NIFTY 500", "instrument_key": "NSE_INDEX|Nifty 500"}]
FATAL_CODES = {"UDAPI100050", "UDAPI1221"}     # token invalid / static IP required
MAX_CONSECUTIVE_FAILURES = 5
PROBE_FROM = date(2021, 12, 1)                 # daily probe starts a month before START


# ------------------------------------------------------------------ plan

def plan(members: list[dict], start: date, end: date, disk_free: int, bytes_per_bar: float,
         sessions_per_month: float, limits=ACQ_LIMITS) -> dict:
    """Request, time and storage estimate for a full download (no network)."""
    months = months_between(start, end)
    n_inst = len(members) + len(INDICES)
    requests = n_inst * len(months) + len(members)          # + one listing probe per stock
    per_30 = min(cap * 1800.0 / w for w, cap in limits)
    bars = n_inst * len(months) * sessions_per_month * 375
    derived = bars * (1 / 5 + 1 / 15)
    raw_ratio = 0.3                                          # gzip of raw rows vs shard JSON (measured in tests)
    storage = bars * bytes_per_bar + derived * bytes_per_bar + bars * bytes_per_bar * raw_ratio
    return {"instruments": n_inst, "stocks": len(members), "indices": len(INDICES), "months": len(months),
            "first_month": months[0], "last_month": months[-1], "requested_range": [start.isoformat(),
                                                                                  end.isoformat()],
            "requests_upper_bound": requests,
            "note": "upper bound: months before a stock's first daily bar are skipped after its probe",
            "client_limits": [list(x) for x in limits], "sustained_requests_per_30_min": per_30,
            "hours_at_client_limits": round(requests / per_30 * 0.5, 2),
            "bars_1m_upper_bound": int(bars), "bytes_per_bar": round(bytes_per_bar, 1),
            "storage_bytes_estimate": int(storage), "storage_gb_estimate": round(storage / 1e9, 1),
            "disk_free_bytes": disk_free, "disk_free_gb": round(disk_free / 1e9, 1),
            "disk_ok": disk_free > 3 * storage}


# ------------------------------------------------------------------ manifest

def manifest_body(members: list[dict], universe_snapshot: dict, start: date, end: date, now: datetime,
                  volume_basis: dict, anomalies: dict, anomalies_sha: str) -> dict:
    ident = {i["symbol"]: i for i in anomalies.get("identity", [])}
    inst = []
    for m in INDICES:
        inst.append({"symbol": m["symbol"], "kind": "index", "instrument_key": m["instrument_key"], "isin": None,
                     "series": None, "identity_valid_from": None, "identity_valid_to": None,
                     "identity_source": "Upstox index key"})
    for m in sorted(members, key=lambda x: x["symbol"]):
        i = ident.get(m["symbol"])
        if i and (i.get("instrument_key") != m["instrument_key"] or i.get("isin") != m["isin"]):
            raise DatasetError(f"{m['symbol']}: identity record does not match the universe mapping")
        inst.append({"symbol": m["symbol"], "kind": "equity", "instrument_key": m["instrument_key"],
                     "isin": m["isin"], "series": m.get("series"),
                     "identity_valid_from": i["valid_from"] if i else None,
                     "identity_valid_to": i["valid_to"] if i else None,
                     "identity_source": ("config/data_anomalies.json: " + i["note"]) if i else
                     "current universe mapping (instrument file); validity period unknown"})
    return {
        "created_at": now.isoformat(timespec="seconds"),
        "provider": "upstox", "api": "Upstox API V3 historical-candle",
        "api_path": "/v3/historical-candle/{instrument_key}/minutes/1/{to_date}/{from_date}",
        "canonical_interval": "1m", "derived_intervals": ["5m", "15m"],
        "derivation": "5m/15m aggregated locally from the stored 1m bars, aligned to 09:15 IST; missing "
                      "minutes are never filled; volume conservation and alignment checked per session",
        "requested_range": {"from": start.isoformat(), "to": end.isoformat(),
                            "note": "per stock from its first available date (listing probe) or identity "
                                    "validity start, whichever is later"},
        "price_basis": PRICE_BASIS, "price_basis_detail": PRICE_BASIS_DETAIL,
        "volume_basis": volume_basis,
        "corporate_action_adjustment": {
            "splits_and_bonuses": "adjusted by Upstox as of the retrieval date (pilot: 4 of 4 events)",
            "dividends": "not adjusted (not assumed adjusted; pilot: not adjusted)",
            "demergers": "not adjusted (pilot: not adjusted)",
            "status": "UNRESOLVED for dividends, demergers and any unlisted event; sessions with a known "
                      "unresolved event or an unexplained gap are marked and not backtest-eligible",
            "basis_date_rule": "each unit records its retrieval (basis) date; a stock whose units span "
                               "more than one retrieval date is marked basis-unverified"},
        "universe": {"index": universe_snapshot.get("index"), "source": universe_snapshot.get("source"),
                     "fetched_at": universe_snapshot.get("fetched_at"),
                     "sha256": universe_snapshot.get("sha256"), "count": len(members),
                     "basis": "CURRENT_CONSTITUENTS_AS_OF_" + str(universe_snapshot.get("fetched_at", ""))[:10],
                     "survivorship": "Current Nifty 500 constituents applied to all history: stocks that "
                                     "left the index (or were delisted) are absent and current members are "
                                     "included before they joined. Not point-in-time; results over this "
                                     "universe carry survivorship bias.",
                     "point_in_time_membership": None},
        "instruments": inst,
        "reference_instrument": REFERENCE["instrument_key"],
        "client_limits": [list(x) for x in ACQ_LIMITS], "retry_backoff": ACQ_BACKOFF,
        "anomalies_file": {"path": "config/data_anomalies.json", "sha256": anomalies_sha},
        "storage": "HistoryCache shards per month under months/<YYYY-MM>/<interval>/; raw responses gzip "
                   "under raw/; journal.jsonl append-only; this manifest is immutable",
        "permitted_use": "private local research only (Upstox API usage policy); no redistribution or display",
    }


# ------------------------------------------------------------------ run

class Counter_:
    def __init__(self):
        self.n = 0


def _request(provider, key: str, unit: str, frm: date, to: date, count: Counter_) -> list:
    """One request; a range rejected as too long (UDAPI1148) is split in two."""
    try:
        count.n += 1
        return provider.candle_rows(key, unit, 1, to, frm)
    except ProviderError as e:
        if getattr(e, "code", None) == "UDAPI1148" and to > frm:
            mid = frm + (to - frm) / 2
            return (_request(provider, key, unit, frm, mid, count) +
                    _request(provider, key, unit, mid + timedelta(days=1), to, count))
        raise


class Stop(Exception):
    pass


def _fatal(e: Exception) -> bool:
    return getattr(e, "code", None) in FATAL_CODES or getattr(e, "status", None) == 401 or \
        type(e).__name__ == "MissingCredentials"


def run(ds: Dataset, provider, cal: Calendar, clock: Callable[[], datetime], *, symbols: list[str] | None = None,
        max_requests: int | None = None, stop_at: datetime | None = None,
        monotonic: Callable[[], float] = _time.monotonic) -> dict:
    """Download every pending unit of the version (or of `symbols`). Returns a run summary."""
    man = ds.manifest()
    end = date.fromisoformat(man["requested_range"]["to"])
    start = date.fromisoformat(man["requested_range"]["from"])
    t0, started = monotonic(), clock()
    if end >= started.date():
        raise DatasetError(f"requested range ends {end}, not before today {started.date()}: sessions are not final")
    ds.append({"event": "run_start", "at": started.isoformat(timespec="seconds"), "symbols": symbols,
               "max_requests": max_requests, "stop_at": stop_at.isoformat() if stop_at else None})
    count = Counter_()
    tally = Counter()
    consecutive = [0]
    stopped = None

    def check_stop_after(extra: int):
        if max_requests is not None and count.n + extra >= max_requests:
            raise Stop(f"request budget reached ({count.n + extra})")
        if stop_at is not None and clock() >= stop_at:
            raise Stop(f"stop time {stop_at.isoformat(timespec='minutes')} reached")

    def check_stop():
        if max_requests is not None and count.n >= max_requests:
            raise Stop(f"request budget reached ({count.n})")
        if stop_at is not None and clock() >= stop_at:
            raise Stop(f"stop time {stop_at.isoformat(timespec='minutes')} reached")

    def fetch(u: UnitInput):
        """(rows or ProviderError, requests used). Runs in the prefetch thread."""
        c = Counter_()
        try:
            return _request(provider, u.key, "minutes", u.frm, u.to, c), c.n
        except ProviderError as e:
            return e, c.n
        except Exception as e:           # never crash the run: an unexpected error is a failed unit
            return ProviderError(f"unexpected {type(e).__name__}: {e}"), max(c.n, 1)

    def do_unit(u: UnitInput, fetched=None) -> dict:
        if fetched is None:
            check_stop()
            fetched = fetch(u)
        result, used = fetched
        count.n += used
        before = count.n - used
        if isinstance(result, ProviderError):
            e = result
            rec = failed_record(u, clock(), count.n - before, e)
            ds.append(rec)
            tally["failed"] += 1
            consecutive[0] += 1
            if _fatal(e):
                raise Stop(f"fatal provider error, stopping: {rec['error']}") from None
            if consecutive[0] >= MAX_CONSECUTIVE_FAILURES:
                raise Stop(f"{consecutive[0]} consecutive failures, stopping (last: {rec['error']})") from None
            return rec
        consecutive[0] = 0
        rec = store_unit(ds, u, result, count.n - before, clock(), cal)
        ds.append(rec)
        tally[rec["status"]] += 1
        return rec

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        state = ds.unit_state()
        insts = [i for i in man["instruments"] if symbols is None or i["symbol"] in symbols
                 or i["instrument_key"] == man["reference_instrument"]]
        ref = next(i for i in man["instruments"] if i["instrument_key"] == man["reference_instrument"])
        # 1. reference index
        ref_expected: dict[str, dict] = {}
        for month in months_between(start, end):
            frm, to = month_bounds(month)
            u = UnitInput(ref["instrument_key"], ref["symbol"], month, max(frm, start), min(to, end), None)
            rec = state.get((u.key, month))
            if not ds.unit_done(rec):
                rec = do_unit(u)
                if rec["status"] != "validated":
                    raise Stop(f"reference index {month} not validated ({rec['status']}); stocks need it")
            else:
                tally["skipped_done"] += 1
            ref_expected[month] = expected_from_reference(rec)
        probes = ds.probe_state()
        for inst in insts:
            if inst["instrument_key"] == ref["instrument_key"]:
                continue
            first = max(start, date.fromisoformat(inst["identity_valid_from"])
                        if inst.get("identity_valid_from") else start)
            if inst["kind"] == "equity":
                p = probes.get(inst["instrument_key"])
                if not p or p.get("status") != "ok":
                    check_stop()
                    p = _probe(ds, provider, inst, end, clock, count, cal)
                    if p["status"] != "ok":
                        tally["probe_failed"] += 1
                        consecutive[0] += 1
                        if consecutive[0] >= MAX_CONSECUTIVE_FAILURES or p.get("fatal"):
                            raise Stop(f"listing probe failures, stopping (last: {p.get('error')})")
                        continue
                    consecutive[0] = 0
                if not p.get("first_daily_bar"):
                    continue                                   # no data at all: recorded by the probe
                first = max(first, date.fromisoformat(p["first_daily_bar"]))
            todo = []
            for month in months_between(first, end):
                frm, to = month_bounds(month)
                u = UnitInput(inst["instrument_key"], inst["symbol"], month, max(frm, first), min(to, end),
                              dict(ref_expected[month]))
                if ds.unit_done(state.get((u.key, month))):
                    tally["skipped_done"] += 1
                else:
                    todo.append(u)
            # one request in flight while the previous unit is validated and stored
            # (a single fetch thread, so the client's rate limiter sees one caller)
            pending = None
            try:
                for i, u in enumerate(todo):
                    if pending is None:
                        check_stop()
                        pending = pool.submit(fetch, u)
                    fetched = pending.result()
                    pending = None
                    if i + 1 < len(todo) and not isinstance(fetched[0], ProviderError):
                        try:
                            check_stop_after(fetched[1])
                            pending = pool.submit(fetch, todo[i + 1])
                        except Stop:
                            pending = None
                    do_unit(u, fetched)
            finally:
                if pending is not None:          # stopped mid-stock: let the request finish, count it, discard it
                    try:
                        count.n += pending.result()[1]
                    except Exception:            # fetch() returns errors; this is only a safeguard
                        pass
    except Stop as e:
        stopped = str(e)
    finally:
        pool.shutdown(wait=True)
    finished = clock()
    summary = {"event": "run_end", "at": finished.isoformat(timespec="seconds"),
               "started_at": started.isoformat(timespec="seconds"), "requests": count.n,
               "seconds": round(monotonic() - t0, 1), "units": dict(tally), "stopped": stopped,
               "retries_used": getattr(getattr(provider, "client", None), "retries_used", None)}
    ds.append(summary)
    return summary


def _probe(ds: Dataset, provider, inst: dict, end: date, clock, count: Counter_, cal: Calendar) -> dict:
    """One daily request from PROBE_FROM: the stock's first available date in range."""
    from .brokers.upstox.marketdata import parse_daily
    from .marketdata.history import group_by_date
    rec = {"event": "probe", "key": inst["instrument_key"], "symbol": inst["symbol"],
           "from": PROBE_FROM.isoformat(), "to": end.isoformat()}
    try:
        rows = _request(provider, inst["instrument_key"], "days", PROBE_FROM, end, count)
        now = clock()
        bars = parse_daily(rows, now)
        ds.cache(None).merge(inst["instrument_key"], None, group_by_date(bars), "upstox-v3:days/1", now, cal)
        first = next((b.day for b in bars if b.day >= START), None)
        rec.update(status="ok", rows=len(rows), first_daily_bar=first.isoformat() if first else None,
                   listed_before_start=any(b.day < START for b in bars),
                   last_daily_bar=bars[-1].day.isoformat() if bars else None,
                   at=now.isoformat(timespec="seconds"))
    except ProviderError as e:
        rec.update(status="failed", error=f"{type(e).__name__}: {str(e)[:300]}", code=getattr(e, "code", None),
                   fatal=_fatal(e), at=clock().isoformat(timespec="seconds"))
    ds.append(rec)
    return rec


# ------------------------------------------------------------------ status / eligibility

def _ranges(months: list[str]) -> list[list[str]]:
    out: list[list[str]] = []
    for m in sorted(months):
        if out and months_between(date.fromisoformat(out[-1][1] + "-01"), date.fromisoformat(m + "-01"))[1:] == [m]:
            out[-1][1] = m
        else:
            out.append([m, m])
    return out


def session_exclusions(symbol: str, d: str, s: dict, anomalies: dict, identity_from: str | None,
                       gap_pct: float | None, gap_limit: float) -> list[str]:
    """Why one 1m session is not backtest-eligible (empty list = eligible)."""
    out = []
    if s["s"] not in (COMPLETE, INCOMPLETE):
        out.append(f"session {s['s']}")
    if s.get("p"):
        out.append("validation problems")
    for q in anomalies.get("quarantine", []):
        if q["symbol"] == symbol and "1m" in q["intervals"] and q["from"] <= d <= q["to"]:
            out.append("quarantined")
    for c in anomalies.get("unresolved_corporate_actions", []):
        if c["symbol"] == symbol and c["ex_date"] == d:
            out.append(f"unresolved corporate action ({c['type']})")
    if identity_from and d < identity_from:
        out.append("before identity validity")
    if gap_pct is not None and abs(gap_pct) > gap_limit:
        out.append(f"unexplained gap {gap_pct:+.1f}%")
    return out


def status(ds: Dataset, anomalies: dict, with_storage: bool = True) -> dict:
    """Progress, coverage, validation and eligibility of one version (no network)."""
    man = ds.manifest()
    records, torn = ds.journal()
    units = ds.unit_state(records)
    probes = ds.probe_state(records)
    end = date.fromisoformat(man["requested_range"]["to"])
    start = date.fromisoformat(man["requested_range"]["from"])
    all_months = months_between(start, end)
    gap_limit = float(anomalies.get("gap_rule", {}).get("max_unexplained_session_gap_pct", 20.0))
    runs = run_history(records)
    requests = sum(r.get("requests", 0) for r in records if r.get("event") == "unit") + \
        sum(1 for r in records if r.get("event") == "probe")
    failed_requests = [{k: r.get(k) for k in ("symbol", "month", "at", "code", "error")}
                       for r in records if r.get("event") == "unit" and r.get("status") == "failed"]
    # expected candles per session are recomputed from the reference index here
    # (the rule may be corrected after units were stored; the journal is append-only)
    ref_exp: dict[str, int] = {}
    for (key, month), r in units.items():
        if key == man["reference_instrument"] and r.get("status") == "validated":
            ref_exp.update({d.isoformat(): n for d, n in expected_from_reference(r).items()})
    rows, totals = [], Counter()
    exceptions = []
    by_key: dict[str, list[dict]] = {}
    for (key, month), r in units.items():
        by_key.setdefault(key, []).append(r)
    # special sessions of the reference calendar: never strategy sessions, but the previous actual session
    ref_sum = {}
    for r in by_key.get(man["reference_instrument"], []):
        if r.get("status") == "validated":
            ref_sum.update(r.get("sessions") or {})
    special_days = SR.special_reference_days(ds, man["reference_instrument"], ref_sum)
    for inst in man["instruments"]:
        key = inst["instrument_key"]
        recs = sorted(by_key.get(key, []), key=lambda r: r["month"])
        p = probes.get(key)
        first_avail = None
        if inst["kind"] == "index":
            planned = all_months
        elif p and p.get("status") == "ok":
            first_avail = p.get("first_daily_bar")
            f = max(start, date.fromisoformat(first_avail)) if first_avail else None
            if f and inst.get("identity_valid_from"):
                f = max(f, date.fromisoformat(inst["identity_valid_from"]))
            planned = months_between(f, end) if f else []
        else:
            planned = None                                   # not probed yet
        validated = [r for r in recs if ds.unit_done(r)]
        failed = [r for r in recs if r["status"] == "failed"]
        vfail = [r for r in recs if r["status"] == "validation_failed"]
        done_months = {r["month"] for r in validated}
        pending = [m for m in (planned or []) if m not in done_months]
        basis_dates = sorted({r["basis_date"] for r in validated})
        sessions = {}
        for r in validated:
            sessions.update(r["sessions"])
        elig = Counter()
        received = sum(r["received"] for r in validated)
        expected = missing_min = 0
        for d, s in sessions.items():
            e = ref_exp.get(d, s.get("e", 375))
            expected += e
            if s["s"] != EMPTY:
                missing_min += missing_in_session(s, e)
        missing_sessions = sum(len(r.get("missing_sessions", [])) for r in validated)
        cw = 0
        off = SR.OfficialCloses(ds, key, inst["symbol"], anomalies) if inst["kind"] != "index" else None
        cls = SR.classify_instrument(inst, sessions, anomalies, basis_unverified=len(basis_dates) > 1, official=off,
                                     special_days=special_days)
        for d in sorted(sessions):
            s = sessions[d]
            rec = cls[d]
            if s.get("s") == EMPTY:
                elig["missing_session"] += 1
                continue
            if rec["codes"]:
                elig["excluded"] += 1
                for c in rec["codes"]:
                    elig["reason: " + c] += 1
                if "UNEXPLAINED_GAP" in rec["codes"]:
                    exceptions.append({"symbol": inst["symbol"], "date": d, "type": "unexplained_gap",
                                       "detail": next(w for w in rec["reasons"] if w.startswith("unexplained gap")),
                                       "gap": rec["gap"]})
            elif rec["not_tradeable"]:
                elig["history_only"] += 1
                for c in rec["not_tradeable"]:
                    elig["history_only: " + c] += 1
            else:
                elig["eligible_complete" if s["s"] == COMPLETE else "eligible_with_missing_minutes"] += 1
            if s.get("cw"):
                cw += 1
        dates = sorted(d for d, s in sessions.items() if s.get("b"))
        if inst["kind"] == "index":
            state_ = "complete" if planned and not pending else ("in_progress" if validated else "pending")
        elif planned is None:
            state_ = "probe_failed" if p else "pending"
        elif not planned:
            state_ = "no_data_in_range"
        else:
            state_ = "complete" if not pending else ("in_progress" if validated or failed else "pending")
        row = {"symbol": inst["symbol"], "kind": inst["kind"], "instrument_key": key, "isin": inst.get("isin"),
               "state": state_, "first_daily_bar": first_avail,
               "listed_before_start": p.get("listed_before_start") if p else None,
               "identity_valid_from": inst.get("identity_valid_from"),
               "first_session": dates[0] if dates else None, "last_session": dates[-1] if dates else None,
               "months_planned": len(planned) if planned is not None else None,
               "months_validated": len(done_months), "months_failed": len({r['month'] for r in failed}),
               "months_validation_failed": len(vfail),
               "completed_ranges": _ranges(list(done_months)), "pending_ranges": _ranges(pending),
               "sessions": len(dates), "candles_received": received, "candles_expected": expected,
               "missing_minutes": missing_min, "missing_sessions": missing_sessions,
               "closing_window_sessions": cw, "basis_dates": basis_dates,
               "eligibility": dict(elig),
               "backtest_eligible_sessions": elig["eligible_complete"] + elig["eligible_with_missing_minutes"]}
        rows.append(row)
        totals["instruments"] += 1
        totals["state_" + state_] += 1
        totals["units_validated"] += len(validated)
        totals["units_failed_latest"] += len(failed)
        totals["units_validation_failed"] += len(vfail)
        totals["candles_received"] += received
        totals["candles_expected"] += expected
        totals["missing_minutes"] += missing_min
        totals["sessions_downloaded"] += len(dates)
        totals["sessions_backtest_eligible"] += row["backtest_eligible_sessions"]
        totals["sessions_closing_window"] += cw
        for r in vfail:
            exceptions.append({"symbol": inst["symbol"], "month": r["month"], "type": "validation_failed",
                               "detail": "; ".join(r.get("problems", []))[:300]})
        if len(basis_dates) > 1:
            exceptions.append({"symbol": inst["symbol"], "type": "basis_unverified",
                               "detail": f"units retrieved on {', '.join(basis_dates)}"})
    for e in anomalies.get("classified_events", []):
        exceptions.append({"symbol": e["symbol"], "date": e["date"], "type": "classified_event",
                           "detail": f"{e['class']} (user decision {e.get('decided_at')}); human review pending"})
    for q in anomalies.get("quarantine", []):
        exceptions.append({"symbol": q["symbol"], "type": "quarantine", "detail":
                           f"{'/'.join(q['intervals'])} {q['from']}..{q['to']}: {q['reason'][:160]}"})
    for i in anomalies.get("identity", []):
        exceptions.append({"symbol": i["symbol"], "type": "identity_change",
                           "detail": f"{i['isin']} valid from {i['valid_from']}: {i['note'][:160]}"})
    totals["units_downloaded"] = totals["units_validated"] + totals["units_validation_failed"]
    size = ds.size_bytes() if with_storage else None
    return {"dataset_version": man["dataset_version"], "created_at": man["created_at"],
            "provider": man["provider"], "api": man["api"], "price_basis": man["price_basis"],
            "volume_basis": man["volume_basis"].get("classification"),
            "requested_range": man["requested_range"], "universe_basis": man["universe"]["basis"],
            "survivorship": man["universe"]["survivorship"],
            "corporate_action_status": man["corporate_action_adjustment"]["status"],
            "totals": dict(totals), "requests": requests, "runs": runs[-10:], "run_count": len(runs),
            "download_seconds": round(sum(r["seconds"] for r in runs), 1),
            "failed_requests": failed_requests[-50:], "failed_request_count": len(failed_requests),
            "exceptions": exceptions[:500], "exception_count": len(exceptions),
            "journal_unreadable_lines": torn,
            "storage_bytes": size, "storage_gb": round(size / 1e9, 2) if size is not None else None,
            "download_hours": round(sum(r["seconds"] for r in runs) / 3600, 2),
            "definitions": {
                "downloaded": "a unit whose request succeeded and whose data is stored (validated or not)",
                "validated": "stored shards re-read with checksums, derived 5m/15m checked for alignment "
                             "and volume conservation, no conflict",
                "backtest_eligible_session": "a validated 1m session that is complete or has only missing "
                                             "minutes, is not quarantined, has no unresolved corporate "
                                             "action or unexplained gap, is inside the identity validity "
                                             "period and comes from a single retrieval date; closing-window "
                                             "bars (15:15-15:29 on flagged sessions) remain flagged"},
            "instruments": rows}


def run_history(records: list[dict]) -> list[dict]:
    """Runs from the journal: each run_start to its run_end, or (interrupted or
    still running) to the run's last journal record."""
    runs: list[dict] = []
    for r in records:
        ev = r.get("event")
        if ev == "run_start":
            runs.append({"started_at": r["at"], "last_at": r["at"], "ended": False, "stopped": None,
                         "requests": 0, "units": Counter()})
        elif runs and ev in ("unit", "probe"):
            cur = runs[-1]
            cur["last_at"] = r.get("at") or cur["last_at"]
            cur["requests"] += r.get("requests", 1) if ev == "unit" else 1
            cur["units"][r.get("status")] += ev == "unit"
        elif runs and ev == "run_end":
            runs[-1].update(last_at=r["at"], ended=True, stopped=r.get("stopped"))
    out = []
    for x in runs:
        secs = (datetime.fromisoformat(x["last_at"]) - datetime.fromisoformat(x["started_at"])).total_seconds()
        out.append({"started_at": x["started_at"], "last_record_at": x["last_at"],
                    "state": "ended" if x["ended"] else "running or interrupted", "stopped": x["stopped"],
                    "requests": x["requests"], "units": {k: v for k, v in x["units"].items() if v},
                    "seconds": round(secs, 1)})
    return out


# ------------------------------------------------------------------ volume basis

def _median(xs):
    return statistics.median(xs) if xs else None


def volume_basis_event(event: dict, daily: dict[date, tuple], minute_volume: dict[date, int],
                       window: int = 20) -> dict:
    """Is volume adjusted for this split/bonus? `daily` date -> (o, h, l, c, v)
    from the provider; `minute_volume` date -> sum of 1m volumes.

    If OHLC is adjusted (price x factor before the ex-date) and volume is
    adjusted too (volume / factor), traded value (close x volume) is continuous
    across the ex-date: before/after ratio near 1. If volume is not adjusted,
    the ratio is near the factor. Same test on volume alone."""
    ex = date.fromisoformat(event["ex_date"])
    f = float(event["price_factor"])
    before = sorted(d for d in daily if d < ex)[-window:]
    after = sorted(d for d in daily if d >= ex)[:window]
    out = {"symbol": event["symbol"], "type": event["type"], "ex_date": event["ex_date"], "price_factor": f,
           "sessions_before": len(before), "sessions_after": len(after)}
    if len(before) < 5 or len(after) < 5:
        out["verdict"] = "insufficient data"
        return out

    def ratio(fn):
        b, a = _median([fn(d) for d in before]), _median([fn(d) for d in after])
        return None if not b or not a else b / a

    tv = ratio(lambda d: daily[d][3] * daily[d][4])
    vol = ratio(lambda d: daily[d][4])

    def verdict(r):
        if r is None:
            return "insufficient data"
        d_adj, d_raw = abs(math.log(r)), abs(math.log(r / f))
        if d_adj < d_raw / 2:
            return "adjusted"
        if d_raw < d_adj / 2:
            return "not adjusted"
        return "inconclusive"

    m_days = [d for d in before + after if d in minute_volume and daily[d][4]]
    sums = [minute_volume[d] / daily[d][4] for d in m_days]
    m_before = [minute_volume[d] for d in before if d in minute_volume]
    m_after = [minute_volume[d] for d in after if d in minute_volume]
    m_ratio = (_median(m_before) / _median(m_after)) if m_before and m_after and _median(m_after) else None
    out.update(traded_value_ratio_before_after=round(tv, 4) if tv else None,
               volume_ratio_before_after=round(vol, 4) if vol else None,
               daily_verdict_traded_value=verdict(tv), daily_verdict_volume=verdict(vol),
               minute_sessions_compared=len(m_days),
               minute_to_daily_volume_ratio_median=round(_median(sums), 4) if sums else None,
               minute_to_daily_volume_ratio_range=[round(min(sums), 4), round(max(sums), 4)] if sums else None,
               minute_sessions_before=len(m_before), minute_sessions_after=len(m_after),
               minute_volume_ratio_before_after=round(m_ratio, 4) if m_ratio else None,
               minute_verdict_volume=verdict(m_ratio))
    return out


def volume_basis_classification(results: list[dict]) -> dict:
    verdicts = [r.get(k) for r in results for k in ("daily_verdict_traded_value", "daily_verdict_volume",
                                                    "minute_verdict_volume")]
    c = Counter(v for v in verdicts if v)
    if c and set(c) == {"adjusted"}:
        cls = "UPSTOX_SPLIT_BONUS_ADJUSTED_AS_OF_DOWNLOAD"
    elif c and set(c) == {"not adjusted"}:
        cls = "UNADJUSTED_FOR_SPLITS_AND_BONUSES"
    else:
        cls = "UNKNOWN"
    return {"classification": cls, "verdict_counts": dict(c), "events": len(results),
            "rule": "all tests on all events must agree; otherwise UNKNOWN"}


__all__ = ["expected_from_reference", "run_history", "plan", "manifest_body", "run", "status", "volume_basis_event", "volume_basis_classification",
           "ACQ_LIMITS", "ACQ_BACKOFF", "INDICES", "REFERENCE", "START", "VERSION_PREFIX"]
