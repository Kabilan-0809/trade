"""Data interface between the backtester and its bar sources (Phase 6).

A source answers, read-only and per session: which sessions exist, the instruments, the session's
1-minute bars (as stored, in stored order: the simulator validates them), and the provider daily close.
Everything a session needs beyond that is derived here from data BEFORE the session (no lookahead):

- history_5m: the previous `history_sessions` sessions' 5-minute bars, derived from their 1-minute bars
  with the dataset's own `derive` (a bucket built from fewer than five minutes is marked incomplete);
- previous close: common.previous_close (provider daily close cross-checked against the previous
  session's last 30 minutes);
- eligibility evidence: average daily traded value over the previous `avg_traded_value_sessions`
  sessions, plus restriction / circuit evidence that is DATED FOR THIS SESSION only (EvidenceStore).
  Evidence for any other date, including today's files, is never applied to a past session.

Sources:
- SyntheticWorld: invented multi-day, multi-instrument 1-minute bars (labelled SYNTHETIC everywhere).
- HistoricalSource: the versioned Upstox dataset, read-only, refused unless a passed readiness report
  for exactly this dataset state is supplied (readiness.py). It never writes to the dataset folder.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from ..clock import IST
from ..marketdata.datasets import Dataset, derive
from ..marketdata.models import Candle
from ..marketdata import session_rules as SR
from ..strategy import common as C

SURVIVORSHIP_WARNING = ("SURVIVORSHIP BIAS: the universe is the CURRENT Nifty 500 constituent list applied to all "
                        "history (no point-in-time membership); stocks that left the index or were delisted are "
                        "absent. Results over this universe are biased and are not evidence of tradable performance.")
ELIGIBILITY_WARNING = ("HISTORICAL ELIGIBILITY UNCERTAINTY: no dated MIS, surveillance, series, suspension or "
                       "short-selling records exist for past sessions. Longs run under the UNVERIFIED HISTORICAL "
                       "TRADABILITY ASSUMPTION; shorts without dated evidence are rejected. Circuit limits are "
                       "unverified unless dated evidence is supplied.")


class DataError(ValueError):
    """A source cannot serve a request (unknown session, refused dataset)."""


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _bar_row(b: Candle) -> list:
    return [b.start.isoformat(), b.open, b.high, b.low, b.close, b.volume, b.interval_minutes, b.complete]


# ------------------------------------------------------------------ dated evidence


class EvidenceStore:
    """Restriction and circuit evidence, each record dated for one session:
    {"key", "session": "YYYY-MM-DD", "control": <series|suspension|mis|surveillance_long|surveillance_short|
    short_selling>, "state", "source"} or {"key", "session", "circuit": {"lower", "upper"}, "source"}.
    A record is used only for its own session (dated=True); nothing is carried to other dates."""

    def __init__(self, records: list[dict] | None = None, source: str = "none"):
        self.records = [dict(r) for r in (records or [])]
        self.source = source
        for r in self.records:
            date.fromisoformat(r["session"])
            if "control" not in r and "circuit" not in r:
                raise DataError("evidence record needs a control or a circuit")

    def for_session(self, key: str, day: date) -> tuple[dict, dict | None]:
        d = day.isoformat()
        restr, circuit = {}, None
        for r in self.records:
            if r["key"] != key or r["session"] != d:
                continue
            if "control" in r:
                restr[r["control"]] = {"state": r["state"], "dated": True, "source": r.get("source", self.source)}
            else:
                circuit = {"lower": r["circuit"]["lower"], "upper": r["circuit"]["upper"],
                           "source": r.get("source", self.source)}
        return restr, circuit

    def fingerprint(self) -> str:
        return _sha(self.records)


# ------------------------------------------------------------------ sources


class SyntheticWorld:
    """Invented 1-minute bars for several instruments over several sessions. NOT market data."""
    kind = "synthetic"

    def __init__(self, fixture_id: str, sessions: list[date], symbols: dict[str, str],
                 bars: dict[str, dict[date, list[Candle]]], daily_close: dict | None = None,
                 evidence: EvidenceStore | None = None, notes: list[str] | None = None):
        if list(sessions) != sorted(set(sessions)):
            raise DataError("sessions must be unique and in order")
        self.fixture_id = fixture_id
        self._sessions = list(sessions)
        self.symbols = dict(symbols)
        self.bars = bars
        self._daily = daily_close or {}
        self.evidence = evidence or EvidenceStore(source="synthetic: none")
        self.notes = list(notes or [])

    def sessions(self) -> list[date]:
        return list(self._sessions)

    def universe(self) -> dict[str, str]:
        return dict(self.symbols)

    def bars_1m(self, day: date, keys) -> dict[str, list[Candle]]:
        return {k: list(self.bars.get(k, {}).get(day, [])) for k in keys}

    def daily_close(self, day: date, key: str) -> float | None:
        v = self._daily.get(key, {}).get(day)
        if v is not None:
            return v
        bars = [b for b in self.bars.get(key, {}).get(day, []) if b.is_sane()]
        return max(bars, key=lambda b: b.start).close if bars else None

    def fingerprint(self) -> str:
        return _sha({"id": self.fixture_id, "sessions": [d.isoformat() for d in self._sessions],
                     "symbols": self.symbols, "daily": {k: {d.isoformat(): v for d, v in m.items()}
                                                         for k, m in self._daily.items()},
                     "bars": {k: {d.isoformat(): [_bar_row(b) for b in bs] for d, bs in sorted(m.items())}
                              for k, m in sorted(self.bars.items())},
                     "evidence": self.evidence.fingerprint()})

    def provenance(self) -> dict:
        return {"kind": "synthetic", "dataset_id": self.fixture_id, "dataset_version": f"synthetic:{self.fingerprint()[:16]}",
                "provider": "SYNTHETIC generator (invented data)", "price_basis": "SYNTHETIC",
                "survivorship": "not applicable (invented instruments)", "notes": self.notes,
                "labels": ["SYNTHETIC: invented data; not market data, not results"]}


class ShardStore:
    """Bounded, read-only reader of one dataset version's 1-minute shards and daily closes.

    - One entry per (instrument, month): the month's sessions packed compactly (status, minute offsets as
      array('H'), open/high/low/close/volume/oi as array('d')); the JSON document is released at once.
    - Each 1-minute file's SHA-256 is checked against the journal before use (a changed file is refused).
    - LRU with explicit limits (`max_bytes`, `max_entries`); `release_before(month)` drops older months.
    - Daily closes are kept per (instrument, month) in a second bounded LRU; a quarantined daily bar is
      never returned.
    Decoded bars are identical to HistoryCache.bars (same decoder, exact float round trip)."""

    def __init__(self, ds: Dataset, files: dict, anomalies: dict, symbols: dict[str, str], *,
                 max_bytes: int = 512 * 2**20, max_entries: int = 1500, max_daily_entries: int = 1500):
        from collections import OrderedDict
        self.ds, self.files, self.anomalies, self.symbols = ds, files, anomalies, symbols
        self.max_bytes, self.max_entries, self.max_daily = max_bytes, max_entries, max_daily_entries
        self._lru: "OrderedDict[tuple[str, str], tuple[dict, int]]" = OrderedDict()
        self._daily: "OrderedDict[tuple[str, str], dict]" = OrderedDict()
        self.bytes = 0
        self.stats = {"shard_loads": 0, "shard_bytes_read": 0, "hits": 0, "evictions": 0, "released": 0,
                      "daily_loads": 0, "peak_bytes": 0, "peak_entries": 0}

    def _load(self, key: str, month: str) -> dict:
        from array import array
        ent = self._lru.get((key, month))
        if ent is not None:
            self._lru.move_to_end((key, month))
            self.stats["hits"] += 1
            return ent[0]
        f = self.files.get((key, month))
        out, size = {}, 0
        if f is not None:
            path = self.ds.root / f[0]
            try:
                raw = path.read_bytes()
            except OSError as e:
                raise DataError(f"{f[0]}: unreadable ({type(e).__name__}); refused") from None
            if hashlib.sha256(raw).hexdigest() != f[1]:
                raise DataError(f"{f[0]}: SHA-256 differs from the journal; refused (fail closed)")
            doc = json.loads(raw)
            if doc.get("instrument_key") != key or doc.get("interval") != "1m":
                raise DataError(f"{f[0]}: instrument or interval mismatch; refused")
            for d, sess in doc["sessions"].items():
                mins, vals = array("H"), array("d")
                for r in sess["bars"]:
                    mins.append(int(r[0][:2]) * 60 + int(r[0][3:5]))
                    vals.extend((r[1], r[2], r[3], r[4], r[5], r[6]))
                out[d] = (sess.get("status"), mins, vals)
                size += 2 * len(mins) + 8 * len(vals) + 200
            self.stats["shard_loads"] += 1
            self.stats["shard_bytes_read"] += len(raw)
            del raw, doc
        self._lru[(key, month)] = (out, size)
        self.bytes += size
        while self._lru and (self.bytes > self.max_bytes or len(self._lru) > self.max_entries) \
                and next(iter(self._lru)) != (key, month):
            _, (_, sz) = self._lru.popitem(last=False)
            self.bytes -= sz
            self.stats["evictions"] += 1
        self.stats["peak_bytes"] = max(self.stats["peak_bytes"], self.bytes)
        self.stats["peak_entries"] = max(self.stats["peak_entries"], len(self._lru))
        return out

    def session(self, key: str, day: date) -> tuple[str | None, list[Candle]]:
        """(stored status, bars) of one session; (None, []) if not stored."""
        from ..marketdata.history import _dec_intraday
        rec = self._load(key, day.strftime("%Y-%m")).get(day.isoformat())
        if rec is None:
            return None, []
        status, mins, vals = rec
        rows = [[f"{m // 60:02d}:{m % 60:02d}", vals[6 * i], vals[6 * i + 1], vals[6 * i + 2], vals[6 * i + 3],
                 vals[6 * i + 4], vals[6 * i + 5]] for i, m in enumerate(mins)]
        return status, _dec_intraday(day, rows, 1)

    def daily_close(self, key: str, day: date) -> float | None:
        from ..marketdata import session_rules as SR
        d = day.isoformat()
        if SR.quarantined(self.anomalies, self.symbols.get(key, ""), "1d", d):
            return None                       # a quarantined daily bar is never used (no unchecked fallback)
        m = d[:7]
        ent = self._daily.get((key, m))
        if ent is None:
            doc = self.ds.cache(None).load(key, None)          # fresh copy, checksums verified, not memoised
            ent = {dd: float(sv["bars"][0][3]) for dd, sv in (doc or {}).get("sessions", {}).items()
                   if dd[:7] == m and sv.get("bars")}
            del doc
            self.stats["daily_loads"] += 1
            self._daily[(key, m)] = ent
            while len(self._daily) > self.max_daily:
                self._daily.popitem(last=False)
        else:
            self._daily.move_to_end((key, m))
        return ent.get(d)

    def release_before(self, month: str) -> None:
        for k in [k for k in self._lru if k[1] < month]:
            _, sz = self._lru.pop(k)
            self.bytes -= sz
            self.stats["released"] += 1
        for k in [k for k in self._daily if k[1] < month]:
            del self._daily[k]

    def entries(self) -> int:
        return len(self._lru)


class HistoricalSource:
    """The versioned 1-minute dataset, read-only and streamed session by session with bounded memory.
    Refused unless `readiness` is a passed report of the current gate version for this exact dataset state
    (manifest, journal, review and anomaly-register fingerprints) whose excluded and not-tradeable session
    lists equal the lists re-derived from the dataset now.

    - bars_1m(day, keys): the HISTORY view: excluded sessions are withheld (empty, recorded in `withheld`);
      not-tradeable sessions (post-event warm-up, price-band session) are served, because their data is valid.
    - trading_bars(day, keys): the TRADING view for the replayed session: excluded and not-tradeable sessions
      are both withheld (recorded in `not_traded`).
    Any session served must have a stored status complete / incomplete and valid OHLC, otherwise the exclusion
    metadata is out of step with the data and the read is refused (DataError)."""
    kind = "historical"

    def __init__(self, ds: Dataset, readiness: dict, anomalies: dict, *, universe: list[str] | None = None,
                 evidence: EvidenceStore | None = None, cache_bytes: int = 512 * 2**20):
        from . import readiness as R
        if not readiness or readiness.get("passed") is not True:
            raise DataError("historical replay refused: the dataset has not passed the readiness gate")
        if readiness.get("gate_version") != R.GATE_VERSION:
            raise DataError(f"historical replay refused: readiness report of gate version {readiness.get('gate_version')}"
                            f", version {R.GATE_VERSION} required; re-run the gate")
        if readiness.get("dataset_version") != ds.version:
            raise DataError("historical replay refused: the readiness report is for another dataset version")
        fp = R.fingerprint(ds, readiness.get("review"), anomalies)
        if readiness.get("fingerprint") != fp:
            raise DataError("historical replay refused: the dataset or anomaly register changed since the readiness "
                            "report (fingerprint mismatch); re-run the gate")
        records, torn = ds.journal()
        if torn:
            raise DataError(f"historical replay refused: {torn} unreadable journal line(s)")
        # the exclusion and tradeability lists are re-derived; any difference from the report refuses the source
        exd = R.derive_exclusions(ds, anomalies, records)
        if exd["defects"]:
            raise DataError(f"historical replay refused: {len(exd['defects'])} unverifiable exclusion(s), e.g. "
                            f"{exd['defects'][0]}")
        if R._sha(exd["records"]) != R._sha(readiness.get("excluded_sessions")) or \
                R._sha(exd["not_tradeable"]) != R._sha(readiness.get("not_tradeable_sessions")) or \
                R._sha(exd["special_closes"]) != R._sha(readiness.get("special_reference_closes")):
            raise DataError("historical replay refused: the excluded / not-tradeable sessions in the readiness report "
                            "do not match the dataset (exclusion metadata altered); re-run the gate")
        if exd["regular_reference"] != readiness["date_coverage"]["reference_sessions"]:
            raise DataError("historical replay refused: the report's sessions differ from the dataset's regular "
                            "reference sessions")
        files = {}
        for (k, m), r in ds.unit_state(records).items():
            f1 = (r.get("files") or {}).get("1m") if r.get("status") == "validated" else None
            if f1:
                files[(k, m)] = (f1["file"], f1["sha256"])
        self.ds, self.readiness, self.anomalies = ds, readiness, anomalies
        man = ds.manifest()
        self.man = man
        allsym = {i["instrument_key"]: i["symbol"] for i in man["instruments"]}
        inst = {k: v for k, v in allsym.items()
                if next(i for i in man["instruments"] if i["instrument_key"] == k).get("kind") != "index"}
        if universe is not None:
            unknown = sorted(set(universe) - set(inst))
            if unknown:
                raise DataError(f"instruments not in the dataset: {unknown[:5]}")
            inst = {k: inst[k] for k in universe}
        self.symbols = inst
        self.excluded = {(e["key"], e["date"]): e["codes"] for e in exd["records"]}
        self.not_tradeable = {(e["key"], e["date"]): e["codes"] for e in exd["not_tradeable"]}
        self.warmup_sessions = int(readiness.get("post_event_warmup_sessions", 0))
        self.withheld: set[tuple[str, str]] = set()
        self.not_traded: set[tuple[str, str]] = set()
        self._sessions = [date.fromisoformat(d) for d in readiness["date_coverage"]["reference_sessions"]]
        # special sessions: reference sessions only (never strategy sessions); their validated official closes
        self._special = [date.fromisoformat(d) for d in exd["special_reference"]]
        self._actual = sorted(self._sessions + self._special)
        self.special_closes = {(e["key"], e["date"]): e["close"] for e in exd["special_closes"]
                               if e["status"] == "validated"}
        self.store = ShardStore(ds, files, anomalies, allsym, max_bytes=cache_bytes)
        self.evidence = evidence or EvidenceStore(source="none: no dated historical restriction or circuit records")
        del records, exd

    def is_excluded(self, key: str, day: date) -> bool:
        return (key, day.isoformat()) in self.excluded

    def is_tradeable(self, key: str, day: date) -> bool:
        d = day.isoformat()
        return (key, d) not in self.excluded and (key, d) not in self.not_tradeable

    def sessions(self) -> list[date]:
        return list(self._sessions)

    def universe(self) -> dict[str, str]:
        return dict(self.symbols)

    def previous_actual_session(self, day: date) -> date | None:
        """The previous actual exchange session (regular or special) before `day`."""
        import bisect
        i = bisect.bisect_left(self._actual, day)
        return self._actual[i - 1] if i else None

    def is_special(self, day: date) -> bool:
        return day in self._special

    def special_close(self, day: date, key: str) -> float | None:
        """The official close of a special session, only if the readiness gate validated it (else None)."""
        return self.special_closes.get((key, day.isoformat()))

    def _served(self, k: str, day: date) -> list[Candle]:
        from ..marketdata.history import COMPLETE, INCOMPLETE
        status, bars = self.store.session(k, day)
        if status is not None and status not in (COMPLETE, INCOMPLETE):
            raise DataError(f"{k} {day}: stored session status {status!r} but not excluded by the readiness report; "
                            "refused (fail closed)")
        if any(not b.is_sane() for b in bars):
            raise DataError(f"{k} {day}: invalid OHLC in a session the readiness report does not exclude; "
                            "refused (fail closed)")
        return bars

    def bars_1m(self, day: date, keys) -> dict[str, list[Candle]]:
        """History view (see class doc)."""
        out = {}
        for k in keys:
            if (k, day.isoformat()) in self.excluded:
                self.withheld.add((k, day.isoformat()))
                out[k] = []
            else:
                out[k] = self._served(k, day)
        return out

    def trading_bars(self, day: date, keys) -> dict[str, list[Candle]]:
        """Trading view for the replayed session (see class doc)."""
        out = {}
        for k in keys:
            if not self.is_tradeable(k, day):
                (self.withheld if self.is_excluded(k, day) else self.not_traded).add((k, day.isoformat()))
                out[k] = []
            else:
                out[k] = self._served(k, day)
        return out

    def daily_close(self, day: date, key: str) -> float | None:
        if (key, day.isoformat()) in self.excluded:
            return None
        return self.store.daily_close(key, day)

    def release_before(self, day: date) -> None:
        self.store.release_before(day.strftime("%Y-%m"))

    def fingerprint(self) -> str:
        return self.readiness["fingerprint"]

    def provenance(self) -> dict:
        m = self.man
        return {"kind": "historical", "dataset_id": m["dataset_version"], "dataset_version": m["dataset_version"],
                "provider": m.get("provider"), "api": m.get("api"), "price_basis": m.get("price_basis"),
                "volume_basis": m.get("volume_basis"), "created_at": m.get("created_at"),
                "readiness_report": {"evaluated_at": self.readiness.get("evaluated_at"),
                                     "fingerprint": self.readiness["fingerprint"]},
                "survivorship": SURVIVORSHIP_WARNING, "labels": [SURVIVORSHIP_WARNING, ELIGIBILITY_WARNING]}


# ------------------------------------------------------------------ per-session inputs


@dataclass
class SessionInputs:
    day: date
    bars_1m: dict
    history_5m: dict
    prev: dict
    eligibility: dict
    notes: dict = field(default_factory=dict)


@dataclass(frozen=True)
class SessionFeatures:
    """Compact per-(instrument, session) state kept for rolling lookbacks: the session's cleaned 5-minute bars
    (partial buckets marked incomplete), its traded value, and the cleaned 1-minute bars from the previous-close
    cross-check time (all the previous-close rule reads)."""
    five: tuple
    traded_value: float | None
    close_tail: tuple


class InputBuilder:
    """Builds SessionInputs from a source using only data before the session (plus the session's own
    1-minute bars, which the simulator releases minute by minute).

    Bounded memory: only `SessionFeatures` of the sessions inside the rolling window (max(history_sessions,
    avg_traded_value_sessions)) are kept; older ones are released after every build, and a source that
    streams (HistoricalSource) is told to release shard data before the window. Features are a pure function
    of the source, so results do not depend on where a run starts or resumes."""

    def __init__(self, source, common: dict, history_sessions: int):
        self.src, self.common, self.h = source, common, history_sessions
        self.adtv_n = common["eligibility"]["avg_traded_value_sessions"]
        self.window = max(self.h, self.adtv_n)
        pc = common.get("previous_close") if common.get("version", 1) >= 2 else None
        self._pc = pc
        self._frm = time.fromisoformat(pc["cross_check_from"]) if pc else None
        an = getattr(source, "anomalies", None)
        if pc and an is not None:
            # the readiness gate decided tradeability with the register's cross-check; the strategy must get the
            # previous close from the same rule with the same parameters, or the replay is refused
            cc = an.get("gap_rule", {}).get("official_close_cross_check", {})
            if cc.get("from", "15:00") != pc["cross_check_from"] or                     float(cc.get("tolerance_pct", 0.1)) != float(pc["tolerance_pct"]):
                raise DataError("previous-close cross-check of the anomaly register "
                                f"({cc.get('from')}, {cc.get('tolerance_pct')} %) differs from the strategy's "
                                f"({pc['cross_check_from']}, {pc['tolerance_pct']} %): refused")
        self._feat: dict[tuple[str, date], SessionFeatures] = {}
        self.peak_features = 0

    def _valid(self, key: str, day: date) -> list[Candle]:
        """A prior session's usable 1-minute bars: sane, complete, 1-minute, one per start, in order.
        (The trading session itself is validated by the simulator, never here.)"""
        seen, out = set(), []
        raw = self.src.bars_1m(day, [key])[key]
        if raw and getattr(self.src, "is_excluded", None) and self.src.is_excluded(key, day):
            raise DataError(f"{key} {day}: bars of an excluded session reached the input builder; refused")
        for b in sorted(raw, key=lambda x: x.start):
            if b.start in seen or not b.is_sane() or not b.complete or b.interval_minutes != 1 \
                    or b.start.date() != day:
                continue
            seen.add(b.start)
            out.append(b)
        return out

    def features(self, key: str, day: date) -> SessionFeatures:
        k = (key, day)
        f = self._feat.get(k)
        if f is None:
            clean = self._valid(key, day)
            bars, rec = derive(clean, 5)
            partial = rec["partial_buckets"]
            five = tuple(Candle(b.start, b.open, b.high, b.low, b.close, b.volume, b.oi, 5, False)
                         if b.start.strftime("%H:%M") in partial else b for b in bars)
            tail = tuple(b for b in clean if b.start.time() >= self._frm) if self._frm else ()
            f = self._feat[k] = SessionFeatures(five, sum(b.close * b.volume for b in clean) if clean else None, tail)
            self.peak_features = max(self.peak_features, len(self._feat))
        return f

    def build(self, day: date, keys: list[str]) -> SessionInputs:
        sessions = self.src.sessions()
        if day not in sessions:
            raise DataError(f"{day} is not a session of this source")
        i = sessions.index(day)
        prior = sessions[max(0, i - self.window):i]
        hist = prior[-self.h:] if self.h else []
        prev_day = prior[-1] if prior else None
        trading = getattr(self.src, "trading_bars", None)
        today = trading(day, keys) if trading else self.src.bars_1m(day, keys)
        h5, prev, el, notes = {}, {}, {}, {}
        actual = getattr(self.src, "previous_actual_session", None)
        prev_actual = actual(day) if actual else prev_day
        for k in keys:
            h5[k] = [b for d in hist for b in self.features(k, d).five]
            if prev_actual is not None and prev_actual != prev_day:
                # the previous actual session is a special session: its validated official close is the previous
                # close; it is never a strategy session (no bars, indicators or windows come from it)
                c = self.src.special_close(prev_actual, k)
                prev[k] = {"status": "ok", "value": c, "day": prev_actual,
                           "detail": "special-session official close, validated by the readiness gate against the "
                                     "session's own last 30 minutes"} if c is not None else \
                    {"status": "missing", "value": None, "day": prev_actual,
                     "detail": "previous actual session is a special session without a validated official close "
                               "(fail closed)"}
            elif self._pc is not None:
                # one rule for the gate and the strategy (session_rules.previous_close_reference): validated daily
                # close; else, when the daily close is missing or quarantined, the validated final 1-minute close;
                # a daily close that disagrees with the 1-minute bars is quarantined (nothing substituted)
                dc = self.src.daily_close(prev_day, k) if prev_day else None
                tail = [(b.start.strftime("%H:%M"), b.high, b.low, b.close)
                        for b in self.features(k, prev_day).close_tail] if prev_day else []
                prev[k] = {"day": prev_day} | SR.previous_close_reference(
                    dc, tail, float(self._pc["tolerance_pct"]), self._pc["cross_check_from"])
            else:
                dc = self.src.daily_close(prev_day, k) if prev_day else None
                prev[k] = C.previous_close(dc, list(self.features(k, prev_day).close_tail) if prev_day else None,
                                           prev_day, self.common)
            tv = [self.features(k, d).traded_value for d in prior[-self.adtv_n:]]
            tv = [x for x in tv if x is not None]
            adtv = (sum(tv) / len(tv)) if len(tv) == self.adtv_n else None
            if adtv is None:
                notes[k] = f"average daily traded value needs {self.adtv_n} prior sessions with data, {len(tv)} available"
            restr, circuit = self.src.evidence.for_session(k, day)
            el[k] = C.Eligibility(avg_daily_traded_value=adtv, restrictions=restr, circuit=circuit)
        # release everything outside the rolling window (bounded by keys x window)
        keep = set(prior)
        for kk in [kk for kk in self._feat if kk[1] not in keep]:
            del self._feat[kk]
        # every prior session's features are now cached, so shard data before the previous session's month is
        # no longer needed (a later build only reads the sessions after this one)
        release = getattr(self.src, "release_before", None)
        if release and prior:
            release(prior[-1])
        return SessionInputs(day=day, bars_1m=today, history_5m=h5, prev=prev, eligibility=el, notes=notes)


# ------------------------------------------------------------------ synthetic generator


def _t(day: date, hh: int, mm: int) -> datetime:
    return datetime.combine(day, time(hh, mm), IST)


def pattern_closes(pattern: str, base: float) -> list[float]:
    """75 five-minute closes for one session, relative to `base` (the previous close)."""
    if pattern == "flat":
        return [base * (1 + (0.002 if i % 2 else -0.002)) for i in range(75)]
    if pattern in ("rise", "fall"):
        sgn = 1 if pattern == "rise" else -1
        path = [base * (1 + sgn * 0.0035 * (i + 1)) for i in range(24)]
    elif pattern in ("rev_long", "rev_short"):
        sgn = -1 if pattern == "rev_long" else 1
        # stretch away from VWAP, consolidate (EMA catches up), a 3-bar flush, a confirming reversal bar,
        # then a move back toward VWAP
        path = ([base * (1 + sgn * 0.005 * (i + 1)) for i in range(20)] + [base * (1 + sgn * 0.10)] * 10
                + [base * (1 + sgn * (0.103 + 0.003 * i)) for i in range(3)]
                + [base * (1 + sgn * (0.100 - 0.006 * i)) for i in range(8)])
    else:
        raise DataError(f"unknown pattern {pattern!r}")
    return path + [path[-1]] * (75 - len(path))


def session_1m(day: date, pattern: str, base: float, vol_5m: int) -> list[Candle]:
    """One session of 1-minute bars whose derived 5-minute bars follow pattern_closes."""
    closes = pattern_closes(pattern, base)
    out, prev = [], base
    for i, c in enumerate(closes):
        s = _t(day, 9, 15) + timedelta(minutes=5 * i)
        if pattern == "flat":
            o = base * (1 - (0.002 if i % 2 else -0.002))
            hi, lo = max(o, c) + base * 0.001, min(o, c) - base * 0.001
        else:
            o = prev
            hi, lo = max(o, c) + base * 0.001, min(o, c) - base * 0.001
        v = vol_5m // 5
        out.append(Candle(s, round(o, 4), round(hi, 4), round(lo, 4), round(c, 4), v, 0.0, 1, True))
        for k in range(1, 5):
            out.append(Candle(s + timedelta(minutes=k), round(c, 4), round(c, 4), round(c, 4), round(c, 4), v, 0.0, 1,
                              True))
        prev = c
    return out


def weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def build_world(fixture_id: str, *, start: date, warmup: int, plan: dict[str, list[str]], base: float = 100.0,
                vol_5m: int = 500_000, active_vol_factor: int = 2, evidence: EvidenceStore | None = None,
                notes: list[str] | None = None) -> SyntheticWorld:
    """`warmup` flat sessions (history for indicators, ADTV and previous close), then one session per
    entry of plan[key] with that pattern. Each session starts at the previous session's close.
    Keys must start with 'SYN' (synthetic instruments only)."""
    n_trade = {len(v) for v in plan.values()}
    if len(n_trade) != 1:
        raise DataError("every instrument needs the same number of planned sessions")
    days = weekdays(start, warmup + n_trade.pop())
    bars, symbols = {}, {}
    for key, pats in sorted(plan.items()):
        if not key.startswith("SYN"):
            raise DataError(f"{key}: synthetic keys must start with SYN")
        symbols[key] = key.split("|")[-1]
        price, per = base, {}
        for d, pat in zip(days, ["flat"] * warmup + list(pats)):
            v = vol_5m if pat == "flat" else vol_5m * active_vol_factor
            per[d] = session_1m(d, pat, price, v)
            price = per[d][-1].close
        bars[key] = per
    return SyntheticWorld(fixture_id, days, symbols, bars, evidence=evidence,
                          notes=(notes or []) + [f"{warmup} warm-up sessions, then {days[warmup:]}"])


# ------------------------------------------------------------------ preset synthetic worlds (CLI, demo, UI)

_PRESET_PATTERNS = {   # active sessions spaced so that at most 4 of any 10 sessions are active (RVOL stays meaningful)
    "SYN|AAA": ["rise", "flat", "flat", "rev_long", "flat", "flat", "fall", "flat", "flat", "rise", "flat", "flat"],
    "SYN|BBB": ["flat", "fall", "flat", "flat", "rise", "flat", "flat", "rev_long", "flat", "flat", "fall", "flat"],
    "SYN|CCC": ["flat", "flat", "rev_long", "flat", "flat", "rise", "flat", "flat", "rev_short", "flat", "flat", "rise"],
}
PRESETS = ("demo", "demo_short_evidence")


def preset_world(name: str) -> SyntheticWorld:
    """Fixed SYNTHETIC worlds: 20 warm-up sessions from 2026-01-05, then 12 patterned sessions on three
    invented instruments. 'demo_short_evidence' adds dated restriction (incl. short-selling) and circuit evidence for SYN|BBB on
    every patterned session (so its shorts may be eligible), and nothing for the others."""
    if name not in PRESETS:
        raise DataError(f"unknown synthetic preset {name!r}; one of {PRESETS}")
    start, warmup = date(2026, 1, 5), 20
    ev = None
    if name == "demo_short_evidence":
        days = weekdays(start, warmup + 12)[warmup:]
        recs = []
        for d in days:
            s = d.isoformat()
            recs += [{"key": "SYN|BBB", "session": s, "control": c, "state": "VERIFIED",
                      "source": "synthetic fixture"}
                     for c in ("series", "suspension", "mis", "surveillance_long", "surveillance_short",
                               "short_selling")]
            recs.append({"key": "SYN|BBB", "session": s, "circuit": {"lower": 1.0, "upper": 10_000.0},
                         "source": "synthetic fixture"})
        ev = EvidenceStore(recs, source="synthetic fixture (dated, per session)")
    return build_world(f"preset-{name}", start=start, warmup=warmup, plan=_PRESET_PATTERNS, evidence=ev,
                       active_vol_factor=3, notes=[f"preset {name}"])


def preset_first_session(name: str) -> date:
    return preset_world(name).sessions()[20]
