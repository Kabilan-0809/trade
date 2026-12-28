"""Entry size for a position held overnight. A stop does not limit an overnight loss: the price can open below it. So
size is the smallest of the usual stop risk and a stress loss in which every holding opens `gap_pct` lower at once."""
from __future__ import annotations

import math


def size(state: dict, *, price: float, stop: float, limits: dict) -> dict:
    """state: ledger state with every position valued. Quantity 0 with reasons when anything is missing or exceeded."""
    why = [f"{k} is not set by the user" for k in ("capital", *LIMITS) if limits.get(k) is None]
    if why:
        return {"quantity": 0, "reasons": why}
    if not 0 < stop < price:
        return {"quantity": 0, "reasons": ["the stop must be below the price"]}
    frozen = [s for s, p in state["positions"].items() if p["frozen"]]
    if frozen:
        return {"quantity": 0, "reasons": [f"positions waiting for the user: {', '.join(sorted(frozen))}"]}
    if len(state["positions"]) >= limits["max_positions"]:
        return {"quantity": 0, "reasons": [f"{limits['max_positions']} positions are open"]}
    eq = state["equity"]
    held = sum(p["qty"] * p["close"] for p in state["positions"].values())
    risk = sum(p["qty"] * max(0.0, p["close"] - p["stop"]) for p in state["positions"].values())
    gap = limits["gap_pct"] / 100.0
    pct = lambda k: eq * limits[k] / 100.0                                          # noqa: E731
    caps = {"risk_per_trade_pct": pct("risk_per_trade_pct") / (price - stop),
            "max_open_risk_pct": (pct("max_open_risk_pct") - risk) / (price - stop),
            "max_gap_loss_per_stock_pct": pct("max_gap_loss_per_stock_pct") / (price * gap),
            "max_gap_loss_total_pct": (pct("max_gap_loss_total_pct") - held * gap) / (price * gap),
            "max_exposure_pct": (pct("max_exposure_pct") - held) / price,
            "cash": state["cash"] * 0.99 / price}                                   # 1 % kept for charges
    k = min(caps, key=caps.get)
    q = max(0, math.floor(caps[k] + 1e-9))
    return {"quantity": q, "limited_by": k, "reasons": [] if q else [f"no room under {k}"],
            "loss_at_stop": round(q * (price - stop), 2), "loss_if_all_open_lower": round((held + q * price) * gap, 2)}


LIMITS = ("max_positions", "risk_per_trade_pct", "max_open_risk_pct", "gap_pct", "max_gap_loss_per_stock_pct",
          "max_gap_loss_total_pct", "max_exposure_pct")
