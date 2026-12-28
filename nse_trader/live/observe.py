"""Live feed observation (P3, 2026-12-22; Mode B observation only: no orders, no paper fills, no strategy).

Decoded feed messages (brokers/upstox/feed.decode) go into the existing MarketState (latest prices and depth) and
CandleBuilder (provider I1 minutes, S1 20 s finalisation deadline, tick validation). Candles are built only while the
connection is UP (healthy); minutes decided while it is DOWN are UNAVAILABLE, exactly as in a paper session.

Durable output under runtime/live/feed/ (readers: `feed status`, the dashboard):
- status.json: the feed state, counters and one row per instrument (written atomically, about once a second);
- health-YYYY-MM-DD.jsonl: one line per minute (frames, trade ticks, segment status, counters, and two separate
  measures: no message received for 60 s (feed staleness, receipt time) vs no trade for 60 s (inactivity));
- candles-YYYY-MM-DD.jsonl: every decided minute (final with provenance, or unavailable / late / conflict); minutes
  that ended before the observer started are only counted (`unavailable_before_start`).
Every number shown is computed here (change % from the feed's previous close), never in the UI.
"""
from __future__ import annotations

import json
import os
import time
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from . import candles as CB
from . import market_state as MS

FORMAT = 1
STALE_SECONDS = 10.0          # status.json older than this: the observer is not running (reader-side rule)


def _iso(t: datetime | None) -> str | None:
    return None if t is None else t.isoformat(timespec="milliseconds")


def _cjs(c) -> dict:
    return {"minute": _iso(c.start), "open": c.open, "high": c.high, "low": c.low, "close": c.close,
            "volume": c.volume}


class Observer:
    def __init__(self, *, instruments: dict[str, dict], day: date, deadline_seconds: float, out_dir: Path,
                 universe: dict | None = None, own_candles: bool = True):
        """own_candles False: the desk engine builds the candles once and hands its records to _candles."""
        self.instruments = instruments                  # key -> {"symbol", "kind"}
        self.day, self.out_dir, self.universe = day, out_dir, universe or {}
        self.ms = MS.MarketState(instruments)
        self.cb = CB.CandleBuilder(day=day, keys=instruments, deadline_seconds=deadline_seconds) if own_candles \
            else None
        self.status, self.reason, self.since = "STARTING", None, None
        self.started_at: datetime | None = None
        self.frames, self.decode_errors, self.last_frame = 0, 0, None
        self.market_info, self.market_info_at = None, None
        self.last_candle: dict[str, dict] = {}
        self.counts: Counter = Counter()
        self.reconnects = 0
        self.history: list[dict] = []                   # recent state changes
        self._written = 0.0
        self._minute: datetime | None = None              # health log: the minute being counted
        self.window: Counter = Counter()
        self.last_recv: dict[str, datetime] = {}         # key -> last message receipt (feed staleness)
        self.last_trade: dict[str, datetime] = {}        # key -> latest exchange trade time (inactivity)
        self.ever_up = False
        self.outcome: str | None = None                  # None while running; completed | interrupted | failed

    # ------------------------------------------------------------------ inputs

    def on_state(self, status: str, reason: str | None, now: datetime) -> None:
        if self.started_at is None:
            self.started_at = now
        if status == "CONNECTING" and self.status in ("DOWN", "UP"):
            self.reconnects += 1
        if status != self.status or reason != self.reason:
            self.history = (self.history + [{"at": _iso(now), "status": status, "reason": reason}])[-20:]
        self.status, self.reason, self.since = status, reason, now
        self.ever_up = self.ever_up or status == "UP"
        self.advance(now)
        self.write(now, force=True)

    def finish(self, outcome: str, reason: str | None, now: datetime) -> None:
        """How the run ended (read by tools/feed_validation.py, which refuses a failed or unfinished run)."""
        self.outcome = outcome
        self.on_state("STOPPED", reason, now)

    def on_decoded(self, d: dict, now: datetime) -> None:
        self.frames += 1
        self.last_frame = now
        self.window["frames"] += 1
        self.window["trade_ticks"] += sum(1 for t in d["ticks"] if t.ltp is not None)
        self.window["keys_in_frames"] += len({t.key for t in d["ticks"]})
        if d.get("market_info") is not None:
            self.market_info, self.market_info_at = d["market_info"], now
        healthy = self.status == "UP"
        for t in d["ticks"]:
            if t.key in self.instruments:
                self.last_recv[t.key] = t.t_recv
                if t.ltt is not None and (t.key not in self.last_trade or t.ltt > self.last_trade[t.key]):
                    self.last_trade[t.key] = t.ltt
            if self.cb is not None:
                self._candles(self.cb.on_tick(t, healthy=healthy), now)
            if t.ltp is not None or t.depth or t.cp is not None:
                self.ms.update(t)

    def on_decode_error(self, now: datetime) -> None:
        self.decode_errors += 1

    def advance(self, now: datetime) -> None:
        if self.cb is not None:
            self._candles(self.cb.advance(now, healthy=self.status == "UP"), now)
        m = now.replace(second=0, microsecond=0)
        if self._minute is None:
            self._minute = m
        elif m > self._minute:
            self._health(self._minute, now)
            self._minute, self.window = m, Counter()

    def _health(self, minute: datetime, now: datetime) -> None:
        """One line per wall-clock minute in health-YYYY-MM-DD.jsonl (the session validation record)."""
        # Two separate measures: feed staleness (no MESSAGE received for 60 s, receipt time) and inactivity (no
        # TRADE for 60 s, exchange trade time). An illiquid stock can be inactive while its feed is current.
        recv = [(now - self.last_recv[k]).total_seconds() for k in self.instruments if k in self.last_recv]
        trade = [(now - self.last_trade[k]).total_seconds() for k in self.instruments if k in self.last_trade]
        row = {"minute": _iso(minute), "written_at": _iso(now), "status": self.status, **dict(self.window),
               "subscribed": len(self.instruments),
               "never_received": len(self.instruments) - len(self.last_recv),
               "no_message_60s": sum(1 for a in recv if a > 60),
               "no_trade_60s": sum(1 for a in trade if a > 60),
               "no_trade_today": sum(1 for k in self.instruments
                                     if k not in self.last_trade or self.last_trade[k].date() != self.day),
               "nse_eq": (self.market_info or {}).get("segment_status", {}).get("NSE_EQ"),
               "reconnects": self.reconnects, "decode_errors": self.decode_errors, "candles": dict(self.counts)}
        self.out_dir.mkdir(parents=True, exist_ok=True)
        with open(self.out_dir / f"health-{self.day.isoformat()}.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")

    def _candles(self, recs: list[dict], now: datetime) -> None:
        lines = []
        for r in recs:
            kind = r["kind"]
            if kind == CB.IGNORED:
                continue
            if kind == CB.UNAVAILABLE and self.started_at is not None and r["minute"] + CB.ONE <= self.started_at:
                self.counts["unavailable_before_start"] += 1    # never observed: counted, not written
                continue
            self.counts[kind] += 1
            row = {"key": r["key"], "kind": kind, "minute": _iso(r["minute"]), "decided_at": _iso(now)}
            if kind == CB.FINAL:
                c = r["candle"]
                row.update(_cjs(c), validation=(r["provenance"] or {}).get("validation_status"),
                           source=(r["provenance"] or {}).get("source"))
                self.last_candle[r["key"]] = row
            else:
                row["detail"] = r["detail"]
            lines.append(json.dumps(row, sort_keys=True))
        if lines:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            with open(self.out_dir / f"candles-{self.day.isoformat()}.jsonl", "a", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")

    # ------------------------------------------------------------------ output

    def rows(self, now: datetime) -> list[dict]:
        out = []
        for key in sorted(self.instruments, key=lambda k: (self.instruments[k]["kind"] != "index",
                                                            self.instruments[k]["symbol"])):
            v = self.ms.view(key, now)
            ltp, cp = v.get("ltp"), v.get("cp")
            out.append({"key": key, "symbol": self.instruments[key]["symbol"], "kind": self.instruments[key]["kind"],
                        "available": v["available"], "ltp": ltp, "cp": cp,
                        "change_pct": round((ltp - cp) / cp * 100.0, 2) if ltp and cp else None,
                        "bid": v.get("bid"), "ask": v.get("ask"), "vtt": v.get("vtt"), "ltt": v.get("ltt"),
                        "recv_age_seconds": round((now - self.last_recv[key]).total_seconds(), 1)
                        if key in self.last_recv else None,
                        "trade_age_seconds": round((now - self.last_trade[key]).total_seconds(), 1)
                        if key in self.last_trade else None,
                        "last_candle": self.last_candle.get(key)})
        return out

    def snapshot(self, now: datetime) -> dict:
        rows = self.rows(now)
        return {"format": FORMAT, "kind": "live_feed_status", "label": "LIVE", "mode": "observation",
                "provider": "upstox_v3_websocket", "subscription_mode": "full", "day": self.day.isoformat(),
                "updated_at": _iso(now), "pid": os.getpid(), "status": self.status, "reason": self.reason,
                "outcome": self.outcome, "ever_up": self.ever_up,
                "status_since": _iso(self.since), "started_at": _iso(self.started_at),
                "reconnects": self.reconnects, "history": self.history,
                "subscribed": len(self.instruments), "with_data": sum(1 for r in rows if r["available"]),
                "frames": self.frames, "decode_errors": self.decode_errors, "last_frame_at": _iso(self.last_frame),
                "market_info": self.market_info, "market_info_at": _iso(self.market_info_at),
                "candles": dict(self.counts), "universe": self.universe,
                "unknown_keys": dict(self.ms.unknown), "rows": rows}

    def write(self, now: datetime, *, force: bool = False) -> bool:
        if not force and time.monotonic() - self._written < 1.0:
            return False
        self.out_dir.mkdir(parents=True, exist_ok=True)
        path, tmp = self.out_dir / "status.json", self.out_dir / "status.json.tmp"
        tmp.write_text(json.dumps(self.snapshot(now), sort_keys=True), encoding="utf-8")
        for _ in range(5):                              # Windows: a reader may hold the file for a moment
            try:
                os.replace(tmp, path)
                self._written = time.monotonic()
                return True
            except PermissionError:
                time.sleep(0.05)
        return False


def read_status(out_dir: Path, now: datetime) -> dict:
    """Reader side (`feed status`): the last snapshot and whether the observer is running (fresh) and UP."""
    path = out_dir / "status.json"
    if not path.exists():
        return {"running": False, "fresh": False, "reason": "no feed has run (runtime/live/feed/status.json absent)"}
    try:
        snap = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        return {"running": False, "fresh": False, "reason": f"status.json unreadable: {type(e).__name__}"}
    age = (now - datetime.fromisoformat(snap["updated_at"])).total_seconds()
    fresh = age <= STALE_SECONDS and snap["status"] not in ("STOPPED",)
    return {"running": fresh, "fresh": fresh, "age_seconds": round(age, 1), "up": fresh and snap["status"] == "UP",
            **snap}
