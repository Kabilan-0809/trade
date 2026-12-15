"""Dataset provenance: which provider produced a dataset and what it declared
about its own data, fixed when the dataset is created.

A replay must read the source's behaviour (today: whether it emits
zero-volume bars for intervals without trades) from the dataset, never from
this machine's current configuration. So every dataset carries a manifest:

    {"kind": "real", "note": "...",
     "provenance": {"format": 1, "provider": "upstox",
                    "declarations": {"emits_zero_volume_bars": true},
                    "declared_from": "scanner config 0.6.0 quality....upstox",
                    "recorded_at": "<when this manifest was written, IST>",
                    "adopted": null | {...sessions already cached at that time...}}}

Rules (all fail closed: a violation raises ProvenanceError):
- `provenance` is validated strictly: exact keys, format 1, declaration
  values true/false/null only, provider/kind combinations (`real` datasets
  only from a known live provider, `synthetic` datasets only from
  `synthetic`).
- A real dataset without a manifest or without provenance is refused.
- Old synthetic manifests (no `provenance`) are accepted: `kind: synthetic`
  plus their own `source_behaviour` declare them. They never read config.
- Provenance is immutable: once written it is never rewritten. A different
  provider or declaration needs a new dataset folder.
- `recorded_at` is when the manifest was written. It is not a download time:
  every cached session keeps its own `retrieved_at`, and adoption records the
  range of those separately.
- Every session served from a dataset must come from the manifest's provider
  (checked per session by the replay provider).
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from ..clock import IST
from .history import CacheError, HistoryCache
from .provider import ProviderError

MANIFEST = "manifest.json"
FORMAT = 1
DECLARATIONS = ("emits_zero_volume_bars",)
REAL_PROVIDERS = ("upstox",)
SYNTHETIC = "synthetic"
_REQUIRED = {"format", "provider", "declarations", "declared_from", "recorded_at", "adopted"}
_REAL_TOP = {"kind", "note", "provenance"}
_ADOPTED = {"files", "instruments", "sessions", "sessions_by_interval", "sources", "data_retrieved_at"}


class ProvenanceError(ProviderError):
    """Missing, corrupt, unsupported or inconsistent dataset provenance."""


def _is_decl(v) -> bool:
    return v is True or v is False or v is None


def _is_count(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _check_time(text, what: str) -> None:
    try:
        t = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        raise ProvenanceError(f"{what} is not an ISO timestamp") from None
    if t.utcoffset() != IST.utcoffset(None):
        raise ProvenanceError(f"{what} must carry the IST offset +05:30")


def _check_adopted(a) -> None:
    if a is None:
        return
    if not isinstance(a, dict) or set(a) != _ADOPTED:
        raise ProvenanceError(f"provenance.adopted must be null or have exactly {sorted(_ADOPTED)}")
    for k in ("files", "instruments", "sessions"):
        if not _is_count(a[k]):
            raise ProvenanceError(f"provenance.adopted.{k} must be a non-negative integer")
    by = a["sessions_by_interval"]
    if not isinstance(by, dict) or not all(isinstance(k, str) and _is_count(v) for k, v in by.items()) \
            or sum(by.values()) != a["sessions"]:
        raise ProvenanceError("provenance.adopted.sessions_by_interval is inconsistent")
    if not isinstance(a["sources"], list) or not all(isinstance(s, str) for s in a["sources"]):
        raise ProvenanceError("provenance.adopted.sources must be a list of strings")
    r = a["data_retrieved_at"]
    if r is not None:
        if not isinstance(r, dict) or set(r) != {"first", "last"}:
            raise ProvenanceError("provenance.adopted.data_retrieved_at must be null or {first, last}")
        _check_time(r["first"], "provenance.adopted.data_retrieved_at.first")
        _check_time(r["last"], "provenance.adopted.data_retrieved_at.last")


def validate(manifest, cache_kind: str) -> dict:
    """The dataset's provenance, normalised, or ProvenanceError.
    Returns {"provider", "declarations", "declared_from", "recorded_at", "legacy"}."""
    if manifest is None:
        raise ProvenanceError("dataset has no manifest.json: provenance unknown, replay refused")
    if not isinstance(manifest, dict):
        raise ProvenanceError("manifest must be a JSON object")
    kind = manifest.get("kind")
    if kind not in ("real", "synthetic"):
        raise ProvenanceError(f"manifest kind {kind!r} is not supported")
    if kind != cache_kind:
        raise ProvenanceError(f"manifest kind {kind!r} does not match the {cache_kind!r} cache")
    p = manifest.get("provenance")
    if p is None:
        if kind == "real":
            raise ProvenanceError("real dataset manifest has no provenance: replay refused")
        sb = manifest.get("source_behaviour")
        if not isinstance(sb, dict) or set(sb) != set(DECLARATIONS) or not all(_is_decl(v) for v in sb.values()):
            raise ProvenanceError("old synthetic manifest needs source_behaviour with exactly "
                                  f"{list(DECLARATIONS)} set to true, false or null")
        return {"provider": SYNTHETIC, "declarations": dict(sb), "legacy": True,
                "declared_from": "synthetic manifest source_behaviour (pre-provenance format)",
                "recorded_at": manifest.get("generated_as_of")}
    if kind == "real" and set(manifest) - _REAL_TOP:
        raise ProvenanceError(f"unexpected manifest field(s): {sorted(set(manifest) - _REAL_TOP)}")
    if not isinstance(p, dict) or set(p) != _REQUIRED:
        raise ProvenanceError(f"provenance must have exactly {sorted(_REQUIRED)}")
    if p["format"] != FORMAT or isinstance(p["format"], bool):
        raise ProvenanceError(f"provenance format {p['format']!r} is not supported (expected {FORMAT})")
    provider = p["provider"]
    if not isinstance(provider, str) or not provider:
        raise ProvenanceError("provenance.provider must be a non-empty string")
    if kind == "real" and provider not in REAL_PROVIDERS:
        raise ProvenanceError(f"provider {provider!r} is not allowed for a real dataset {REAL_PROVIDERS}")
    if kind == "synthetic" and provider != SYNTHETIC:
        raise ProvenanceError(f"a synthetic dataset must have provider {SYNTHETIC!r}, not {provider!r}")
    d = p["declarations"]
    if not isinstance(d, dict) or set(d) != set(DECLARATIONS) or not all(_is_decl(v) for v in d.values()):
        raise ProvenanceError(f"provenance.declarations must have exactly {list(DECLARATIONS)}, "
                              "each true, false or null")
    if not isinstance(p["declared_from"], str) or not p["declared_from"]:
        raise ProvenanceError("provenance.declared_from must be a non-empty string")
    _check_time(p["recorded_at"], "provenance.recorded_at")
    _check_adopted(p["adopted"])
    if kind == "real" and p["adopted"] is not None and set(p["adopted"]["sources"]) - {provider}:
        raise ProvenanceError("provenance.adopted.sources include another provider")
    if kind == "synthetic":
        if p["adopted"] is not None:
            raise ProvenanceError("a synthetic dataset cannot adopt sessions")
        sb = manifest.get("source_behaviour")
        if sb is not None and sb != d:
            raise ProvenanceError("source_behaviour disagrees with provenance.declarations")
    return {"provider": provider, "declarations": dict(d), "legacy": False,
            "declared_from": p["declared_from"], "recorded_at": p["recorded_at"]}


def source_matches(prov: dict, source) -> bool:
    """Whether a cached session's `source` belongs to the dataset's provider."""
    if not isinstance(source, str):
        return False
    if prov["provider"] == SYNTHETIC:
        return source.startswith("synthetic:")
    return source == prov["provider"]


def read(root: Path) -> dict | None:
    """The manifest document at root, None if absent; ProvenanceError if unreadable."""
    path = Path(root) / MANIFEST
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ProvenanceError(f"{path}: unreadable manifest ({type(e).__name__})") from None
    return doc


def write_atomic(root: Path, doc: dict) -> Path:
    """Write manifest.json via a temporary file, fsync and replace."""
    path = Path(root) / MANIFEST
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(MANIFEST + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(doc, indent=1, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return path


def _interval_of(label: str):
    if label == "1d":
        return None
    if label.endswith("m") and label[:-1].isdigit():
        return int(label[:-1])
    return False


def inventory(cache: HistoryCache) -> dict:
    """Every cached file and session under the cache root (checksums verified).
    Raises ProvenanceError on an unreadable or inconsistent file."""
    files, keys, sources = 0, set(), set()
    by_interval: dict[str, int] = {}
    times: list[str] = []
    seen: list[tuple[str, object]] = []
    if cache.root.is_dir():
        for sub in sorted(p for p in cache.root.iterdir() if p.is_dir()):
            iv = _interval_of(sub.name)
            if iv is False:
                continue
            for f in sorted(sub.glob("*.json")):
                try:
                    raw = json.loads(f.read_text(encoding="utf-8"))
                    key = raw["instrument_key"]
                    doc = cache.load(key, iv)
                    if doc is None or cache.path(key, iv) != f:
                        raise CacheError("file name does not match its instrument")
                except (OSError, ValueError, KeyError, TypeError) as e:
                    raise ProvenanceError(f"cannot inspect {sub.name}/{f.name}: {e}") from None
                files += 1
                keys.add(key)
                for d, s in sorted(doc["sessions"].items()):
                    by_interval[sub.name] = by_interval.get(sub.name, 0) + 1
                    src = s.get("source")
                    sources.add(str(src))
                    times.append(s.get("retrieved_at"))
                    seen.append((f"{sub.name}/{key} {d}", src))
    return {"files": files, "instruments": len(keys), "sessions": sum(by_interval.values()),
            "sessions_by_interval": by_interval, "sources": sorted(sources),
            "data_retrieved_at": {"first": min(times), "last": max(times)} if times else None,
            "_detail": seen}


def ensure_real(cache: HistoryCache, provider: str, declarations: dict, declared_from: str,
                now: datetime) -> dict:
    """Make sure the real dataset at cache.root has provenance for `provider`
    with exactly these declarations. Creates it once (adopting what is
    already cached only if every session came from `provider`); never rewrites
    it. Returns {"status": "existing"|"created"|"adopted", "provenance": ...}."""
    if cache.kind != "real":
        raise ProvenanceError("only a real dataset gets live-provider provenance")
    if provider not in REAL_PROVIDERS:
        raise ProvenanceError(f"provider {provider!r} cannot write a real dataset {REAL_PROVIDERS}")
    existing = read(cache.root)
    if existing is not None:
        prov = validate(existing, "real")
        if prov["provider"] != provider or prov["declarations"] != declarations:
            raise ProvenanceError(
                f"dataset provenance is immutable: it was recorded as provider {prov['provider']!r} "
                f"with {prov['declarations']}, now {provider!r} with {declarations}. "
                "Use a new dataset folder for different provenance.")
        return {"status": "existing", "provenance": existing["provenance"]}
    inv = inventory(cache)
    if inv["sessions"]:
        bad = [f"{where}: source {src!r}" for where, src in inv["_detail"] if src != provider]
        if bad:
            raise ProvenanceError(f"cannot adopt the existing cache: {len(bad)} session(s) not from "
                                  f"{provider!r}, e.g. {bad[0]}")
    adopted = None
    if inv["files"]:
        adopted = {k: v for k, v in inv.items() if k != "_detail"}
    doc = {"kind": "real",
           "note": f"Real NSE market data downloaded from {provider}. Provenance is fixed; "
                   "a different provider or declaration needs a new dataset folder.",
           "provenance": {"format": FORMAT, "provider": provider, "declarations": dict(declarations),
                          "declared_from": declared_from,
                          "recorded_at": now.astimezone(IST).isoformat(timespec="seconds"),
                          "adopted": adopted}}
    validate(doc, "real")
    write_atomic(cache.root, doc)
    return {"status": "adopted" if adopted else "created", "provenance": doc["provenance"]}


def live_declarations(provider_name: str, cfg: dict) -> tuple[dict, str]:
    """A live provider's declarations from config, for recording at download time."""
    by_provider = cfg["quality"].get("provider_emits_zero_volume_bars") or {}
    return ({"emits_zero_volume_bars": by_provider.get(provider_name)},
            f"scanner config {cfg['version']} quality.provider_emits_zero_volume_bars.{provider_name}")
