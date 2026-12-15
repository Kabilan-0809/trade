"""Read-only summaries of books and risk limits for the CLI and UI. All numbers are
computed here (deterministic); callers only display them. Nothing is written."""

from __future__ import annotations

from pathlib import Path

from . import book as B
from . import store as ST

MODE_LABEL = {"historical": "HISTORICAL", "paper": "PAPER (simulated)", "synthetic": "SYNTHETIC"}

SAFETY_RULES = [
    "historical / paper / synthetic books only: no live mode, no order placement",
    "no caller override: evaluate_entry has no bypass parameter; limits come only from the validated portfolio spec",
    "the portfolio spec cannot disable a limit (unknown keys and pyramiding=true are rejected)",
    "kill switch runtime/KILL blocks new entries; the engine never creates or deletes it",
    "daily loss limit halts new entries until the next trading day",
    "reconciliation mismatch halts new entries until a later reconciliation matches; the book is never rewritten",
    "unmarked positions make equity unknown: new entries fail closed",
    "one position per stock, no pyramiding, one action per signal intent (also across restarts)",
    "paper mode needs VERIFIED tradability; historical ASSUMED tradability stays labelled",
    "liquidity: quantity <= participation % of the mean volume of prior completed 1-minute bars; unmeasurable = rejected",
    "capital: notional <= 1x equity (MIS leverage never assumed)",
]


def _pct(x, of):
    return None if x is None or not of else round(100.0 * x / of, 4)


def book_summary(book: dict, limits: dict) -> dict:
    eq = B.equity(book)
    notional = B.notional(book)
    risk = B.open_risk(book)
    c = B.counts(book)
    day_start = book["day_start_equity"]
    day_pnl = None if eq is None or day_start is None else eq - day_start
    loss_limit = None if day_start is None else day_start * limits["max_daily_loss_pct"] / 100.0
    unreal = B.unrealised(book)
    positions = []
    for k, p in sorted(book["positions"].items()):
        m = book["marks"].get(k)
        positions.append({"key": k, "symbol": p["symbol"], "side": p["side"], "strategy": p["strategy"],
                          "qty": p["qty"], "entry_price": p["entry_price"], "entry_time": p["entry_time"],
                          "stop": p["stop"], "target": p["target"], "mark": m["price"] if m else None,
                          "mark_time": m["time"] if m else None, "unrealised": unreal.get(k),
                          "open_risk": p["qty"] * abs(p["entry_price"] - p["stop"]),
                          "notional": p["qty"] * m["price"] if m else None,
                          "tradability": p["tradability"], "labels": p["labels"]})
    return {
        "book_id": book["book_id"], "mode": book["mode"], "data_label": MODE_LABEL[book["mode"]],
        "strategies": book["strategies"], "trading_day": book["trading_day"],
        "initial_capital": book["initial_capital"], "equity": eq, "realised_net": B.realised_net(book),
        "costs_paid": book["costs_paid"], "unrealised": None if eq is None else sum(unreal.values()),
        "day_start_equity": day_start, "day_pnl": day_pnl,
        "usage": {
            "open_positions": {"used": c["open"], "limit": limits["max_open_positions"]},
            "long_positions": {"used": c["long"], "limit": limits["max_long_positions"]},
            "short_positions": {"used": c["short"], "limit": limits["max_short_positions"]},
            "open_risk": {"used": risk, "limit": None if eq is None else eq * limits["max_open_risk_pct"] / 100.0,
                          "pct_of_equity": _pct(risk, eq)},
            "gross_exposure": {"used": notional,
                               "limit": None if eq is None else eq * limits["max_gross_exposure_pct"] / 100.0,
                               "pct_of_equity": _pct(notional, eq)},
            "daily_loss": {"used": None if day_pnl is None else max(0.0, -day_pnl), "limit": loss_limit},
        },
        "unmarked": B.unmarked(book), "halts": B.active_halts(book), "halt_history": book["halts"],
        "positions": positions, "closed_trades": len(book["closed"]),
        "recent_closed": book["closed"][-10:], "recent_events": book["events"][-15:],
        "metadata": book["metadata"], "updated_at": book["updated_at"],
    }


def scan_books(root: Path, limits: dict) -> dict:
    """Every book under runtime/portfolio/<mode>/; corrupt or tampered files are reported, not loaded."""
    books, refused = [], []
    for mode, path in ST.list_books(root):
        try:
            books.append(book_summary(ST.load(path), limits))
        except B.BookError as e:
            refused.append({"mode": mode, "file": path.name, "error": str(e)})
    return {"books": books, "refused": refused}
