"""Valuation of open paper longs (paper_safety@3, B2, 2026-12-22). Pure.

VALUED   the last best bid from a quote that passed the S3 book checks, no older than the S3 quote age limit;
UNVALUED otherwise. UNVALUED blocks new entries and makes the daily-loss check UNKNOWN; exits continue.
There are no fallbacks: no last-trade price, haircut or stale bid is ever used. A valuation is never an executable
price: it is never a fill price and never an S3 quote.
"""
from __future__ import annotations

from datetime import datetime

VALUED, UNVALUED = "VALUED", "UNVALUED"


def value(*, key: str, last_bid: tuple | None, now: datetime, s3: dict) -> dict:
    """last_bid: (price, exchange time) from the last S3-valid book, or None."""
    bid, t_bid = last_bid if last_bid else (None, None)
    age = None if t_bid is None else (now - t_bid).total_seconds()
    base = {"key": key, "at": now, "inputs": {"bid": bid, "bid_time": t_bid, "bid_age_seconds": age},
            "executable": False}
    if bid is not None and age is not None and 0 <= age <= s3["quote_max_age_seconds"]:
        return dict(base, status=VALUED, price=bid, method="fresh valid best bid (S3 book, within the S3 quote age)")
    why = "no valid best bid" if bid is None else f"last valid bid {age:.1f} s old (S3 limit " \
                                                 f"{s3['quote_max_age_seconds']} s)"
    return dict(base, status=UNVALUED, price=None, method="none: " + why)
