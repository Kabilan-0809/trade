"""Reference-data store: per-session security reference records (series,
price-band regime and exchange-published limits), kept apart from candles.

Layout (one folder per dataset, e.g. data/reference/<dataset_id>/):
    manifest.json                       written once, immutable
    sessions/YYYY-MM-DD.v<N>.json       one file per published version, immutable

manifest.json:
    {"format": 1, "dataset_id": "...", "kind": "synthetic" | "licensed",
     "licensor": null | "...", "product": "...", "permission_id": null | "...",
     "retrieval_method": "synthetic_fixture" | "licensed_delivery"
                         | "permitted_automated" | "manual_import",
     "parser_version": "...", "recorded_at": "<ISO +05:30>", "description": "..."}
  `synthetic` <=> no licensor, no permission, retrieval `synthetic_fixture`;
  `licensed` needs a licensor, a permission_id and another retrieval method.

A session file (version N; v1 is the first publication, later versions are
corrections and must name the records_sha256 of version N-1):
    {"format": 1, "session_date": "YYYY-MM-DD", "version": N,
     "supersedes_sha256": null | "<records_sha256 of N-1>",
     "published_at": "<ISO +05:30>", "retrieved_at": "<ISO +05:30>",
     "source_file": "...", "file_date": "YYYY-MM-DD" (before session_date),
     "source_sha256": "<hex>" (null only in synthetic datasets),
     "completeness": "complete" | "partial", "expected_count": int | null,
     "records": [RECORD, ...], "records_sha256": "<sha256 of canonical records>"}

RECORD (one security, exactly these keys):
    isin, symbol, series (null: not published), normal_market_eligible,
    security_status, surveillance_remark, tick_size, published_prev_close,
    band_regime: "fixed" | "dynamic_fo" | "unknown",
    fixed_band_pct, fixed_lower, fixed_upper,            (fixed only)
    dynamic_start_lower, dynamic_start_upper,            (dynamic_fo only)
    flex_coverage: "complete" | "none" (dynamic_fo) | null,
    flex_events: [{effective_at, lower, upper, source_ref}]  (dynamic_fo only)
Absolute limits are only ever the exchange-published values; nothing here
computes a limit from a previous close or a band percentage.

Point in time: replay uses the newest version published at or before the
session's 09:15 open. A security whose record a later version changes is
`corrected_after_open` (unknown for that session). If no version was
published before the open the whole session is unavailable.
Fail closed: an unreadable or invalid manifest refuses the dataset; an
invalid session file makes that session unavailable; an invalid or
duplicated record makes that security unknown.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from datetime import date, datetime, time
from pathlib import Path

from ..clock import IST, OPEN
from ..universe import isin_valid

FORMAT = 1
MANIFEST = "manifest.json"
KINDS = ("synthetic", "licensed")
METHODS = ("synthetic_fixture", "licensed_delivery", "permitted_automated", "manual_import")
REGIMES = ("fixed", "dynamic_fo", "unknown")
SESSION_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.v([1-9]\d*)\.json$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_MANIFEST_KEYS = {"format", "dataset_id", "kind", "licensor", "product", "permission_id",
                  "retrieval_method", "parser_version", "recorded_at", "description"}
_SESSION_KEYS = {"format", "session_date", "version", "supersedes_sha256", "published_at",
                 "retrieved_at", "source_file", "file_date", "source_sha256", "completeness",
                 "expected_count", "records", "records_sha256"}
RECORD_KEYS = ("isin", "symbol", "series", "normal_market_eligible", "security_status",
               "surveillance_remark", "tick_size", "published_prev_close", "band_regime",
               "fixed_band_pct", "fixed_lower", "fixed_upper", "dynamic_start_lower",
               "dynamic_start_upper", "flex_coverage", "flex_events")
_FLEX_KEYS = {"effective_at", "lower", "upper", "source_ref"}


class ReferenceError(ValueError):
    """The reference dataset as a whole cannot be used."""


def canonical_sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def _ist(text, what: str) -> datetime:
    try:
        t = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        raise ValueError(f"{what} is not an ISO timestamp") from None
    if t.utcoffset() != IST.utcoffset(None):
        raise ValueError(f"{what} must carry the IST offset +05:30")
    return t


def _day(text, what: str) -> date:
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be YYYY-MM-DD") from None


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _pos(v, what: str, nullable: bool = True) -> None:
    if v is None and nullable:
        return
    if not _num(v) or v <= 0:
        raise ValueError(f"{what} must be a positive number" + (" or null" if nullable else ""))


def _pair(lo, up, what: str) -> None:
    if lo is None and up is None:
        return
    if lo is None or up is None:
        raise ValueError(f"{what}: lower and upper must both be given or both be null")
    _pos(lo, f"{what} lower", False)
    _pos(up, f"{what} upper", False)
    if not lo < up:
        raise ValueError(f"{what}: lower must be below upper")


def _opt_text(v, what: str) -> None:
    if v is not None and (not isinstance(v, str) or not v.strip()):
        raise ValueError(f"{what} must be non-empty text or null")


def validate_manifest(m) -> dict:
    if not isinstance(m, dict) or set(m) != _MANIFEST_KEYS:
        raise ReferenceError(f"reference manifest must have exactly {sorted(_MANIFEST_KEYS)}")
    if m["format"] != FORMAT:
        raise ReferenceError(f"reference manifest format {m['format']!r} is not supported")
    if not isinstance(m["dataset_id"], str) or not re.match(r"^[a-z0-9][a-z0-9._-]{0,63}$", m["dataset_id"]):
        raise ReferenceError("dataset_id must match [a-z0-9][a-z0-9._-]{0,63}")
    if m["kind"] not in KINDS:
        raise ReferenceError(f"kind must be one of {list(KINDS)}")
    if m["retrieval_method"] not in METHODS:
        raise ReferenceError(f"retrieval_method must be one of {list(METHODS)}")
    for k in ("product", "parser_version", "description"):
        if not isinstance(m[k], str) or not m[k].strip():
            raise ReferenceError(f"{k} is required")
    if m["kind"] == "synthetic":
        if m["licensor"] is not None or m["permission_id"] is not None \
                or m["retrieval_method"] != "synthetic_fixture":
            raise ReferenceError("a synthetic reference dataset has no licensor or permission "
                                 "and retrieval_method synthetic_fixture")
    else:
        if not isinstance(m["licensor"], str) or not m["licensor"].strip() \
                or not isinstance(m["permission_id"], str) or not m["permission_id"] \
                or m["retrieval_method"] == "synthetic_fixture":
            raise ReferenceError("a licensed reference dataset needs a licensor, a permission_id "
                                 "and a non-synthetic retrieval_method")
    try:
        _ist(m["recorded_at"], "recorded_at")
    except ValueError as e:
        raise ReferenceError(str(e)) from None
    return m


def validate_record(r, session_date: date) -> None:
    """Raise ValueError if the record is not exactly well formed."""
    if not isinstance(r, dict) or set(r) != set(RECORD_KEYS):
        raise ValueError("record keys wrong")
    if not isinstance(r["isin"], str) or not isin_valid(r["isin"]):
        raise ValueError("invalid ISIN")
    if not isinstance(r["symbol"], str) or not r["symbol"].strip():
        raise ValueError("symbol is required")
    _opt_text(r["series"], "series")
    if r["normal_market_eligible"] not in (True, False, None):
        raise ValueError("normal_market_eligible must be true, false or null")
    _opt_text(r["security_status"], "security_status")
    _opt_text(r["surveillance_remark"], "surveillance_remark")
    _pos(r["tick_size"], "tick_size")
    _pos(r["published_prev_close"], "published_prev_close")
    regime = r["band_regime"]
    if regime not in REGIMES:
        raise ValueError(f"band_regime must be one of {list(REGIMES)}")
    fixed = (r["fixed_band_pct"], r["fixed_lower"], r["fixed_upper"])
    dyn = (r["dynamic_start_lower"], r["dynamic_start_upper"])
    if regime != "fixed" and any(v is not None for v in fixed):
        raise ValueError(f"fixed-band fields must be null for band_regime {regime}")
    if regime != "dynamic_fo" and (any(v is not None for v in dyn) or r["flex_coverage"] is not None
                                   or r["flex_events"] != []):
        raise ValueError(f"dynamic-range fields must be null/empty for band_regime {regime}")
    if regime == "fixed":
        _pos(r["fixed_band_pct"], "fixed_band_pct")
        _pair(r["fixed_lower"], r["fixed_upper"], "fixed band")
    if regime == "dynamic_fo":
        _pair(*dyn, "dynamic starting range")
        if r["flex_coverage"] not in ("complete", "none"):
            raise ValueError("flex_coverage must be complete or none for dynamic_fo")
        ev = r["flex_events"]
        if not isinstance(ev, list):
            raise ValueError("flex_events must be a list")
        last = None
        for i, e in enumerate(ev):
            if not isinstance(e, dict) or set(e) != _FLEX_KEYS:
                raise ValueError(f"flex_events[{i}] must have exactly {sorted(_FLEX_KEYS)}")
            t = _ist(e["effective_at"], f"flex_events[{i}].effective_at")
            if t.date() != session_date:
                raise ValueError(f"flex_events[{i}] is not on the session date")
            if last is not None and t <= last:
                raise ValueError("flex_events must be in strictly increasing time order")
            last = t
            _pair(e["lower"], e["upper"], f"flex_events[{i}]")
            if not isinstance(e["source_ref"], str) or not e["source_ref"].strip():
                raise ValueError(f"flex_events[{i}].source_ref is required")


def validate_session(doc, session_date: date, version: int, kind: str) -> tuple[dict, dict[str, str]]:
    """Validate the file-level fields. Returns ({isin: record}, {isin: problem}).
    Raises ValueError for a file-level problem (session unusable)."""
    if not isinstance(doc, dict) or set(doc) != _SESSION_KEYS:
        raise ValueError(f"session file must have exactly {sorted(_SESSION_KEYS)}")
    if doc["format"] != FORMAT:
        raise ValueError(f"format {doc['format']!r} is not supported")
    if doc["session_date"] != session_date.isoformat() or doc["version"] != version:
        raise ValueError("session_date/version do not match the file name")
    if version == 1:
        if doc["supersedes_sha256"] is not None:
            raise ValueError("version 1 cannot supersede anything")
    elif not isinstance(doc["supersedes_sha256"], str) or not SHA_RE.match(doc["supersedes_sha256"]):
        raise ValueError("a correction must give supersedes_sha256")
    _ist(doc["published_at"], "published_at")
    _ist(doc["retrieved_at"], "retrieved_at")
    if not isinstance(doc["source_file"], str) or not doc["source_file"].strip():
        raise ValueError("source_file is required")
    if _day(doc["file_date"], "file_date") >= session_date:
        raise ValueError("file_date must be before the session it applies to")
    sha = doc["source_sha256"]
    if sha is None:
        if kind != "synthetic":
            raise ValueError("source_sha256 is required for licensed data")
    elif not isinstance(sha, str) or not SHA_RE.match(sha):
        raise ValueError("source_sha256 must be 64 lowercase hex characters")
    recs = doc["records"]
    if not isinstance(recs, list):
        raise ValueError("records must be a list")
    if doc["records_sha256"] != canonical_sha(recs):
        raise ValueError("records_sha256 does not match the records")
    n = doc["expected_count"]
    if n is not None and (not isinstance(n, int) or isinstance(n, bool) or n < 0):
        raise ValueError("expected_count must be a non-negative integer or null")
    if doc["completeness"] == "complete":
        if n != len(recs):
            raise ValueError("a complete session needs expected_count equal to the record count")
    elif doc["completeness"] != "partial":
        raise ValueError("completeness must be complete or partial")
    good, bad = {}, {}
    isins = [r.get("isin") if isinstance(r, dict) else None for r in recs]
    for i, r in enumerate(recs):
        isin = isins[i] if isinstance(isins[i], str) else f"#{i + 1}"
        if isinstance(isins[i], str) and isins.count(isins[i]) > 1:
            bad[isin] = "duplicate records for this ISIN"
            continue
        try:
            validate_record(r, session_date)
        except ValueError as e:
            bad[isin] = f"invalid record: {e}"
            continue
        good[isin] = r
    return good, bad


def _atomic_write_new(path: Path, obj) -> None:
    if path.exists():
        raise ReferenceError(f"{path.name} already exists; reference files are immutable")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def write_manifest(root: Path, manifest: dict) -> Path:
    validate_manifest(manifest)
    path = Path(root) / MANIFEST
    _atomic_write_new(path, manifest)
    return path


def write_session(root: Path, doc: dict) -> Path:
    """Write one session version (records_sha256 is filled in). Validates it
    against the dataset manifest first; never overwrites."""
    man = ReferenceStore.open(root).manifest
    doc = dict(doc, records_sha256=canonical_sha(doc.get("records")))
    d = _day(doc.get("session_date"), "session_date")
    good, bad = validate_session(doc, d, doc.get("version"), man["kind"])
    if bad:
        raise ReferenceError("refusing to write invalid records: " +
                             "; ".join(f"{k}: {v}" for k, v in list(bad.items())[:5]))
    path = Path(root) / "sessions" / f"{d.isoformat()}.v{doc['version']}.json"
    _atomic_write_new(path, doc)
    return path


class SessionView:
    """What replay may know about one session."""

    def __init__(self, session_date: date, status: str, detail: str, records: dict | None = None,
                 invalid: dict | None = None, corrected: set | None = None, meta: dict | None = None):
        self.session_date = session_date
        self.status = status                      # available | unavailable
        self.detail = detail
        self.records = records or {}
        self.invalid = invalid or {}
        self.corrected = corrected or set()
        self.meta = meta or {}


class ReferenceStore:
    def __init__(self, root: Path, manifest: dict):
        self.root = Path(root)
        self.manifest = manifest
        self._cache: dict[date, SessionView] = {}
        self.session_gate = None                  # optional callable(SessionView) -> (ok, reason)

    @classmethod
    def open(cls, root: Path) -> "ReferenceStore":
        path = Path(root) / MANIFEST
        if not path.exists():
            raise ReferenceError(f"{path}: no reference manifest; dataset refused")
        try:
            m = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise ReferenceError(f"{path.name} is unreadable: {type(e).__name__}") from None
        return cls(root, validate_manifest(m))

    @property
    def kind(self) -> str:
        return self.manifest["kind"]

    def identity(self) -> dict:
        return {"root": str(self.root), "dataset_id": self.manifest["dataset_id"],
                "kind": self.kind, "manifest_sha256": canonical_sha(self.manifest)}

    def session_files(self) -> dict[date, dict[int, Path]]:
        out: dict[date, dict[int, Path]] = {}
        folder = self.root / "sessions"
        if not folder.is_dir():
            return out
        for p in folder.iterdir():
            m = SESSION_RE.match(p.name)
            if m:
                try:
                    d = date.fromisoformat(m.group(1))
                except ValueError:
                    continue
                out.setdefault(d, {})[int(m.group(2))] = p
        return out

    def session(self, d: date) -> SessionView:
        if d not in self._cache:
            view = self._load(d)
            if view.status == "available" and self.session_gate is not None:
                ok, why = self.session_gate(view)
                if not ok:
                    view = SessionView(d, "unavailable", f"use not permitted: {why}")
            self._cache[d] = view
        return self._cache[d]

    def _load(self, d: date) -> SessionView:
        files = self.session_files().get(d, {})
        if not files:
            return SessionView(d, "unavailable", "no reference file for this session")
        versions = sorted(files)
        if versions != list(range(1, len(versions) + 1)):
            return SessionView(d, "unavailable", f"versions {versions} are not contiguous from 1")
        docs = []
        for v in versions:
            try:
                doc = json.loads(files[v].read_text(encoding="utf-8"))
                good, bad = validate_session(doc, d, v, self.kind)
            except (OSError, ValueError) as e:
                return SessionView(d, "unavailable", f"{files[v].name}: {e}")
            if v > 1 and doc["supersedes_sha256"] != docs[-1][0]["records_sha256"]:
                return SessionView(d, "unavailable", f"{files[v].name}: supersedes_sha256 does not "
                                                     "match the previous version")
            docs.append((doc, good, bad))
        cutoff = datetime.combine(d, OPEN, IST)
        usable = [x for x in docs if datetime.fromisoformat(x[0]["published_at"]) <= cutoff]
        if not usable:
            return SessionView(d, "unavailable", "no version was published before the session "
                                                 "opened (09:15 IST)")
        doc, good, bad = usable[-1]
        corrected: set[str] = set()
        for later, lgood, lbad in docs[len(usable):]:
            for isin in set(good) | set(bad) | set(lgood) | set(lbad):
                before = good.get(isin, bad.get(isin))
                after = lgood.get(isin, lbad.get(isin))
                if before != after:
                    corrected.add(isin)
        meta = {k: doc[k] for k in ("version", "published_at", "retrieved_at", "source_file",
                                    "file_date", "completeness", "expected_count")}
        meta["records"] = len(doc["records"])
        meta["later_versions"] = len(docs) - len(usable)
        return SessionView(d, "available", f"version {doc['version']} published {doc['published_at']}",
                           good, bad, corrected, meta)

    def check(self) -> dict:
        """Validate every session (for `reference check`)."""
        out, problems = {}, []
        for d in sorted(self.session_files()):
            v = self._load(d)
            out[d.isoformat()] = {"status": v.status, "detail": v.detail,
                                  "records": len(v.records), "invalid_records": len(v.invalid),
                                  "corrected_after_open": len(v.corrected),
                                  "completeness": v.meta.get("completeness")}
            if v.status != "available":
                problems.append(f"{d}: {v.detail}")
            problems += [f"{d} {k}: {x}" for k, x in sorted(v.invalid.items())]
        return {"sessions": out, "problems": problems}


def open_for_replay(root: Path, replay_kind: str, registry, wall_now: datetime) -> ReferenceStore:
    """Open a reference dataset for a replay of `replay_kind` data.

    - synthetic reference data only with synthetic candles, licensed reference
      data only with real candles (never mixed);
    - licensed data must be permitted for local storage and personal
      backtesting by its recorded permission at `wall_now` (the real clock,
      not the replay's --now), checked for the dataset and again for every
      session (coverage dates; post-expiry terms use the session's retrieval
      time). A refused session is unavailable, so its limits are unknown."""
    store = ReferenceStore.open(root)
    want = "synthetic" if replay_kind == "synthetic" else "licensed"
    if store.kind != want:
        raise ReferenceError(f"a {store.kind} reference dataset cannot be used with a "
                             f"{replay_kind} replay (needs {want})")
    if store.kind == "licensed":
        m = store.manifest
        acquired = datetime.fromisoformat(m["recorded_at"])
        for use in ("local_storage", "personal_backtesting"):
            ok, why = registry.permits(m["permission_id"], use, m["dataset_id"], wall_now,
                                       acquired_at=acquired)
            if not ok:
                raise ReferenceError(f"reference dataset {m['dataset_id']} refused: {why}")

        def gate(view: SessionView) -> tuple[bool, str]:
            got = datetime.fromisoformat(view.meta["retrieved_at"])
            for use in ("local_storage", "personal_backtesting"):
                ok, why = registry.permits(m["permission_id"], use, m["dataset_id"], wall_now,
                                           data_date=view.session_date, acquired_at=got)
                if not ok:
                    return False, why
            return True, "permitted"
        store.session_gate = gate
    return store
