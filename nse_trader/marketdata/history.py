"""Cache of past sessions' candles with provenance and safe merging.

Layout: <root>/<interval>/<instrument_key with '|'->'__', ' '->'_'>.json where
<interval> is "5m" style for minute bars or "1d" for daily bars.

Each file records the dataset's kind ("real" or "synthetic"), instrument,
interval and, per session date: status, source, retrieved_at, the validation
result, the bars and a SHA-256 of the bars. A file-level checksum detects
corruption; a corrupt file is moved aside (quarantined), never trusted.

Merge rules (never silently overwrite good data):
  rank: complete 3 > incomplete 2 > invalid 1 = empty 1
  - higher rank replaces lower ("upgraded")
  - identical complete data -> "unchanged" (duplicate download)
  - different complete data over complete -> "conflict": existing kept
  - lower rank never replaces higher ("rejected_downgrade")
  - incomplete over incomplete replaces only with strictly more valid bars
Only sessions dated before the retrieval day are accepted (today is never
cached: it is not final). Bars on a calendar holiday/weekend mark the session
invalid; calendar_unverified days are accepted and flagged.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from ..clock import (CALENDAR_UNVERIFIED, CLOSE, HOLIDAY, IST, OPEN, SPECIAL_SESSION, TRADING_DAY,
                     WEEKEND, Calendar)
from .models import Candle, DailyBar

FORMAT = 1
KINDS = ("real", "synthetic")
COMPLETE, INCOMPLETE, INVALID, EMPTY = "complete", "incomplete", "invalid", "empty"
RANK = {COMPLETE: 3, INCOMPLETE: 2, INVALID: 1, EMPTY: 1}


class CacheError(ValueError):
    pass


class CacheCorruptError(CacheError):
    pass


def interval_label(interval_minutes: int | None) -> str:
    return "1d" if interval_minutes is None else f"{interval_minutes}m"


def file_name(instrument_key: str) -> str:
    safe = instrument_key.replace("|", "__").replace(" ", "_")
    if not safe or any(c in safe for c in '/\\:*?"<>'):
        raise CacheError(f"instrument key {instrument_key!r} cannot be used as a file name")
    return safe + ".json"


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# ------------------------------------------------------------ validation

def _expected_starts(d: date, interval: int) -> list[datetime]:
    step = timedelta(minutes=interval)
    t, end, out = datetime.combine(d, OPEN, IST), datetime.combine(d, CLOSE, IST), []
    while t + step <= end:
        out.append(t)
        t += step
    return out


def validate_intraday(d: date, bars: list[Candle], interval: int, cal: Calendar) -> dict:
    """Validation record for one session of minute bars."""
    problems: list[str] = []
    day_status = cal.day_status(d)
    if day_status in (HOLIDAY, WEEKEND):
        problems.append(f"bars on a {day_status}")
    elif day_status == SPECIAL_SESSION:
        problems.append("special session (not a regular session)")
    expected = _expected_starts(d, interval)
    grid = set(expected)
    seen = set()
    for b in bars:
        if b.start.utcoffset() != timedelta(hours=5, minutes=30):
            problems.append(f"{b.start}: not IST")
        elif b.start.date() != d:
            problems.append(f"{b.start}: wrong date")
        elif b.start not in grid:
            problems.append(f"{b.start:%H:%M}: off grid or outside session")
        if b.interval_minutes != interval:
            problems.append(f"{b.start:%H:%M}: interval {b.interval_minutes}")
        if b.start in seen:
            problems.append(f"{b.start:%H:%M}: duplicate")
        seen.add(b.start)
        if not b.is_sane():
            problems.append(f"{b.start:%H:%M}: invalid OHLC/volume")
    missing = [t.strftime("%H:%M") for t in expected if t not in seen]
    if problems:
        status = INVALID
    elif not bars:
        status = EMPTY
    elif missing:
        status = INCOMPLETE
    else:
        status = COMPLETE
    return {"status": status, "expected": len(expected), "present": len(seen & grid),
            "missing": missing, "problems": problems[:20], "calendar": day_status}


def validate_daily(d: date, bars: list[DailyBar], cal: Calendar) -> dict:
    problems: list[str] = []
    day_status = cal.day_status(d)
    if day_status in (HOLIDAY, WEEKEND):
        problems.append(f"bar on a {day_status}")
    if len(bars) > 1:
        problems.append("more than one daily bar")
    for b in bars:
        if not b.complete:
            problems.append("bar not complete")
        if not b.is_sane():
            problems.append("invalid OHLC/volume")
    status = INVALID if problems else (EMPTY if not bars else COMPLETE)
    return {"status": status, "expected": 1, "present": len(bars), "missing": [] if bars else ["day"],
            "problems": problems, "calendar": day_status}


# ------------------------------------------------------------ encoding

def _enc_intraday(bars: list[Candle]) -> list:
    return [[b.start.strftime("%H:%M"), b.open, b.high, b.low, b.close, b.volume, b.oi]
            for b in sorted(bars, key=lambda x: x.start)]


def _dec_intraday(d: date, rows: list, interval: int) -> list[Candle]:
    out = []
    for r in rows:
        hh, mm = map(int, r[0].split(":"))
        start = datetime(d.year, d.month, d.day, hh, mm, tzinfo=IST)
        out.append(Candle(start, float(r[1]), float(r[2]), float(r[3]), float(r[4]),
                          int(r[5]), float(r[6]), interval, True))
    return out


def _enc_daily(bars: list[DailyBar]) -> list:
    return [[b.open, b.high, b.low, b.close, b.volume, b.oi] for b in bars]


def _dec_daily(d: date, rows: list) -> list[DailyBar]:
    return [DailyBar(d, float(r[0]), float(r[1]), float(r[2]), float(r[3]), int(r[4]), float(r[5]), True)
            for r in rows]


# ------------------------------------------------------------ cache

@dataclass
class MergeReport:
    actions: dict[str, str]          # date -> action
    written: bool

    def count(self, action: str) -> int:
        return sum(1 for a in self.actions.values() if a == action)


class HistoryCache:
    def __init__(self, root: Path, kind: str):
        if kind not in KINDS:
            raise CacheError(f"kind must be one of {KINDS}")
        self.root = Path(root)
        self.kind = kind
        self._memo: dict[Path, tuple[tuple[int, int], dict, dict]] = {}
        self._paths: dict[tuple[str, int | None], Path] = {}

    def path(self, instrument_key: str, interval_minutes: int | None) -> Path:
        k = (instrument_key, interval_minutes)
        p = self._paths.get(k)
        if p is None:
            p = self._paths[k] = self.root / interval_label(interval_minutes) / file_name(instrument_key)
        return p

    # -------- reading

    def load(self, instrument_key: str, interval_minutes: int | None) -> dict | None:
        """The stored document (a fresh copy), or None if absent. Raises CacheCorruptError."""
        path = self.path(instrument_key, interval_minutes)
        if not path.exists():
            return None
        return self._load_path(path, instrument_key, interval_minutes)

    def forget(self, instrument_key: str) -> None:
        """Drop the memoised documents and decoded bars for one instrument (all
        intervals). Full-dataset scans call this per unit so memory stays bounded."""
        for (k, iv), p in list(self._paths.items()):
            if k == instrument_key:
                self._memo.pop(p, None)
                del self._paths[(k, iv)]

    def memo_size(self) -> int:
        """Number of memoised shard documents (for tests and diagnostics)."""
        return len(self._memo)

    def _read_only(self, instrument_key: str, interval_minutes: int | None) -> dict | None:
        """Like load(), but memoised per (mtime, size) for repeated reads. Never mutate.
        The file is stat-ed on every call, so a changed or corrupted file is re-read."""
        entry = self._entry(instrument_key, interval_minutes)
        return entry[1] if entry else None

    def _entry(self, instrument_key: str, interval_minutes: int | None):
        path = self.path(instrument_key, interval_minutes)
        try:
            st = path.stat()
        except FileNotFoundError:
            self._memo.pop(path, None)
            return None
        stamp = (st.st_mtime_ns, st.st_size)
        hit = self._memo.get(path)
        if hit and hit[0] == stamp:
            return hit
        doc = self._load_path(path, instrument_key, interval_minutes)
        self._memo[path] = (stamp, doc, {})
        return self._memo[path]

    def _load_path(self, path: Path, instrument_key: str, interval_minutes: int | None) -> dict:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            raise CacheCorruptError(f"{path.name}: unreadable ({type(e).__name__})") from None
        if not isinstance(doc, dict) or doc.get("format") != FORMAT:
            raise CacheCorruptError(f"{path.name}: unknown format")
        if doc.get("kind") != self.kind:
            raise CacheError(f"{path.name}: dataset kind {doc.get('kind')!r} in a {self.kind!r} cache")
        if doc.get("instrument_key") != instrument_key or \
                doc.get("interval") != interval_label(interval_minutes):
            raise CacheCorruptError(f"{path.name}: instrument or interval mismatch")
        sessions = doc.get("sessions")
        if not isinstance(sessions, dict) or doc.get("checksum") != _sha(sessions):
            raise CacheCorruptError(f"{path.name}: checksum mismatch")
        for d, sess in sessions.items():
            if _sha(sess.get("bars")) != sess.get("bars_sha256"):
                raise CacheCorruptError(f"{path.name}: session {d} checksum mismatch")
        return doc

    def load_or_quarantine(self, instrument_key: str, interval_minutes: int | None,
                           now: datetime) -> tuple[dict | None, list[str]]:
        try:
            return self.load(instrument_key, interval_minutes), []
        except CacheCorruptError as e:
            path = self.path(instrument_key, interval_minutes)
            target = path.with_name(path.name + f".corrupt-{now.strftime('%Y%m%dT%H%M%S')}")
            path.replace(target)
            return None, [f"{e}; moved to {target.name}"]

    def sessions(self, instrument_key: str, interval_minutes: int | None) -> dict[str, dict]:
        doc = self._read_only(instrument_key, interval_minutes)
        return doc["sessions"] if doc else {}

    def bars(self, instrument_key: str, interval_minutes: int | None, d: date):
        """(bars, session record) for one date; ([], None) if not cached.
        Decoded bars (immutable) are memoised with the file; a new list is returned."""
        entry = self._entry(instrument_key, interval_minutes)
        if entry is None:
            return [], None
        key = d.isoformat()
        sess = entry[1]["sessions"].get(key)
        if sess is None:
            return [], None
        decoded = entry[2].get(key)
        if decoded is None:
            decoded = entry[2][key] = tuple(_dec_daily(d, sess["bars"]) if interval_minutes is None
                                            else _dec_intraday(d, sess["bars"], interval_minutes))
        return list(decoded), sess

    # -------- writing

    def merge(self, instrument_key: str, interval_minutes: int | None, bars_by_date: dict,
              source: str, retrieved_at: datetime, cal: Calendar,
              expected_dates: list[date] = (), annotations: dict | None = None) -> MergeReport:
        """Validate and merge sessions. `bars_by_date` maps date -> list of bars.
        `expected_dates` with no bars are recorded as empty sessions.
        `annotations` (date -> JSON dict, optional) is stored with a session when
        it is added or upgraded (e.g. how derived bars were built); it is covered
        by the file checksum, not by bars_sha256, and never changes the decision."""
        if (source.startswith("synthetic")) != (self.kind == "synthetic"):
            raise CacheError(f"source {source!r} cannot be written to a {self.kind!r} cache")
        retrieved_at = retrieved_at.astimezone(IST)
        doc = self.load(instrument_key, interval_minutes) or {
            "format": FORMAT, "kind": self.kind, "instrument_key": instrument_key,
            "interval": interval_label(interval_minutes), "sessions": {}}
        sessions = doc["sessions"]
        incoming = dict(bars_by_date)
        for d in expected_dates:
            incoming.setdefault(d, [])
        actions: dict[str, str] = {}
        for d in sorted(incoming):
            key = d.isoformat()
            if d >= retrieved_at.date():
                actions[key] = "rejected_not_final"
                continue
            bars = incoming[d]
            if interval_minutes is None:
                check = validate_daily(d, bars, cal)
                encoded = _enc_daily(bars)
            else:
                check = validate_intraday(d, bars, interval_minutes, cal)
                encoded = _enc_intraday(bars)
            new = {"status": check["status"], "source": source,
                   "retrieved_at": retrieved_at.isoformat(timespec="seconds"),
                   "validation": check, "bars": encoded, "bars_sha256": _sha(encoded)}
            if annotations and d in annotations:
                new["annotations"] = annotations[d]
            old = sessions.get(key)
            action = _decide(old, new)
            actions[key] = action
            if action in ("added", "upgraded"):
                sessions[key] = new
            elif action == "unchanged":
                old["last_confirmed_at"] = new["retrieved_at"]
        changed = any(a in ("added", "upgraded") for a in actions.values())
        confirmed = any(a == "unchanged" for a in actions.values())
        if changed or confirmed:
            doc["sessions"] = dict(sorted(sessions.items()))
            doc["checksum"] = _sha(doc["sessions"])
            doc["updated_at"] = retrieved_at.isoformat(timespec="seconds")
            self._write(self.path(instrument_key, interval_minutes), doc)
        return MergeReport(actions, changed or confirmed)

    def _write(self, path: Path, doc: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(doc, separators=(",", ":")))     # C encoder (json.dump streams in Python)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        self._memo.pop(path, None)

    def summary(self, instrument_key: str, interval_minutes: int | None) -> dict:
        """Provenance summary of one cached dataset."""
        doc = self.load(instrument_key, interval_minutes)
        if not doc:
            return {"instrument_key": instrument_key, "interval": interval_label(interval_minutes),
                    "cached": False}
        sess = doc["sessions"]
        dates = sorted(sess)
        by_status: dict[str, int] = {}
        for s in sess.values():
            by_status[s["status"]] = by_status.get(s["status"], 0) + 1
        return {
            "instrument_key": instrument_key, "interval": doc["interval"], "kind": doc["kind"],
            "cached": True, "date_range": [dates[0], dates[-1]] if dates else None,
            "sessions": len(dates), "by_status": by_status,
            "sources": sorted({s["source"] for s in sess.values()}),
            "retrieved": [min(s["retrieved_at"] for s in sess.values()),
                          max(s["retrieved_at"] for s in sess.values())] if sess else None,
            "updated_at": doc.get("updated_at"),
        }


def _decide(old: dict | None, new: dict) -> str:
    if old is None:
        return "added"
    ro, rn = RANK[old["status"]], RANK[new["status"]]
    if old["status"] == COMPLETE and new["status"] == COMPLETE:
        return "unchanged" if old["bars_sha256"] == new["bars_sha256"] else "conflict"
    if rn > ro:
        return "upgraded"
    if rn < ro:
        return "rejected_downgrade"
    if old["bars_sha256"] == new["bars_sha256"]:
        return "unchanged"
    if new["status"] == INCOMPLETE and new["validation"]["present"] > old["validation"]["present"]:
        return "upgraded"
    return "rejected_not_better"


def group_by_date(bars) -> dict[date, list]:
    out: dict[date, list] = {}
    for b in bars:
        d = b.day if isinstance(b, DailyBar) else b.start.astimezone(IST).date()
        out.setdefault(d, []).append(b)
    return out


__all__ = ["HistoryCache", "CacheError", "CacheCorruptError", "MergeReport", "group_by_date",
           "validate_intraday", "validate_daily", "COMPLETE", "INCOMPLETE", "INVALID", "EMPTY",
           "TRADING_DAY", "CALENDAR_UNVERIFIED"]
