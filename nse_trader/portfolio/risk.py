"""Deterministic pre-trade risk manager and capital allocation (historical / paper only).

Nothing in this module can be overridden by a caller: there is no bypass parameter,
limits come only from a validated portfolio specification (whose safety rules cannot
be switched off), and every decision records its inputs and reasons. Claude reads the
decisions; it cannot change them.

Order of a decision (all gates are evaluated and every failure is recorded):
 1. gates: kill switch, active halts (daily loss, reconciliation), trading day, strategy
    of the book, duplicate intent, valid signal, eligibility for the side (paper: only
    VERIFIED tradability), duplicate position (no pyramiding), positions marked,
    position counts (total / long / short), stop on the correct side;
 2. sizing: qty = floor(equity x risk_per_trade % / |entry - stop|), then capped by the
    remaining combined open risk, remaining gross exposure, available capital (1x equity,
    no leverage assumed) and liquidity participation (pct of the mean volume of the N
    completed 1-minute bars before the entry bar; the entry bar's own volume is never used);
    0 shares = rejected with the binding constraint;
 3. optional cost projection (cost_fn(qty, price, side) -> charges): the quantity is reduced until open risk, gross exposure
    and capital stay within their limits of the equity AFTER the order's own estimated charges
    (binding "post_cost_projection"). This only ever tightens a limit.

After every actual fill the caller runs post_fill_check: open risk at the actual (slipped) entry
prices, gross exposure and capital against the configured limits of the current equity (which
already includes every charge paid). There is no tolerance: any excess is a breach. A breach
halts new entries ("risk_limit_breach", for the rest of the trading day); open positions keep
their stops and exits, and nothing is closed by the check itself.

Exit liquidity (exit_capacity): the participation cap of the prior completed 1-minute bars of
the session. With fewer bars than the lookback the evidence is insufficient; what happens then
is an explicit scenario: strict = no fill (the exit stays pending), exploratory = the documented
fallback (the same participation % of the mean volume of the k >= min_evidence_bars bars that
exist), labelled ASSUMED and reported separately. Liquidity is never unlimited.
"""

from __future__ import annotations

import math
from datetime import date, datetime

from . import book as B

QTY_EPS = 1e-9


def _floor(x: float) -> int:
    return max(0, int(math.floor(x + QTY_EPS)))


def kill_switch_active(paths) -> bool:
    """True when runtime/KILL exists. Read-only: this code never creates or deletes it."""
    return paths.kill_switch.exists()


def participation_cap(prior_1m: list, entry_at: datetime, sizing: dict) -> dict:
    n = sizing["participation_lookback_bars"]
    day = entry_at.date()
    bars = [b for b in prior_1m if b.interval_minutes == 1 and b.complete and b.start.date() == day
            and b.end <= entry_at]
    bars = bars[-n:]
    if len(bars) < n:
        return {"qty": None, "detail": f"{len(bars)} completed 1-minute bar(s) before {entry_at:%H:%M}, need {n} "
                                       "(participation cannot be measured; fail closed)"}
    mean = sum(b.volume for b in bars) / n
    return {"qty": _floor(mean * sizing["max_participation_pct_of_bar_volume"] / 100.0),
            "mean_volume": mean, "bars": [b.start.isoformat(timespec="minutes") for b in bars]}


def evaluate_entry(book: dict, cand: dict, *, portfolio: dict, now: datetime, kill_switch: bool,
                   prior_1m: list, reserved: tuple | list = (), cost_fn=None) -> dict:
    """cand: {intent_id, strategy, key, symbol, side, reference_price, stop, signal}.
    reserved: entries already accepted in the same allocation round (they count as open)."""
    lim, sz = portfolio["limits"], portfolio["sizing"]
    side, key = cand.get("side"), cand.get("key")
    reasons = []
    if kill_switch:
        reasons.append("kill_switch_active: no new entries (exits continue)")
    if book["mode"] not in B.BOOK_MODES:
        reasons.append(f"book mode {book['mode']!r} not allowed")
    for h in B.active_halts(book):
        reasons.append(f"halted: {h['reason']} ({h['detail']})")
    if book["trading_day"] != now.date().isoformat():
        reasons.append(f"trading day {now.date()} not started for this book")
    if cand.get("strategy") not in book["strategies"]:
        reasons.append(f"strategy {cand.get('strategy')!r} does not trade in book {book['book_id']}")
    if cand.get("intent_id") in book["processed_intents"] or any(r["intent_id"] == cand.get("intent_id")
                                                                  for r in reserved):
        reasons.append("duplicate_intent: this signal was already acted on")
    sig = cand.get("signal")
    if not isinstance(sig, dict) or sig.get("signal") is not True or sig.get("side") != side \
            or sig.get("key") != key:
        reasons.append("missing_or_invalid_signal")
        sig = sig if isinstance(sig, dict) else {}
    el = sig.get("eligibility")
    if not el:
        reasons.append("missing_eligibility: no eligibility record")
    elif el.get("side") != side or not el.get("eligible"):
        reasons.append(("missing_short_eligibility" if side == "short" else "missing_long_eligibility")
                       + ": " + "; ".join(el.get("failures") or ["not eligible for this side"]))
    trad = sig.get("tradability")
    if book["mode"] == "paper" and trad != "VERIFIED":
        reasons.append(f"paper mode needs VERIFIED tradability, got {trad!r}")
    if key in book["positions"] or any(r["key"] == key for r in reserved):
        reasons.append("duplicate_position: one position per stock, no pyramiding")
    eq = B.equity(book)
    if eq is None:
        reasons.append("positions not marked: equity unknown (fail closed): " + ", ".join(B.unmarked(book)))
    c = B.counts(book)
    n_open = c["open"] + len(reserved)
    n_side = c[side] + sum(r["side"] == side for r in reserved) if side in ("long", "short") else 0
    if side not in ("long", "short"):
        reasons.append(f"side {side!r}")
    if n_open >= lim["max_open_positions"]:
        reasons.append(f"max_open_positions {lim['max_open_positions']} reached")
    if side in ("long", "short") and n_side >= lim[f"max_{side}_positions"]:
        reasons.append(f"max_{side}_positions {lim[f'max_{side}_positions']} reached")
    price, stop = cand.get("reference_price"), cand.get("stop")
    rps = None
    if not (isinstance(price, (int, float)) and price > 0 and isinstance(stop, (int, float)) and stop > 0):
        reasons.append("invalid reference price or stop")
    else:
        rps = (price - stop) if side == "long" else (stop - price)
        if not (rps > 0):
            reasons.append("stop on the wrong side of the entry")
    out = {"intent_id": cand.get("intent_id"), "strategy": cand.get("strategy"), "key": key,
           "symbol": cand.get("symbol"), "side": side, "accepted": False, "qty": 0, "reasons": reasons,
           "binding": None, "constraints": {}, "inputs": {}, "labels": list(sig.get("labels") or []),
           "execution_uncertainties": list(sig.get("execution_uncertainties") or []), "tradability": trad,
           "decided_at": now.isoformat(timespec="seconds")}
    if reasons:
        return out
    entry_at = cand.get("entry_at") or sig.get("entry_at")
    _size(out, book, eq, rps, price, stop, lim, sz, reserved, entry_at, prior_1m, already_qty=0, cost_fn=cost_fn)
    if out["reasons"]:
        return out
    qty = out["qty"]
    out.update(accepted=True, qty=qty, risk_per_share=rps, reference_price=price, stop=stop)
    return out


def _size(out: dict, book: dict, eq: float, rps: float, price: float, stop: float, lim: dict, sz: dict,
          reserved, entry_at, prior_1m: list, already_qty: int, cap_qty: int | None = None,
          cost_fn=None) -> None:
    """Shared sizing for new entries and for continuing a partially filled order. Writes
    constraints, inputs, binding, qty (or a 0-share rejection reason) into `out`."""
    res_risk = sum(r["qty"] * r["risk_per_share"] for r in reserved)
    res_notional = sum(r["qty"] * r["reference_price"] for r in reserved)
    notional = B.notional(book) + res_notional
    risk_budget = eq * lim["risk_per_trade_pct"] / 100.0
    open_rem = eq * lim["max_open_risk_pct"] / 100.0 - B.open_risk(book) - res_risk
    gross_rem = eq * lim["max_gross_exposure_pct"] / 100.0 - notional
    cap_rem = eq - notional                       # 1x equity: MIS leverage is never assumed
    liq = participation_cap(prior_1m, entry_at, sz) if entry_at else {"qty": None, "detail": "no entry time"}
    cons = {"risk_budget": max(0, _floor(risk_budget / rps) - already_qty), "open_risk_limit": _floor(open_rem / rps),
            "gross_exposure_limit": _floor(gross_rem / price), "insufficient_capital": _floor(cap_rem / price),
            "liquidity_cap": liq["qty"]}
    if cap_qty is not None:
        cons["order_remaining"] = cap_qty
    out["constraints"] = cons
    out["inputs"] = {"equity": eq, "risk_per_share": rps, "reference_price": price, "stop": stop,
                     "risk_budget": risk_budget, "open_risk_remaining": open_rem,
                     "gross_exposure_remaining": gross_rem, "capital_remaining": cap_rem,
                     "liquidity": liq, "reserved_entries": len(reserved), "already_filled": already_qty}
    if liq["qty"] is None:
        out["reasons"] = ["liquidity_unmeasurable: " + liq["detail"]]
        out["binding"] = "liquidity_cap"
        return
    qty = min(cons.values())
    binding = next(k for k in ("risk_budget", "open_risk_limit", "gross_exposure_limit", "insufficient_capital",
                               "liquidity_cap", "order_remaining") if k in cons and cons[k] == qty)
    if cost_fn is not None and qty >= 1:
        base_risk = B.open_risk(book) + res_risk

        def fits(q: int) -> bool:
            eq2 = eq - cost_fn(q, price, out["side"])
            return (base_risk + q * rps <= eq2 * lim["max_open_risk_pct"] / 100.0
                    and notional + q * price <= eq2 * lim["max_gross_exposure_pct"] / 100.0
                    and notional + q * price <= eq2)
        if not fits(qty):
            lo, hi = 0, qty                       # fits(lo) assumed for lo = 0; monotone in q
            while hi - lo > 1:
                mid = (lo + hi) // 2
                lo, hi = (mid, hi) if fits(mid) else (lo, mid)
            cons["post_cost_projection"] = lo
            qty, binding = lo, "post_cost_projection"
            out["inputs"]["post_cost_projection"] = {"qty": lo, "estimated_charges": cost_fn(lo, price, out["side"]) if lo else 0.0}
    out["binding"] = binding
    out["qty"] = qty
    if qty < 1:
        out["qty"] = 0
        out["reasons"] = [f"{binding}: leaves 0 shares"]


def evaluate_continuation(book: dict, order: dict, *, portfolio: dict, now: datetime, kill_switch: bool,
                          prior_1m: list, cost_fn=None) -> dict:
    """Risk decision for the next fill of an entry order that is already partially filled.
    order: {intent_id, key, side, reference_price, stop, remaining_qty, entry_at}. The same gates
    and limits as a new entry apply (kill switch, halts, marks, open risk, exposure, capital,
    liquidity), the already-filled shares count against the risk budget. No override."""
    lim, sz = portfolio["limits"], portfolio["sizing"]
    key, side = order.get("key"), order.get("side")
    reasons = []
    if kill_switch:
        reasons.append("kill_switch_active: no new entries (exits continue)")
    for h in B.active_halts(book):
        reasons.append(f"halted: {h['reason']} ({h['detail']})")
    pos = book["positions"].get(key)
    if pos is None or pos["intent_id"] != order.get("intent_id"):
        reasons.append("no partially filled position for this order")
    elif pos.get("exited_qty"):
        reasons.append("exit already started: the entry order cannot add")
    eq = B.equity(book)
    if eq is None:
        reasons.append("positions not marked: equity unknown (fail closed): " + ", ".join(B.unmarked(book)))
    price, stop = order.get("reference_price"), order.get("stop")
    rps = None
    if not (isinstance(price, (int, float)) and price > 0 and isinstance(stop, (int, float)) and stop > 0):
        reasons.append("invalid reference price or stop")
    else:
        rps = (price - stop) if side == "long" else (stop - price)
        if not (rps > 0):
            reasons.append("stop on the wrong side of the entry")
    out = {"intent_id": order.get("intent_id"), "key": key, "side": side, "accepted": False, "qty": 0,
           "reasons": reasons, "binding": None, "constraints": {}, "inputs": {}, "continuation": True,
           "decided_at": now.isoformat(timespec="seconds")}
    if reasons:
        return out
    _size(out, book, eq, rps, price, stop, lim, sz, (), order.get("entry_at"), prior_1m,
          already_qty=pos["qty"], cap_qty=int(order["remaining_qty"]), cost_fn=cost_fn)
    if out["reasons"]:
        return out
    out.update(accepted=True, risk_per_share=rps, reference_price=price, stop=stop)
    return out


LIQUIDITY_SCENARIOS = ("strict", "exploratory")
FALLBACK_LABEL = ("LIQUIDITY ASSUMED (exploratory fallback): capacity from fewer prior bars than the lookback; "
                  "not measured to the standard of the participation cap and not verified")


def exit_capacity(prior_1m: list, at: datetime, portfolio: dict, *, scenario: str = "strict",
                  fallback: dict | None = None) -> dict:
    """Shares an exit may execute in the 1-minute bar starting `at`. Exits are never blocked by risk
    limits, only by liquidity evidence; liquidity is never assumed unlimited.
    -> {qty (None = no fill this bar), basis: participation_cap | fallback_reduced_lookback | None,
        evidence_bars, needed_bars, detail, label}"""
    if scenario not in LIQUIDITY_SCENARIOS:
        raise ValueError(f"liquidity scenario {scenario!r}: only {LIQUIDITY_SCENARIOS}")
    sz = portfolio["sizing"]
    n = sz["participation_lookback_bars"]
    cap = participation_cap(prior_1m, at, sz)
    if cap["qty"] is not None:
        return {"qty": cap["qty"], "basis": "participation_cap", "evidence_bars": n, "needed_bars": n,
                "mean_volume": cap["mean_volume"], "detail": f"{sz['max_participation_pct_of_bar_volume']} % of the "
                f"mean volume of the {n} prior completed 1-minute bars", "label": None}
    bars = [b for b in prior_1m if b.interval_minutes == 1 and b.complete and b.start.date() == at.date()
            and b.end <= at][-n:]
    k = len(bars)
    held = {"qty": None, "basis": None, "evidence_bars": k, "needed_bars": n, "label": None}
    if scenario == "strict":
        return held | {"detail": f"strict liquidity scenario: {k} of {n} prior completed 1-minute bars; insufficient "
                                 "volume evidence, no fill this bar (exit stays pending)"}
    fb = fallback or {}
    if fb.get("insufficient_volume_evidence") != "reduced_lookback":
        raise ValueError("exploratory liquidity scenario needs the reduced_lookback fallback")
    m = fb["min_evidence_bars"]
    if k < m:
        return held | {"detail": f"exploratory fallback needs at least {m} prior completed bar(s), {k} exist: "
                                 "no fill this bar (exit stays pending)"}
    mean = sum(b.volume for b in bars) / k
    return {"qty": _floor(mean * sz["max_participation_pct_of_bar_volume"] / 100.0),
            "basis": "fallback_reduced_lookback", "evidence_bars": k, "needed_bars": n, "mean_volume": mean,
            "detail": f"{sz['max_participation_pct_of_bar_volume']} % of the mean volume of only {k} of {n} prior "
                      "bars (fallback assumption)", "label": FALLBACK_LABEL}


POST_FILL_HALT = "risk_limit_breach"


def post_fill_check(book: dict, *, portfolio: dict, at: datetime) -> dict:
    """Limits re-checked after an actual fill, at actual (slipped) entry prices, marks and the equity
    after every charge paid. No tolerance. A breach halts new entries for the trading day; it never
    closes, resizes or protects a position by itself (exits continue under their own rules)."""
    lim = portfolio["limits"]
    eq, nt, orisk = B.equity(book), B.notional(book), B.open_risk(book)
    out = {"at": at.isoformat(timespec="minutes"), "equity": eq, "open_risk": orisk, "gross_exposure": nt,
           "breaches": []}
    if eq is None or nt is None:
        out["breaches"].append({"limit": "equity_unknown", "detail": "positions not marked: " + ", ".join(B.unmarked(book))})
    else:
        lims = {"max_open_risk_pct": (orisk, eq * lim["max_open_risk_pct"] / 100.0),
                "max_gross_exposure_pct": (nt, eq * lim["max_gross_exposure_pct"] / 100.0),
                "capital_1x_equity": (nt, eq)}
        out["limits"] = {k: {"value": v, "limit": L} for k, (v, L) in lims.items()}
        for k, (v, L) in lims.items():
            if v > L:
                out["breaches"].append({"limit": k, "value": v, "limit_value": L, "excess": v - L,
                                        "detail": f"{k}: {v:.2f} > {L:.2f} after the fill"})
    if out["breaches"]:
        B.halt(book, at, POST_FILL_HALT, "; ".join(b["detail"] for b in out["breaches"]),
               date.fromisoformat(book["trading_day"]) if book.get("trading_day") else None)
    return out


def allocation_order(cands: list[dict]) -> list[dict]:
    """Deterministic: strategy rank (1 = best), then strategy id, then symbol, then key.
    In a shared book the strategies interleave by rank."""
    for c in cands:
        if not isinstance(c.get("rank"), int) or c["rank"] < 1:
            raise ValueError(f"{c.get('symbol')}: candidate without a rank")
    return sorted(cands, key=lambda c: (c["rank"], c["strategy"], c["symbol"], c["key"]))


def allocate(book: dict, cands: list[dict], *, portfolio: dict, now: datetime, kill_switch: bool,
             prior_1m_by_key: dict, cost_fn=None) -> dict:
    """Decide a batch of simultaneous candidates in allocation order; earlier acceptances
    consume slots, risk, exposure and capital. Pure: the book is not changed."""
    accepted, rejected, order = [], [], []
    for c in allocation_order(cands):
        d = evaluate_entry(book, c, portfolio=portfolio, now=now, kill_switch=kill_switch,
                           prior_1m=prior_1m_by_key.get(c["key"], []), reserved=accepted,
                           cost_fn=cost_fn)
        order.append(d["intent_id"])
        (accepted if d["accepted"] else rejected).append(d)
    return {"accepted": accepted, "rejected": rejected, "order": order}


def intent_id(strategy: str, key: str, decision_time: datetime) -> str:
    """One signal = one intent, stable across restarts."""
    return f"{strategy}|{key}|{decision_time.isoformat(timespec='minutes')}"
