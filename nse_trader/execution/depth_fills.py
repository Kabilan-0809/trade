"""Depth-aware paper fill pricing for execution@5+ (Q7, U6; approved 2026-12-20). Pure: no I/O, no clock.

One call prices at most one fill of one parent order against one S3-qualified quote snapshot:
- entries (buy) take the best ask only; exits (sell) may walk bid levels 1..exit_levels;
- per level the model capacity is floor(max_displayed_participation x displayed qty) of THAT snapshot, shared
  by every paper order: the DepthLedger (keyed by instrument, snapshot, side, level) holds what all orders have
  already consumed, and only capacity - consumed is available. A new snapshot is a distinct observation with its
  own capacity. A (snapshot, side, level) already consumed by the same parent order is skipped;
- the walk stops at the first invalid level (missing / non-positive price or size, off the tick grid, not
  strictly worse than the previous level, or crossed with the other side's best price);
- each consumed level is priced at its own price moved against the trader by the additional bps;
- total quantity is also capped by `cap_qty` (remaining order quantity, participation cap left this minute and
  any risk limit, computed by the caller).
Displayed depth is a paper fill model, not proof of executable liquidity.
"""
from __future__ import annotations

import hashlib
import json
import math

from ..marketdata.models import FeedTick
from .fills import adverse

TICK_EPS = 1e-6
DEPTH_LABEL = "PAPER FILL MODEL: displayed depth is not proof of executable liquidity"


class DepthFillError(ValueError):
    pass


class DepthLedger:
    """Aggregate consumption of displayed depth across ALL paper orders, keyed by (instrument, snapshot id, side,
    level). Never decreases within a session."""

    def __init__(self):
        self.used: dict[tuple, int] = {}

    def consumed(self, key: str, sid: str, side: str, level: int) -> int:
        return self.used.get((key, sid, side, level), 0)

    def add(self, key: str, sid: str, side: str, level: int, qty: int) -> None:
        if qty < 0:
            raise DepthFillError("consumption cannot be negative")
        self.used[(key, sid, side, level)] = self.consumed(key, sid, side, level) + qty


def snapshot_id(t: FeedTick) -> str:
    """Identity of a quote snapshot: instrument, exchange-side timestamps and the full displayed depth. The same
    snapshot re-delivered (another receipt time, same content) has the same identity."""
    body = {"key": t.key, "msg_ts": None if t.msg_ts is None else t.msg_ts.isoformat(),
            "ltt": None if t.ltt is None else t.ltt.isoformat(),
            "depth": [[d.bid_price, d.bid_qty, d.ask_price, d.ask_qty] for d in t.depth]}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]


def _on_grid(price: float, tick: float) -> bool:
    return abs(round(price / tick) * tick - price) <= TICK_EPS


def walk(*, action: str, tick: FeedTick, sid: str, execution: dict, levels: int, tick_size: float, cap_qty: int,
         consumed: set, ledger: DepthLedger) -> dict:
    """Levels taken from `tick` for one fill. Mutates nothing: the caller applies `consumed_keys` (this order) and
    `ledger_adds` (all orders) only if the fill is accepted."""
    if not isinstance(ledger, DepthLedger):
        raise DepthFillError("a shared DepthLedger is required")
    if action not in ("buy", "sell"):
        raise DepthFillError(f"action {action!r}")
    if not (isinstance(cap_qty, int) and not isinstance(cap_qty, bool) and cap_qty >= 0):
        raise DepthFillError("cap_qty must be a non-negative integer")
    dm = execution["depth_model"]
    frac, bps = float(dm["max_displayed_participation"]), float(execution["additional_slippage"]["bps_per_side"])
    side = "ask" if action == "buy" else "bid"
    if not tick.depth:
        return {"qty": 0, "levels": [], "stop": "no displayed depth", "consumed_keys": []}
    best_bid, best_ask = tick.depth[0].bid_price, tick.depth[0].ask_price
    mid = (best_bid + best_ask) / 2.0
    best = best_ask if side == "ask" else best_bid
    out, left, prev, stop, keys, adds = [], cap_qty, None, f"level limit {levels}", [], []
    for i, d in enumerate(tick.depth[:levels], start=1):
        px, qty = (d.ask_price, d.ask_qty) if side == "ask" else (d.bid_price, d.bid_qty)
        bad = None
        if px is None or not px > 0 or not (isinstance(qty, int) and not isinstance(qty, bool) and qty > 0):
            bad = "missing or non-positive price or size"
        elif not _on_grid(px, tick_size):
            bad = f"price {px} off the {tick_size} tick grid"
        elif prev is not None and not (px > prev if side == "ask" else px < prev):
            bad = f"price {px} not strictly worse than level {i - 1} ({prev})"
        elif (side == "ask" and not px > best_bid) or (side == "bid" and not px < best_ask):
            bad = "level crosses the other side's best price"
        if bad:
            stop = f"level {i} invalid: {bad}"
            break
        prev = px
        if left <= 0:
            stop = "quantity cap reached"
            break
        k = (sid, side, i)
        capacity = math.floor(frac * qty)
        before = ledger.consumed(tick.key, sid, side, i)
        avail = max(0, capacity - before)
        rec = {"level": i, "price": px, "displayed_qty": qty, "model_capacity": capacity,
               "previously_consumed": before, "available": avail}
        if k in consumed:
            out.append(dict(rec, taken_qty=0, skipped="snapshot level already consumed by this order"))
            continue
        take = min(avail, left)
        if take <= 0:
            out.append(dict(rec, taken_qty=0, skipped=(f"{frac:g} x displayed quantity rounds to 0" if capacity == 0
                                                       else "snapshot level capacity already consumed by other "
                                                            "paper orders")))
            continue
        fill_px = adverse(px, action, bps)
        out.append(dict(rec, taken_qty=take, newly_consumed=take, price_after_slippage=fill_px,
                        spread_cost=abs(best - mid) * take, depth_walk_cost=abs(px - best) * take,
                        additional_slippage=abs(fill_px - px) * take))
        keys.append(k)
        adds.append((tick.key, sid, side, i, take))
        left -= take
    else:
        if left <= 0:
            stop = "quantity cap reached"
    qty = sum(x["taken_qty"] for x in out)
    res = {"qty": qty, "levels": out, "stop": stop, "consumed_keys": keys, "ledger_adds": adds, "snapshot_id": sid,
           "best_bid": best_bid, "best_ask": best_ask, "mid": mid, "bps": bps, "max_displayed_participation": frac}
    if qty:
        turnover = sum(x["price_after_slippage"] * x["taken_qty"] for x in out if x["taken_qty"])
        res.update(price=turnover / qty, turnover=turnover,
                   spread_cost=sum(x.get("spread_cost", 0.0) for x in out),
                   depth_walk_cost=sum(x.get("depth_walk_cost", 0.0) for x in out),
                   additional_slippage=sum(x.get("additional_slippage", 0.0) for x in out))
    return res
