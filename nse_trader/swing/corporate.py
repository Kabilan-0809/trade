"""What a corporate action does to a held position. Pure and fail closed.

The provider documents neither the direction of its split / bonus ratio nor whether its previous close is adjusted on the
ex-date. So a quantity is changed only when the ratio, read in exactly one direction, explains the observed ratio of
today's previous close to the close stored yesterday. Everything else freezes the position for the user: no stop, no
target and no exit acts on a frozen position, because its price levels may belong to a different share count.
"""
from __future__ import annotations

from datetime import date
from fractions import Fraction

OK, ADJUST, FREEZE = "ok", "adjust", "freeze"


def factors(name: str, ratio: str | None) -> set[Fraction]:
    """Possible share-count multipliers. Bonus a:b is a new per b held (or the reverse); a split a:b multiplies."""
    try:
        a, b = (Fraction(x.strip()) for x in str(ratio).split(":"))
        if a <= 0 or b <= 0:
            raise ValueError
    except ValueError:
        return set()
    if name == "bonus":
        return {1 + a / b, 1 + b / a}
    return {a / b, b / a} - {Fraction(1)}


def assess(*, stored_close: float, provider_prev_close: float | None, actions: list[dict] | None, day: date,
           tolerance_pct: float) -> dict:
    """actions: [{"name", "ex_date": date, "amount", "ratio"}] for this stock, or None when they could not be read."""
    if provider_prev_close is None or not provider_prev_close > 0:
        return {"state": FREEZE, "why": "no previous close from the provider to check against"}
    if actions is None:
        return {"state": FREEZE, "why": "corporate actions could not be read today"}
    seen = provider_prev_close / stored_close
    near = lambda x: abs(seen / x - 1.0) * 100.0 <= tolerance_pct                  # noqa: E731
    today = [a for a in actions if a["ex_date"] == day]
    names = sorted({a["name"].strip().lower() for a in today})
    cash = sum(a["amount"] or 0.0 for a in today if a["name"].strip().lower() == "dividend")
    shares = [a for a in today if a["name"].strip().lower() in ("split", "bonus")]
    if set(names) - {"dividend", "split", "bonus"}:
        return {"state": FREEZE, "why": f"needs a decision by the user: {', '.join(names)}"}
    if any(a["name"].strip().lower() == "dividend" and not a["amount"] for a in today):
        return {"state": FREEZE, "why": "a dividend without an amount"}
    if len(shares) > 1:
        return {"state": FREEZE, "why": "more than one share-count change on one day"}
    if shares:
        fit = [f for f in factors(shares[0]["name"].strip().lower(), shares[0]["ratio"]) if near(1.0 / float(f))]
        if len(fit) != 1 or near(1.0):
            return {"state": FREEZE, "why": f"{shares[0]['name']} {shares[0]['ratio']}: the previous close moved by a factor "
                                            f"{seen:.4f}, which does not confirm one reading of the ratio"}
        return {"state": ADJUST, "factor": fit[0], "dividend_per_share": cash, "why": f"{shares[0]['name']} "
                f"{shares[0]['ratio']} confirmed by the previous close"}
    if not (near(1.0) or (cash and near((stored_close - cash) / stored_close))):
        return {"state": FREEZE, "why": f"the previous close {provider_prev_close} does not match the stored close "
                                        f"{stored_close} and no corporate action explains it"}
    return {"state": ADJUST if cash else OK, "factor": Fraction(1), "dividend_per_share": cash,
            "why": "dividend" if cash else "no corporate action today; closes agree"}
