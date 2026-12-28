"""Requests from the CLI to the running engine through files (runtime/desk/inbox and outbox). No sockets, no service.

A request is one atomic file. The engine answers each id once. A request older than MAX_AGE is refused, never executed
late. When the CLI gives up waiting it withdraws the file; if the engine already took it, the outcome is reported as
unknown and is read later with the same id.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

MAX_AGE_SECONDS = 15.0


def write_json(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, sort_keys=True, default=str), encoding="utf-8")
    for i in range(20):                                  # Windows: a reader may hold the file for a moment
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == 19:
                raise
            time.sleep(0.02)


def read_json(path: Path) -> dict | None:
    for _ in range(5):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (PermissionError, json.JSONDecodeError):
            time.sleep(0.02)
    return None


def ask(root: Path, rid: str, kind: str, doc: dict, now: datetime, *, timeout: float = 10.0) -> dict:
    """{"answered": True, "data"} | {"answered": False, "executed": False | None, "why"}."""
    box, out = root / "inbox" / f"{rid}.json", root / "outbox" / f"{rid}.json"
    write_json(box, {"id": rid, "kind": kind, "doc": doc, "created_at": now.isoformat()})
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        r = read_json(out)
        if r is not None:
            return {"answered": True, "data": r}
        time.sleep(0.05)
    try:
        box.unlink()
        return {"answered": False, "executed": False, "why": "the engine did not take the request; it was withdrawn"}
    except (FileNotFoundError, PermissionError):
        r = read_json(out)
        if r is not None:
            return {"answered": True, "data": r}
        return {"answered": False, "executed": None, "why": f"the engine took the request but has not answered: read "
                                                            f"`desk result --id {rid}` before doing anything else"}


def take(root: Path) -> list[dict]:
    """Engine side: read and remove every waiting request, oldest first. Unreadable files are set aside."""
    d, out = root / "inbox", []
    if not d.is_dir():
        return out
    for p in sorted(d.glob("*.json"), key=lambda x: x.name):
        try:
            r = json.loads(p.read_text(encoding="utf-8"))
            if r["id"] != p.stem or not isinstance(r["kind"], str):
                raise ValueError("id mismatch")
            datetime.fromisoformat(r["created_at"])
            p.unlink()
        except PermissionError:
            continue                                     # still being written or read: next time
        except FileNotFoundError:
            continue                                     # withdrawn by the CLI
        except (ValueError, KeyError, TypeError):
            os.replace(p, p.with_suffix(".bad"))
            continue
        out.append(r)
    return sorted(out, key=lambda r: r["created_at"])


def answer(root: Path, rid: str, doc: dict) -> None:
    write_json(root / "outbox" / f"{rid}.json", doc)
