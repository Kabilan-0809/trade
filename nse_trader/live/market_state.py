"""Latest live market state per instrument and the S3 quote-qualification rule (P2; design 5.6, 8.1 S3).

Pure: no I/O and no clock reads. A quote qualifies for a paper fill only if ALL of:
 (1) it was received after the paper order was created (t_recv > t_order);
 (2) the book is valid: best bid and ask present with positive sizes, not crossed (bid < ask), and both
     prices on the instrument's tick grid;
 (3) it is at most `quote_max_age_seconds` old at the moment of use, measured against the exchange-side
     timestamp: the OLDER of the message timestamp and the last trade time (Q14: which field dates a depth
     snapshot is undocumented; the local receipt time alone is never used);
 (4) it arrived within `max_wait_after_order_seconds` of t_order.
Every rejection carries all failed conditions. This module never fills anything; it only qualifies quotes.
"""
from __future__ import annotations

from datetime import datetime

from ..marketdata.models import FeedTick

TICK_EPS = 1e-6


class MarketStateError(ValueError):
    pass


def _on_grid(price: float, tick: float) -> bool:
    n = round(price / tick)
    return abs(n * tick - price) <= TICK_EPS


def exch_time(t: FeedTick) -> datetime | None:
    """Conservative exchange-side timestamp for quote age (Q14): the older of msg_ts and ltt."""
    c = [x for x in (t.msg_ts, t.ltt) if x is not None]
    return min(c) if c else None


def qualify(t: FeedTick, *, t_order: datetime, now: datetime, s3: dict, tick_size: float | None) -> dict:
    """S3 decision for one received quote. Returns {"ok", "reasons", "bid", "ask", "bid_qty", "ask_qty",
    "t_exch", "age_seconds", "wait_seconds", "tick_size"}."""
    for name, v in (("t_order", t_order), ("now", now), ("t_recv", t.t_recv)):
        if v is None or v.tzinfo is None:
            raise MarketStateError(f"{name} must be timezone-aware")
    reasons = []
    best = t.depth[0] if t.depth else None
    bid, ask = (best.bid_price, best.ask_price) if best else (None, None)
    bq, aq = (best.bid_qty, best.ask_qty) if best else (None, None)
    if s3.get("quote_must_arrive_after_order", True) and not t.t_recv > t_order:
        reasons.append("quote received at or before the order (S3-1)")
    if t.mode != "full" or best is None:
        reasons.append("no order book (S3-2: full-mode depth required)")
    else:
        if bid is None or ask is None or not bid > 0 or not ask > 0:
            reasons.append("empty best bid or ask (S3-2)")
        if not (isinstance(bq, int) and bq > 0 and isinstance(aq, int) and aq > 0):
            reasons.append("non-positive size at the best level (S3-2)")
        if bid is not None and ask is not None and not bid < ask:
            reasons.append(f"crossed or locked book bid {bid} >= ask {ask} (S3-2)")
        if tick_size is None or not tick_size > 0:
            reasons.append("tick size unknown: grid check impossible (S3-2, fail closed)")
        elif bid is not None and ask is not None and not (_on_grid(bid, tick_size) and _on_grid(ask, tick_size)):
            reasons.append(f"price off the {tick_size} tick grid (S3-2)")
    te = exch_time(t)
    age = None if te is None else (now - te).total_seconds()
    if te is None:
        reasons.append("no exchange-side timestamp: age cannot be established (S3-3; receipt time never used)")
    elif age > s3["quote_max_age_seconds"]:
        reasons.append(f"quote {age:.3f} s old > {s3['quote_max_age_seconds']} s (S3-3)")
    elif age < -s3["quote_max_age_seconds"]:
        reasons.append(f"quote timestamp {-age:.3f} s in the future: clock inconsistency (S3-3)")
    wait = (t.t_recv - t_order).total_seconds()
    if wait > s3["max_wait_after_order_seconds"]:
        reasons.append(f"arrived {wait:.3f} s after the order > {s3['max_wait_after_order_seconds']} s (S3-4)")
    return {"ok": not reasons, "reasons": reasons, "bid": bid, "ask": ask, "bid_qty": bq, "ask_qty": aq,
            "t_exch": None if te is None else te.isoformat(timespec="milliseconds"),
            "age_seconds": age, "wait_seconds": wait, "tick_size": tick_size}


class MarketState:
    """Latest update per instrument (for display, valuation input and staleness). Never a fill source by itself."""

    def __init__(self, keys):
        self.latest: dict[str, FeedTick] = {}
        self.keys = set(keys)
        self.unknown: dict[str, int] = {}

    def update(self, t: FeedTick, *, snapshot: bool = False) -> None:
        if t.key not in self.keys:
            self.unknown[t.key] = self.unknown.get(t.key, 0) + 1
            return
        prev = self.latest.get(t.key)
        if prev is not None and exch_time(prev) and exch_time(t) and exch_time(t) < exch_time(prev):
            return                                   # an older message never replaces a newer one
        self.latest[t.key] = t

    def age(self, key: str, now: datetime) -> float | None:
        t = self.latest.get(key)
        te = exch_time(t) if t else None
        return None if te is None else (now - te).total_seconds()

    def view(self, key: str, now: datetime) -> dict:
        t = self.latest.get(key)
        if t is None:
            return {"key": key, "available": False}
        best = t.depth[0] if t.depth else None
        return {"key": key, "available": True, "mode": t.mode, "ltp": t.ltp,
                "ltt": None if t.ltt is None else t.ltt.isoformat(timespec="milliseconds"),
                "cp": t.cp, "vtt": t.vtt, "age_seconds": self.age(key, now),
                "bid": best.bid_price if best else None, "ask": best.ask_price if best else None,
                "bid_qty": best.bid_qty if best else None, "ask_qty": best.ask_qty if best else None}
