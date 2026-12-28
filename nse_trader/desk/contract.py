"""The Claude -> Python decision document (docs/AI_DESK.md). Pure validation: shape and arithmetic sense only, never
an opinion about the trade. One document per decision, written BEFORE the outcome is known.

Every action:   action, symbol (null only for a market-level "wait"), book, reason, market_context, evidence, change_mind
enter:          setup, attention, why_now, entry {type, level, max_price}, stop, target or exit_plan, expires_at,
                thesis {expected, why, holding, supporting, opposing, invalidation}, alternatives
exit:           reason only; modify: stop and/or target; cancel: plan_id
"""
from __future__ import annotations

import math

ACTIONS = ("enter", "wait", "reject", "hold", "modify", "exit", "cancel")
ENGINE_ACTIONS = ("enter", "modify", "exit", "cancel")          # the rest are recorded, nothing is executed
BOOKS = ("intraday", "swing")
SETUPS = ("pre_breakout", "early_move", "unusual_volume", "relative_strength", "pullback", "reversal", "catalyst",
          "sector_rotation", "other")
ENTRY_TYPES = ("now", "breakout", "pullback")
COMMON = {"action", "symbol", "book", "reason", "market_context", "evidence", "change_mind", "alternatives"}
FIELDS = {"enter": {"setup", "attention", "why_now", "entry", "stop", "target", "exit_plan", "expires_at", "thesis"},
          "modify": {"stop", "target"}, "cancel": {"plan_id"}}
WATCHING = {"setup", "attention", "why_now", "thesis"}          # optional on wait / reject / hold
THESIS = ("expected", "why", "holding", "supporting", "opposing", "invalidation")


def num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def _text(x) -> bool:
    return isinstance(x, str) and bool(x.strip())


def validate(doc) -> list[str]:
    """Problems, each naming the field and what is needed; empty when the document is acceptable."""
    if not isinstance(doc, dict):
        return ["the decision must be a JSON object"]
    a = doc.get("action")
    if a not in ACTIONS:
        return [f"action: one of {', '.join(ACTIONS)}"]
    out = []
    extra = set(doc) - COMMON - FIELDS.get(a, WATCHING)
    if extra:
        hint = "; quantity and P&L are calculated by Python" if extra & {"qty", "quantity", "size", "pnl"} else ""
        out.append(f"unknown field(s) for {a}: {', '.join(sorted(extra))}{hint}")
    if not _text(doc.get("symbol")) and not (a == "wait" and doc.get("symbol") is None):
        out.append("symbol: the NSE symbol (null only for a market-level wait)")
    if doc.get("book") not in BOOKS:
        out.append(f"book: one of {', '.join(BOOKS)}")
    for f in ("reason", "change_mind"):
        if not _text(doc.get(f)):
            out.append(f"{f}: required text")
    mc = doc.get("market_context")
    if not isinstance(mc, dict) or not _text(mc.get("regime")):
        out.append("market_context.regime: your reading of the market now")
    ev = doc.get("evidence")
    if not isinstance(ev, list) or not ev or not all(_text(x) for x in ev):
        out.append("evidence: evidence ids returned by the desk read commands")
    if a == "enter":
        out += _enter(doc)
    elif a == "modify":
        if doc.get("stop") is None and doc.get("target") is None:
            out.append("modify: give a new stop, a new target, or both")
        out += [f"{f}: a positive price" for f in ("stop", "target") if doc.get(f) is not None and not num(doc[f])]
    elif a == "cancel" and not _text(doc.get("plan_id")):
        out.append("plan_id: the plan to cancel")
    return out


def _enter(d: dict) -> list[str]:
    out = []
    if d.get("setup") not in SETUPS:
        out.append(f"setup: one of {', '.join(SETUPS)}")
    out += [f"{f}: required text" for f in ("attention", "why_now") if not _text(d.get(f))]
    if not isinstance(d.get("alternatives"), list) or not d["alternatives"]:
        out.append("alternatives: what else you considered, including not trading")
    t = d.get("thesis")
    t = t if isinstance(t, dict) else {}
    for f in THESIS:
        ok = isinstance(t.get(f), list) and t[f] if f in ("supporting", "opposing") else _text(t.get(f))
        if not ok:
            out.append(f"thesis.{f}: required" + (" (a non-empty list)" if f in ("supporting", "opposing") else ""))
    e = d.get("entry")
    e = e if isinstance(e, dict) else {}
    if e.get("type") not in ENTRY_TYPES:
        out.append(f"entry.type: one of {', '.join(ENTRY_TYPES)}")
    if not num(e.get("max_price")):
        out.append("entry.max_price: the highest price you accept, costs of slippage included")
    if e.get("type") in ("breakout", "pullback") and not num(e.get("level")):
        out.append("entry.level: the trigger price for a breakout or pullback")
    if not num(d.get("stop")):
        out.append("stop: a positive price")
    if d.get("target") is None and not _text(d.get("exit_plan")):
        out.append("target or exit_plan: say how the trade ends if it works")
    if d.get("target") is not None and not num(d["target"]):
        out.append("target: a positive price")
    if not _text(d.get("expires_at")):
        out.append("expires_at: HH:MM IST after which the plan is dropped")
    if out:
        return out
    lv, mx, st, tg = e.get("level"), e["max_price"], d["stop"], d.get("target")
    if lv is not None and lv > mx:
        out.append(f"entry.level {lv} is above entry.max_price {mx}: it could never fill")
    if st >= (lv if lv is not None else mx):
        out.append(f"stop {st} must be below the entry (long only)")
    if tg is not None and tg <= mx:
        out.append(f"target {tg} must be above entry.max_price {mx}")
    return out
