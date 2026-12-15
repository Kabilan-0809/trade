"""Shared, pure building blocks for the strategy modules (Phase 3).

No I/O, no clock, no market-data access: every input is passed in, so the same
code serves historical replay, backtests and (later) paper trading. All times
are IST datetimes supplied by the caller.

Modes: "historical" (replay / backtest) and "paper". There is no live mode here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from ..clock import IST
from ..indicators import compute
from ..marketdata.models import Candle

MODES = ("historical", "paper")
PASS_STATES = ("VERIFIED", "RESTRICTED")   # restriction known and permits the trade
UNKNOWN_STATES = ("UNKNOWN", "UNVERIFIED")
BLOCKED = "BLOCKED"
STATES = PASS_STATES + UNKNOWN_STATES + (BLOCKED,)
SESSION_OPEN = time(9, 15)
DECISION_STEP = timedelta(minutes=5)

# Restriction controls per scope. Common controls apply to both sides.
COMMON_CONTROLS = ("series", "suspension", "mis")
SIDE_CONTROLS = {"long": ("surveillance_long",), "short": ("surveillance_short", "short_selling")}

TRADABILITY_VERIFIED = "VERIFIED"
TRADABILITY_ASSUMED = "ASSUMED"


class StrategyInputError(ValueError):
    """Inputs that make a decision impossible (wrong mode, off-grid time, bad spec)."""


def hhmm(s: str) -> time:
    return time(int(s[:2]), int(s[3:]))


def check_mode(mode: str) -> None:
    if mode not in MODES:
        raise StrategyInputError(f"mode {mode!r} not supported (only {MODES}; no live mode)")


def is_decision_time(t: datetime) -> bool:
    """T is the close of a completed 5-minute bar of the regular session."""
    t = t.astimezone(IST)
    o = datetime.combine(t.date(), SESSION_OPEN, IST)
    return t > o and (t - o) % DECISION_STEP == timedelta(0) and t.second == 0 and t.microsecond == 0


def window_of(t: datetime, common: dict) -> str | None:
    """Name of the time window holding decision time T (start <= T < end), or None."""
    tt = t.astimezone(IST).time()
    for name, w in common["windows"].items():
        if hhmm(w["start"]) <= tt < hhmm(w["end"]):
            return name
    return None


def rule(name: str, ok: bool, value=None, threshold=None, text: str = "") -> dict:
    return {"rule": name, "pass": bool(ok), "value": value, "threshold": threshold, "text": text}


# ------------------------------------------------------------------ indicators

def indicator_cfg(spec: dict) -> dict:
    i = spec["indicators"]
    return {"interval_minutes": 5, "ema_fast": i["ema_fast"], "ema_slow": i["ema_slow"],
            "atr_period": i["atr_period"], "rvol_lookback_sessions": i["rvol_lookback_sessions"],
            "er_periods": i["er_periods"], "er_cross_sessions": i["er_cross_sessions"],
            "ema_slope_bars": i["ema_slope_bars"], "vwap_cross_lookback": i["vwap_cross_lookback"],
            "seed_weight_tolerance": 0.01, "max_missing_bars": 0}


def indicator_names(spec: dict) -> dict[str, str]:
    i = spec["indicators"]
    return {"ema_fast": f"ema_{i['ema_fast']}", "ema_slow": f"ema_{i['ema_slow']}", "vwap": "vwap",
            "atr": f"atr_{i['atr_period']}", "rvol": "relative_volume",
            "er": f"efficiency_ratio_{i['er_periods']}",
            "slope": f"ema_{i['ema_slow']}_slope_{i['ema_slope_bars']}",
            "crossings": f"vwap_crossings_{i['vwap_cross_lookback']}"}


def indicators_at(bars_5m: list[Candle], t: datetime, spec: dict) -> dict:
    """The existing engine's indicators as of T, by role (ema_fast, vwap, ...)."""
    res = compute(bars_5m, t, indicator_cfg(spec))
    names = indicator_names(spec)
    return {role: res["indicators"][n] for role, n in names.items()}


def completed_today(bars_5m: list[Candle], t: datetime) -> list[Candle]:
    """Today's completed 5-minute bars up to T (ordered; no gaps filled)."""
    d = t.astimezone(IST).date()
    return [b for b in bars_5m if b.start.date() == d and b.complete and b.end <= t]


def signal_bar(bars_5m: list[Candle], t: datetime) -> Candle | None:
    want = t - DECISION_STEP
    for b in reversed(bars_5m):
        if b.start == want:
            return b if b.complete else None
        if b.start < want:
            return None
    return None


# ------------------------------------------------------------------ previous close (Q4)

def previous_close(daily_close: float | None, prev_session_1m: list[Candle] | None, prev_day: date | None,
                   common: dict) -> dict:
    """Validated previous regular-session close (Upstox daily close), cross-checked against the
    previous session's valid 1-minute bars from `cross_check_from` to the close. NSE's official close
    is a weighted average of the last 30 minutes, so it must lie inside that range (+/- tolerance).

    status: "ok" (cross-checked), "unchecked" (no valid 1-minute bars; usable, labelled),
    "quarantined" (sources disagree; never substituted), "missing"."""
    if daily_close is None or not (daily_close > 0):
        return {"status": "missing", "value": None, "day": prev_day,
                "detail": "no valid previous-session daily close"}
    if common["version"] < 2:
        return {"status": "unchecked", "value": daily_close, "day": prev_day,
                "detail": "common v1 has no cross-check rule"}
    pc = common["previous_close"]
    frm = hhmm(pc["cross_check_from"])
    bars = [b for b in (prev_session_1m or [])
            if prev_day is not None and b.start.date() == prev_day and b.start.time() >= frm
            and b.complete and b.is_sane()]
    if not bars:
        return {"status": "unchecked", "value": daily_close, "day": prev_day,
                "detail": "previous close NOT cross-checked: no valid 1-minute bars from "
                          f"{pc['cross_check_from']} of {prev_day}"}
    lo, hi = min(b.low for b in bars), max(b.high for b in bars)
    tol = daily_close * pc["tolerance_pct"] / 100.0
    inside = lo - tol <= daily_close <= hi + tol
    detail = (f"daily close {daily_close} vs 1-minute range {lo}..{hi} from {pc['cross_check_from']} "
              f"(+/- {pc['tolerance_pct']} %, {len(bars)} bars)")
    if inside:
        return {"status": "ok", "value": daily_close, "day": prev_day, "detail": detail,
                "range": [lo, hi]}
    return {"status": "quarantined", "value": None, "day": prev_day, "range": [lo, hi],
            "rejected_value": daily_close,
            "detail": "previous close QUARANTINED: daily close outside the last-30-minute range; " + detail}


def session_change_pct(close: float, prev: dict) -> float | None:
    if prev["status"] not in ("ok", "unchecked"):
        return None
    return (close - prev["value"]) / prev["value"] * 100.0


# ------------------------------------------------------------------ eligibility (Q1)

@dataclass
class Eligibility:
    """Per-stock evidence for one session. `restrictions` maps a control name to
    {"state": one of STATES, "dated": bool, "source": str}. `dated` means the evidence was
    published for this session (never today's file applied to a past date)."""
    avg_daily_traded_value: float | None
    restrictions: dict = field(default_factory=dict)
    circuit: dict | None = None          # {"lower": float, "upper": float, "source": str} or None


def _control(name: str, ev: dict | None, mode: str, side: str, policy: str, label: str) -> dict:
    """One restriction control under the mode / historical policy."""
    state = (ev or {}).get("state", "UNKNOWN")
    if state not in STATES:
        state = "UNKNOWN"
    dated = bool((ev or {}).get("dated"))
    src = (ev or {}).get("source")
    base = {"control": name, "state": state, "source": src, "dated": dated}
    if state == BLOCKED:
        return dict(base, outcome="reject", detail=f"{name} BLOCKED")
    known = state in PASS_STATES and (dated or mode == "paper")
    if known:
        return dict(base, outcome="pass", tradability=TRADABILITY_VERIFIED)
    why = (f"{name} {state}" if state in UNKNOWN_STATES
           else f"{name} {state} but not dated for this session (current evidence is never applied to the past)")
    if mode == "paper" or policy == "fail_closed":
        return dict(base, outcome="reject", detail=why + " (fail closed)")
    if policy == "assumed_eligible_labelled" or (policy == "longs_assumed_shorts_rejected" and side == "long"):
        return dict(base, outcome="pass", tradability=TRADABILITY_ASSUMED, detail=f"{why}: {label}")
    return dict(base, outcome="reject",
                detail=why + (": no dated short-selling eligibility evidence" if name == "short_selling"
                              else ": shorts need dated evidence") + " (historical short rejected)")


CIRCUIT_SCENARIOS = ("strict", "exploratory")


def eligibility(side: str, close: float, prev: dict, el: Eligibility, common: dict, mode: str,
                circuit_scenario: str | None = None) -> dict:
    """Common + side eligibility at T. Never reports ASSUMED tradability as VERIFIED.
    circuit_scenario (historical, common v3+; required): "strict" excludes a session without
    verified circuit limits; "exploratory" analyses it under the UNVERIFIED CIRCUIT-LIMIT ASSUMPTION.
    Paper mode always rejects missing limits.
    Returns {"eligible", "tradability", "circuit_status", "failures", "labels",
             "execution_uncertainties", "controls"}."""
    check_mode(mode)
    v3 = common["version"] >= 3
    if mode == "historical" and v3 and circuit_scenario not in CIRCUIT_SCENARIOS:
        raise StrategyInputError(f"historical runs must name a circuit scenario {CIRCUIT_SCENARIOS}")
    if mode == "paper" and circuit_scenario is not None:
        raise StrategyInputError("paper mode has no circuit scenario (missing limits always fail closed)")
    if side not in ("long", "short"):
        raise StrategyInputError(f"side {side!r}")
    cfg = common["eligibility"]
    policy = common["historical_eligibility_policy"]
    label = common.get("tradability_assumption_label", "UNVERIFIED HISTORICAL TRADABILITY ASSUMPTION")
    failures, labels, unc = [], [], []
    if close < cfg["min_price"]:
        failures.append(f"price {close} < min_price {cfg['min_price']}")
    adtv = el.avg_daily_traded_value
    if adtv is None:
        failures.append("average daily traded value unavailable")
    elif adtv < cfg["min_avg_daily_traded_value"]:
        failures.append(f"average daily traded value {adtv:.0f} < {cfg['min_avg_daily_traded_value']:.0f}")
    if prev["status"] == "quarantined":
        failures.append(prev["detail"])
    elif prev["status"] == "missing":
        failures.append(prev["detail"])
    elif prev["status"] == "unchecked":
        labels.append(prev["detail"])
    controls = [_control(n, el.restrictions.get(n), mode, side, policy, label)
                for n in COMMON_CONTROLS + SIDE_CONTROLS[side]]
    for c in controls:
        if c["outcome"] == "reject":
            failures.append(c["detail"])
    assumed = [c for c in controls if c["outcome"] == "pass" and c["tradability"] == TRADABILITY_ASSUMED]
    if assumed:
        labels.append(f"{label}: " + ", ".join(c["control"] for c in assumed))
    room = cfg["min_circuit_room_pct"]
    circuit_status = "verified"
    if el.circuit is None or el.circuit.get("lower") is None or el.circuit.get("upper") is None:
        if mode == "paper":
            failures.append("circuit limits unavailable (fail closed)")
            circuit_status = "rejected_missing"
        elif v3 and circuit_scenario == "strict":
            failures.append("circuit limits unverified for this session: EXCLUDED (strict circuit scenario)")
            circuit_status = "excluded_unverified"
        else:
            clabel = common.get("circuit_assumption_label", "UNVERIFIED CIRCUIT-LIMIT ASSUMPTION")
            unc.append(f"{clabel}: circuit limits unverified for this session; executability of entry and "
                       "exits is uncertain")
            if v3:
                labels.append(clabel)
            circuit_status = "assumed_unverified"
    else:
        lo, hi = el.circuit["lower"], el.circuit["upper"]
        up = (hi - close) / close * 100.0
        dn = (close - lo) / close * 100.0
        if min(up, dn) < room:
            failures.append(f"circuit room {min(up, dn):.2f} % < {room} % (bands {lo}-{hi})")
            circuit_status = "insufficient_room"
    eligible = not failures
    trad = None
    if eligible:
        # assumed restrictions OR assumed circuit limits: never reported as verified
        trad = TRADABILITY_ASSUMED if assumed or circuit_status == "assumed_unverified" else TRADABILITY_VERIFIED
    return {"side": side, "eligible": eligible, "tradability": trad, "circuit_status": circuit_status,
            "circuit_scenario": circuit_scenario, "failures": failures,
            "labels": labels, "execution_uncertainties": unc, "controls": controls}


def circuit_counts(records: list[dict]) -> dict:
    """Separate counts for reports: signals that passed every rule except possibly the circuit
    check, split by circuit status. Assumption-dependent trades are never counted as verified."""
    out = {"verified_circuit": 0, "excluded_unverified_circuit": 0, "assumption_dependent_circuit": 0,
           "insufficient_circuit_room": 0}
    m = {"verified": "verified_circuit", "excluded_unverified": "excluded_unverified_circuit",
         "assumed_unverified": "assumption_dependent_circuit", "insufficient_room": "insufficient_circuit_room"}
    for r in records:
        el = r.get("eligibility")
        if not el or el.get("circuit_status") not in m:
            continue
        others = [f for f in el["failures"] if "circuit" not in f]
        rules_ok = all(x["pass"] for x in r.get("rules", []))
        if rules_ok and not others:
            out[m[el["circuit_status"]]] += 1
    return out


# ------------------------------------------------------------------ ranking (Q5)

def rank_universe(rows: list[dict], top_n: int) -> dict:
    """rows: {"symbol", "key", "change_pct" (None = unranked)}. Gainers: change > 0, descending;
    losers: change < 0, ascending. Ties: symbol, then instrument key. Returns ranks by key."""
    ranked = [r for r in rows if r.get("change_pct") is not None]
    gain = sorted((r for r in ranked if r["change_pct"] > 0),
                  key=lambda r: (-r["change_pct"], r["symbol"], r["key"]))[:top_n]
    lose = sorted((r for r in ranked if r["change_pct"] < 0),
                  key=lambda r: (r["change_pct"], r["symbol"], r["key"]))[:top_n]
    return {"gainers": {r["key"]: i + 1 for i, r in enumerate(gain)},
            "losers": {r["key"]: i + 1 for i, r in enumerate(lose)},
            "unranked": sorted(r["key"] for r in rows if r.get("change_pct") is None)}


def rank_candidates(signals: list[dict], order: list[str]) -> list[dict]:
    """Lexicographic: each ranking key descending in the configured priority order, then symbol,
    then instrument key (ascending). Signals lacking a ranking value are refused."""
    for s in signals:
        for k in order:
            v = s["ranking_values"].get(k)
            if v is None or v != v:
                raise StrategyInputError(f"{s['symbol']}: ranking value {k!r} missing")
    out = sorted(signals, key=lambda s: tuple(-s["ranking_values"][k] for k in order) + (s["symbol"], s["key"]))
    return [dict(s, rank=i + 1) for i, s in enumerate(out)]


# ------------------------------------------------------------------ holding time

def bars_held(entry_time: datetime, t: datetime) -> int:
    """Completed 5-minute grid intervals since entry (time elapses even when bars are missing)."""
    if t <= entry_time:
        return 0
    return int((t - entry_time) // DECISION_STEP)


def common_exit(entry_time: datetime, t: datetime, time_exit_bars: int, common: dict) -> dict | None:
    """Square-off and time exit, evaluated at decision time T (fill at the 1-minute open at T)."""
    if t.astimezone(IST).time() >= hhmm(common["square_off"]):
        return {"exit": True, "reason": "square_off", "at": t}
    n = bars_held(entry_time, t)
    if n >= time_exit_bars:
        return {"exit": True, "reason": "time_exit", "at": t, "bars_held": n}
    return None
