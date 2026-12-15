"""Indian transaction costs per executed order (pure), from the date-effective
schedule in execution@N. Every result carries the applied rates, the schedule
entry, the cost-model reference and whether the rates are ASSUMED for that date.
Nothing here claims the costs are verified.
"""

from __future__ import annotations

from datetime import date

from ..strategy.spec import costs_for

UNVERIFIED_LABEL = "transaction costs UNVERIFIED"


def order_charges(action: str, qty: int, price: float, day: date, execution: dict,
                  model_ref: str, model_sha: str, multiplier: float = 1.0) -> dict:
    """Charges for one executed order. action: 'buy' or 'sell'."""
    if action not in ("buy", "sell"):
        raise ValueError(f"action {action!r}")
    if qty <= 0 or not (price > 0):
        raise ValueError("qty and price must be positive")
    if not (multiplier > 0):
        raise ValueError("multiplier must be positive")
    c = costs_for(execution, day)
    r = c["rates"]
    turnover = qty * price
    pct = lambda p: turnover * p / 100.0  # noqa: E731
    b = r["brokerage"]
    parts = {
        "brokerage": min(b["per_order_flat"], pct(b["per_order_pct"])),
        "stt": pct(r["stt_sell_pct"]) if action == "sell" else 0.0,
        "stamp_duty": pct(r["stamp_duty_buy_pct"]) if action == "buy" else 0.0,
        "exchange_txn": pct(r["exchange_txn_pct"]),
        "sebi_fee": pct(r["sebi_fee_pct"]),
        "ipft": pct(r.get("ipft_pct", 0.0)),
    }
    gst_base = sum(parts[k] for k in r.get("gst_on", ("brokerage", "exchange_txn", "sebi_fee")))
    parts["gst"] = gst_base * r["gst_pct"] / 100.0
    parts = {k: v * multiplier for k, v in parts.items()}
    labels = [UNVERIFIED_LABEL] if not c["verified"] else []
    if c["assumed"]:
        labels.append(c["label"])
    return {"action": action, "qty": qty, "price": price, "turnover": turnover, "day": day.isoformat(),
            "charges": parts, "total": sum(parts.values()), "multiplier": multiplier,
            "applied_rates": {k: r[k] for k in r if k not in ("source",)} | {"source": r.get("source")},
            "schedule_index": c["schedule_index"], "assumed": c["assumed"], "verified": c["verified"],
            "cost_model": {"ref": model_ref, "sha256": model_sha}, "labels": labels}
