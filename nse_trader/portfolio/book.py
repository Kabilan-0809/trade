"""Virtual trading book (historical or paper; no live mode). Deterministic accounting.

A book holds capital, open positions, closed trades, the trading day's starting
equity, halts (daily loss, reconciliation mismatch) and processed intent ids (so a
signal is never acted on twice, also across restarts). Persistence: store.py.

Accounting (cash equities, no leverage assumed):
- Charges of every executed order reduce realised P&L when the order executes.
- Equity = initial capital + realised net P&L + unrealised P&L at the supplied marks.
- Notional of a position = qty x mark (long and short alike).
- Open risk of a position = qty x |entry - stop|.
"""

from __future__ import annotations

import copy
from datetime import date, datetime

BOOK_FORMAT = 1
BOOK_MODES = ("historical", "paper", "synthetic")
DAY_HALTS = ("daily_loss_limit", "risk_limit_breach")   # cleared only by the start of the next trading day


class BookError(ValueError):
    """Inconsistent operation (unknown position, day change with open positions, ...)."""


def new_book(*, book_id: str, mode: str, strategies: list[str], initial_capital: float, metadata: dict,
             created_at: datetime) -> dict:
    if mode not in BOOK_MODES:
        raise BookError(f"mode {mode!r} not allowed (only {BOOK_MODES}; no live mode)")
    if not (initial_capital > 0):
        raise BookError("initial capital must be positive")
    if not strategies:
        raise BookError("a book needs at least one strategy")
    return {"format": BOOK_FORMAT, "book_id": book_id, "mode": mode, "strategies": sorted(strategies),
            "initial_capital": float(initial_capital), "realised_gross": 0.0, "costs_paid": 0.0,
            "trading_day": None, "day_start_equity": None, "day_realised_net": 0.0,
            "halts": [], "positions": {}, "closed": [], "processed_intents": [], "marks": {},
            "events": [], "seq": 0, "created_at": created_at.isoformat(timespec="seconds"),
            "updated_at": created_at.isoformat(timespec="seconds"), "metadata": metadata}


def _event(book: dict, at: datetime, kind: str, **detail) -> None:
    book["seq"] += 1
    book["events"].append({"seq": book["seq"], "at": at.isoformat(timespec="seconds"), "kind": kind, **detail})
    book["updated_at"] = at.isoformat(timespec="seconds")


def realised_net(book: dict) -> float:
    return book["realised_gross"] - book["costs_paid"]


def set_marks(book: dict, marks: dict[str, dict]) -> None:
    """marks: {key: {"price": float, "time": iso}} from the caller's market data."""
    for k, m in marks.items():
        if not (m.get("price", 0) > 0):
            raise BookError(f"invalid mark for {k}")
        book["marks"][k] = {"price": float(m["price"]), "time": m["time"]}


def unmarked(book: dict) -> list[str]:
    return sorted(k for k in book["positions"] if k not in book["marks"])


def unrealised(book: dict) -> dict:
    out = {}
    for k, p in book["positions"].items():
        m = book["marks"].get(k)
        if m is None:
            out[k] = None
            continue
        sgn = 1 if p["side"] == "long" else -1
        out[k] = sgn * (m["price"] - p["entry_price"]) * p["qty"]
    return out


def equity(book: dict) -> float | None:
    """None when any open position has no mark (callers must fail closed)."""
    u = unrealised(book)
    if any(v is None for v in u.values()):
        return None
    return book["initial_capital"] + realised_net(book) + sum(u.values())


def notional(book: dict) -> float | None:
    tot = 0.0
    for k, p in book["positions"].items():
        m = book["marks"].get(k)
        if m is None:
            return None
        tot += p["qty"] * m["price"]
    return tot


def open_risk(book: dict) -> float:
    return sum(p["qty"] * abs(p["entry_price"] - p["stop"]) for p in book["positions"].values())


def counts(book: dict) -> dict:
    ps = book["positions"].values()
    return {"open": len(book["positions"]), "long": sum(p["side"] == "long" for p in ps),
            "short": sum(p["side"] == "short" for p in ps)}


def active_halts(book: dict) -> list[dict]:
    return [h for h in book["halts"] if h["active"]]


def halt(book: dict, at: datetime, reason: str, detail: str, day: date | None = None) -> None:
    if any(h["active"] and h["reason"] == reason for h in book["halts"]):
        return
    book["halts"].append({"reason": reason, "detail": detail, "at": at.isoformat(timespec="seconds"),
                          "day": day.isoformat() if day else None, "active": True})
    _event(book, at, "halt", reason=reason, detail=detail)


def clear_halt(book: dict, at: datetime, reason: str, why: str) -> None:
    for h in book["halts"]:
        if h["active"] and h["reason"] == reason:
            h["active"] = False
            h["cleared_at"] = at.isoformat(timespec="seconds")
            h["cleared_because"] = why
            _event(book, at, "halt_cleared", reason=reason, detail=why)


def start_day(book: dict, day: date, at: datetime) -> None:
    """Begin a trading day. Intraday book: the previous day must be flat. Clears daily halts."""
    if book["trading_day"] == day.isoformat():
        return
    if book["positions"]:
        raise BookError(f"cannot start {day}: {len(book['positions'])} position(s) still open from "
                        f"{book['trading_day']} (intraday positions must be squared off)")
    eq = book["initial_capital"] + realised_net(book)
    book["trading_day"] = day.isoformat()
    book["day_start_equity"] = eq
    book["day_realised_net"] = 0.0
    book["marks"] = {}
    for h in book["halts"]:
        if h["active"] and h["reason"] in DAY_HALTS:
            h["active"] = False
            h["cleared_at"] = at.isoformat(timespec="seconds")
            h["cleared_because"] = "new trading day"
    _event(book, at, "start_day", day=day.isoformat(), day_start_equity=eq)


def start_day_with_carry(book: dict, day: date, at: datetime) -> list[str]:
    """Paper only (P5, user decision 2026-12-21): begin a day while UNRESOLVED positions remain from the previous
    session. They are not squared off at any price here; the caller must exit them at the first qualifying quote.
    Day-start equity is realised equity only (carried positions' gap counts against the new day). Additive: the
    historical path keeps using start_day, which still refuses open positions."""
    if book["mode"] == "historical":
        raise BookError("carrying positions is a paper-session rule only")
    if book["trading_day"] == day.isoformat():
        raise BookError(f"{day} already started")
    carried = sorted(book["positions"])
    eq = book["initial_capital"] + realised_net(book)
    book["trading_day"] = day.isoformat()
    book["day_start_equity"] = eq
    book["day_realised_net"] = 0.0
    book["marks"] = {}
    for h in book["halts"]:
        if h["active"] and h["reason"] in DAY_HALTS:
            h["active"] = False
            h["cleared_at"] = at.isoformat(timespec="seconds")
            h["cleared_because"] = "new trading day"
    _event(book, at, "start_day_carry", day=day.isoformat(), day_start_equity=eq, carried=carried)
    return carried


def check_daily_loss(book: dict, max_daily_loss_pct: float, at: datetime) -> dict:
    """Halts new entries for the day once the loss from the day's starting equity reaches the limit.
    Open positions stay protected by their stops and the square-off."""
    eq = equity(book)
    start = book["day_start_equity"]
    if start is None:
        raise BookError("no trading day started")
    if eq is None:
        return {"breached": None, "detail": "equity unknown: positions not marked " + ", ".join(unmarked(book))}
    loss = start - eq
    limit = start * max_daily_loss_pct / 100.0
    breached = loss >= limit
    if breached:
        halt(book, at, "daily_loss_limit", f"loss {loss:.2f} >= limit {limit:.2f} ({max_daily_loss_pct} % of "
                                           f"day-start equity {start:.2f})", date.fromisoformat(book["trading_day"]))
    return {"breached": breached, "loss": loss, "limit": limit, "equity": eq}


def _iso_t(t):
    return t.isoformat(timespec="seconds") if hasattr(t, "isoformat") else t


def open_position(book: dict, *, intent_id: str, key: str, symbol: str, side: str, strategy: str, qty: int,
                  fill: dict, stop: float, target: float | None, charges: dict, at: datetime,
                  tradability: str, labels: list[str]) -> dict:
    """First fill of an entry order. Later fills of the SAME order use add_fill (a partial fill
    completing, never pyramiding)."""
    if key in book["positions"]:
        raise BookError(f"{symbol}: position already open (no pyramiding)")
    if intent_id in book["processed_intents"]:
        raise BookError(f"intent {intent_id} already processed")
    if strategy not in book["strategies"]:
        raise BookError(f"strategy {strategy} does not trade in book {book['book_id']}")
    if qty < 1:
        raise BookError("quantity must be >= 1")
    t = _iso_t(fill["time"])
    pos = {"key": key, "symbol": symbol, "side": side, "strategy": strategy, "qty": int(qty),
           "entry_price": fill["price"], "entry_raw_price": fill["raw_price"],
           "entry_time": t, "stop": stop, "target": target, "intent_id": intent_id,
           "entry_charges": charges, "entry_costs_open": charges["total"], "filled_qty": int(qty),
           "entry_fills": [{"time": t, "qty": int(qty), "price": fill["price"], "raw_price": fill["raw_price"],
                            "costs": charges["total"]}],
           "exited_qty": 0, "tradability": tradability, "labels": list(labels)}
    book["positions"][key] = pos
    book["processed_intents"].append(intent_id)
    book["costs_paid"] += charges["total"]
    book["day_realised_net"] -= charges["total"]
    book["marks"][key] = {"price": fill["price"], "time": t}
    _event(book, at, "open", key=key, symbol=symbol, side=side, qty=qty, price=fill["price"], intent_id=intent_id)
    return pos


def add_fill(book: dict, *, key: str, intent_id: str, qty: int, fill: dict, charges: dict, at: datetime,
             stop: float | None = None, target: float | None = None) -> dict:
    """Another fill of the same entry order (partial fill continuing). Entry price becomes the
    quantity-weighted average. Refused for any other intent (no pyramiding) or after an exit began."""
    p = book["positions"].get(key)
    if p is None:
        raise BookError(f"no open position {key}")
    if p["intent_id"] != intent_id:
        raise BookError(f"{p['symbol']}: a different order cannot add to the position (no pyramiding)")
    if p.get("exited_qty"):
        raise BookError(f"{p['symbol']}: exit already started; the entry order cannot add")
    if qty < 1:
        raise BookError("quantity must be >= 1")
    t = _iso_t(fill["time"])
    tot = p["qty"] + int(qty)
    p["entry_price"] = (p["entry_price"] * p["qty"] + fill["price"] * qty) / tot
    p["entry_raw_price"] = (p["entry_raw_price"] * p["qty"] + fill["raw_price"] * qty) / tot
    p["qty"] = tot
    p["filled_qty"] = p.get("filled_qty", 0) + int(qty)
    p["entry_costs_open"] = p.get("entry_costs_open", p["entry_charges"]["total"]) + charges["total"]
    p.setdefault("entry_fills", []).append({"time": t, "qty": int(qty), "price": fill["price"],
                                            "raw_price": fill["raw_price"], "costs": charges["total"]})
    if stop is not None:
        p["stop"] = stop
    if target is not None:
        p["target"] = target
    book["costs_paid"] += charges["total"]
    book["day_realised_net"] -= charges["total"]
    book["marks"][key] = {"price": fill["price"], "time": t}
    _event(book, at, "add_fill", key=key, qty=qty, price=fill["price"], intent_id=intent_id)
    return p


def reduce_position(book: dict, *, key: str, qty: int, fill: dict, reason: str, charges: dict,
                    at: datetime) -> dict:
    """Exit `qty` shares (a partial or the final exit). Entry costs are allocated pro rata to the
    exited shares. The position closes only when its quantity reaches 0."""
    p = book["positions"].get(key)
    if p is None:
        raise BookError(f"no open position {key}")
    if not (1 <= qty <= p["qty"]):
        raise BookError(f"{p['symbol']}: exit quantity {qty} outside 1..{p['qty']}")
    sgn = 1 if p["side"] == "long" else -1
    gross = sgn * (fill["price"] - p["entry_price"]) * qty
    open_costs = p.get("entry_costs_open", p["entry_charges"]["total"])
    entry_part = open_costs * qty / p["qty"]
    remaining = p["qty"] - qty
    trade = dict(copy.deepcopy(p), qty=int(qty), exit_price=fill["price"], exit_raw_price=fill["raw_price"],
                 exit_time=_iso_t(fill["time"]), exit_reason=reason, exit_charges=charges, gross_pnl=gross,
                 costs=entry_part + charges["total"], net_pnl=gross - entry_part - charges["total"],
                 partial=remaining > 0, remaining_qty=remaining)
    book["closed"].append(trade)
    book["realised_gross"] += gross
    book["costs_paid"] += charges["total"]
    book["day_realised_net"] += gross - charges["total"]
    if remaining == 0:
        book["positions"].pop(key)
        book["marks"].pop(key, None)
    else:
        p["qty"] = remaining
        p["entry_costs_open"] = open_costs - entry_part
        p["exited_qty"] = p.get("exited_qty", 0) + int(qty)
    _event(book, at, "close" if remaining == 0 else "partial_close", key=key, reason=reason, qty=qty,
           price=fill["price"], gross=gross, remaining=remaining)
    return trade


def close_position(book: dict, *, key: str, fill: dict, reason: str, charges: dict, at: datetime) -> dict:
    p = book["positions"].get(key)
    if p is None:
        raise BookError(f"no open position {key}")
    return reduce_position(book, key=key, qty=p["qty"], fill=fill, reason=reason, charges=charges, at=at)


def reconcile(book: dict, source: list[dict], at: datetime, source_name: str) -> dict:
    """Compare the book with an external position list [{key, side, qty}] (paper fill ledger,
    later a broker). Any difference halts new entries until a later reconciliation matches.
    The book is never silently rewritten to match the source."""
    ext = {}
    dup = []
    for r in source:
        if r["key"] in ext:
            dup.append(r["key"])
        ext[r["key"]] = (r["side"], int(r["qty"]))
    mine = {k: (p["side"], p["qty"]) for k, p in book["positions"].items()}
    mism = []
    for k in sorted(set(mine) | set(ext)):
        if mine.get(k) != ext.get(k):
            mism.append({"key": k, "book": mine.get(k), "source": ext.get(k)})
    for k in dup:
        mism.append({"key": k, "book": mine.get(k), "source": "duplicate rows"})
    ok = not mism
    if ok:
        clear_halt(book, at, "reconciliation_mismatch", f"matched {source_name}")
    else:
        halt(book, at, "reconciliation_mismatch", f"{len(mism)} difference(s) against {source_name}")
    _event(book, at, "reconcile", source=source_name, ok=ok, differences=len(mism))
    return {"ok": ok, "mismatches": mism, "source": source_name}
