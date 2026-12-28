"""Append-only, hash-chained event journal (docs/PAPER_TRADING_DESIGN.md 5.10; plan section 5.4).

One JSON object per line:
  {"seq", "prev_sha", "t_journal", "event", "run_id", "label", "data", ...optional "key", "t_exch", "t_recv"}
  followed by "sha" = SHA-256 of the canonical JSON of every other field of that line.
`prev_sha` is the previous line's `sha` ("0"*64 for the first line). Each append is written with flush + fsync
and then read back and verified before the call returns (a fault counts as recorded only after a verified
durable write, D18). The journal never rewrites or deletes a line. Readers verify the whole chain; any break
(edited, removed, reordered or inserted line, a torn last line) is reported and nothing after it is trusted.
Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path

GENESIS = "0" * 64
EVENT_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
LABELS = ("LIVE OBSERVATION", "PAPER (simulated)", "HISTORICAL REPLAY", "SYNTHETIC", "SYSTEM")
EVENT_GROUPS = {
    "session": {"session_started", "approval_checked", "prep_loaded", "session_ended"},
    "feed": {"feed_state", "feed_minute_stats", "reconnect_attempt", "reconnect_ok", "feed_down",
             "outage_ended", "stale_feed_ignored"},
    "subscriptions": {"sub_requested", "sub_confirmed", "sub_failed", "unsub", "mode_changed", "key_mapping_failed",
                      "limit_reached"},
    "data_quality": {"candle_final", "candle_unavailable", "candle_late", "candle_conflict", "quote_stale",
                     "clock_offset"},
    "scanner": {"scanner_snapshot", "candidate_added", "candidate_dropped"},
    "strategy": {"decision", "signal", "signal_rejected", "signal_expired"},
    "risk": {"risk_check", "entry_block_raised", "entry_block_cleared", "daily_loss_halt"},
    "orders": {"order_created", "fill", "fill_partial", "fill_rejected", "order_expired", "order_cancelled"},
    "positions": {"position_opened", "stop_updated", "stop_update_rejected", "target_set", "exit_triggered",
                  "exit_due", "exit_attempt", "exit_alert", "position_closed", "unresolved", "exit_data_gap",
                  "exit_status_unknown", "carry_exit_waiting", "carry_exit_started", "carry_exit_superseded"},
    "valuation": {"valuation", "unvalued_alert"},
    "controls": {"kill_seen", "kill_cleared", "flatten_seen", "flatten_exit", "flatten_refused", "flatten_skipped"},
    "agent": {"agent_note", "ai_request", "ai_response", "plan_created", "plan_triggered", "plan_closed",
              "protection_changed", "exit_requested"},
    "faults": {"fault", "fault_record_written", "fault_record_failed", "emergency_state", "recovery"},
    "checkpoints": {"checkpoint_written", "checkpoint_failed", "restart_recovery", "carry_loaded",
                    "carry_position_blocked"},
    "preparation": {"preparation", "fault_acknowledgement_status"},
    "reconciliation": {"eod_bar_reconciliation", "eod_book_reconciliation", "parity_result"},
}
EVENTS = frozenset().union(*EVENT_GROUPS.values())


class JournalError(RuntimeError):
    """The journal cannot be written durably or its chain is broken."""


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def line_sha(rec: dict) -> str:
    body = {k: v for k, v in rec.items() if k != "sha"}
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


def verify(path: Path) -> dict:
    """Verify the whole chain. Returns {"ok", "lines", "last_seq", "last_sha", "problem", "bad_line"}.
    Records before the first problem are valid; nothing at or after it is trusted."""
    out = {"ok": True, "lines": 0, "last_seq": 0, "last_sha": GENESIS, "problem": None, "bad_line": None}
    if not Path(path).exists():
        return out
    raw = Path(path).read_bytes()
    lines = raw.split(b"\n")
    if lines and lines[-1] == b"":
        lines = lines[:-1]
    elif lines:
        return dict(out, ok=False, problem="torn last line (no newline terminator)", bad_line=len(lines),
                    **_partial(lines[:-1]))
    return _check(lines, out)


def _partial(lines) -> dict:
    r = _check(lines, {"ok": True, "lines": 0, "last_seq": 0, "last_sha": GENESIS, "problem": None,
                       "bad_line": None})
    return {"lines": r["lines"], "last_seq": r["last_seq"], "last_sha": r["last_sha"]}


def _check(lines, out) -> dict:
    prev, seq = GENESIS, 0
    for n, b in enumerate(lines, 1):
        try:
            rec = json.loads(b.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return dict(out, ok=False, problem=f"line {n}: not valid JSON", bad_line=n)
        if not isinstance(rec, dict) or "sha" not in rec:
            return dict(out, ok=False, problem=f"line {n}: not a journal record", bad_line=n)
        if rec.get("seq") != seq + 1:
            return dict(out, ok=False, problem=f"line {n}: seq {rec.get('seq')} after {seq}", bad_line=n)
        if rec.get("prev_sha") != prev:
            return dict(out, ok=False, problem=f"line {n}: prev_sha does not match the previous line", bad_line=n)
        if line_sha(rec) != rec["sha"]:
            return dict(out, ok=False, problem=f"line {n}: content does not match its sha", bad_line=n)
        prev, seq = rec["sha"], rec["seq"]
        out = dict(out, lines=n, last_seq=seq, last_sha=prev)
    return out


class Journal:
    """Single-writer journal. Open refuses a broken chain (the run must not continue on an untrusted journal)."""

    def __init__(self, path: Path, *, run_id: str, label: str, clock=None):
        if label not in LABELS:
            raise JournalError(f"label {label!r}: one of {LABELS}")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", run_id or ""):
            raise JournalError("run_id must be a safe identifier")
        self.path, self.run_id, self.label = Path(path), run_id, label
        self.clock = clock
        state = verify(self.path)
        if not state["ok"]:
            raise JournalError(f"{self.path.name}: chain broken ({state['problem']}); refusing to append")
        self.seq, self.prev = state["last_seq"], state["last_sha"]

    def append(self, event: str, data: dict | None = None, *, at: datetime, key: str | None = None,
               t_exch: datetime | None = None, t_recv: datetime | None = None) -> dict:
        """Write one event durably (flush, fsync, read-back check). Raises JournalError if it is not durable."""
        if event not in EVENTS:
            raise JournalError(f"unknown event {event!r}")
        if at.tzinfo is None:
            raise JournalError("journal times must be timezone-aware (IST)")
        rec = {"seq": self.seq + 1, "prev_sha": self.prev, "t_journal": at.isoformat(timespec="milliseconds"),
               "event": event, "run_id": self.run_id, "label": self.label, "data": data or {}}
        if key is not None:
            rec["key"] = key
        for name, v in (("t_exch", t_exch), ("t_recv", t_recv)):
            if v is not None:
                if v.tzinfo is None:
                    raise JournalError(f"{name} must be timezone-aware")
                rec[name] = v.isoformat(timespec="milliseconds")
        try:
            rec["sha"] = line_sha(rec)
            line = (_canonical(rec) + "\n").encode("utf-8")
        except (TypeError, ValueError) as e:
            raise JournalError(f"event {event}: not serialisable ({e})") from None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            size = self.path.stat().st_size if self.path.exists() else 0
            with open(self.path, "ab") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
            with open(self.path, "rb") as fh:
                fh.seek(size)
                back = fh.read()
        except OSError as e:
            raise JournalError(f"journal write failed: {e}") from None
        if back != line:
            raise JournalError("journal read-back does not match the written line (not durably recorded)")
        self.seq, self.prev = rec["seq"], rec["sha"]
        return rec


def read(path: Path, *, since: int = 0, limit: int | None = None, events: set | None = None) -> dict:
    """Verified records with seq > since (optionally filtered). Records after a chain break are never returned."""
    state = verify(path)
    recs = []
    if Path(path).exists():
        for n, b in enumerate(Path(path).read_bytes().split(b"\n"), 1):
            if not b or n > state["lines"]:
                break
            r = json.loads(b.decode("utf-8"))
            if r["seq"] > since and (events is None or r["event"] in events):
                recs.append(r)
                if limit is not None and len(recs) >= limit:
                    break
    return {"chain": state, "records": recs}
