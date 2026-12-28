"""Paper parent orders with depth-aware partial fills (execution@5+, Q7; approved 2026-12-20). Pure.

A ParentOrder is one paper entry (buy, long only, D5) or one paper exit (sell). Nothing is ever sent anywhere.
- Every candidate quote must pass S3 (live.market_state.qualify) against the order's current attempt start.
- Quantity per fill = execution.depth_fills.walk capped by: remaining quantity, the participation cap left for
  this stock in this minute (ParticipationLedger, shared by every order of the stock), and for entries after a
  first fill the risk re-check (callback, e.g. risk.evaluate_continuation).
- A quote snapshot's level is never consumed twice by the same order.
- Entries retry until `deadline` (signal time + S5), then the remainder is cancelled. A risk refusal other than
  a liquidity cap cancels the remainder (as the historical simulator does).
- Exits retry until filled or session end; an S3 attempt window that ends without a fill expires and the next
  attempt starts immediately. After `alert_after` consecutive expired attempts the order raises S11 (urgent alert,
  block new entries) and keeps trying. Nothing flattens and no fill is invented. At session end an unfilled exit
  remainder is UNRESOLVED.
- Charges are per parent order: costs.order_charges on the cumulative filled quantity at the volume-weighted fill
  price (brokerage minimum once, turnover charges on the actual cumulative turnover). Each fill journals the
  increment, so the increments sum exactly to the parent-order charge.
Methods return journal-ready records {"event", ...} using live.journal event names.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from ..execution import costs as CO
from ..execution import depth_fills as DF
from ..marketdata.models import FeedTick
from ..portfolio import risk as K
from . import market_state as MS

ENTRY, EXIT = "entry", "exit"


class PaperOrderError(ValueError):
    pass


def participation_cap(prior_1m: list, minute: datetime, portfolio: dict) -> int | None:
    """The portfolio participation cap for the 1-minute bar starting `minute` (strict: no evidence = None)."""
    return K.exit_capacity(prior_1m, minute, portfolio, scenario="strict")["qty"]


class ParticipationLedger:
    """Shares filled per stock per minute, across every parent order of that stock (cumulative cap)."""

    def __init__(self):
        self.used: dict[tuple[str, datetime], int] = {}

    def left(self, key: str, minute: datetime, cap: int | None) -> int | None:
        return None if cap is None else max(0, cap - self.used.get((key, minute), 0))

    def add(self, key: str, minute: datetime, qty: int) -> None:
        self.used[(key, minute)] = self.used.get((key, minute), 0) + qty


def _minute(t: datetime) -> datetime:
    return t.replace(second=0, microsecond=0)


def _iso(t):
    return None if t is None else t.isoformat(timespec="milliseconds")


class ParentOrder:
    def __init__(self, *, order_id: str, kind: str, key: str, qty: int, t_order: datetime, execution: dict,
                 ex_ref: str, ex_sha: str, s3: dict, tick_size: float | None, day: date,
                 deadline: datetime | None = None, alert_after: int | None = None, reason: str = ""):
        if kind not in (ENTRY, EXIT):
            raise PaperOrderError(f"kind {kind!r}")
        if "depth_model" not in execution:
            raise PaperOrderError(f"{ex_ref} has no depth model: paper orders need execution@5 or later")
        if not (isinstance(qty, int) and not isinstance(qty, bool) and qty > 0):
            raise PaperOrderError("qty must be a positive integer")
        if t_order.tzinfo is None:
            raise PaperOrderError("t_order must be timezone-aware")
        if kind == ENTRY and deadline is None:
            raise PaperOrderError("an entry needs its signal-validity deadline (S5)")
        if kind == EXIT and not (isinstance(alert_after, int) and alert_after >= 1):
            raise PaperOrderError("an exit needs the S11 consecutive-expired-attempt threshold")
        self.id, self.kind, self.key, self.requested = order_id, kind, key, qty
        self.action = "buy" if kind == ENTRY else "sell"
        self.ex, self.ex_ref, self.ex_sha, self.s3, self.tick_size, self.day = execution, ex_ref, ex_sha, s3, \
            tick_size, day
        self.levels = execution["depth_model"]["entry_levels" if kind == ENTRY else "exit_levels"]
        self.t_order, self.attempt_start, self.attempt_no = t_order, t_order, 1
        self.wait = timedelta(seconds=s3["max_wait_after_order_seconds"])
        self.deadline, self.alert_after, self.reason = deadline, alert_after, reason
        self.filled, self.turnover, self.fills, self.consumed = 0, 0.0, [], set()
        self.consecutive_expired, self.alerted = 0, False
        self.state = "working"                    # working | partial | filled | cancelled | unresolved
        self.charges_booked = 0.0

    # ------------------------------------------------------------------ state

    @property
    def remaining(self) -> int:
        return self.requested - self.filled

    @property
    def open(self) -> bool:
        return self.state in ("working", "partial")

    @property
    def avg_price(self) -> float | None:
        return self.turnover / self.filled if self.filled else None

    def _rec(self, event: str, at: datetime, **kw) -> dict:
        return {"event": event, "order_id": self.id, "kind": self.kind, "key": self.key, "action": self.action,
                "at": _iso(at), "requested_qty": self.requested, "filled_qty": self.filled,
                "remaining_qty": self.remaining, "state": self.state, "execution_ref": self.ex_ref, **kw}

    def parent_charges(self) -> dict | None:
        """Charges of the parent order so far: one order, cumulative quantity, volume-weighted price."""
        if not self.filled:
            return None
        return CO.order_charges(self.action, self.filled, self.turnover / self.filled, self.day, self.ex,
                                self.ex_ref, self.ex_sha)

    # ------------------------------------------------------------------ time

    def advance(self, now: datetime) -> list[dict]:
        """Apply the entry deadline or expire exit attempt windows that ended by `now` (no quote needed)."""
        out = []
        if not self.open:
            return out
        if self.kind == ENTRY:
            if now >= self.deadline:
                self.state = "cancelled"
                out.append(self._rec("order_cancelled", now, unfilled_qty=self.remaining,
                                     reason="signal validity window (S5) expired: remaining quantity cancelled"))
                return out
            while now > self.attempt_start + self.wait:        # S3 wait windows roll inside the S5 window
                self.attempt_start, self.attempt_no = self.attempt_start + self.wait, self.attempt_no + 1
            return out
        while now > self.attempt_start + self.wait:
            end = self.attempt_start + self.wait
            self.consecutive_expired += 1
            out.append(self._rec("order_expired", end, attempt=self.attempt_no,
                                 consecutive_expired=self.consecutive_expired,
                                 reason=f"exit attempt {self.attempt_no}: no fill within the S3 wait "
                                        f"({self.wait.total_seconds():g} s); retrying"))
            if self.consecutive_expired >= self.alert_after and not self.alerted:
                self.alerted = True
                out.append(self._rec("exit_alert", end, severity="urgent", rule="S11",
                                     consecutive_expired=self.consecutive_expired,
                                     reason=f"{self.consecutive_expired} consecutive expired exit attempts: urgent "
                                            "alert, new entries blocked, protective exit attempts continue, no "
                                            "automatic flatten"))
            self.attempt_start, self.attempt_no = end, self.attempt_no + 1
        return out

    # ------------------------------------------------------------------ quotes

    def on_quote(self, tick: FeedTick, now: datetime, *, cap: int | None, ledger: ParticipationLedger,
                 depth: DF.DepthLedger, risk_check=None) -> list[dict]:
        out = self.advance(now)
        if not self.open or tick.key != self.key:
            return out
        q = MS.qualify(tick, t_order=self.attempt_start, now=now, s3=self.s3, tick_size=self.tick_size)
        if self.kind == EXIT:
            out.append(self._rec("exit_attempt", now, attempt=self.attempt_no, qualified=q["ok"],
                                 reasons=q["reasons"]))
        if not q["ok"]:
            out.append(self._rec("fill_rejected", now, reasons=q["reasons"], quote=_quote(q, tick)))
            return out
        limit, risk = self.remaining, None
        if self.kind == ENTRY and self.filled:
            if risk_check is None:
                raise PaperOrderError("an entry with a partial fill needs its risk re-check")
            risk = risk_check(self)
            out.append(self._rec("risk_check", now, accepted=risk["accepted"], qty=risk.get("qty"),
                                 binding=risk.get("binding"), reasons=risk.get("reasons", [])))
            if not risk["accepted"]:
                if risk.get("binding") == "liquidity_cap" and not any(
                        str(r).startswith(("kill", "halted")) for r in risk.get("reasons", [])):
                    out.append(self._rec("fill_rejected", now, reasons=["risk: no liquidity capacity now"]))
                    return out
                self.state = "cancelled"
                out.append(self._rec("order_cancelled", now, unfilled_qty=self.remaining,
                                     reason="risk re-check refused the remaining quantity: " +
                                            "; ".join(risk.get("reasons", []))))
                return out
            limit = min(limit, int(risk["qty"]))
        m = _minute(now)
        part_left = ledger.left(self.key, m, cap)
        if part_left is None:
            out.append(self._rec("fill_rejected", now, reasons=["no participation evidence for this minute: no fill"]))
            return out
        cap_qty = max(0, min(limit, part_left))
        sid = DF.snapshot_id(tick)
        w = DF.walk(action=self.action, tick=tick, sid=sid, execution=self.ex, levels=self.levels,
                    tick_size=self.tick_size, cap_qty=cap_qty, consumed=self.consumed, ledger=depth)
        if w["qty"] == 0:
            sk = [x.get("skipped", "") for x in w["levels"]]
            if sk and all(s == "snapshot level already consumed by this order" for s in sk):
                why = "snapshot already consumed by this order"
            elif sk and all(s.startswith(("snapshot level", "snapshot level capacity")) for s in sk):
                why = "snapshot depth capacity already consumed by paper orders"
            else:
                why = "depth or capacity zero"
            out.append(self._rec("fill_rejected", now, snapshot_id=sid, reasons=[why],
                                 caps={"remaining": self.remaining, "risk": limit, "participation_left": part_left},
                                 levels=w["levels"], walk_stop=w["stop"]))
            return out
        caps = {"remaining": self.remaining, "risk": limit, "participation": part_left}
        binding = min(caps, key=lambda k: (caps[k], k)) if w["qty"] == cap_qty else "displayed_depth"
        before = self.charges_booked
        self.consumed.update(w["consumed_keys"])
        for a in w["ledger_adds"]:
            depth.add(*a)
        ledger.add(self.key, m, w["qty"])
        self.filled += w["qty"]
        self.turnover += w["turnover"]
        ch = self.parent_charges()
        self.charges_booked = ch["total"]
        self.state = "filled" if self.remaining == 0 else "partial"
        fill = {"fill_no": len(self.fills) + 1, "qty": w["qty"], "price": w["price"], "turnover": w["turnover"],
                "snapshot_id": sid, "t_recv": _iso(tick.t_recv), "quote": _quote(q, tick),
                "levels": w["levels"], "walk_stop": w["stop"], "spread_cost": w["spread_cost"],
                "depth_walk_cost": w["depth_walk_cost"], "additional_slippage": w["additional_slippage"],
                "additional_slippage_bps": w["bps"], "max_displayed_participation": w["max_displayed_participation"],
                "binding": binding, "participation_cap": cap, "participation_left_before": part_left,
                "charges_increment": self.charges_booked - before, "parent_charges_total": self.charges_booked,
                "labels": [DF.DEPTH_LABEL, "ADDITIONAL SLIPPAGE ASSUMED"] + list(ch.get("labels", []))}
        self.fills.append(fill)
        out.append(self._rec("fill" if self.state == "filled" else "fill_partial", now, **fill))
        if self.kind == EXIT:
            self.consecutive_expired = 0
        self.attempt_start, self.attempt_no = now, self.attempt_no + 1     # the next fill needs a later quote
        return out

    def session_end(self, now: datetime) -> list[dict]:
        if not self.open:
            return []
        if self.kind == ENTRY:
            self.state = "cancelled"
            return [self._rec("order_cancelled", now, unfilled_qty=self.remaining, reason="session end")]
        self.state = "unresolved"
        return [self._rec("unresolved", now, unresolved_qty=self.remaining,
                          reason="session ended with the exit not completely filled: the remaining quantity stays "
                                 "open and UNRESOLVED; never squared off at a fabricated price")]


def _quote(q: dict, tick: FeedTick) -> dict:
    return {"bid": q["bid"], "ask": q["ask"], "bid_qty": q["bid_qty"], "ask_qty": q["ask_qty"], "t_exch": q["t_exch"],
            "t_recv": _iso(tick.t_recv), "age_seconds": q["age_seconds"], "wait_seconds": q["wait_seconds"],
            "levels_displayed": len(tick.depth)}
