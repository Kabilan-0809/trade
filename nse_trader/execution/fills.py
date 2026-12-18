"""1-minute fill rules (pure). Used by the risk/portfolio layer now and by the
execution simulator (Phase 5) later. All prices are rupees; slippage in basis points.

Rules (execution@2):
- Entry at the open of the first available complete 1-minute bar starting at or
  after the decision time T (never the signal bar's close), within the decision
  interval [T, T+5 min) and before the entry cutoff; otherwise no fill.
- Adverse slippage on every market execution: buys pay more, sells receive less.
- Stop (a stop-market order): triggered when a bar trades at or beyond the stop.
  If the bar OPENS beyond the stop (gap), the fill is that open, then slippage.
  Otherwise the stop price, then slippage. A stop never guarantees its price.
- Target (a limit order): filled only when a bar trades THROUGH it
  (long: high > target; short: low < target), at the target, without slippage
  (no price improvement is assumed when the bar opens beyond it).
- Same bar reaches stop and target: stop first.
- Missing bars: no fill is invented.
"""

from __future__ import annotations

from datetime import datetime, timedelta

ENTRY_WINDOW = timedelta(minutes=5)


def _action(side: str, opening: bool) -> str:
    if side not in ("long", "short"):
        raise ValueError(f"side {side!r}")
    return "buy" if (side == "long") == opening else "sell"


def adverse(price: float, action: str, bps: float) -> float:
    """Price after adverse slippage: a buy fills higher, a sell lower."""
    if bps < 0:
        raise ValueError("slippage must be >= 0")
    k = bps / 10_000.0
    return price * (1 + k) if action == "buy" else price * (1 - k)


def scenario_bps(execution: dict, scenario: str) -> tuple[float, float]:
    sc = execution["slippage_scenarios"].get(scenario)
    if sc is None:
        raise ValueError(f"unknown slippage scenario {scenario!r}")
    return sc["bps_per_side"], sc["stop_extra_bps"]


def entry_fill(bars_1m: list, t: datetime, side: str, bps: float, cutoff: datetime) -> dict:
    """Next available 1-minute open at or after decision time T."""
    action = _action(side, True)
    for b in bars_1m:
        if b.interval_minutes != 1:
            raise ValueError("entry fills need 1-minute bars")
        if not b.complete or b.start < t:
            continue
        if b.start >= t + ENTRY_WINDOW:
            break
        if b.start >= cutoff:
            return {"filled": False, "reason": f"no 1-minute bar before the entry cutoff {cutoff:%H:%M}"}
        return {"filled": True, "time": b.start, "raw_price": b.open, "price": adverse(b.open, action, bps),
                "action": action, "slippage_bps": bps, "delay_minutes": int((b.start - t).total_seconds() // 60),
                "basis": "next 1-minute open (never the signal bar's close)"}
    return {"filled": False, "reason": f"no 1-minute bar in [{t:%H:%M}, {t + ENTRY_WINDOW:%H:%M}) "
                                       "(missing bars are never filled)"}


ENTRY_AFTER_WINDOW = (timedelta(minutes=1), timedelta(minutes=6))


def entry_fill_after(bars_1m: list, t: datetime, side: str, bps: float, cutoff: datetime) -> dict:
    """execution@3 (HISTORICAL CONVENTION, not verified live execution): the open of the first complete,
    traded 1-minute bar starting STRICTLY AFTER decision time T, in [T+1, T+6) and before the entry cutoff.
    The bar starting at T is never used. Choosing the first bar that traded (volume > 0) uses information
    not available at that bar's open, so this convention says nothing about live executability."""
    action = _action(side, True)
    lo, hi = t + ENTRY_AFTER_WINDOW[0], t + ENTRY_AFTER_WINDOW[1]
    for b in bars_1m:
        if b.interval_minutes != 1:
            raise ValueError("entry fills need 1-minute bars")
        if not b.complete or b.start < lo:
            continue
        if b.start >= hi:
            break
        if b.start >= cutoff:
            return {"filled": False, "reason": f"no 1-minute bar before the entry cutoff {cutoff:%H:%M}"}
        return {"filled": True, "time": b.start, "raw_price": b.open, "price": adverse(b.open, action, bps),
                "action": action, "slippage_bps": bps, "delay_minutes": int((b.start - t).total_seconds() // 60),
                "basis": "first 1-minute open strictly after the decision time (execution@3 historical "
                         "convention; not verified live execution)"}
    return {"filled": False, "reason": f"no 1-minute bar in [{lo:%H:%M}, {hi:%H:%M}) "
                                       "(missing bars are never filled)"}


def exit_on_bar(bar, side: str, stop: float, target: float | None, bps: float, stop_extra_bps: float) -> dict:
    """Stop / target evaluation on one complete 1-minute bar."""
    if bar.interval_minutes != 1 or not bar.complete:
        raise ValueError("exits are evaluated on complete 1-minute bars")
    action = _action(side, False)
    sb = bps + stop_extra_bps
    long = side == "long"
    gap = bar.open <= stop if long else bar.open >= stop
    stop_hit = bar.low <= stop if long else bar.high >= stop
    tgt_hit = target is not None and (bar.high > target if long else bar.low < target)
    if gap:
        return {"exit": True, "reason": "stop_gap", "time": bar.start, "raw_price": bar.open,
                "price": adverse(bar.open, action, sb), "action": action, "slippage_bps": sb,
                "detail": "opened beyond the stop: first available price is the bar's open"}
    if stop_hit:
        return {"exit": True, "reason": "stop_same_bar_as_target" if tgt_hit else "stop", "time": bar.start,
                "raw_price": stop, "price": adverse(stop, action, sb), "action": action, "slippage_bps": sb,
                "detail": "stop assumed first" if tgt_hit else "stop-market at the stop price"}
    if tgt_hit:
        return {"exit": True, "reason": "target", "time": bar.start, "raw_price": target, "price": target,
                "action": action, "slippage_bps": 0.0, "detail": "limit filled on trade-through at the target"}
    return {"exit": False}


def market_exit(bar, side: str, bps: float, reason: str) -> dict:
    """Time exit / square-off / signal exit at a 1-minute bar's open."""
    action = _action(side, False)
    return {"exit": True, "reason": reason, "time": bar.start, "raw_price": bar.open,
            "price": adverse(bar.open, action, bps), "action": action, "slippage_bps": bps}
