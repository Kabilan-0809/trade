"""Durable session checkpoints (P5). Atomic write (temp file, fsync, replace), SHA-256 of the canonical body,
read-back verification. A corrupt, truncated, foreign or tampered checkpoint is refused, never repaired."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

FORMAT, KIND = 1, "paper_session_checkpoint"


class CheckpointError(ValueError):
    pass


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def write(path: Path, body: dict, *, kind: str = KIND) -> str:
    """Write and verify; returns the body SHA-256. Raises CheckpointError (the caller raises S6 / F5)."""
    path = Path(path)
    sha = hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()
    data = _canonical({"format": FORMAT, "kind": kind, "sha256": sha, "body": body}).encode("utf-8")
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        if read(path, kind=kind)["sha256"] != sha:
            raise CheckpointError("read-back SHA mismatch")
    except (OSError, ValueError, TypeError) as e:
        raise CheckpointError(f"checkpoint not durably written: {e}") from None
    return sha


def read(path: Path, *, kind: str = KIND) -> dict:
    """{'sha256', 'body'} or CheckpointError."""
    try:
        raw = json.loads(Path(path).read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise CheckpointError(f"checkpoint unreadable: {e}") from None
    if not isinstance(raw, dict) or raw.get("format") != FORMAT or raw.get("kind") != kind:
        raise CheckpointError(f"not a {kind} file (format/kind)")
    body = raw.get("body")
    if not isinstance(body, dict):
        raise CheckpointError("checkpoint body missing")
    sha = hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()
    if sha != raw.get("sha256"):
        raise CheckpointError("checkpoint SHA-256 mismatch (corrupt or edited)")
    return {"sha256": sha, "body": body}
