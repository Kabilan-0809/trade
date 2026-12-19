"""Strategy LSRR: Level Sweep -> Reclaim Reversal (pure; spec lsrr@N). Research only, never a trading approval.

Levels, known at decision time T and never revised:
  PDH / PDL  high / low of the immediately preceding session's complete 5-minute bars (the full 09:15-15:25
             grid); that session is prev["day"] from the session context, never inferred from the bars;
  ORH / ORL  high / low of today's 09:15, 09:20 and 09:25 bars, all complete; available only from T = 09:30.
Zone half-width w = max(zone_atr_mult x ATR14(5m) at T, zone_min_ticks x tick).
Long (support L in {PDL, ORL}), on the completed signal bar [T-5, T):
  approach  the previous completed 5-minute bar closed above L - w (price came from above / inside the zone);
            for the 09:15 signal bar that is the previous session's last bar
  sweep     low < L - w
  reclaim   close > L
  geometry  (close - low) / (high - low) >= min_close_location (upper 30 %)
  volume    v1: relative volume (existing indicator: today's cumulative volume to T vs the same time of day
            over rvol_lookback_sessions sessions) >= min_relative_volume.
            v2: signal_candle_rvol = the signal candle's own volume / the mean volume of the SAME 5-minute slot
            over the previous rvol_lookback_sessions valid sessions >= min_relative_volume. The cumulative
            session RVOL is reported only as the diagnostic cumulative_session_rvol, never as a rule.
  plus common.eligibility for the side, valid indicators and the strategy windows.
Short: the exact mirror on resistance {PDH, ORH}.
Level choice and duplicates:
  v1: the geometry-ok level nearest the close is chosen first; if that (session, level, side) already gave a
      complete qualifying signal earlier this session, the decision is a duplicate (no fallback).
  v2: duplicates are tracked per level (PDH, PDL, ORH, ORL). Every swept level is evaluated against every
      rule (relative volume and eligibility included); levels already consumed this session are excluded;
      the nearest remaining qualifying level is chosen (ties: level name). A level is consumed only by an
      emitted signal (every rule passed and it was the selected level); consumption is recomputed from the
      bars available at each earlier decision time, so no state is kept.
Exits (price-distance rules, never a change to portfolio risk): stop initial_stop_pct from the actual entry,
fixed target target_pct; trailing stop: every trail_step_pct of maximum favourable excursion advances the
stop by trail_step_pct, never backwards, always short of the target. update_stop() proposes; the simulator
validates, applies it from the NEXT 1-minute bar and executes stops/targets with its existing rules.
Tick size (audit M1): a per-instrument reference is used only with explicit provenance: verified True, a
recognised point-in-time source, units exactly 'INR', an effective date on or before the session (and not
expired), and a sane positive value in whole paise. Anything else, including the current Upstox instrument
master, falls back to the spec's labelled assumption (or a rejection); units are never inferred or converted.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta

from .. import indicators as IND
from . import common as C

STRATEGY_ID = "lsrr"
ACCEPTS_TICK = True                        # receives the optional validated per-instrument tick record
HAS_STOP_UPDATE = True                     # the simulator calls update_stop after every completed 1-minute bar
REQUIRES_EXECUTION_ENTRY_FILL = "next_1m_open_after_decision"
SUPPORT = ("PDL", "ORL")
RESISTANCE = ("PDH", "ORH")
OPENING_RANGE_STARTS = ("09:15", "09:20", "09:25")
OR_READY = "09:30"
SESSION_GRID_BARS = 75                     # 09:15 .. 15:25 on the 5-minute grid
_EPS = 1e-9
# M1: the only sources accepted as point-in-time tick-size references. None of them exists in this repository
# today; the Upstox instrument master (current, unit unverified) is deliberately not one of them.
TICK_REFERENCE_SOURCES = ("NSE_SECURITY_MASTER_POINT_IN_TIME", "NSE_TICK_SIZE_CIRCULAR")
TICK_REFERENCE_UNITS = "INR"
TICK_REFERENCE_RANGE = (0.01, 1.0)         # rupees; outside this the value is treated as invalid


# ------------------------------------------------------------------ helpers

def _check(spec: dict, mode: str, t: datetime) -> None:
    if spec.get("id") != STRATEGY_ID:
        raise C.StrategyInputError(f"spec {spec.get('id')!r} is not {STRATEGY_ID}")
    C.check_mode(mode)
    if not C.is_decision_time(t):
        raise C.StrategyInputError(f"{t} is not the close of a completed 5-minute bar")


def bp(pct: float) -> int:
    """A percentage as integer basis points (0.1 % -> 10). Spec values are validated to whole basis points."""
    return int(round(pct * 100))


def floor_tick(x: float, tick: float) -> float:
    return round(math.floor(x / tick + _EPS) * tick, 10)


def ceil_tick(x: float, tick: float) -> float:
    return round(math.ceil(x / tick - _EPS) * tick, 10)


def _iso_day(x):
    """A calendar date from a date or an exact 'YYYY-MM-DD' string; None otherwise (datetimes are refused)."""
    if isinstance(x, datetime):
        return None
    if isinstance(x, date):
        return x
    if isinstance(x, str) and len(x) == 10:
        try:
            return date.fromisoformat(x)
        except ValueError:
            return None
    return None


def tick_reference_problem(tick, session_day) -> str | None:
    """Why a tick-size reference may NOT be used for `session_day`, or None when its provenance is complete:
    verified is True, source recognised, units exactly 'INR' (never inferred or converted), effective_from on or
    before the session (effective_to, if given, not before it), value finite, in range and in whole paise."""
    if tick is None:
        return "no tick-size reference supplied"
    if not isinstance(tick, dict):
        return "tick-size reference is not a record"
    if tick.get("verified") is not True:
        return "reference not verified"
    src = tick.get("source")
    if not src:
        return "reference source missing"
    if src not in TICK_REFERENCE_SOURCES:
        return f"reference source {src!r} not recognised (accepted: {', '.join(TICK_REFERENCE_SOURCES)})"
    u = tick.get("units")
    if u is None or u == "":
        return "reference units missing"
    if u != TICK_REFERENCE_UNITS:
        return f"reference units {u!r} not accepted (only {TICK_REFERENCE_UNITS!r}; rupees/paise never inferred)"
    v = tick.get("value")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return "reference value is not a finite number"
    lo, hi = TICK_REFERENCE_RANGE
    if not (lo - _EPS <= v <= hi + _EPS):
        return f"reference value {v} outside the sane range [{lo}, {hi}] (non-positive or implausible)"
    if abs(v * 100 - round(v * 100)) > 1e-6:
        return f"reference value {v} is not a whole number of paise"
    sd = _iso_day(session_day)
    if sd is None:
        return "trading session day unknown"
    ef = _iso_day(tick.get("effective_from"))
    if ef is None:
        return "reference effective_from missing or not a 'YYYY-MM-DD' date"
    if ef > sd:
        return f"reference effective_from {ef} is after the session {sd}"
    if tick.get("effective_to") is not None:
        et = _iso_day(tick["effective_to"])
        if et is None:
            return "reference effective_to not a 'YYYY-MM-DD' date"
        if et < sd:
            return f"reference effective_to {et} is before the session {sd}"
    return None


def resolve_tick(tick: dict | None, spec: dict, session_day=None) -> dict:
    """{'value', 'source', 'verified', 'label', 'reference_rejected', ...} or {'value': None, 'reason'}.
    A reference with complete provenance (tick_reference_problem) wins and is marked verified; otherwise the
    spec's assumption, always labelled TICK SIZE ASSUMED and never marked verified, or a rejection when the
    spec says so. Invalid or ambiguous references fall back safely; the reason is kept."""
    ts = spec["tick_size"]
    why = tick_reference_problem(tick, session_day)
    if why is None:
        return {"value": float(tick["value"]), "source": tick["source"], "verified": True,
                "units": TICK_REFERENCE_UNITS, "effective_from": _iso_day(tick["effective_from"]).isoformat(),
                "label": None, "reference_rejected": None}
    if ts["on_missing"] == "assume_labelled":
        v = float(ts["assumed_value"])
        return {"value": v, "source": "assumed", "verified": False,
                "label": f"TICK SIZE ASSUMED {v} (no validated point-in-time reference)",
                "reference_rejected": why}
    return {"value": None, "reason": f"no validated tick size for this instrument ({why}) and the spec rejects "
                                     "assumptions"}


def _day_bars(bars_5m: list, day) -> list:
    return [b for b in bars_5m if b.start.astimezone(C.IST).date() == day]


def expected_previous_day(prev: dict | None):
    """The immediately preceding session from the session/previous-close context (`prev["day"]`, set from the
    session calendar by the input builder, never from the stock's own bars), as a date; None if absent."""
    d = (prev or {}).get("day")
    if isinstance(d, str):
        try:
            return date.fromisoformat(d[:10])
        except ValueError:
            return None
    if isinstance(d, datetime):
        return d.astimezone(C.IST).date()
    return d if isinstance(d, date) else None


def previous_session_levels(bars_5m: list, t: datetime, expected_day) -> dict:
    """PDH / PDL of the immediately preceding session `expected_day` (authoritative, from the session context).
    Fails closed when it is unknown, when the stock's latest earlier session in the bars is not that day (an
    older session is never substituted; audit C2), or unless that session has every 5-minute bar of the
    regular grid, all complete."""
    today = t.astimezone(C.IST).date()
    if not isinstance(expected_day, date) or isinstance(expected_day, datetime) or expected_day >= today:
        return {"available": False, "reason": f"expected previous session unknown or not before today ({expected_day!r})"}
    days = sorted({b.start.astimezone(C.IST).date() for b in bars_5m if b.start.astimezone(C.IST).date() < today})
    if not days:
        return {"available": False, "reason": "no previous session in the history"}
    d = days[-1]
    if d != expected_day:
        return {"available": False, "reason": f"latest session in the history is {d}, not the immediately preceding "
                                              f"session {expected_day} (no older session substituted)"}
    bars = _day_bars(bars_5m, d)
    starts = {b.start.astimezone(C.IST).strftime("%H:%M") for b in bars}
    if len(bars) != SESSION_GRID_BARS or len(starts) != SESSION_GRID_BARS or not all(b.complete for b in bars):
        return {"available": False, "reason": f"previous session {d} incomplete "
                                              f"({sum(1 for b in bars if b.complete)}/{SESSION_GRID_BARS} complete bars)"}
    return {"available": True, "day": d.isoformat(), "PDH": max(b.high for b in bars), "PDL": min(b.low for b in bars)}


def opening_range(bars_5m: list, t: datetime) -> dict:
    """ORH / ORL from today's first three 5-minute bars; only once T >= 09:30 and all three are complete."""
    tt = t.astimezone(C.IST)
    if tt.time() < C.hhmm(OR_READY):
        return {"available": False, "reason": f"opening range not complete before {OR_READY}"}
    today = {b.start.astimezone(C.IST).strftime("%H:%M"): b for b in _day_bars(bars_5m, tt.date()) if b.end <= t}
    bars = [today.get(s) for s in OPENING_RANGE_STARTS]
    if any(b is None or not b.complete for b in bars):
        return {"available": False, "reason": "opening-range bar missing or incomplete (never filled)"}
    return {"available": True, "ORH": max(b.high for b in bars), "ORL": min(b.low for b in bars)}


def _previous_bar(bars_5m: list, sig) -> object | None:
    prior = [b for b in bars_5m if b.start < sig.start]
    if not prior:
        return None
    b = max(prior, key=lambda x: x.start)
    return b if b.complete else None


def _close_location(bar, side: str) -> float | None:
    rng = bar.high - bar.low
    if not (rng > 0):
        return None
    return (bar.close - bar.low) / rng if side == "long" else (bar.high - bar.close) / rng


def _prefilter(bar, side: str, level: float, min_loc: float) -> bool:
    """Necessary conditions that need no indicator (w > 0): the bar traded through the level and closed back
    on the reclaim side. Close location, zone depth, approach and volume are then evaluated as rules."""
    if side == "long":
        return bar.low < level and bar.close > level
    return bar.high > level and bar.close < level


def _valid_volume_bar(b) -> bool:
    vals = (b.open, b.high, b.low, b.close, b.volume)
    return (bool(b.complete) and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
                                     for x in vals)
            and 0 < b.low <= min(b.open, b.close) and max(b.open, b.close) <= b.high and b.volume >= 0)


def signal_candle_rvol(bars_5m: list, t: datetime, lookback: int) -> IND.Indicator:
    """Audit M3 (v2): the signal candle's own volume divided by the mean volume of the SAME 5-minute slot
    (the signal bar's start time) over the previous `lookback` valid sessions. Only sessions strictly before
    today are used (the current session and anything later are excluded). Sessions are taken newest first;
    one without exactly one complete, sane bar at that slot is skipped and recorded. Fewer than `lookback`
    valid observations, or a zero mean, makes the value unavailable (fail closed). A zero-volume signal candle
    gives 0. Individual zero-volume reference bars are valid observations."""
    name = "signal_candle_rvol"
    today = t.astimezone(C.IST).date()
    sig = C.signal_bar(bars_5m, t)
    if sig is None:
        return IND.Indicator(name, IND.INSUFFICIENT, bars_required=lookback,
                             detail="signal bar missing or incomplete")
    if not _valid_volume_bar(sig):
        return IND.Indicator(name, IND.INVALID_INPUT, bars_required=lookback, detail="signal bar invalid")
    slot = sig.start.astimezone(C.IST).strftime("%H:%M")
    by_day: dict = {}
    for b in bars_5m:
        s = b.start.astimezone(C.IST)
        if s.date() < today:
            by_day.setdefault(s.date(), []).append(b)
    used, skipped = [], []
    for d in sorted(by_day, reverse=True):
        if len(used) == lookback:
            break
        at_slot = [b for b in by_day[d] if b.start.astimezone(C.IST).strftime("%H:%M") == slot]
        if len(at_slot) != 1:
            skipped.append(f"{d}: {'no' if not at_slot else 'more than one'} {slot} bar")
        elif not _valid_volume_bar(at_slot[0]):
            skipped.append(f"{d}: {slot} bar incomplete or invalid")
        else:
            used.append((d, float(at_slot[0].volume)))
    extra = {"slot": slot, "signal_volume": float(sig.volume), "reference_days": [d.isoformat() for d, _ in used],
             "skipped": skipped}
    if len(used) < lookback:
        return IND.Indicator(name, IND.INSUFFICIENT, bars_used=len(used), bars_required=lookback,
                             detail=f"{len(used)} valid prior observation(s) of the {slot} slot, need {lookback}",
                             extra=extra)
    mean = math.fsum(v for _, v in used) / lookback
    extra["reference_mean_volume"] = mean
    if not mean > 0:
        return IND.Indicator(name, IND.ZERO_BASELINE, bars_used=lookback, bars_required=lookback,
                             detail=f"mean {slot} volume over the reference sessions is zero", extra=extra)
    return IND.Indicator(name, IND.VALID, value=float(sig.volume) / mean, bars_used=lookback,
                         bars_required=lookback, as_of_bar=sig.start,
                         detail=f"{slot} candle volume / mean {slot} volume of the previous {lookback} valid sessions",
                         extra=extra)


def _v2(spec: dict) -> bool:
    return spec["version"] >= 2


def _indicators(bars_5m: list, t: datetime, spec: dict) -> dict:
    """The existing indicator engine (completed bars only, warm-up and gap checks included), only the
    indicators LSRR may use. v2 adds signal_candle_rvol (the entry filter) and renames the cumulative
    session RVOL to cumulative_session_rvol (diagnostic only)."""
    i = spec["indicators"]
    s = IND.prepare(bars_5m, t, 5)
    if _v2(spec):
        return {"atr": IND.wilder_atr(s, i["atr_period"], 0.01, 0),
                "signal_candle_rvol": signal_candle_rvol(bars_5m, t, i["rvol_lookback_sessions"]),
                "cumulative_session_rvol": IND.relative_volume(s, i["rvol_lookback_sessions"], 0),
                "vwap": IND.session_vwap(s, 0)}
    return {"atr": IND.wilder_atr(s, i["atr_period"], 0.01, 0),
            "rvol": IND.relative_volume(s, i["rvol_lookback_sessions"], 0),
            "vwap": IND.session_vwap(s, 0)}


# ------------------------------------------------------------------ decision

def evaluate(*, symbol: str, key: str, bars_5m: list, t: datetime, prev: dict, membership: dict,
             eligibility: C.Eligibility, spec: dict, common: dict, mode: str,
             circuit_scenario: str | None = None, tick: dict | None = None, _dedupe: bool = True,
             _consumed: dict | None = None) -> dict:
    """membership is accepted for the common contract and not used (LSRR has no top-N requirement)."""
    _check(spec, mode, t)
    e = spec["entry"]
    out = {"strategy": STRATEGY_ID, "version": spec["version"], "symbol": symbol, "key": key,
           "decision_time": t, "side": None, "signal": False, "rules": [], "rejections": [],
           "labels": [], "execution_uncertainties": [], "indicators": {}, "ranking_values": {},
           "exit_plan": None, "eligibility": None}
    win = C.window_of(t, common)
    if win is None or win not in spec["windows"]:
        out["rejections"].append(f"decision time {t:%H:%M} outside the strategy's windows {spec['windows']}")
        return out
    out["window"] = win
    if t.astimezone(C.IST).time() < C.hhmm(e["earliest_decision_time"]):
        out["rejections"].append(f"before earliest_decision_time {e['earliest_decision_time']}")
        return out
    tk = resolve_tick(tick, spec, t.astimezone(C.IST).date())
    if tk["value"] is None:
        out["rejections"].append(tk["reason"])
        return out
    bar = C.signal_bar(bars_5m, t)
    if bar is None:
        out["rejections"].append(f"signal bar {t - C.DECISION_STEP:%H:%M} missing or incomplete (no fill-in)")
        return out
    pd_, or_ = previous_session_levels(bars_5m, t, expected_previous_day(prev)), opening_range(bars_5m, t)
    levels = {}
    if pd_["available"]:
        levels.update({"PDH": pd_["PDH"], "PDL": pd_["PDL"]})
    if or_["available"]:
        levels.update({"ORH": or_["ORH"], "ORL": or_["ORL"]})
    out["levels"] = dict(levels)
    out["levels_unavailable"] = {k: v["reason"] for k, v in (("previous_session", pd_), ("opening_range", or_))
                                 if not v["available"]}
    min_loc = e["min_close_location"]
    cands = [(side, name, levels[name]) for side, names in (("long", SUPPORT), ("short", RESISTANCE))
             if side in spec["sides"] for name in names if name in levels and e["levels"][name]
             and _prefilter(bar, side, levels[name], min_loc)]
    if not cands:
        out["rejections"].append("no sweep-and-reclaim of an available level on the signal bar")
        return out
    ind = _indicators(bars_5m, t, spec)
    out["indicators"] = {r: {"status": v.status, "value": v.value} for r, v in ind.items()}
    v2 = _v2(spec)
    rv_key = "signal_candle_rvol" if v2 else "rvol"
    if v2:
        out["indicators"]["signal_candle_rvol"]["detail"] = ind["signal_candle_rvol"].detail
        out["indicators"]["cumulative_session_rvol"]["note"] = "diagnostic only; not an entry rule"
    bad = [f"{r} {ind[r].status}" for r in ("atr", rv_key) if not ind[r].valid]
    if bad:
        out["rejections"].append("indicators not valid: " + ", ".join(bad))
        return out
    atr, rvol = ind["atr"].value, ind[rv_key].value
    w = max(e["zone_atr_mult"] * atr, e["zone_min_ticks"] * tk["value"])
    pb = _previous_bar(bars_5m, bar)
    evaluated = []
    for side, name, lv in cands:
        sgn = 1 if side == "long" else -1
        boundary = lv - sgn * w
        loc = _close_location(bar, side)
        rules = [
            C.rule("approach", pb is not None and sgn * (pb.close - boundary) > 0,
                   None if pb is None else pb.close, boundary,
                   f"previous completed bar closed {'above' if side == 'long' else 'below'} the zone boundary"),
            C.rule("sweep", sgn * (boundary - (bar.low if side == "long" else bar.high)) > 0,
                   bar.low if side == "long" else bar.high, boundary,
                   f"signal bar traded {'below' if side == 'long' else 'above'} the zone boundary"),
            C.rule("reclaim", sgn * (bar.close - lv) > 0, bar.close, lv,
                   f"signal bar closed back {'above' if side == 'long' else 'below'} the level"),
            C.rule("close_location", loc is not None and loc >= min_loc, loc, min_loc,
                   f"close in the {'upper' if side == 'long' else 'lower'} part of the range"),
            C.rule("signal_candle_rvol", rvol >= e["min_relative_volume"], rvol, e["min_relative_volume"],
                   "signal candle volume / mean volume of the same 5-minute slot over the previous valid sessions")
            if v2 else
            C.rule("relative_volume", rvol >= e["min_relative_volume"], rvol, e["min_relative_volume"], "RVOL"),
        ]
        evaluated.append({"side": side, "level": name, "price": lv, "zone_half_width": w,
                          "zone": [lv - w, lv + w], "boundary": boundary, "rules": rules,
                          "geometry_ok": all(r["pass"] for r in rules[:4]), "all_ok": all(r["pass"] for r in rules)})
    tick_out = {"value": tk["value"], "source": tk["source"], "verified": tk["verified"],
                "reference_rejected": tk["reference_rejected"]}
    if v2:
        return _select_v2(out, evaluated=evaluated, bar=bar, atr=atr, rvol=rvol, ind=ind, tk=tk, tick_out=tick_out,
                          symbol=symbol, key=key, bars_5m=bars_5m, t=t, prev=prev, eligibility=eligibility,
                          spec=spec, common=common, mode=mode, circuit_scenario=circuit_scenario, tick=tick,
                          dedupe=_dedupe, consumed=_consumed)
    geo = [x for x in evaluated if x["geometry_ok"]]
    pick = min(geo or evaluated, key=lambda x: (abs(bar.close - x["price"]), x["level"]))
    side = pick["side"]
    out["side"] = side
    out["level"] = {k: pick[k] for k in ("level", "price", "zone_half_width", "zone", "boundary")}
    out["other_levels"] = [{k: x[k] for k in ("side", "level", "price", "geometry_ok")} for x in evaluated
                           if x is not pick]
    out["rules"] = pick["rules"]
    out["context"] = {"vwap": ind["vwap"].value if ind["vwap"].valid else None, "vwap_status": ind["vwap"].status,
                      "note": "session VWAP is context only; no LSRR rule uses it"}
    el = C.eligibility(side, bar.close, prev, eligibility, common, mode, circuit_scenario)
    out["eligibility"] = el
    out["labels"] = list(el["labels"]) + ([tk["label"]] if tk["label"] else [])
    out["execution_uncertainties"] = list(el["execution_uncertainties"])
    out["tick"] = tick_out
    failed = [r["rule"] for r in pick["rules"] if not r["pass"]]
    if failed:
        out["rejections"].append("rules failed: " + ", ".join(failed))
    if not el["eligible"]:
        out["rejections"].append("ineligible: " + "; ".join(el["failures"]))
    if out["rejections"]:
        return out
    if _dedupe:
        prior = earlier_complete_signal(symbol=symbol, key=key, bars_5m=bars_5m, t=t, prev=prev,
                                        eligibility=eligibility, spec=spec, common=common, mode=mode,
                                        circuit_scenario=circuit_scenario, tick=tick, side=side,
                                        level=pick["level"])
        if prior is not None:
            out["rejections"].append(f"duplicate: {side} {pick['level']} already gave a complete qualifying "
                                     f"signal at {prior:%H:%M} this session")
            out["duplicate_of"] = prior
            return out
    return _emit(out, side=side, pick=pick, el=el, bar=bar, atr=atr, rvol=rvol, tk=tk, spec=spec, t=t,
                 rank_key="relative_volume")


def _emit(out: dict, *, side, pick, el, bar, atr, rvol, tk, spec, t, rank_key) -> dict:
    sgn = 1 if side == "long" else -1
    x = spec["exits"]
    out["signal"] = True
    out["tradability"] = el["tradability"]
    out["signal_bar_close"] = bar.close
    out["entry_at"] = t + timedelta(minutes=1)
    out["entry_rule"] = ("first 1-minute open strictly after the decision time (execution@3 historical "
                         "convention; not verified live execution)")
    out["ranking_values"] = {rank_key: rvol, "reclaim_depth_atr": sgn * (bar.close - pick["price"]) / atr}
    out["exit_plan"] = {"initial_stop_pct": x["initial_stop_pct"], "target_pct": x["target_pct"],
                        "trail_step_pct": x["trail_step_pct"], "tick": tk["value"], "tick_source": tk["source"],
                        "tick_verified": tk["verified"], "atr": atr}
    return out


def _select_v2(out: dict, *, evaluated, bar, atr, rvol, ind, tk, tick_out, symbol, key, bars_5m, t, prev,
               eligibility, spec, common, mode, circuit_scenario, tick, dedupe, consumed) -> dict:
    """Audit M2 (v2): per-level duplicates with fallback. Every swept level gets a status:
    rules_failed / ineligible / duplicate / selected / not_selected (qualifying but farther). The nearest
    qualifying non-duplicate level is selected (ties: level name). Nothing ineligible or duplicated can hide
    an eligible alternative."""
    els = {s: C.eligibility(s, bar.close, prev, eligibility, common, mode, circuit_scenario)
           for s in sorted({x["side"] for x in evaluated})}
    for x in evaluated:
        el = els[x["side"]]
        failed = [r["rule"] for r in x["rules"] if not r["pass"]]
        if failed:
            x["status"], x["why"] = "rules_failed", "rules failed: " + ", ".join(failed)
        elif not el["eligible"]:
            x["status"], x["why"] = "ineligible", "ineligible: " + "; ".join(el["failures"])
        else:
            x["status"], x["why"] = "qualifying", "every rule passed and eligible"
    if dedupe and any(x["status"] == "qualifying" for x in evaluated):
        if consumed is None:
            consumed = consumed_levels(symbol=symbol, key=key, bars_5m=bars_5m, t=t, prev=prev,
                                       eligibility=eligibility, spec=spec, common=common, mode=mode,
                                       circuit_scenario=circuit_scenario, tick=tick)
        for x in evaluated:
            at = consumed.get((x["side"], x["level"]))
            if x["status"] == "qualifying" and at is not None:
                x["status"], x["duplicate_of"] = "duplicate", at
                x["why"] = (f"duplicate: {x['side']} {x['level']} already gave a complete qualifying signal at "
                            f"{at:%H:%M} this session")
    order = sorted(evaluated, key=lambda x: (abs(bar.close - x["price"]), x["level"]))
    qual = [x for x in order if x["status"] == "qualifying"]
    if qual:
        pick = qual[0]
        pick["status"], pick["why"] = "selected", "nearest qualifying non-duplicate level to the signal close"
        for x in qual[1:]:
            x["status"], x["why"] = "not_selected", f"qualifying but farther from the close than {pick['level']}"
    else:
        pick = (next((x for x in order if x["status"] == "duplicate"), None)
                or next((x for x in order if x["geometry_ok"]), None) or order[0])
    side = pick["side"]
    out["side"] = side
    out["level"] = {k: pick[k] for k in ("level", "price", "zone_half_width", "zone", "boundary")}
    out["other_levels"] = [{k: x[k] for k in ("side", "level", "price", "geometry_ok")} for x in evaluated
                           if x is not pick]
    out["candidates"] = [dict({k: x[k] for k in ("side", "level", "price", "status", "why")},
                              distance=abs(bar.close - x["price"]),
                              **({"duplicate_of": x["duplicate_of"]} if "duplicate_of" in x else {}))
                         for x in order]
    out["rules"] = pick["rules"]
    out["context"] = {"vwap": ind["vwap"].value if ind["vwap"].valid else None, "vwap_status": ind["vwap"].status,
                      "cumulative_session_rvol": ind["cumulative_session_rvol"].value
                      if ind["cumulative_session_rvol"].valid else None,
                      "note": "session VWAP and cumulative_session_rvol are context only; no LSRR rule uses them"}
    el = els[side]
    out["eligibility"] = el
    out["labels"] = list(el["labels"]) + ([tk["label"]] if tk["label"] else [])
    out["execution_uncertainties"] = list(el["execution_uncertainties"])
    out["tick"] = tick_out
    if not qual:
        out["rejections"].append("no qualifying non-duplicate level: " +
                                 "; ".join(f"{x['side']} {x['level']} {x['why']}" for x in order))
        if pick["status"] == "duplicate":
            out["duplicate_of"] = pick["duplicate_of"]
        return out
    out["selection"] = {"level": pick["level"], "side": side,
                        "reason": "nearest qualifying non-duplicate level to the signal close (ties: level name)"}
    return _emit(out, side=side, pick=pick, el=el, bar=bar, atr=atr, rvol=rvol, tk=tk, spec=spec, t=t,
                 rank_key="signal_candle_rvol")


def earliest_times(t: datetime, spec: dict) -> list[datetime]:
    """Today's decision times from earliest_decision_time up to (not including) T."""
    day = t.astimezone(C.IST).date()
    cur = datetime.combine(day, C.hhmm(spec["entry"]["earliest_decision_time"]), C.IST)
    out = []
    while cur < t:
        out.append(cur)
        cur += C.DECISION_STEP
    return out


def earlier_complete_signal(*, symbol, key, bars_5m, t, prev, eligibility, spec, common, mode, circuit_scenario,
                            tick, side, level) -> datetime | None:
    """The earliest earlier decision time today at which the SAME side and level produced a complete
    qualifying signal (every rule, relative volume and eligibility included), or None."""
    min_loc = spec["entry"]["min_close_location"]
    for tp in earliest_times(t, spec):
        bars = [b for b in bars_5m if b.end <= tp]
        sb = C.signal_bar(bars, tp)
        if sb is None:
            continue
        lv = None
        if level in ("PDH", "PDL"):
            p = previous_session_levels(bars, tp, expected_previous_day(prev))
            lv = p.get(level) if p["available"] else None
        else:
            o = opening_range(bars, tp)
            lv = o.get(level) if o["available"] else None
        if lv is None or not _prefilter(sb, side, lv, min_loc):
            continue
        d = evaluate(symbol=symbol, key=key, bars_5m=bars, t=tp, prev=prev, membership={}, eligibility=eligibility,
                     spec=spec, common=common, mode=mode, circuit_scenario=circuit_scenario, tick=tick,
                     _dedupe=False)
        if d["signal"] and d["side"] == side and d["level"]["level"] == level:
            return tp
    return None


def consumed_levels(*, symbol, key, bars_5m, t, prev, eligibility, spec, common, mode, circuit_scenario,
                    tick) -> dict:
    """v2: {(side, level): first decision time} of the levels consumed earlier today, walking today's earlier
    decision times forward. A level is consumed only when an emitted signal selected it (every rule passed,
    eligibility included). Each earlier decision is recomputed from the bars available then, with the
    consumption known at that time, so the result matches what the strategy emitted; sessions never share it."""
    consumed: dict = {}
    for tp in earliest_times(t, spec):
        bars = [b for b in bars_5m if b.end <= tp]
        if C.signal_bar(bars, tp) is None:
            continue
        d = evaluate(symbol=symbol, key=key, bars_5m=bars, t=tp, prev=prev, membership={}, eligibility=eligibility,
                     spec=spec, common=common, mode=mode, circuit_scenario=circuit_scenario, tick=tick,
                     _consumed=dict(consumed))
        if d["signal"]:
            consumed.setdefault((d["side"], d["level"]["level"]), tp)
    return consumed


# ------------------------------------------------------------------ exits

def plan_exits(signal: dict, entry_price: float) -> dict:
    """Initial stop initial_stop_pct and fixed target target_pct from the entry price (the actual average
    fill price, slippage included, when called at the fill). Rounded conservatively to the decision's tick:
    the stop away from the price (never tighter than the rule), the target away from the price (never
    easier to reach than the rule)."""
    if not signal.get("signal"):
        raise C.StrategyInputError("plan_exits needs an accepted signal")
    if not (entry_price > 0):
        return {"accepted": False, "reason": "non-positive entry"}
    p = signal["exit_plan"]
    tick, long = p["tick"], signal["side"] == "long"
    s_bp, t_bp = bp(p["initial_stop_pct"]), bp(p["target_pct"])
    if long:
        stop = floor_tick(entry_price * (1 - s_bp / 10_000), tick)
        target = ceil_tick(entry_price * (1 + t_bp / 10_000), tick)
    else:
        stop = ceil_tick(entry_price * (1 + s_bp / 10_000), tick)
        target = floor_tick(entry_price * (1 - t_bp / 10_000), tick)
    risk = (entry_price - stop) if long else (stop - entry_price)
    if not (risk > 0) or stop <= 0 or target <= 0:
        return {"accepted": False, "reason": "non-positive risk, stop or target"}
    reward = (target - entry_price) if long else (entry_price - target)
    return {"accepted": True, "entry": entry_price, "stop": stop, "target": target, "risk_per_share": risk,
            "reward_r": reward / risk}


def trailing_stop(*, side: str, entry_price: float, favourable: float, target: float, tick: float,
                  initial_stop_pct: float, trail_step_pct: float) -> float:
    """The rule's stop for a maximum favourable price `favourable` (long: highest high, short: lowest low)
    since entry. Steps are counted in whole basis points so floating-point noise never adds or drops a step.
    Capped one tick short of the target."""
    long = side == "long"
    mfe_bp = math.floor(((favourable / entry_price - 1) if long else (1 - favourable / entry_price)) * 10_000 + _EPS)
    step = bp(trail_step_pct)
    steps = max(0, mfe_bp) // step
    stop_bp = -bp(initial_stop_pct) + steps * step
    if long:
        stop = floor_tick(entry_price * (1 + stop_bp / 10_000), tick)
        return min(stop, round(target - tick, 10))
    stop = ceil_tick(entry_price * (1 - stop_bp / 10_000), tick)
    return max(stop, round(target + tick, 10))


def update_stop(*, side: str, entry_price: float, current_stop: float, target: float, bars_1m: list,
                decision: dict, spec: dict) -> float | None:
    """Optional stop-update hook (called by the simulator after each completed 1-minute bar s, with the
    position's completed bars from its entry bar through s). Returns a proposed stop that is strictly more
    protective than the current one, or None. The simulator validates it and activates it from bar s+1.
    Only bars that traded count: a zero-volume bar never contributes its high / low (audit C1)."""
    traded = [b for b in bars_1m if b.volume > 0]
    if not traded:
        return None
    x, tick = spec["exits"], decision["exit_plan"]["tick"]
    fav = max(b.high for b in traded) if side == "long" else min(b.low for b in traded)
    new = trailing_stop(side=side, entry_price=entry_price, favourable=fav, target=target, tick=tick,
                        initial_stop_pct=x["initial_stop_pct"], trail_step_pct=x["trail_step_pct"])
    better = new > current_stop if side == "long" else new < current_stop
    return new if better else None


def bar_exit(*, entry_time: datetime, t: datetime, spec: dict, common: dict) -> dict:
    """Only the common session square-off (15:10); LSRR has no time exit."""
    if not C.is_decision_time(t):
        raise C.StrategyInputError(f"{t} is not a decision time")
    if t.astimezone(C.IST).time() >= C.hhmm(common["square_off"]):
        return {"exit": True, "reason": "square_off", "at": t}
    return {"exit": False}
