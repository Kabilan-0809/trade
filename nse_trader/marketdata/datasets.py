"""Versioned, immutable historical datasets built on the history cache (Stage 1.5).

A dataset version is one download of the canonical 1-minute history, stored
under the existing history-cache root:

  data/history/versions/<version>/
    manifest.json                 what this version is (written once, checksummed)
    journal.jsonl                 append-only record of every probe, unit and run
    months/<YYYY-MM>/1m/<key>.json   HistoryCache shard: one instrument-month of 1m bars
    months/<YYYY-MM>/5m|15m/...      derived locally from the stored 1m bars
    1d/<key>.json                 daily bars of the listing probe (HistoryCache)
    raw/<YYYY-MM>/<key>.<sha12>.json.gz   the rows exactly as Upstox returned them

Every shard is an ordinary HistoryCache file (same validation, per-session
checksums, file checksum and merge rules), so a version never silently
overwrites data: a different re-download of a complete session is a
"conflict" and the stored data is kept. A new download (or a changed
adjustment basis) is a new version folder; an existing version folder is never
reused for a different basis.

A unit (instrument, month) counts as done only when the journal's latest record
for it is "validated" and its shard files still have the recorded sizes. A
failed request writes a "failed" record and no shard, so it is never complete.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from ..clock import CLOSE, IST, OPEN, SPECIAL_SESSION, Calendar
from .history import (COMPLETE, EMPTY, INCOMPLETE, INVALID, HistoryCache, file_name, group_by_date)
from .models import Candle

DATASET_FORMAT = 1
PRICE_BASIS = "UPSTOX_SPLIT_BONUS_ADJUSTED_AS_OF_DOWNLOAD"
PRICE_BASIS_DETAIL = ("Historical OHLC is adjusted by Upstox for splits and bonuses, as of the retrieval "
                      "date. It is not raw historical exchange prices. Dividends and demergers are not "
                      "assumed to be adjusted.")
CANONICAL_INTERVAL = 1
DERIVED_INTERVALS = (5, 15)
SOURCE_1M = "upstox-v3:minutes/1"
SOURCE_DERIVED = "derived-from-1m:upstox-v3"
IST_OFFSET = timedelta(hours=5, minutes=30)
# 1m bars 15:15-15:28 flat with zero volume and a traded 15:29 bar: the pattern
# seen from 2026-08-03 for CAS-eligible stocks (closing auction not verified
# against an NSE circular). Flagged, never treated as continuous trading.
CLOSE_WINDOW_FIRST, CLOSE_WINDOW_LAST = time(15, 15), time(15, 28)
CLOSE_WINDOW_SLOTS = 14
REGULAR_MIN_ON_GRID = 338          # 90 % of the 375-minute grid
PRE_WINDOW_MAX_IDLE = 5


class DatasetError(ValueError):
    pass


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def month_bounds(month: str) -> tuple[date, date]:
    y, m = map(int, month.split("-"))
    first = date(y, m, 1)
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    return first, nxt - timedelta(days=1)


def months_between(first: date, last: date) -> list[str]:
    out, y, m = [], first.year, first.month
    while (y, m) <= (last.year, last.month):
        out.append(f"{y:04d}-{m:02d}")
        y, m = y + (m == 12), m % 12 + 1
    return out


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


# ------------------------------------------------------------------ the version folder

class Dataset:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.version = self.root.name
        self._caches: dict[str, HistoryCache] = {}

    # ---- creation and manifest

    @staticmethod
    def versions(base: Path) -> list[str]:
        if not base.exists():
            return []
        return sorted(p.name for p in base.iterdir() if (p / "manifest.json").exists())

    @classmethod
    def create(cls, base: Path, prefix: str, body: dict) -> "Dataset":
        """A new version folder (next number); an existing folder is never reused."""
        base.mkdir(parents=True, exist_ok=True)
        n = 1 + max([int(v.rsplit("-v", 1)[1]) for v in cls.versions(base)
                     if v.startswith(prefix + "-v") and v.rsplit("-v", 1)[1].isdigit()] or [0])
        root = base / f"{prefix}-v{n:03d}"
        if root.exists():
            raise DatasetError(f"{root.name} already exists; versions are never reused")
        root.mkdir(parents=True)
        doc = dict(body, format=DATASET_FORMAT, dataset_version=root.name)
        doc["manifest_sha256"] = _sha({k: v for k, v in doc.items() if k != "manifest_sha256"})
        _write_atomic(root / "manifest.json", json.dumps(doc, indent=1).encode("utf-8"))
        return cls(root)

    def manifest(self) -> dict:
        path = self.root / "manifest.json"
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise DatasetError(f"{self.version}: manifest unreadable ({type(e).__name__})") from None
        if doc.get("format") != DATASET_FORMAT or \
                doc.get("manifest_sha256") != _sha({k: v for k, v in doc.items() if k != "manifest_sha256"}):
            raise DatasetError(f"{self.version}: manifest checksum mismatch (the manifest is immutable)")
        return doc

    # ---- storage

    def cache(self, month: str | None) -> HistoryCache:
        """HistoryCache for one month's shards, or (None) the daily probe cache."""
        k = month or "1d"
        if k not in self._caches:
            self._caches[k] = HistoryCache(self.root / "months" / month if month else self.root, "real")
        return self._caches[k]

    def write_raw(self, month: str, key: str, rows: list) -> dict:
        """Store the response rows exactly as returned (gzip). Write-once: a
        different response for the same unit gets its own file."""
        body = json.dumps(rows, separators=(",", ":")).encode("utf-8")
        sha = hashlib.sha256(body).hexdigest()
        path = self.root / "raw" / month / (file_name(key)[:-5] + f".{sha[:12]}.json.gz")
        if not path.exists():
            _write_atomic(path, gzip.compress(body, mtime=0))
        return {"file": path.relative_to(self.root).as_posix(), "sha256": sha, "rows": len(rows)}

    # ---- journal

    def append(self, event: dict) -> None:
        line = json.dumps(event, separators=(",", ":"), sort_keys=True) + "\n"
        with open(self.root / "journal.jsonl", "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())

    def journal(self) -> tuple[list[dict], int]:
        """(records, unreadable lines). A torn last line (interrupted write) is skipped."""
        path = self.root / "journal.jsonl"
        if not path.exists():
            return [], 0
        out, bad = [], 0
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    bad += 1
        return out, bad

    def unit_state(self, records: list[dict] | None = None) -> dict[tuple[str, str], dict]:
        """Latest record per (instrument_key, month)."""
        records = self.journal()[0] if records is None else records
        out = {}
        for r in records:
            if r.get("event") == "unit":
                out[(r["key"], r["month"])] = r
        return out

    def probe_state(self, records: list[dict] | None = None) -> dict[str, dict]:
        records = self.journal()[0] if records is None else records
        return {r["key"]: r for r in records if r.get("event") == "probe"}

    def unit_done(self, rec: dict | None) -> bool:
        """Validated and the shard files still have their recorded sizes."""
        if not rec or rec.get("status") != "validated":
            return False
        for f in rec.get("files", {}).values():
            p = self.root / f["file"]
            if not p.exists() or p.stat().st_size != f["bytes"]:
                return False
        return True

    def size_bytes(self) -> int:
        total = 0
        for dirpath, _, names in os.walk(self.root):
            for n in names:
                try:
                    total += os.path.getsize(os.path.join(dirpath, n))
                except OSError:
                    pass
        return total


# ------------------------------------------------------------------ row analysis

def analyse_rows(rows: list, frm: date, to: date) -> tuple[dict[date, list[Candle]], dict]:
    """Raw [ts, o, h, l, c, v, oi] rows -> 1m candles by date plus what was odd
    about them. Duplicates keep the first row; conflicting duplicates are listed."""
    seen: dict[datetime, tuple] = {}
    stats = {"rows": len(rows), "duplicates": 0, "conflicting_duplicates": [], "not_ist_offset": 0,
             "outside_requested_range": 0, "unparseable": 0}
    candles: list[Candle] = []
    for row in rows or []:
        try:
            ts = datetime.fromisoformat(row[0])
            vals = (float(row[1]), float(row[2]), float(row[3]), float(row[4]), int(row[5]),
                    float(row[6]) if len(row) > 6 and row[6] is not None else 0.0)
        except (TypeError, ValueError, IndexError):
            stats["unparseable"] += 1
            continue
        if ts.utcoffset() != IST_OFFSET:
            stats["not_ist_offset"] += 1
        ts = ts.astimezone(IST)
        if not frm <= ts.date() <= to:
            stats["outside_requested_range"] += 1
            continue
        if ts in seen:
            stats["duplicates"] += 1
            if seen[ts] != vals:
                stats["conflicting_duplicates"].append(ts.isoformat())
            continue
        seen[ts] = vals
        candles.append(Candle(ts, vals[0], vals[1], vals[2], vals[3], vals[4], vals[5], 1, True))
    stats["conflicting_duplicates"] = stats["conflicting_duplicates"][:20]
    if candles:
        stats["earliest"] = min(c.start for c in candles).isoformat()
        stats["latest"] = max(c.start for c in candles).isoformat()
    return group_by_date(candles), stats


def closing_window(bars: list[Candle]) -> dict | None:
    """The closing-auction-like pattern in one session of 1m bars, or None: all
    14 bars 15:15-15:28 present, flat and with zero volume, a traded 15:29 bar,
    and continuous trading just before (at most PRE_WINDOW_MAX_IDLE zero-volume
    bars in 14:45-15:14), so an illiquid stock's idle minutes are not mistaken
    for it."""
    flat = idle_before = 0
    last = None
    for b in bars:
        t = b.start.time()
        if CLOSE_WINDOW_FIRST <= t <= CLOSE_WINDOW_LAST and b.volume == 0 and                 b.open == b.high == b.low == b.close:
            flat += 1
        elif time(14, 45) <= t < CLOSE_WINDOW_FIRST and b.volume == 0:
            idle_before += 1
        if t == time(15, 29):
            last = b
    if flat == CLOSE_WINDOW_SLOTS and last is not None and last.volume > 0 and             idle_before <= PRE_WINDOW_MAX_IDLE:
        return {"pattern": "closing_auction_like", "flat_zero_volume_bars_15_15_to_15_28": flat,
                "bar_15_29_volume": last.volume, "zero_volume_bars_14_45_to_15_14": idle_before}
    return None


# ------------------------------------------------------------------ derivation

def bucket_start(t: datetime, interval: int) -> datetime | None:
    """Start of the `interval`-minute bar (aligned to 09:15 IST) containing t; None outside."""
    open_dt = datetime.combine(t.date(), OPEN, IST)
    mins = int((t - open_dt).total_seconds() // 60)
    if mins < 0 or t >= datetime.combine(t.date(), CLOSE, IST):
        return None
    return open_dt + timedelta(minutes=mins - mins % interval)


def derive(bars_1m: list[Candle], interval: int) -> tuple[list[Candle], dict]:
    """Aggregate one session of 1m bars into `interval`-minute bars aligned to
    09:15. Missing 1m bars are never filled: a bucket with no 1m bar has no bar,
    and a bucket built from fewer minutes than its length is listed as partial.
    Returns (bars, record of the alignment and volume-conservation checks)."""
    groups: dict[datetime, list[Candle]] = {}
    unaligned = 0
    for b in sorted(bars_1m, key=lambda x: x.start):
        s = bucket_start(b.start, interval)
        if s is None:
            unaligned += 1
            continue
        groups.setdefault(s, []).append(b)
    out, partial = [], {}
    for s in sorted(groups):
        g = groups[s]
        out.append(Candle(s, g[0].open, max(x.high for x in g), min(x.low for x in g), g[-1].close,
                          sum(x.volume for x in g), g[-1].oi, interval, True))
        if len(g) < interval:
            partial[s.strftime("%H:%M")] = len(g)
    vol_in = sum(b.volume for b in bars_1m)
    vol_out = sum(b.volume for b in out)
    vol_unaligned = vol_in - sum(b.volume for g in groups.values() for b in g)
    aligned = all((b.start - datetime.combine(b.start.date(), OPEN, IST)).total_seconds() % (interval * 60) == 0
                  for b in out)
    return out, {"from_interval": "1m", "bars_1m": len(bars_1m), "bars": len(out),
                 "partial_buckets": partial, "unaligned_1m_bars": unaligned,
                 "volume_1m": vol_in, "volume_derived": vol_out, "volume_unaligned": vol_unaligned,
                 "volume_conserved": vol_out + vol_unaligned == vol_in, "aligned": aligned}


# ------------------------------------------------------------------ one unit

@dataclass
class UnitInput:
    key: str
    symbol: str
    month: str
    frm: date               # first date requested (may be after the month start: listing / identity)
    to: date                # last date requested
    expected: dict | None   # date -> expected 1m candles (reference sessions); None for the reference itself


def store_unit(ds: Dataset, u: UnitInput, rows: list, requests: int, now: datetime, cal: Calendar) -> dict:
    """Validate, store and verify one successfully downloaded unit. Returns the
    journal record (status "validated" or "validation_failed"); the caller appends it."""
    raw = ds.write_raw(u.month, u.key, rows)
    by_date, stats = analyse_rows(rows, u.frm, u.to)
    expected_dates = sorted(d for d in (u.expected or {}) if u.frm <= d <= u.to)
    cache = ds.cache(u.month)
    flags: dict[date, dict] = {}
    for d, bars in by_date.items():
        cw = closing_window(bars)
        if cw:
            flags[d] = {"closing_window": cw}
    rep = cache.merge(u.key, CANONICAL_INTERVAL, by_date, SOURCE_1M, now, cal,
                      expected_dates=expected_dates, annotations=flags)
    problems: list[str] = []
    if stats["unparseable"]:
        problems.append(f"{stats['unparseable']} unparseable rows")
    if stats["conflicting_duplicates"]:
        problems.append(f"conflicting duplicate rows: {len(stats['conflicting_duplicates'])}")
    for d, a in rep.actions.items():
        if a in ("conflict", "rejected_not_final"):
            problems.append(f"{d}: {a}")
    derived_checks = {}
    sessions = cache.sessions(u.key, CANONICAL_INTERVAL)
    for n in DERIVED_INTERVALS:
        out, notes = {}, {}
        for dkey in sessions:
            d = date.fromisoformat(dkey)
            if not u.frm <= d <= u.to:
                continue
            bars, _ = cache.bars(u.key, CANONICAL_INTERVAL, d)
            dbars, note = derive(bars, n)
            if d in flags:
                note["closing_window"] = flags[d]["closing_window"]
            out[d], notes[d] = dbars, note
        drep = cache.merge(u.key, n, out, SOURCE_DERIVED, now, cal, annotations=notes)
        bad_vol = sorted(d.isoformat() for d, x in notes.items() if not x["volume_conserved"])
        bad_align = sorted(d.isoformat() for d, x in notes.items() if not x["aligned"])
        conflicts = sorted(d for d, a in drep.actions.items() if a == "conflict")
        derived_checks[f"{n}m"] = {"sessions": len(out), "volume_not_conserved": bad_vol,
                                   "misaligned": bad_align, "conflicts": conflicts}
        if bad_vol or bad_align or conflicts:
            problems.append(f"{n}m derivation: {len(bad_vol)} volume, {len(bad_align)} alignment, "
                            f"{len(conflicts)} conflict failures")
    files = {}
    for n in (CANONICAL_INTERVAL,) + DERIVED_INTERVALS:
        p = cache.path(u.key, n)
        if p.exists():
            cache.load(u.key, n)          # checksums verified on read (raises if corrupt)
            files[f"{n}m"] = {"file": p.relative_to(ds.root).as_posix(), "bytes": p.stat().st_size,
                              "sha256": file_sha256(p)}
    sess_out, received, missing_minutes, expected_total = {}, 0, 0, 0
    for dkey, s in cache.sessions(u.key, CANONICAL_INTERVAL).items():
        d = date.fromisoformat(dkey)
        if not u.frm <= d <= u.to:
            continue
        v = s["validation"]
        bars = s["bars"]
        if u.expected is not None:
            e = u.expected.get(d, v["expected"])
        else:                               # the reference itself: its special sessions define their length
            e = len(bars) if v["calendar"] == SPECIAL_SESSION else v["expected"]
        rec = {"s": s["status"], "n": v["present"], "b": len(bars), "e": e}
        rec["m"] = missing_in_session(rec, e)
        if bars:
            rec["o"], rec["c"] = bars[0][1], bars[-1][4]
        if v["problems"]:
            rec["p"] = v["problems"][:3]
        if (s.get("annotations") or {}).get("closing_window"):
            rec["cw"] = 1
        if u.expected is not None and d not in u.expected and bars:
            rec["off_reference"] = 1        # data on a day the reference index has no session
        sess_out[dkey] = rec
        received += len(bars)
        expected_total += e
        if s["status"] != EMPTY:            # an empty session is counted in missing_sessions
            missing_minutes += rec["m"]
    return {"event": "unit", "key": u.key, "symbol": u.symbol, "month": u.month,
            "from": u.frm.isoformat(), "to": u.to.isoformat(),
            "status": "validation_failed" if problems else "validated", "problems": problems,
            "at": now.isoformat(timespec="seconds"), "basis_date": now.date().isoformat(),
            "requests": requests, "raw": raw, "row_stats": stats,
            "merge": {a: sum(1 for x in rep.actions.values() if x == a) for a in set(rep.actions.values())},
            "received": received, "expected": expected_total, "missing_minutes": missing_minutes,
            "missing_sessions": sorted(d.isoformat() for d in expected_dates if d.isoformat() not in sess_out
                                       or sess_out[d.isoformat()]["s"] == EMPTY),
            "sessions": sess_out, "derived": derived_checks, "files": files}


def failed_record(u: UnitInput, now: datetime, requests: int, error: Exception) -> dict:
    return {"event": "unit", "key": u.key, "symbol": u.symbol, "month": u.month,
            "from": u.frm.isoformat(), "to": u.to.isoformat(), "status": "failed",
            "at": now.isoformat(timespec="seconds"), "requests": requests,
            "code": getattr(error, "code", None), "http_status": getattr(error, "status", None),
            "error": f"{type(error).__name__}: {str(error)[:300]}"}


def expected_from_reference(rec: dict | None) -> dict[date, int]:
    """Reference sessions (Nifty 50 1m unit) -> expected 1m candles per session.
    375 (the regular grid) on a regular session, including one the reference
    shows as invalid only because of extra bars outside 09:15-15:29 (it still
    has >= 90 % of the grid); otherwise (weekend, Muhurat, other short special
    session) the reference's own bar count."""
    out = {}
    for dkey, s in (rec or {}).get("sessions", {}).items():
        if s["s"] in (COMPLETE, INCOMPLETE) or (s["s"] == INVALID and s.get("n", 0) >= REGULAR_MIN_ON_GRID):
            out[date.fromisoformat(dkey)] = 375
        elif s["s"] == INVALID and s.get("b"):
            out[date.fromisoformat(dkey)] = s["b"]
    return out


def missing_in_session(s: dict, expected: int) -> int:
    """Missing 1m candles of one stored session record against `expected`:
    on-grid bars for a regular session, all bars for a special one."""
    if s["s"] == EMPTY:
        return expected
    have = s["b"] if s["s"] == INVALID and expected != 375 else s["n"]
    return max(0, expected - have)


__all__ = ["Dataset", "DatasetError", "UnitInput", "store_unit", "failed_record", "derive", "analyse_rows",
           "closing_window", "months_between", "month_bounds", "expected_from_reference", "PRICE_BASIS",
           "file_sha256"]
