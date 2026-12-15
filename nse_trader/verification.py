"""Recorded live verifications of market-data providers (evidence, not health).

A verification is a past, dated result recorded in SYSTEM_CAPABILITIES 9.2.
It says the read path worked when it was tested. It is **not** a current
health check: provider health now comes only from `md-health`. Nothing here
unblocks live scanning or changes any eligibility rule.
"""

from __future__ import annotations

# Only add an entry when SYSTEM_CAPABILITIES 9.2 records the evidence.
LIVE_VERIFICATIONS: dict[str, dict] = {
    "upstox": {
        "provider": "upstox",
        "result": "passed",
        "scope": ("market-data read path: instrument lookup, quotes (incl. a 501-stock snapshot), "
                  "intraday, historical and daily candles, IST timestamps, freshness and missing bars, "
                  "error path"),
        "not_covered": ["rate limiting", "WebSocket feed", "live scanning", "orders"],
        "started_at": "2026-12-03T11:38:00+05:30",
        "completed_at": "2026-12-03T11:46:00+05:30",
        "evidence": "SYSTEM_CAPABILITIES 9.2",
        "kind": "historical",
    },
}


def live_verification(provider: str) -> dict | None:
    """The recorded verification for this provider, or None (unverified)."""
    rec = LIVE_VERIFICATIONS.get(provider)
    return dict(rec, not_covered=list(rec["not_covered"])) if rec else None


def live_data_note(provider: str) -> str:
    """Warning text for live market-data output: past evidence, never current health."""
    rec = LIVE_VERIFICATIONS.get(provider)
    if not rec:
        return (f"live {provider} market data is not verified (no recorded verification in "
                "SYSTEM_CAPABILITIES 9.2); treat results as unverified")
    return (f"live {provider} market-data read path last verified {rec['started_at'][:10]} "
            f"{rec['started_at'][11:16]}-{rec['completed_at'][11:16]} IST ({rec['evidence']}); "
            "that is a past result, not a current health check (run md-health)")
