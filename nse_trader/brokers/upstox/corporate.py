"""Upstox corporate actions for one ISIN (GET /v2/fundamentals/{isin}/corporate-actions), normalised.
The documentation (read 2026-12-29) does not say whether future events are listed or how a ratio is oriented."""
from __future__ import annotations

import re
from datetime import datetime

from ...marketdata.provider import ProviderError

ISIN = re.compile(r"[A-Z]{2}[A-Z0-9]{9}[0-9]")


def corporate_actions(client, isin: str) -> list[dict]:
    """[{"name", "ex_date": date, "amount", "ratio"}]; ProviderError on anything not understood (never a partial list)."""
    if not ISIN.fullmatch(isin):
        raise ProviderError(f"not an ISIN: {isin!r}")
    data, out = client.get(f"/v2/fundamentals/{isin}/corporate-actions"), []
    if not isinstance(data, list):
        raise ProviderError("corporate actions: a list was expected")
    for e in data:
        try:
            amt = e.get("amount")
            out.append({"name": str(e["name"]), "ex_date": datetime.strptime(e["expiry_date"], "%d %b %Y").date(),
                        "amount": None if amt in (None, "") else float(amt), "ratio": e.get("ratio")})
        except (KeyError, TypeError, ValueError, AttributeError) as x:
            raise ProviderError(f"corporate actions: unreadable event ({type(x).__name__})") from None
    return out
