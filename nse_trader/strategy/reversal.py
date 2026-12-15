"""Strategy B: VWAP mean-reversion reversal (pure; spec vwap_reversal@N).

Bars: B0 = signal bar (completed at T), B-1, B-2, B-3 the bars before it, all today and
contiguous on the 5-minute grid.
Long: top losers; VWAP - close(B0) >= k x ATR; close(B-1) < close(B-2) < close(B-3)
(consecutive lower closes, never close vs own open); close(B0) > high(B-1); close(B0) > EMA9;
RVOL >= min. Short mirrored.
Stop: lowest low (long) / highest high (short) of the last `swing_bars` bars INCLUDING B0,
-/+ buffer x ATR. Target: session VWAP at T, frozen (or a fixed R-multiple variant).
"""

from __future__ import annotations

from datetime import datetime

from . import common as C

STRATEGY_ID = "vwap_reversal"


def _check(spec: dict, mode: str, t: datetime) -> None:
    if spec.get("id") != STRATEGY_ID:
        raise C.StrategyInputError(f"spec {spec.get('id')!r} is not {STRATEGY_ID}")
    C.check_mode(mode)
    if not C.is_decision_time(t):
        raise C.StrategyInputError(f"{t} is not the close of a completed 5-minute bar")


def pattern_bars(bars_5m: list, t: datetime, n: int) -> list | None:
    """The last n completed bars ending at T, oldest first, today only and contiguous; else None."""
    today = C.completed_today(bars_5m, t)
    if len(today) < n:
        return None
    last = today[-n:]
    if last[-1].end != t:
        return None
    for a, b in zip(last, last[1:]):
        if b.start - a.start != C.DECISION_STEP:
            return None
    return last


def evaluate(*, symbol: str, key: str, bars_5m: list, t: datetime, prev: dict, membership: dict,
             eligibility: C.Eligibility, spec: dict, common: dict, mode: str,
             circuit_scenario: str | None = None) -> dict:
    _check(spec, mode, t)
    e, x = spec["entry"], spec["exits"]
    out = {"strategy": STRATEGY_ID, "version": spec["version"], "symbol": symbol, "key": key,
           "decision_time": t, "side": None, "signal": False, "rules": [], "rejections": [],
           "labels": [], "execution_uncertainties": [], "indicators": {}, "ranking_values": {},
           "exit_plan": None, "eligibility": None}
    win = C.window_of(t, common)
    if win is None or win not in spec["windows"]:
        out["rejections"].append(f"decision time {t:%H:%M} outside the strategy's windows {spec['windows']}")
        return out
    out["window"] = win
    in_g, in_l = key in membership["gainers"], key in membership["losers"]
    if e["require_top_n"] and not (in_g or in_l):
        out["rejections"].append(f"not among the top {common['universe']['top_n']} gainers or losers")
        return out
    side = "long" if in_l else "short"          # reversal: losers -> long, gainers -> short
    out["side"] = side
    if side not in spec["sides"]:
        out["rejections"].append(f"side {side} not enabled by the spec (sides {spec['sides']})")
        return out
    out["top_rank"] = membership["losers" if in_l else "gainers"][key]
    need = max(e["prior_trend_bars"] + 2, x["swing_bars"])   # B-(k+1) .. B0
    bars = pattern_bars(bars_5m, t, need)
    if bars is None:
        out["rejections"].append(f"need {need} contiguous completed bars of today's session ending at "
                                 f"{t:%H:%M} (missing bars are never filled)")
        return out
    ind = C.indicators_at(bars_5m, t, spec)
    req = ("ema_fast", "vwap", "atr", "rvol")
    out["indicators"] = {r: {"status": ind[r].status, "value": ind[r].value} for r in req}
    bad = [f"{r} {ind[r].status}" for r in req if not ind[r].valid]
    if bad:
        out["rejections"].append("indicators not valid: " + ", ".join(bad))
        return out
    v = {r: ind[r].value for r in req}
    b0, b1 = bars[-1], bars[-2]
    close = b0.close
    chg = C.session_change_pct(close, prev)
    sgn = 1 if side == "long" else -1           # long expects a move UP from below VWAP
    ext = sgn * (v["vwap"] - close)             # distance on the stretched side
    closes = [b.close for b in bars[-(e["prior_trend_bars"] + 2):-1]]   # B-(k+1) .. B-1
    trend_ok = all(sgn * (b - a) < 0 for a, b in zip(closes, closes[1:]))
    conf = sgn * (close - (b1.high if side == "long" else b1.low))
    rules = [
        C.rule("vwap_extension_atr", ext >= e["min_vwap_extension_atr"] * v["atr"], ext / v["atr"],
               e["min_vwap_extension_atr"], f"price {'below' if side == 'long' else 'above'} VWAP by >= k x ATR"),
        C.rule("prior_consecutive_closes", trend_ok, closes, None,
               f"{e['prior_trend_bars']} consecutive {'lower' if side == 'long' else 'higher'} closes before the signal bar"),
        C.rule("confirmation", conf > 0, close, b1.high if side == "long" else b1.low,
               f"close {'above the previous high' if side == 'long' else 'below the previous low'}"),
        C.rule("close_vs_ema_fast", (not e["require_close_vs_ema_fast"]) or sgn * (close - v["ema_fast"]) > 0,
               close, v["ema_fast"], f"close {'>' if side == 'long' else '<'} EMA{spec['indicators']['ema_fast']}"),
        C.rule("relative_volume", v["rvol"] >= e["min_relative_volume"], v["rvol"], e["min_relative_volume"], "RVOL"),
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
    if chg is None:
        out["rejections"].append(f"no session change: previous close {prev['status']}")
    if not el["eligible"]:
        out["rejections"].append("ineligible: " + "; ".join(el["failures"]))
    if out["rejections"]:
        return out
    swing = bars[-x["swing_bars"]:]
    extreme = min(b.low for b in swing) if side == "long" else max(b.high for b in swing)
    stop = extreme - sgn * x["stop_buffer_atr"] * v["atr"]
    out["signal"] = True
    out["tradability"] = el["tradability"]
    out["signal_bar_close"] = close
    out["entry_at"] = t                      # the 1-minute bar starting at T: next available open
    out["entry_rule"] = "next_1m_open_at_or_after_decision_time (never the signal bar's close)"
    out["ranking_values"] = {"vwap_extension_atr": ext / v["atr"], "relative_volume": v["rvol"],
                             "confirmation_strength_atr": conf / v["atr"]}
    out["exit_plan"] = {"atr": v["atr"], "stop": stop, "swing_extreme": extreme,
                        "target_vwap_at_signal": v["vwap"], "target_r": x["target_r"],
                        "min_reward_r": x["min_reward_r"], "time_exit_bars": x["time_exit_bars"]}
    return out


def plan_exits(signal: dict, entry_price: float) -> dict:
    """At the actual fill: stop fixed at the signal; target = VWAP frozen at T (or fixed R).
    Rejected if the entry is already beyond the stop or target, or the reward < min_reward_r x R."""
    if not signal.get("signal"):
        raise C.StrategyInputError("plan_exits needs an accepted signal")
    p = signal["exit_plan"]
    sgn = 1 if signal["side"] == "long" else -1
    stop = p["stop"]
    risk = sgn * (entry_price - stop)
    if not (risk > 0):
        return {"accepted": False, "reason": "entry_beyond_stop", "entry": entry_price, "stop": stop}
    if p["target_r"] is None:
        target = p["target_vwap_at_signal"]
        reward = sgn * (target - entry_price)
        if not (reward > 0):
            return {"accepted": False, "reason": "entry_beyond_target", "entry": entry_price, "target": target}
    else:
        target = entry_price + sgn * p["target_r"] * risk
        reward = p["target_r"] * risk
    if reward < p["min_reward_r"] * risk:
        return {"accepted": False, "reason": "insufficient_reward", "entry": entry_price, "stop": stop,
                "target": target, "reward_r": reward / risk}
    return {"accepted": True, "entry": entry_price, "stop": stop, "target": target, "risk_per_share": risk,
            "reward_r": reward / risk}


def bar_exit(*, entry_time: datetime, t: datetime, spec: dict, common: dict) -> dict:
    """Square-off and the time exit (6 completed bars); intrabar stop/target belong to Phase 5."""
    if not C.is_decision_time(t):
        raise C.StrategyInputError(f"{t} is not a decision time")
    return C.common_exit(entry_time, t, spec["exits"]["time_exit_bars"], common) or {"exit": False}
