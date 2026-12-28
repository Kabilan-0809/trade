"""Paper protective stops (U5, paper_protection@1; approved 2026-12-20). Pure: no I/O, no clock reads.

TrailingStop (one open long position):
- level: the unchanged lsrr.update_stop over FINAL 1-minute candles with volume > 0 whose minute starts after
  the entry minute (the minute containing the entry fill is excluded unconditionally); validated exactly as the
  simulator's step 4b (finite, > 0, strictly more protective, on the protective side of the target);
- activation: t_active = max(start of the minute after the source candle, the time the candle became final);
- trigger: a live trade (ltp, ltt) received on a healthy connection, checked against the stop that was active
  at the trade's own time ltt, so a new stop is never applied retroactively; long stop ltp <= stop, long
  target ltp > target (trade-through). The trigger freezes the position; it is never a fill price.
Protection (all positions of a session): turns triggers into exit ParentOrders, forwards quotes and time,
raises the S11 entry block when an exit order alerts, keeps every exit working while entries are blocked and
never flattens. Mode B uses the same objects without exit orders (observation only).
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta

from ..marketdata.models import Candle, FeedTick
from ..strategy import lsrr as L
from ..execution import depth_fills as DF
from . import paper_orders as PO

ONE = timedelta(minutes=1)


class ProtectionError(ValueError):
    pass


def _iso(t):
    return None if t is None else t.isoformat(timespec="milliseconds")


class TrailingStop:
    def __init__(self, *, key: str, side: str, entry_price: float, entry_fill_time: datetime, stop: float,
                 target: float | None, decision: dict, spec: dict, policy: dict, trail: bool = True):
        """trail: False for strategies without a stop-update rule (their stop never moves)."""
        if side != "long":
            raise ProtectionError("paper trading is long-only (D5)")
        if policy.get("trailing_stop", {}).get("entry_minute") != "excluded":
            raise ProtectionError("policy is not paper_protection@1-compatible")
        if entry_fill_time.tzinfo is None:
            raise ProtectionError("entry_fill_time must be timezone-aware")
        self.key, self.side, self.entry_price, self.target = key, side, entry_price, target
        self.t_fill = entry_fill_time
        self.entry_minute = entry_fill_time.replace(second=0, microsecond=0)
        self.decision, self.spec, self.trail = decision, spec, trail
        self.stops = [{"t_active": entry_fill_time, "stop": float(stop), "source_minute": None}]
        self.held: list[Candle] = []
        self.frozen: dict | None = None

    @property
    def latest_stop(self) -> float:
        return self.stops[-1]["stop"]

    def stop_at(self, t: datetime) -> float:
        cur = self.stops[0]["stop"]
        for s in self.stops:
            if s["t_active"] <= t:
                cur = s["stop"]
        return cur

    def on_final_bar(self, c: Candle, t_final: datetime) -> dict | None:
        """A candle the CandleBuilder made FINAL at t_final. Returns a stop_updated / stop_update_rejected record,
        or None when the bar carries no new information (entry minute, zero volume, frozen, duplicate)."""
        if self.frozen or not self.trail or not c.complete or c.interval_minutes != 1:
            return None
        if c.start <= self.entry_minute or c.volume <= 0 or any(b.start == c.start for b in self.held):
            return None
        self.held.append(c)
        self.held.sort(key=lambda b: b.start)
        cur, tgt = self.latest_stop, self.target
        new = L.update_stop(side=self.side, entry_price=self.entry_price, current_stop=cur, target=tgt,
                            bars_1m=list(self.held), decision=self.decision, spec=self.spec)
        if new is None:
            return None
        ok = isinstance(new, (int, float)) and not isinstance(new, bool) and math.isfinite(new) and new > 0 and \
            new > cur and (tgt is None or new < tgt)
        base = {"key": self.key, "source_minute": _iso(c.start), "t_final": _iso(t_final), "stop_from": cur}
        if not ok:
            return {"event": "stop_update_rejected", **base, "proposed": new,
                    "reason": f"proposed stop {new!r} refused (must be finite, > 0, more protective than {cur} and "
                              f"below the target {tgt})"}
        t_active = max(c.start + ONE, t_final)
        self.stops.append({"t_active": t_active, "stop": float(new), "source_minute": c.start})
        fav = max(b.high for b in self.held)
        return {"event": "stop_updated", **base, "stop_to": float(new), "t_active": _iso(t_active),
                "favourable_price": fav, "bars_used": len(self.held),
                "reason": f"candle {c.start:%H:%M} final at {t_final:%H:%M:%S}; active from {t_active:%H:%M:%S}; "
                          "never applied to trades before that time"}

    def replan(self, *, entry_price: float, stop: float, target: float | None, at: datetime) -> dict | None:
        """A continuation entry fill re-planned stop and target from the new average price (the simulator's
        never-loosen rule is applied by the caller). The stop can only tighten; the new level is active from `at`
        (the fill time), never earlier."""
        if self.frozen:
            return None
        self.entry_price = entry_price
        old_t = self.target
        self.target = target
        rec = None
        if stop > self.latest_stop:
            self.stops.append({"t_active": at, "stop": float(stop), "source_minute": None})
            rec = {"event": "stop_updated", "key": self.key, "source_minute": None, "t_final": None,
                   "stop_from": self.stops[-2]["stop"], "stop_to": float(stop), "t_active": _iso(at),
                   "reason": "entry continuation fill re-planned from the new average entry (never loosened)"}
        elif stop < self.latest_stop:
            raise ProtectionError("a re-planned stop may never be less protective")
        if rec is None and target != old_t:
            rec = {"event": "target_set", "key": self.key, "target_from": old_t, "target_to": target,
                   "reason": "entry continuation fill re-planned from the new average entry"}
        elif rec is not None and target != old_t:
            rec.update(target_from=old_t, target_to=target)
        return rec

    def on_trade(self, t: FeedTick, *, healthy: bool) -> dict | None:
        """exit_triggered record for the first qualifying crossing, else None."""
        if self.frozen or t.ltp is None or t.ltt is None or not healthy:
            return None
        if t.ltt < self.t_fill:
            return None
        stop = self.stop_at(t.ltt)
        kind = "stop" if t.ltp <= stop else ("target" if self.target is not None and t.ltp > self.target else None)
        if kind is None:
            return None
        self.frozen = {"event": "exit_triggered", "key": self.key, "trigger": kind,
                       "level": stop if kind == "stop" else self.target, "ltp": t.ltp, "ltt": _iso(t.ltt),
                       "t_recv": _iso(t.t_recv), "active_stop": stop,
                       "stop_t_active": _iso(max(s["t_active"] for s in self.stops if s["t_active"] <= t.ltt)),
                       "note": "trigger only: the exit fills at the next S3-qualifying quote, never at this price"}
        return self.frozen


class Protection:
    """Session-level protective loop state: positions, exit orders and the S11 entry block."""

    def __init__(self, *, policy: dict, execution: dict, ex_ref: str, ex_sha: str, s3: dict, day: date,
                 portfolio: dict, mode: str, ledger: PO.ParticipationLedger | None = None,
                 depth: DF.DepthLedger | None = None):
        if mode not in ("B", "C"):
            raise ProtectionError("mode must be B (observation) or C (paper fills)")
        self.policy, self.ex, self.ex_ref, self.ex_sha, self.s3, self.day = policy, execution, ex_ref, ex_sha, s3, day
        self.portfolio, self.mode = portfolio, mode
        self.alert_after = policy["S11"]["consecutive_expired_exit_attempts"]
        self.positions: dict[str, TrailingStop] = {}
        self.exits: dict[str, PO.ParentOrder] = {}
        self.qty: dict[str, int] = {}
        self.entry_block: list[str] = []
        self.closed_exits: list = []
        self.ledger = ledger if ledger is not None else PO.ParticipationLedger()
        self.depth = depth if depth is not None else DF.DepthLedger()

    def can_enter(self) -> bool:
        return not self.entry_block

    def add_position(self, ts: TrailingStop, qty: int) -> None:
        self.positions[ts.key], self.qty[ts.key] = ts, qty

    def on_final_bar(self, key: str, c: Candle, t_final: datetime) -> list[dict]:
        ts = self.positions.get(key)
        r = ts.on_final_bar(c, t_final) if ts else None
        return [r] if r else []

    def on_trade(self, t: FeedTick, *, healthy: bool, now: datetime, tick_size: float | None,
                 qty: int | None = None) -> list[dict]:
        """qty: the position's current quantity (from the book); defaults to the quantity given at add_position."""
        if qty is not None:
            self.qty[t.key] = qty
        ts = self.positions.get(t.key)
        if ts is None or t.key in self.exits:
            return []
        trig = ts.on_trade(t, healthy=healthy)
        if trig is None:
            return []
        out = [trig]
        if self.mode == "C":
            o = PO.ParentOrder(order_id=f"exit-{t.key}-{now:%H%M%S%f}", kind=PO.EXIT, key=t.key, qty=self.qty[t.key],
                               t_order=now, execution=self.ex, ex_ref=self.ex_ref, ex_sha=self.ex_sha, s3=self.s3,
                               tick_size=tick_size, day=self.day, alert_after=self.alert_after,
                               reason=trig["trigger"])
            self.exits[t.key] = o
            out.append(o._rec("order_created", now, reason=f"{trig['trigger']} triggered at ltp {trig['ltp']}"))
        return out

    def _after(self, recs: list[dict], now: datetime) -> list[dict]:
        for r in list(recs):
            if r["event"] == "exit_alert" and "S11" not in self.entry_block:
                self.entry_block.append("S11")
                recs.append({"event": "entry_block_raised", "at": r["at"], "rule": "S11", "key": r["key"],
                             "reason": "consecutive expired exit attempts: new entries blocked for the rest of the "
                                       "session; protective exits continue; no automatic flatten"})
        return recs

    def on_quote(self, t: FeedTick, now: datetime, *, cap: int | None) -> list[dict]:
        o = self.exits.get(t.key)
        if o is None or not o.open:
            return []
        recs = o.on_quote(t, now, cap=cap, ledger=self.ledger, depth=self.depth)
        if o.filled:
            self.qty[t.key] = o.requested - o.filled
        return self._after(recs, now)

    def remove(self, key: str) -> None:
        """Position fully closed: stop tracking it (its exit order stays in `closed_exits` for the record)."""
        self.positions.pop(key, None)
        o = self.exits.pop(key, None)
        if o is not None:
            self.closed_exits.append(o)

    def advance(self, now: datetime) -> list[dict]:
        recs = []
        for key in sorted(self.exits):
            recs += self.exits[key].advance(now)
        return self._after(recs, now)

    def session_end(self, now: datetime) -> list[dict]:
        recs = []
        for key in sorted(self.exits):
            recs += self.exits[key].session_end(now)
        return recs
