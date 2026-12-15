"""Merge broker-provided holiday data into config/nse_holidays.json.

Rules:
- Imported years get status "provider" with source and fetch time.
- A "verified" year (checked by a person against the NSE circular) is never
  overwritten; differences are reported instead.
- The file is written atomically; other years are left untouched.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

SOURCE = "Upstox GET /v2/market/holidays (public)"


def merge(doc: dict, normalised: dict, fetched_at: datetime) -> tuple[dict, list[str], list[str]]:
    """Return (new_doc, updated_years, warnings)."""
    doc = json.loads(json.dumps(doc or {}))
    years = doc.setdefault("years", {})
    updated, warnings = [], []
    for year, data in sorted(normalised.items()):
        key = str(year)
        current = years.get(key) or {}
        cur_status = current.get("status") or ("verified" if current.get("verified") is True else "unverified")
        if cur_status == "verified":
            if current.get("holidays", {}) != data["holidays"] or \
                    current.get("special_sessions", {}) != data["special_sessions"]:
                warnings.append(f"{year}: verified calendar differs from {SOURCE}; kept the verified one")
            continue
        years[key] = {
            "status": "provider", "verified": False, "source": SOURCE,
            "fetched_at": fetched_at.isoformat(timespec="seconds"),
            "holidays": dict(sorted(data["holidays"].items())),
            "special_sessions": dict(sorted(data["special_sessions"].items())),
            "notes": data["ignored"],
        }
        updated.append(key)
    return doc, updated, warnings


def write(path: Path, doc: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
