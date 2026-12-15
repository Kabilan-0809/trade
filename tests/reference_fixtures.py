"""SYNTHETIC reference-data and permission fixtures. Nothing here is NSE data,
and no permission record here corresponds to a real grant."""

import hashlib
from datetime import date

from nse_trader.reference import store as ST
from nse_trader.universe import isin_valid

EVIDENCE_BYTES = b"synthetic test evidence - not a real permission"
EVIDENCE_SHA = hashlib.sha256(EVIDENCE_BYTES).hexdigest()
REC_AT = "2026-12-01T10:00:00+05:30"


def make_isin(n: int) -> str:
    body = f"ZZ{n:09d}"
    for c in "0123456789":
        if isin_valid(body + c):
            return body + c
    raise AssertionError("no check digit")


def evidence(**over) -> dict:
    return dict({"kind": "email", "description": "synthetic fixture", "sha256": EVIDENCE_SHA,
                 "file": None}, **over)


def permission(pid="fixture-licence", datasets=("ref-licensed",), **over) -> dict:
    rec = {"permission_id": pid, "licensor": "Fixture Licensor", "basis": "licence",
           "datasets": list(datasets), "coverage_from": None, "coverage_to": None,
           "uses": {"automated_retrieval": False, "local_storage": True,
                    "personal_backtesting": True, "redistribution": False},
           "post_expiry_use": {"local_storage": None, "personal_backtesting": None,
                               "redistribution": None},
           "granted_on": "2026-01-01", "valid_from": "2026-01-01", "expires_on": None,
           "evidence": evidence(), "recorded_at": REC_AT, "recorded_by": "user", "revoked": None}
    rec.update(over)
    return rec


def manifest(kind="synthetic", dataset_id="ref-synth", **over) -> dict:
    m = {"format": 1, "dataset_id": dataset_id, "kind": kind,
         "licensor": None, "product": "synthetic fixture", "permission_id": None,
         "retrieval_method": "synthetic_fixture", "parser_version": "fixture-1",
         "recorded_at": REC_AT, "description": "SYNTHETIC reference fixture - not NSE data"}
    if kind == "licensed":
        m.update(licensor="Fixture Licensor", permission_id="fixture-licence",
                 retrieval_method="licensed_delivery")
    m.update(over)
    return m


def record(isin: str, symbol: str = "FIX", regime: str = "fixed", **over) -> dict:
    r = {"isin": isin, "symbol": symbol, "series": "EQ", "normal_market_eligible": True,
         "security_status": "listed", "surveillance_remark": None, "tick_size": 0.05,
         "published_prev_close": None, "band_regime": regime,
         "fixed_band_pct": None, "fixed_lower": None, "fixed_upper": None,
         "dynamic_start_lower": None, "dynamic_start_upper": None,
         "flex_coverage": None, "flex_events": []}
    if regime == "fixed":
        r.update(fixed_band_pct=20.0, fixed_lower=80.0, fixed_upper=120.0)
    if regime == "dynamic_fo":
        r.update(dynamic_start_lower=90.0, dynamic_start_upper=110.0, flex_coverage="none")
    r.update(over)
    return r


def session(d: date, records: list, version: int = 1, published_at: str | None = None,
            supersedes: str | None = None, kind: str = "synthetic", **over) -> dict:
    prev = date.fromordinal(d.toordinal() - 1)
    doc = {"format": 1, "session_date": d.isoformat(), "version": version,
           "supersedes_sha256": supersedes,
           "published_at": published_at or f"{prev.isoformat()}T18:00:00+05:30",
           "retrieved_at": f"{prev.isoformat()}T19:00:00+05:30",
           "source_file": f"fixture_{prev:%d%m%Y}.json", "file_date": prev.isoformat(),
           "source_sha256": None if kind == "synthetic" else "a" * 64,
           "completeness": "complete", "expected_count": len(records), "records": records}
    doc.update(over)
    return doc


def build(root, sessions: list[dict], kind="synthetic", **manifest_over):
    """Write a reference dataset (manifest + sessions) and return its root."""
    ST.write_manifest(root, manifest(kind=kind, **manifest_over))
    for doc in sessions:
        ST.write_session(root, doc)
    return root
