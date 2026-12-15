"""Strategy A: momentum continuation (pure; spec momentum_continuation@N).

evaluate()      signal at decision time T from completed 5-minute bars
plan_exits()    stop and target from the ACTUAL entry price
bar_exit()      exits decided on completed 5-minute bars (time, square-off, variants)
Intrabar stop/target fills on 1-minute bars belong to the execution simulator (Phase 5).
"""

from __future__ import annotations

from datetime import datetime

from . import common as C

STRATEGY_ID = "momentum_continuation"


def _check(spec: dict, common: dict, mode: str, t: datetime) -> None:
    if spec.get("id") != STRATEGY_ID:
        raise C.StrategyInputError(f"spec {spec.get('id')!r} is not {STRATEGY_ID}")
    C.check_mode(mode)
    if not C.is_decision_time(t):
        raise C.StrategyInputError(f"{t} is not the close of a completed 5-minute bar")


def evaluate(*, symbol: str, key: str, bars_5m: list, t: datetime, prev: dict, membership: dict,
             eligibility: C.Eligibility, spec: dict, common: dict, mode: str,
             circuit_scenario: str | None = None) -> dict:
    """membership: output of common.rank_universe at T. Returns a decision record with every rule."""
    _check(spec, common, mode, t)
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
    earliest = e.get("earliest_decision_time")
    if earliest and t.time() < C.hhmm(earliest):
        out["rejections"].append(f"before earliest_decision_time {earliest} (current-session warm-up)")
        return out
    in_g, in_l = key in membership["gainers"], key in membership["losers"]
    if e["require_top_n"] and not (in_g or in_l):
        out["rejections"].append(f"not among the top {common['universe']['top_n']} gainers or losers")
        return out
    side = "long" if in_g else "short"
    out["side"] = side
    if side not in spec["sides"]:
        out["rejections"].append(f"side {side} not enabled by the spec (sides {spec['sides']})")
        return out
    out["top_rank"] = membership["gainers" if in_g else "losers"][key]
    bar = C.signal_bar(bars_5m, t)
    if bar is None:
        out["rejections"].append(f"signal bar {t - C.DECISION_STEP:%H:%M} missing or incomplete (no fill-in)")
        return out
    ind = C.indicators_at(bars_5m, t, spec)
    out["indicators"] = {r: {"status": v.status, "value": v.value} for r, v in ind.items()}
    bad = [f"{r} {v.status}" for r, v in ind.items() if not v.valid]
    if bad:
        out["rejections"].append("indicators not valid: " + ", ".join(bad))
        return out
    v = {r: x.value for r, x in ind.items()}
    close = bar.close
    chg = C.session_change_pct(close, prev)
    if chg is None:
        out["rejections"].append(f"no session change: previous close {prev['status']}")
        return out
    sgn = 1 if side == "long" else -1
    sep = sgn * (v["ema_fast"] - v["ema_slow"])
    rules = [
        C.rule("ema_direction", sgn * (v["ema_fast"] - v["ema_slow"]) > 0, v["ema_fast"], v["ema_slow"],
               f"EMA{spec['indicators']['ema_fast']} {'>' if side == 'long' else '<'} EMA{spec['indicators']['ema_slow']}"),
        C.rule("close_vs_vwap", (not e["require_close_vs_vwap"]) or sgn * (close - v["vwap"]) > 0, close, v["vwap"],
               f"close {'>' if side == 'long' else '<'} session VWAP"),
        C.rule("ema_slow_slope", sgn * v["slope"] > e["min_ema_slow_slope"], v["slope"], e["min_ema_slow_slope"],
               f"EMA{spec['indicators']['ema_slow']} {'rising' if side == 'long' else 'falling'} over "
               f"{spec['indicators']['ema_slope_bars']} bars"),
        C.rule("ema_separation_atr", sep >= e["min_ema_separation_atr"] * v["atr"], sep / v["atr"],
               e["min_ema_separation_atr"], "EMA separation >= k x ATR"),
        C.rule("relative_volume", v["rvol"] >= e["min_relative_volume"], v["rvol"], e["min_relative_volume"], "RVOL"),
        C.rule("efficiency_ratio", v["er"] >= e["min_efficiency_ratio"], v["er"], e["min_efficiency_ratio"], "ER"),
        C.rule("vwap_crossings", v["crossings"] <= e["max_vwap_crossings"], v["crossings"],
               e["max_vwap_crossings"], "VWAP crossings (today only)"),
        C.rule("session_direction", (not e["require_session_direction"]) or sgn * chg > 0, chg, 0.0,
               f"session change {'positive' if side == 'long' else 'negative'}"),
    ]
    out["rules"] = rules
    out["session_change_pct"] = chg
    el = C.eligibility(side, close, prev, eligibility, common, mode, circuit_scenario)
    out["eligibility"] = el
    out["labels"] = list(el["labels"])
    out["execution_uncertainties"] = list(el["execution_uncertainties"])
    failed = [r["rule"] for r in rules if not r["pass"]]
    if failed:
        out["rejections"].append("rules failed: " + ", ".join(failed))
    if not el["eligible"]:
        out["rejections"].append("ineligible: " + "; ".join(el["failures"]))
    if out["rejections"]:
        return out
    out["signal"] = True
    out["tradability"] = el["tradability"]
    out["signal_bar_close"] = close
    out["entry_at"] = t                      # the 1-minute bar starting at T: next available open
    out["entry_rule"] = "next_1m_open_at_or_after_decision_time (never the signal bar's close)"
    out["ranking_values"] = {"abs_change_pct": abs(chg), "relative_volume": v["rvol"],
                             "ema_separation_atr": sep / v["atr"]}
    out["exit_plan"] = {"atr": v["atr"], "stop_atr": spec["exits"]["stop_atr"],
                        "target_r": spec["exits"]["target_r"], "time_exit_bars": spec["exits"]["time_exit_bars"]}
    return out


def plan_exits(signal: dict, entry_price: float) -> dict:
    """Stop = entry -/+ stop_atr x ATR(at signal); target = entry +/- target_r x R."""
    if not signal.get("signal"):
        raise C.StrategyInputError("plan_exits needs an accepted signal")
    p = signal["exit_plan"]
    risk = p["stop_atr"] * p["atr"]
    if not (risk > 0) or not (entry_price > 0):
        return {"accepted": False, "reason": "non-positive risk or entry"}
    sgn = 1 if signal["side"] == "long" else -1
    stop = entry_price - sgn * risk
    target = entry_price + sgn * p["target_r"] * risk
    if stop <= 0:
        return {"accepted": False, "reason": "stop at or below zero"}
    return {"accepted": True, "entry": entry_price, "stop": stop, "target": target, "risk_per_share": risk,
            "reward_r": p["target_r"]}


def bar_exit(*, side: str, entry_time: datetime, bars_5m: list, t: datetime, spec: dict, common: dict) -> dict:
    """Exit decision at decision time T on completed 5-minute bars; the fill is the 1-minute open at T.
    Baseline: square-off 15:10 and the 12-bar time exit. Variants (experiments only):
    opposite_ema_cross, close_cross_ema_fast."""
    if not C.is_decision_time(t):
        raise C.StrategyInputError(f"{t} is not a decision time")
    x = spec["exits"]
    hit = C.common_exit(entry_time, t, x["time_exit_bars"], common)
    if hit:
        return hit
    if not (x["opposite_ema_cross"] or x["close_cross_ema_fast"]):
        return {"exit": False}
    ind = C.indicators_at(bars_5m, t, spec)
    bar = C.signal_bar(bars_5m, t)
    sgn = 1 if side == "long" else -1
    notes = []
    if x["opposite_ema_cross"]:
        f, s = ind["ema_fast"], ind["ema_slow"]
        if f.valid and s.valid:
            if sgn * (f.value - s.value) < 0:
                return {"exit": True, "reason": "opposite_ema_cross", "at": t}
        else:
            notes.append("EMA cross exit not evaluable (indicators not valid); stop/target still apply")
    if x["close_cross_ema_fast"]:
        f = ind["ema_fast"]
        if f.valid and bar is not None:
            if sgn * (bar.close - f.value) < 0:
                return {"exit": True, "reason": "close_cross_ema_fast", "at": t}
        else:
            notes.append("EMA9 close exit not evaluable; stop/target still apply")
    return {"exit": False, "notes": notes}
