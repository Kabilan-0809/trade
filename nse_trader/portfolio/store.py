"""Restart-safe book persistence: atomic writes, SHA-256 over the canonical content,
format check on load. A corrupt or tampered file is refused (never repaired)."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from .book import BOOK_FORMAT, BOOK_MODES, BookError

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,63}$")


def _canonical(book: dict) -> str:
    return json.dumps(book, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def book_path(root: Path, mode: str, book_id: str) -> Path:
    if mode not in BOOK_MODES:
        raise BookError(f"mode {mode!r}")
    if not ID_RE.match(book_id):
        raise BookError(f"book id {book_id!r}: lowercase letters, digits, _ and - only")
    return root / mode / f"{book_id}.json"


def write_checked(path: Path, payload_key: str, payload: dict, extra: dict | None = None) -> Path:
    """Atomic write (temp file, fsync, replace) of {"sha256", payload_key: payload, **extra};
    the hash covers the canonical JSON of the payload."""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = _canonical(payload)
    doc = {**(extra or {}), "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(), payload_key: payload}
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(doc, indent=1, ensure_ascii=False))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return path


def read_checked(path: Path, payload_key: str) -> tuple[dict, dict]:
    """(payload, whole document). A corrupt, foreign or tampered file is refused (never repaired)."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise BookError(f"{path.name}: unreadable ({e})") from None
    payload = doc.get(payload_key) if isinstance(doc, dict) else None
    if not isinstance(payload, dict):
        raise BookError(f"{path.name}: no {payload_key!r} record")
    if hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest() != doc.get("sha256"):
        raise BookError(f"{path.name}: checksum mismatch (file changed outside the engine); refused")
    return payload, doc


def save(book: dict, root: Path) -> Path:
    return write_checked(book_path(root, book["mode"], book["book_id"]), "book", book)


def load(path: Path) -> dict:
    book, _ = read_checked(path, "book")
    if book.get("format") != BOOK_FORMAT:
        raise BookError(f"{path.name}: not a book file of format {BOOK_FORMAT}")
    return book


def list_books(root: Path) -> list[tuple[str, Path]]:
    out = []
    for mode in BOOK_MODES:
        d = root / mode
        if d.is_dir():
            out += [(mode, p) for p in sorted(d.glob("*.json"))]
    return out
