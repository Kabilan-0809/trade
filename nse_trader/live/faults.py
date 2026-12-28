"""Critical system fault recording (D15-D18; P5 2026-12-21; paper_safety@3 2026-12-22). Every fault class F1-F5
is an emergency: there are no contained faults and no watchdog or supervisor (B1).

FaultRecorder: persistent fault record (atomic, fsync, read-back SHA) and the sticky CRITICAL_FAULT marker. A record
counts as written only after verification; otherwise every alert says "fault NOT durably recorded". Alerts go to
injectable sinks; the default sink is stderr, which does not depend on runtime/ or the primary disk. The marker is
deleted only by `paper acknowledge` (live/fault_ack.py) after a durable, verified acknowledgement.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path

def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False, default=str)


def stderr_sink(alert: dict) -> None:
    sys.stderr.write("PAPER ALERT " + _canonical(alert) + "\n")
    sys.stderr.flush()


class FaultRecorder:
    """runtime_dir/paper/faults/<ts>-<class>.json and runtime_dir/CRITICAL_FAULT (deleted only by paper acknowledge)."""

    def __init__(self, runtime_dir: Path, *, marker: str = "CRITICAL_FAULT", sinks=None):
        self.root, self.marker = Path(runtime_dir), marker
        self.sinks = list(sinks) if sinks is not None else [stderr_sink]

    def alert(self, alert: dict) -> list[str]:
        problems = []
        for s in self.sinks:
            try:
                s(alert)
            except Exception as e:                       # an alert sink failing never stops the others
                problems.append(f"{getattr(s, '__name__', s)}: {e}")
        return problems

    def record(self, fault: dict, now: datetime) -> dict:
        body = json.loads(_canonical(fault))
        sha = hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()
        path = self.root / "paper" / "faults" / f"{now:%Y%m%dT%H%M%S%f}-{fault['class']}.json"
        recorded, why = False, None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = _canonical({"sha256": sha, "fault": body}).encode("utf-8")
            tmp = path.with_name(path.name + ".tmp")
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            back = json.loads(path.read_bytes().decode("utf-8"))
            if hashlib.sha256(_canonical(back["fault"]).encode("utf-8")).hexdigest() != sha:
                raise OSError("read-back SHA mismatch")
            m = self.root / self.marker
            if not m.exists():
                with open(m, "w", encoding="utf-8") as f:
                    f.write(f"{now.isoformat()} {fault['class']} {path.name}\n")
                    f.flush()
                    os.fsync(f.fileno())
            recorded = True
        except (OSError, ValueError, KeyError) as e:
            why = str(e)
        alert = {"severity": "critical", "class": fault["class"], "condition": fault.get("condition"),
                 "at": now.isoformat(), "recorded": recorded,
                 "message": ("fault recorded: " + str(path)) if recorded else
                            f"fault NOT durably recorded ({why}); positions: {fault.get('positions_status')}"}
        sink_problems = self.alert(alert)
        return {"recorded": recorded, "path": str(path) if recorded else None, "sha256": sha if recorded else None,
                "problem": why, "alert": alert, "sink_problems": sink_problems}
