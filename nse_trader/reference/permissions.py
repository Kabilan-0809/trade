"""Data-permission registry: what each data source has permitted us to do,
backed by evidence the user holds.

The registry is `config/data_permissions.json` (gitignored). **This code only
reads it.** Records are created or changed only by the user, from evidence
the user provides (an email, letter or licence agreement); no command writes
the file. A missing file is an empty registry: nothing is permitted.

    {"format": 1,
     "permissions": [{
        "permission_id": "nse-dal-eod-2027",          # [a-z0-9._-], unique
        "licensor": "NSE Data & Analytics Ltd",
        "basis": "written_permission" | "licence" | "vendor_licence",
        "datasets": ["<dataset id>", ...],             # what it covers
        "coverage_from": "YYYY-MM-DD" | null,          # data dates covered
        "coverage_to": "YYYY-MM-DD" | null,            #   (null: not limited)
        "uses": {"automated_retrieval": bool, "local_storage": bool,
                 "personal_backtesting": bool, "redistribution": bool,
                 "paper_trading": bool (optional; absent = false)},
        "post_expiry_use": {"local_storage": bool | null,
                            "personal_backtesting": bool | null,
                            "redistribution": bool | null},
        "granted_on": "YYYY-MM-DD", "valid_from": "YYYY-MM-DD",
        "expires_on": "YYYY-MM-DD" | null,             # null: no expiry stated
        "evidence": {"kind": "email" | "letter" | "licence_agreement" | "other",
                     "description": "...", "sha256": "<64 hex>",
                     "file": "<path>" | null},         # if given, hash is verified
        "recorded_at": "<ISO, +05:30>", "recorded_by": "user",
        "revoked": null | {"on": "YYYY-MM-DD", "evidence": {...same shape...}},
        "notes": "..." (optional)}]}

Decision rules (`permits`), all fail closed:
- unknown permission id, revoked (on or before today), not yet valid, a
  dataset not listed, a data date outside coverage: not permitted;
- while valid: exactly the recorded `uses` flag;
- after expiry: automated retrieval never; any other use only for data
  acquired while the permission was valid, and only as the licence states in
  `post_expiry_use` (true permitted, false prohibited, null = the licence's
  terms are not recorded, so not permitted until the user records them).
  Expiry is not assumed to forbid continued use: the recorded terms decide.
- An invalid record (any schema error, duplicate id, evidence file whose hash
  does not match) is unusable and reported; valid records stay usable.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from pathlib import Path

from ..clock import IST

FORMAT = 1
USES = ("automated_retrieval", "local_storage", "personal_backtesting", "redistribution")
OPTIONAL_USES = ("paper_trading",)      # absent = not permitted; NSE's terms name "virtual trading or simulation"
POST_EXPIRY_USES = ("local_storage", "personal_backtesting", "redistribution")
BASES = ("written_permission", "licence", "vendor_licence")
EVIDENCE_KINDS = ("email", "letter", "licence_agreement", "other")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_KEYS = {"permission_id", "licensor", "basis", "datasets", "coverage_from", "coverage_to", "uses",
         "post_expiry_use", "granted_on", "valid_from", "expires_on", "evidence", "recorded_at",
         "recorded_by", "revoked"}
_OPTIONAL = {"notes"}
_EVIDENCE = {"kind", "description", "sha256", "file"}


class RegistryError(ValueError):
    """The registry file itself is unreadable or has the wrong shape."""


def _date(v, what: str, nullable: bool = False) -> date | None:
    if v is None and nullable:
        return None
    if not isinstance(v, str):
        raise ValueError(f"{what} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(v)
    except ValueError:
        raise ValueError(f"{what} must be YYYY-MM-DD") from None


def _evidence(e, what: str, base: Path) -> None:
    if not isinstance(e, dict) or set(e) != _EVIDENCE:
        raise ValueError(f"{what} must have exactly {sorted(_EVIDENCE)}")
    if e["kind"] not in EVIDENCE_KINDS:
        raise ValueError(f"{what}.kind must be one of {list(EVIDENCE_KINDS)}")
    if not isinstance(e["description"], str) or not e["description"].strip():
        raise ValueError(f"{what}.description is required")
    if not isinstance(e["sha256"], str) or not SHA_RE.match(e["sha256"]):
        raise ValueError(f"{what}.sha256 must be 64 lowercase hex characters")
    if e["file"] is not None:
        if not isinstance(e["file"], str) or not e["file"]:
            raise ValueError(f"{what}.file must be a path or null")
        p = Path(e["file"])
        p = p if p.is_absolute() else base / p
        try:
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
        except OSError as err:
            raise ValueError(f"{what}.file cannot be read: {type(err).__name__}") from None
        if digest != e["sha256"]:
            raise ValueError(f"{what}.file does not match its recorded sha256")


def validate_record(r, base: Path) -> dict:
    """Return the record with parsed dates under `_parsed`; raise ValueError."""
    if not isinstance(r, dict):
        raise ValueError("record is not an object")
    keys = set(r)
    if not _KEYS <= keys or keys - _KEYS - _OPTIONAL:
        missing, extra = sorted(_KEYS - keys), sorted(keys - _KEYS - _OPTIONAL)
        raise ValueError(f"record keys wrong (missing {missing}, unexpected {extra})")
    if not isinstance(r["permission_id"], str) or not ID_RE.match(r["permission_id"]):
        raise ValueError("permission_id must match [a-z0-9][a-z0-9._-]{0,63}")
    if not isinstance(r["licensor"], str) or not r["licensor"].strip():
        raise ValueError("licensor is required")
    if r["basis"] not in BASES:
        raise ValueError(f"basis must be one of {list(BASES)}")
    ds = r["datasets"]
    if not isinstance(ds, list) or not ds or not all(isinstance(x, str) and x for x in ds) \
            or len(set(ds)) != len(ds):
        raise ValueError("datasets must be a non-empty list of distinct names")
    cov_from = _date(r["coverage_from"], "coverage_from", nullable=True)
    cov_to = _date(r["coverage_to"], "coverage_to", nullable=True)
    if cov_from and cov_to and cov_from > cov_to:
        raise ValueError("coverage_from is after coverage_to")
    uses = r["uses"]
    if not isinstance(uses, dict) or set(uses) - set(OPTIONAL_USES) != set(USES) or \
            not all(v is True or v is False for v in uses.values()):
        raise ValueError(f"uses must have exactly {list(USES)}, each true or false")
    pe = r["post_expiry_use"]
    if not isinstance(pe, dict) or set(pe) != set(POST_EXPIRY_USES) or \
            not all(v is True or v is False or v is None for v in pe.values()):
        raise ValueError(f"post_expiry_use must have exactly {list(POST_EXPIRY_USES)}, "
                         "each true, false or null (terms not recorded)")
    granted = _date(r["granted_on"], "granted_on")
    valid_from = _date(r["valid_from"], "valid_from")
    expires = _date(r["expires_on"], "expires_on", nullable=True)
    if expires and expires < valid_from:
        raise ValueError("expires_on is before valid_from")
    _evidence(r["evidence"], "evidence", base)
    if not isinstance(r["recorded_at"], str):
        raise ValueError("recorded_at must be an ISO timestamp")
    try:
        rec_at = datetime.fromisoformat(r["recorded_at"])
    except ValueError:
        raise ValueError("recorded_at must be an ISO timestamp") from None
    if rec_at.utcoffset() != IST.utcoffset(None):
        raise ValueError("recorded_at must carry the IST offset +05:30")
    if r["recorded_by"] != "user":
        raise ValueError("recorded_by must be \"user\": permission records come only from the user")
    revoked_on = None
    if r["revoked"] is not None:
        rv = r["revoked"]
        if not isinstance(rv, dict) or set(rv) != {"on", "evidence"}:
            raise ValueError("revoked must be null or {on, evidence}")
        revoked_on = _date(rv["on"], "revoked.on")
        _evidence(rv["evidence"], "revoked.evidence", base)
    if "notes" in r and not isinstance(r["notes"], str):
        raise ValueError("notes must be text")
    return dict(r, _parsed={"coverage_from": cov_from, "coverage_to": cov_to, "granted_on": granted,
                            "valid_from": valid_from, "expires_on": expires, "revoked_on": revoked_on})


class Registry:
    def __init__(self, records: dict[str, dict], problems: list[str], path: Path | None,
                 present: bool):
        self.records = records
        self.problems = problems
        self.path = path
        self.present = present

    @classmethod
    def load(cls, path: Path) -> "Registry":
        """Missing file: empty registry. Unreadable or wrongly shaped file:
        RegistryError. Invalid records: dropped and listed in `problems`."""
        path = Path(path)
        if not path.exists():
            return cls({}, [], path, False)
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise RegistryError(f"{path.name} is unreadable: {type(e).__name__}: {e}") from None
        if not isinstance(doc, dict) or set(doc) - {"format", "permissions", "notes"} \
                or doc.get("format") != FORMAT or not isinstance(doc.get("permissions"), list):
            raise RegistryError(f"{path.name}: expected {{format: {FORMAT}, permissions: [...]}}")
        return cls.from_records(doc["permissions"], path.parent, path)

    @classmethod
    def from_records(cls, raw: list, base: Path, path: Path | None = None) -> "Registry":
        ids = [r.get("permission_id") for r in raw if isinstance(r, dict)]
        dup = {i for i in ids if ids.count(i) > 1}
        records, problems = {}, []
        for i, r in enumerate(raw):
            label = r.get("permission_id") if isinstance(r, dict) else None
            label = label if isinstance(label, str) else f"#{i + 1}"
            if label in dup:
                problems.append(f"{label}: duplicate permission_id; every copy is unusable")
                continue
            try:
                records[label] = validate_record(r, base)
            except ValueError as e:
                problems.append(f"{label}: {e}; record unusable")
        return cls(records, problems, path, True)

    def permits(self, permission_id: str | None, use: str, dataset: str, now: datetime,
                data_date: date | None = None, acquired_at: datetime | None = None) -> tuple[bool, str]:
        """(permitted, reason). `now` is the real decision time (for a replay,
        the wall clock, not the replay's --now)."""
        if use not in USES + OPTIONAL_USES:
            raise ValueError(f"unknown use {use!r}")
        if not permission_id:
            return False, "no permission recorded for this source"
        r = self.records.get(permission_id)
        if r is None:
            return False, f"permission {permission_id!r} is not in the registry (or is invalid)"
        p, today = r["_parsed"], now.astimezone(IST).date()
        if dataset not in r["datasets"]:
            return False, f"permission {permission_id!r} does not cover dataset {dataset!r}"
        if data_date is not None:
            if (p["coverage_from"] and data_date < p["coverage_from"]) or \
                    (p["coverage_to"] and data_date > p["coverage_to"]):
                return False, f"permission {permission_id!r} does not cover data dated {data_date}"
        if p["revoked_on"] and p["revoked_on"] <= today:
            return False, f"permission {permission_id!r} was revoked on {p['revoked_on']}"
        if today < p["valid_from"]:
            return False, f"permission {permission_id!r} is not valid until {p['valid_from']}"
        expired = p["expires_on"] is not None and today > p["expires_on"]
        if not r["uses"].get(use, False):
            return False, f"permission {permission_id!r} does not allow {use}"
        if not expired:
            return True, f"permitted by {permission_id!r}"
        if use == "automated_retrieval" or use in OPTIONAL_USES:
            return False, f"permission {permission_id!r} expired on {p['expires_on']}; no {use.replace('_', ' ')}"
        if acquired_at is None:
            return False, f"permission {permission_id!r} expired; acquisition time unknown"
        acq = acquired_at.astimezone(IST).date()
        if not p["valid_from"] <= acq <= p["expires_on"]:
            return False, (f"data acquired {acq} outside the validity of {permission_id!r} "
                           f"({p['valid_from']}..{p['expires_on']})")
        term = r["post_expiry_use"][use]
        if term is True:
            return True, f"post-expiry {use} permitted by the terms of {permission_id!r}"
        if term is False:
            return False, f"the terms of {permission_id!r} prohibit {use} after expiry"
        return False, (f"{permission_id!r} expired and its post-expiry terms for {use} are not "
                       "recorded; the user must record the licence's actual terms")

    def summary(self, now: datetime) -> list[dict]:
        today = now.astimezone(IST).date()
        out = []
        for pid, r in sorted(self.records.items()):
            p = r["_parsed"]
            if p["revoked_on"] and p["revoked_on"] <= today:
                state = "revoked"
            elif today < p["valid_from"]:
                state = "not_yet_valid"
            elif p["expires_on"] is not None and today > p["expires_on"]:
                state = "expired"
            else:
                state = "valid"
            out.append({"permission_id": pid, "licensor": r["licensor"], "basis": r["basis"],
                        "datasets": r["datasets"], "state": state, "uses": r["uses"],
                        "post_expiry_use": r["post_expiry_use"],
                        "valid_from": r["valid_from"], "expires_on": r["expires_on"],
                        "coverage": [r["coverage_from"], r["coverage_to"]],
                        "evidence": {"kind": r["evidence"]["kind"],
                                     "description": r["evidence"]["description"],
                                     "file_verified": r["evidence"]["file"] is not None}})
        return out
