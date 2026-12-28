"""Claude's memory: one local SQLite file (runtime/desk/memory.db), written only through these functions.

evidence   exactly what a read command showed, with its data time and hash
decisions  the full decision document, stored BEFORE it is sent to the engine
results    what Python answered (accepted, refused and why)
trades     each closed paper trade as computed by the engine; keyed by the decision that opened it
reviews    one post-trade review per trade
notes      observations, lessons, proposals and activity
Every table is append-only (triggers refuse UPDATE and DELETE), so a reason cannot be rewritten after the outcome.
The hash-chained session journal stays the source of truth for orders, fills and P&L.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

TABLES = {
    "evidence": "id TEXT PRIMARY KEY, at TEXT, kind TEXT, symbol TEXT, snapshot_id TEXT, data_as_of TEXT, sha TEXT, "
                "doc TEXT",
    "decisions": "id TEXT PRIMARY KEY, at TEXT, book TEXT, symbol TEXT, action TEXT, setup TEXT, doc TEXT",
    "results": "id INTEGER PRIMARY KEY, decision_id TEXT REFERENCES decisions(id), at TEXT, status TEXT, doc TEXT",
    "trades": "id TEXT PRIMARY KEY, closed_at TEXT, book TEXT, symbol TEXT, setup TEXT, label TEXT, net_pnl REAL, "
              "r_multiple REAL, doc TEXT",
    "reviews": "trade_id TEXT PRIMARY KEY REFERENCES trades(id), at TEXT, book TEXT, cause TEXT, doc TEXT",
    "notes": "id INTEGER PRIMARY KEY, at TEXT, kind TEXT, book TEXT, symbol TEXT, text TEXT, refs TEXT",
}
NOTE_KINDS = ("observation", "lesson", "proposal", "activity")
CAUSES = ("good_trade", "bad_reasoning", "bad_timing", "bad_execution", "normal_uncertainty")
REVIEW_FIELDS = ("thesis_correct", "entry_timing", "stop_placement", "expected_behaviour_occurred", "exit_justified",
                 "execution_effect", "repeat", "avoid")
SMALL_SAMPLE = 20


class MemoryError_(ValueError):
    pass


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def _dump(x) -> str:
    return json.dumps(x, sort_keys=True, ensure_ascii=False, default=str)


class Memory:
    def __init__(self, path: Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=5.0, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        for t, cols in TABLES.items():
            self.db.execute(f"CREATE TABLE IF NOT EXISTS {t} ({cols})")
            for op in ("UPDATE", "DELETE"):
                self.db.execute(f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op} BEFORE {op} ON {t} "
                                f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END")

    def close(self) -> None:
        self.db.close()

    def _rows(self, sql: str, args=()) -> list[dict]:
        out = []
        for r in self.db.execute(sql, args):
            d = dict(r)
            if "doc" in d:
                d["doc"] = json.loads(d["doc"])
            out.append(d)
        return out

    # ------------------------------------------------------------------ evidence and decisions

    def add_evidence(self, kind: str, doc: dict, *, now: datetime, symbol: str | None = None,
                     snapshot_id: str | None = None, data_as_of: str | None = None) -> str:
        body = _dump(doc)
        sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
        eid = f"E{now:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}"
        self.db.execute("INSERT INTO evidence VALUES (?,?,?,?,?,?,?,?)",
                        (eid, _iso(now), kind, symbol, snapshot_id, data_as_of, sha, body))
        return eid

    def evidence_problems(self, ids: list[str], *, symbol: str | None, now: datetime, max_age_minutes: float,
                          need_stock: bool) -> list[str]:
        out, fresh_stock = [], False
        for i in ids:
            r = self.db.execute("SELECT at, kind, symbol FROM evidence WHERE id=?", (i,)).fetchone()
            if r is None:
                out.append(f"evidence {i} does not exist")
                continue
            age = (now - datetime.fromisoformat(r["at"])).total_seconds() / 60.0
            if r["kind"] == "stock" and r["symbol"] == symbol and 0 <= age <= max_age_minutes:
                fresh_stock = True
        if need_stock and not fresh_stock:
            out.append(f"no `desk stock {symbol}` evidence from the last {max_age_minutes:g} minutes")
        return out

    def add_decision(self, doc: dict, *, now: datetime) -> str:
        did = f"D{now:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}"
        self.db.execute("INSERT INTO decisions VALUES (?,?,?,?,?,?,?)", (
            did, _iso(now), doc["book"], doc.get("symbol"), doc["action"], doc.get("setup"), _dump(doc)))
        return did

    def add_result(self, decision_id: str, status: str, doc: dict, *, now: datetime) -> None:
        self.db.execute("INSERT INTO results (decision_id, at, status, doc) VALUES (?,?,?,?)",
                        (decision_id, _iso(now), status, _dump(doc)))

    def decisions(self, *, symbol: str | None = None, day: str | None = None, limit: int = 20) -> list[dict]:
        rows = self._rows("SELECT * FROM decisions WHERE (? IS NULL OR symbol=?) AND (? IS NULL OR at LIKE ?||'%') "
                          "ORDER BY at DESC, rowid DESC LIMIT ?", (symbol, symbol, day, day, limit))
        for r in rows:
            r["results"] = self._rows("SELECT at, status, doc FROM results WHERE decision_id=? ORDER BY id", (r["id"],))
        return rows

    # ------------------------------------------------------------------ trades and learning

    def add_trade(self, t: dict) -> bool:
        """Idempotent: a trade already stored is left as it is."""
        d = self.db.execute("SELECT setup FROM decisions WHERE id=?", (t["id"],)).fetchone()
        cur = self.db.execute("INSERT OR IGNORE INTO trades VALUES (?,?,?,?,?,?,?,?,?)", (
            t["id"], t["closed_at"], t["book"], t["symbol"], d["setup"] if d else None, t["label"], t["net_pnl"],
            t["r_multiple"], _dump(t)))
        return cur.rowcount == 1

    def trades(self, *, book: str | None = None, symbol: str | None = None, unreviewed: bool = False,
               limit: int = 50) -> list[dict]:
        return self._rows("SELECT * FROM trades WHERE (? IS NULL OR book=?) AND (? IS NULL OR symbol=?) AND "
                          "(?=0 OR id NOT IN (SELECT trade_id FROM reviews)) ORDER BY closed_at DESC LIMIT ?",
                          (book, book, symbol, symbol, int(unreviewed), limit))

    def add_review(self, trade_id: str, doc: dict, *, now: datetime) -> None:
        t = self.db.execute("SELECT book FROM trades WHERE id=?", (trade_id,)).fetchone()
        if t is None:
            raise MemoryError_(f"no closed trade {trade_id}")
        miss = [f for f in REVIEW_FIELDS if not isinstance(doc.get(f), str) or not doc[f].strip()]
        if miss or doc.get("cause") not in CAUSES:
            raise MemoryError_(f"a review needs text for {', '.join(REVIEW_FIELDS)} and cause in {', '.join(CAUSES)}" +
                               (f"; missing: {', '.join(miss)}" if miss else ""))
        try:
            self.db.execute("INSERT INTO reviews VALUES (?,?,?,?,?)", (trade_id, _iso(now), t["book"], doc["cause"],
                                                                      _dump(doc)))
        except sqlite3.IntegrityError:
            raise MemoryError_(f"trade {trade_id} already has its review") from None

    def add_note(self, kind: str, text: str, *, now: datetime, book: str | None = None, symbol: str | None = None,
                 refs: list[str] | None = None) -> int:
        if kind not in NOTE_KINDS or not text.strip():
            raise MemoryError_(f"a note needs text and a kind in {', '.join(NOTE_KINDS)}")
        if kind in ("lesson", "proposal"):
            if not book:
                raise MemoryError_(f"a {kind} belongs to one book")
            known = {r["trade_id"] for r in self.db.execute("SELECT trade_id FROM reviews")}
            if not refs or not set(refs) <= known:
                raise MemoryError_(f"a {kind} must reference reviewed trades")
        return self.db.execute("INSERT INTO notes (at, kind, book, symbol, text, refs) VALUES (?,?,?,?,?,?)", (
            _iso(now), kind, book, symbol, text, _dump(refs or []))).lastrowid

    def notes(self, *, kind: str | None = None, symbol: str | None = None, limit: int = 20) -> list[dict]:
        out = self._rows("SELECT * FROM notes WHERE (? IS NULL OR kind=?) AND (? IS NULL OR symbol=?) ORDER BY id DESC "
                         "LIMIT ?", (kind, kind, symbol, symbol, limit))
        for r in out:
            r["refs"] = json.loads(r["refs"])
        return out

    def performance(self, book: str) -> dict:
        """Per setup and overall, from closed trades; synthetic runs are never mixed in."""
        rows = self.trades(book=book, limit=100000)
        rows = [r for r in rows if r["label"] == "PAPER (simulated)"]
        groups = {"all": rows}
        for r in rows:
            groups.setdefault(r["setup"] or "unknown", []).append(r)

        def one(x):
            rm = [r["r_multiple"] for r in x if r["r_multiple"] is not None]
            return {"trades": len(x), "wins": sum(r["net_pnl"] > 0 for r in x),
                    "net_pnl": round(sum(r["net_pnl"] for r in x), 2),
                    "mean_r": round(sum(rm) / len(rm), 3) if rm else None,
                    "sample": "too small for a conclusion" if len(x) < SMALL_SAMPLE else "adequate for a first look"}
        causes = {r["cause"]: r["n"] for r in self.db.execute(
            "SELECT cause, COUNT(*) n FROM reviews WHERE book=? GROUP BY cause", (book,))}
        return {"book": book, "by_setup": {k: one(v) for k, v in sorted(groups.items())}, "review_causes": causes,
                "costs": "net of the configured intraday charges and modelled spread and slippage (rates unverified)"}
