"""Delivery (CNC) charges for one executed order, from config/paper/swing_book. Not the intraday schedule: STT applies to
both sides, stamp duty is higher, and a depository charge is paid once per stock per day on which it is sold."""
from __future__ import annotations

from datetime import date


def delivery_charges(action: str, qty: int, price: float, day: date, schedule: list[dict], *,
                     first_sale_today: bool = True) -> dict:
    if action not in ("buy", "sell") or qty <= 0 or not price > 0:
        raise ValueError("a buy or sell with a positive quantity and price is needed")
    hit = [s for s in schedule if s["effective_from"] <= day.isoformat() and
           (s["effective_to"] is None or day.isoformat() <= s["effective_to"])]
    if len(hit) != 1:
        raise ValueError(f"{len(hit)} delivery cost schedules apply on {day}")       # never a guessed rate
    r, value = hit[0], qty * price
    c = {"brokerage": r["brokerage_per_order"], "stt": value * r["stt_pct"] / 100.0,
         "stamp_duty": value * r["stamp_duty_buy_pct"] / 100.0 if action == "buy" else 0.0,
         "exchange": value * r["exchange_txn_pct"] / 100.0, "ipft": value * r["ipft_pct"] / 100.0,
         "sebi": value * r["sebi_fee_pct"] / 100.0,
         "depository": r["depository_per_stock_per_sell_day"] if action == "sell" and first_sale_today else 0.0}
    c["gst"] = sum(c[k] for k in ("brokerage", "exchange", "ipft", "sebi", "depository")) * r["gst_pct"] / 100.0
    return {"total": sum(c.values()), "parts": c, "verified": r["verified"], "source": r["source"]}
