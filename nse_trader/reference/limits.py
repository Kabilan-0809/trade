"""Point-in-time series and circuit-limit resolution for replay.

For one security at replay time `now`, using only the reference session file
published before that session's open:

  circuit basis           when                                  limit used
  fixed_published         fixed band, exchange-published        published lower/upper
                          absolute limits (on/after 2024-07-08)
  dynamic_flex_complete   F&O range and the source certifies a  latest widening at or
                          complete widening record for the day  before `now`, else the
                                                                starting range
  fixed_pct_only          fixed band, only the % is known        none (unknown)
  dynamic_start_only      F&O range without a complete           none (unknown); the
                          widening record                        starting range is shown
                                                                as information only
  unknown                 no session/record, invalid record,     none (unknown)
                          corrected after the open, unknown
                          regime, before 2024-07-08

An unknown limit fails the eligibility `circuit` check exactly like a missing
band does today (fail closed, same thresholds). The F&O starting range is never
used as a circuit limit. Absolute limits for sessions before 2024-07-08 are
always unknown: nothing is derived from previous closes or band percentages.
A published limit contradicted by today's completed bars (a trade outside it)
makes that security's limit unknown for the session.
"""

from __future__ import annotations

from datetime import date, datetime

from .store import ReferenceStore

ABSOLUTE_LIMITS_FROM = date(2024, 7, 8)
EPS = 1e-9

FIXED_PUBLISHED, DYNAMIC_COMPLETE = "fixed_published", "dynamic_flex_complete"
FIXED_PCT_ONLY, DYNAMIC_START_ONLY, UNKNOWN = "fixed_pct_only", "dynamic_start_only", "unknown"

R_NO_REFERENCE = "circuit_unknown_no_reference"
R_CORRECTED = "circuit_unknown_corrected_after_open"
R_REGIME = "circuit_unknown_regime_unknown"
R_PRE = "circuit_unknown_pre_2024_07_08"
R_ABSOLUTE = "circuit_unknown_absolute_unpublished"
R_DYNAMIC = "circuit_unknown_dynamic_fo"
R_START_MISSING = "circuit_unknown_dynamic_start_missing"
R_BARS = "circuit_unknown_reference_inconsistent_with_bars"


def _unknown(basis: str, reason: str, detail: str) -> dict:
    return {"basis": basis, "lower": None, "upper": None, "reason": reason, "detail": detail}


def _dynamic_limit(rec: dict, t: datetime) -> tuple[float, float]:
    lo, up = rec["dynamic_start_lower"], rec["dynamic_start_upper"]
    for e in rec["flex_events"]:
        if datetime.fromisoformat(e["effective_at"]) <= t:
            lo, up = e["lower"], e["upper"]
    return lo, up


def _outside(bar, lo: float, up: float) -> bool:
    return bar.high > up + EPS or bar.low < lo - EPS


def circuit(rec: dict, d: date, now: datetime, bars: list) -> dict:
    regime = rec["band_regime"]
    pre = d < ABSOLUTE_LIMITS_FROM
    if regime == "unknown":
        return _unknown(UNKNOWN, R_REGIME, "band regime not published for this session")
    if regime == "fixed":
        basis = FIXED_PCT_ONLY if rec["fixed_band_pct"] is not None else UNKNOWN
        if pre:
            return _unknown(basis, R_PRE, "absolute limits before 2024-07-08 are unknown by policy")
        lo, up = rec["fixed_lower"], rec["fixed_upper"]
        if lo is None:
            return _unknown(basis, R_ABSOLUTE, "fixed band without exchange-published absolute limits")
        bad = [b for b in bars if _outside(b, lo, up)]
        if bad:
            return _unknown(FIXED_PUBLISHED, R_BARS, f"bar at {bad[0].start:%H:%M} traded outside "
                                                     f"the published band {lo}-{up}")
        return {"basis": FIXED_PUBLISHED, "lower": lo, "upper": up, "reason": None,
                "detail": f"published fixed band {lo}-{up}"}
    # dynamic_fo
    if pre:
        return _unknown(DYNAMIC_START_ONLY, R_PRE, "absolute limits before 2024-07-08 are unknown by policy")
    if rec["flex_coverage"] != "complete":
        return _unknown(DYNAMIC_START_ONLY, R_DYNAMIC,
                        "F&O dynamic range: no complete record of intraday widening, so the actual "
                        "limit is unknown (the starting range is not the circuit limit)")
    if rec["dynamic_start_lower"] is None:
        return _unknown(UNKNOWN, R_START_MISSING, "widening record complete but no starting range")
    bad = [b for b in bars if _outside(b, *_dynamic_limit(rec, b.end))]
    if bad:
        return _unknown(DYNAMIC_COMPLETE, R_BARS, f"bar at {bad[0].start:%H:%M} traded outside the "
                                                  "recorded operating range")
    lo, up = _dynamic_limit(rec, now)
    n = sum(1 for e in rec["flex_events"] if datetime.fromisoformat(e["effective_at"]) <= now)
    return {"basis": DYNAMIC_COMPLETE, "lower": lo, "upper": up, "reason": None,
            "detail": f"F&O operating range {lo}-{up} ({n} widening(s) by {now:%H:%M})"}


def resolve(store: ReferenceStore, member: dict, now: datetime, bars: list) -> dict:
    """Reference facts for one member at `now`. `bars`: today's completed bars
    (end <= now). Never raises for missing data: unknowns are explicit."""
    d = now.date()
    view = store.session(d)
    isin = member.get("isin")
    out = {"dataset_id": store.manifest["dataset_id"], "dataset_kind": store.kind,
           "session_date": d.isoformat(), "isin": isin, "series": None,
           "informational": {}, "session": view.meta or None}
    if view.status != "available":
        status, detail = "session_unavailable", view.detail
    elif not isin:
        status, detail = "no_isin", "member has no ISIN to look up"
    elif isin in view.invalid:
        status, detail = "invalid_record", view.invalid[isin]
    elif isin not in view.records:
        status, detail = "no_record", "no record for this ISIN in the session file"
    elif isin in view.corrected:
        status, detail = "corrected_after_open", "a correction published after the open changed this record"
    else:
        status, detail = "found", view.detail
    out["record_status"], out["detail"] = status, detail
    if status != "found":
        reason = R_CORRECTED if status == "corrected_after_open" else R_NO_REFERENCE
        out["circuit"] = _unknown(UNKNOWN, reason, detail)
        return out
    rec = view.records[isin]
    out["series"] = rec["series"]
    out["circuit"] = circuit(rec, d, now, bars)
    info = {"band_regime": rec["band_regime"], "fixed_band_pct": rec["fixed_band_pct"],
            "normal_market_eligible": rec["normal_market_eligible"],
            "security_status": rec["security_status"],
            "surveillance_remark": rec["surveillance_remark"],
            "published_prev_close": rec["published_prev_close"], "tick_size": rec["tick_size"]}
    if rec["band_regime"] == "dynamic_fo":
        info["dynamic_starting_range"] = {
            "lower": rec["dynamic_start_lower"], "upper": rec["dynamic_start_upper"],
            "note": "informational only: the F&O starting range is not the circuit limit"}
        info["flex_coverage"] = rec["flex_coverage"]
        info["flex_events_known_by_now"] = sum(
            1 for e in rec["flex_events"] if datetime.fromisoformat(e["effective_at"]) <= now)
    out["informational"] = info
    return out
