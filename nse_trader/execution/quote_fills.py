"""Paper quote-based fill pricing for execution@4+ (D4, U3, U6). Pure: no I/O, no clock, no feed.

A paper fill happens only against a quote that already qualified under S3 (live.market_state.qualify).
Price: a buy at the best ask, a sell at the best bid, then the execution spec's additional adverse slippage
(`additional_slippage.bps_per_side`, U6) on top. The two costs are recorded separately:
- spread cost      = |quoted price - mid| per share (mid = (bid + ask) / 2), also in bps of mid;
- added slippage   = |fill price - quoted price| per share, also in bps of the quoted price;
Charges come from execution.costs.order_charges on the fill price. Quantity rules (Q7: depth, participation)
are not decided: the caller passes the quantity and this module does not check it against displayed size.
Historical bar execution (fills.py, execution@1-3) is untouched.
"""
from __future__ import annotations

from datetime import date

from . import costs as CO
from .fills import adverse

QUOTE_LABEL = ("PAPER QUOTE FILL (execution@4): best ask / best bid of an S3-qualifying live quote plus an "
               "assumed additional slippage; simulated, no order was sent")


class QuoteFillError(ValueError):
    pass


def quote_fill(*, action: str, qty: int, qualified: dict, execution: dict, ex_ref: str, ex_sha: str,
               day: date, multiplier: float = 1.0) -> dict:
    """Price one paper fill. `qualified` is the dict live.market_state.qualify returned; it must be ok."""
    if execution.get("entry_fill") != "quote_after_order":
        raise QuoteFillError(f"{ex_ref} is not a quote-based execution spec")
    if action not in ("buy", "sell"):
        raise QuoteFillError(f"action {action!r}")
    if not (isinstance(qty, int) and not isinstance(qty, bool) and qty > 0):
        raise QuoteFillError("qty must be a positive integer")
    if not qualified.get("ok"):
        raise QuoteFillError("quote did not qualify under S3: no fill (" + "; ".join(qualified.get("reasons", [])) + ")")
    bid, ask = qualified["bid"], qualified["ask"]
    if not (bid and ask and 0 < bid < ask):
        raise QuoteFillError("qualified quote lacks a valid uncrossed book")
    side_px = execution["price_reference"]["buy" if action == "buy" else "sell"]
    quoted = {"best_ask": ask, "best_bid": bid}[side_px]
    mid = (bid + ask) / 2.0
    bps = float(execution["additional_slippage"]["bps_per_side"])
    price = adverse(quoted, action, bps)
    spread_ps = abs(quoted - mid)
    slip_ps = abs(price - quoted)
    ch = CO.order_charges(action, qty, price, day, execution, ex_ref, ex_sha, multiplier)
    return {
        "action": action, "qty": qty, "price": price,
        "quote": {"bid": bid, "ask": ask, "bid_qty": qualified.get("bid_qty"), "ask_qty": qualified.get("ask_qty"),
                  "mid": mid, "quoted_price": quoted, "reference": side_px, "t_exch": qualified.get("t_exch"),
                  "age_seconds": qualified.get("age_seconds"), "wait_seconds": qualified.get("wait_seconds")},
        "spread_cost": {"per_share": spread_ps, "amount": spread_ps * qty, "bps_of_mid": spread_ps / mid * 1e4},
        "additional_slippage": {"per_share": slip_ps, "amount": slip_ps * qty, "bps": bps,
                                "verified": execution["additional_slippage"]["verified"]},
        "charges": ch,
        "execution_ref": ex_ref, "execution_sha256": ex_sha,
        "labels": [QUOTE_LABEL, "ADDITIONAL SLIPPAGE ASSUMED"] + list(ch.get("labels", [])),
    }
