"""Upstox market-holiday API (public, read-only, no token sent).

GET https://api.upstox.com/v2/market/holidays -> current year's list.
Verified live 2026-12-03 (no Authorization header needed). Entry shape:
  {"date": "YYYY-MM-DD", "description", "holiday_type":
   TRADING_HOLIDAY | SETTLEMENT_HOLIDAY | SPECIAL_TIMING,
   "closed_exchanges": [...], "open_exchanges": [{"exchange", "start_time", "end_time"}]}
start/end_time are epoch milliseconds.

Normalisation for the NSE equity segment:
- "NSE" in closed_exchanges                  -> holiday
- SPECIAL_TIMING with an NSE open window     -> special session (IST open/close)
- SETTLEMENT_HOLIDAY with NSE open           -> normal trading day (not stored)
"""

from __future__ import annotations

import json
from datetime import datetime

from ... import USER_AGENT
from ...clock import IST
from ...marketdata.provider import ProviderError
from .client import BASE_URL, urllib_transport

HOLIDAYS_PATH = "/v2/market/holidays"


def fetch_holidays(transport=urllib_transport, timeout: float = 20.0) -> list:
    status, body = transport("GET", BASE_URL + HOLIDAYS_PATH,
                             {"Accept": "application/json", "User-Agent": USER_AGENT}, timeout)
    try:
        doc = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        doc = None
    if status != 200 or not isinstance(doc, dict) or doc.get("status") != "success" \
            or not isinstance(doc.get("data"), list):
        raise ProviderError(f"Upstox holidays: unexpected response (HTTP {status})", status=status)
    return doc["data"]


def _hhmm(ms) -> str:
    return datetime.fromtimestamp(int(ms) / 1000, IST).strftime("%H:%M")


def normalise_nse(entries: list) -> dict:
    """-> {year: {"holidays": {date: name}, "special_sessions": {date: {...}},
    "ignored": [notes]}}. Raises ProviderError on malformed entries."""
    years: dict[int, dict] = {}
    for e in entries:
        try:
            d = datetime.strptime(e["date"], "%Y-%m-%d").date()
            kind, name = e["holiday_type"], e.get("description") or ""
            closed = e.get("closed_exchanges") or []
            nse_open = [o for o in (e.get("open_exchanges") or []) if o.get("exchange") == "NSE"]
        except (KeyError, TypeError, ValueError) as err:
            raise ProviderError(f"Upstox holidays: malformed entry {e!r}: {err}") from None
        y = years.setdefault(d.year, {"holidays": {}, "special_sessions": {}, "ignored": []})
        if "NSE" in closed:
            y["holidays"][d.isoformat()] = name
        elif kind == "SPECIAL_TIMING" and nse_open:
            o = nse_open[0]
            y["special_sessions"][d.isoformat()] = {
                "name": name, "open": _hhmm(o["start_time"]), "close": _hhmm(o["end_time"])}
        else:
            y["ignored"].append(f"{d} {kind} ({name}): NSE open")
    return years
