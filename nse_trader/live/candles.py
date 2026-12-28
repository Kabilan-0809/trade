"""Live 1-minute candle construction and validation (P2; docs/PAPER_TRADING_DESIGN.md 5.2, D2, D3, S1).

Pure: no I/O, no clock reads, no REST. Every time comes from the caller (`now`, offset-corrected IST).

Per instrument and grid minute m (bar [m, m+1), 09:15 .. 15:29):
- The candle is the provider's own 1-minute candle (`FeedTick.i1`, Upstox `marketOHLC` I1); the last one
  received for m is kept.
- It is FINAL when a later minute's I1 (start > m) has been seen and m has an I1, before the deadline
  m + 1 min + S1 seconds. At finalisation it is validated: sane OHLC and grid (Candle.is_sane), every tick
  of m (by trade time) inside [low, high], tick volume not above the candle volume. Status VALIDATED (ticks
  consistent), UNCHECKED_NO_TICKS (no ticks seen in m) or INVALID (then the minute is unavailable).
- Not final by the deadline: if NO provider candle was received for m, it is reconstructed from ticks only
  when tick completeness is verified (cumulative
  volume `vtt` continuous from the previous minute and its increase over m equal to the sum of the ticks'
  quantities, at least one tick, and the caller reports no active safety limit). Otherwise UNAVAILABLE for
  live decisions, permanently for the session. No bar is invented, nothing is forward-filled.
- An I1 for m arriving after m was decided: if m is unavailable it is recorded LATE (reconciliation only);
  if m is final and the candle differs it is a CONFLICT and the instrument takes no new entries for the
  rest of the session; an identical repeat is ignored.
- Snapshot messages (first message after a (re)connect) never form or finalise a bar.
Outcomes are returned as records {"kind", "key", "minute", "candle", "provenance", "detail"}; the caller
journals them and passes FINAL candles (complete=True) to Simulator.ingest.
"""
from __future__ import annotations

import dataclasses
from datetime import date, datetime, time, timedelta

from ..clock import IST
from ..marketdata.models import Candle, FeedTick

ONE = timedelta(minutes=1)
FINAL, UNAVAILABLE, LATE, CONFLICT, IGNORED = "final", "unavailable", "late", "conflict", "ignored"
VALIDATED, UNCHECKED, INVALID, RECONSTRUCTED = ("VALIDATED", "UNCHECKED_NO_TICKS", "INVALID",
                                                "RECONSTRUCTED_COMPLETE_TICKS")
PRICE_EPS = 1e-9


class CandleError(ValueError):
    pass


def grid(day: date, first: str = "09:15", last: str = "15:29") -> list[datetime]:
    t = datetime.combine(day, time(int(first[:2]), int(first[3:])), IST)
    end = datetime.combine(day, time(int(last[:2]), int(last[3:])), IST)
    out = []
    while t <= end:
        out.append(t)
        t += ONE
    return out


def _minute_of(t: datetime) -> datetime:
    return t.replace(second=0, microsecond=0)


@dataclasses.dataclass
class _Key:
    i1: dict = dataclasses.field(default_factory=dict)          # minute -> (Candle, t_recv)
    ticks: dict = dataclasses.field(default_factory=dict)       # minute -> [(ltt, ltp, ltq, vtt)]
    max_i1: datetime | None = None                              # latest I1 minute seen
    decided: dict = dataclasses.field(default_factory=dict)     # minute -> (kind, Candle | None)
    vtt_before: dict = dataclasses.field(default_factory=dict)  # minute -> vtt at the end of the previous
                                                                # minute, known only from that minute's ticks
                                                                # (a minute without observed ticks breaks it:
                                                                # missed ticks cannot be ruled out)
    blocked: str | None = None


class CandleBuilder:
    def __init__(self, *, day: date, keys, deadline_seconds: float, first: str = "09:15", last: str = "15:29"):
        if not (isinstance(deadline_seconds, (int, float)) and deadline_seconds > 0):
            raise CandleError("deadline_seconds must be positive (S1)")
        self.day, self.deadline = day, timedelta(seconds=deadline_seconds)
        self.grid = grid(day, first, last)
        self.gridset = set(self.grid)
        self.k = {key: _Key() for key in sorted(keys)}
        self._due = 0                                               # grid index: every earlier minute is decided for
                                                                    # every instrument (advance() starts here)

    # ------------------------------------------------------------------ inputs

    def on_tick(self, t: FeedTick, *, snapshot: bool = False, healthy: bool = True) -> list[dict]:
        """Process one feed update received at t.t_recv. Deadlines up to t.t_recv are applied first."""
        if t.t_recv.tzinfo is None:
            raise CandleError("t_recv must be timezone-aware")
        out = self.advance(t.t_recv, healthy=healthy)
        st = self.k.get(t.key)
        if st is None:
            return out + [self._rec(IGNORED, t.key, None, detail="instrument not in this builder")]
        if snapshot:
            return out + [self._rec(IGNORED, t.key, None, detail="snapshot message: never a bar (D2)")]
        if t.ltt is not None and t.ltp is not None and t.ltq is not None:
            m = _minute_of(t.ltt)
            if m in self.gridset and m not in st.decided:
                st.ticks.setdefault(m, []).append((t.ltt, t.ltp, t.ltq, t.vtt))
        if t.i1 is not None:
            out += self._on_i1(t.key, st, t.i1, t.t_recv)
        return out

    def _on_i1(self, key: str, st: _Key, c: Candle, t_recv: datetime) -> list[dict]:
        m = c.start
        if c.interval_minutes != 1 or m not in self.gridset:
            return [self._rec(IGNORED, key, m, detail="I1 candle off the session grid or not 1-minute")]
        if m in st.decided:
            kind, have = st.decided[m]
            cand = dataclasses.replace(c, complete=True)
            if kind == FINAL:
                if have is not None and _same(have, cand):
                    return []
                st.blocked = st.blocked or f"conflicting revision of final minute {m:%H:%M}"
                return [self._rec(CONFLICT, key, m, cand, detail=f"final {m:%H:%M} revised after finalisation: "
                                  "no new entries for this instrument for the rest of the session")]
            return [self._rec(LATE, key, m, cand, detail=f"{m:%H:%M} arrived after it was decided {kind}: "
                              "reconciliation only, never a live bar (D3)", t_recv=t_recv)]
        st.i1[m] = (c, t_recv)
        out = []
        if st.max_i1 is None or m > st.max_i1:
            st.max_i1 = m
            for p in sorted(x for x in st.i1 if x < m and x not in st.decided):
                out.append(self._finalise(key, st, p, t_recv))
        return out

    # ------------------------------------------------------------------ deadlines

    def advance(self, now: datetime, *, healthy: bool = True) -> list[dict]:
        """Decide every undecided minute whose deadline (m + 1 min + S1) has passed by `now`."""
        if now.tzinfo is None:
            raise CandleError("now must be timezone-aware")
        end = self._due
        while end < len(self.grid) and self.grid[end] + ONE + self.deadline <= now:
            end += 1
        if end == self._due:                              # called for every tick: nothing is due most of the time
            return []
        due, out = self.grid[self._due:end], []
        for key, st in self.k.items():
            for m in due:
                if m not in st.decided:
                    out.append(self._deadline(key, st, m, now, healthy))
        self._due = end
        return out

    def discard_before(self, cut: datetime, detail: str) -> list[dict]:
        """Restart: every undecided minute that starts before `cut` (the downtime and the recovery minute) is
        UNAVAILABLE now. Never reconstructed from ticks; a provider bar for it later is LATE, never a live bar."""
        out = []
        for key, st in self.k.items():
            for m in self.grid:
                if m >= cut:
                    break
                if m not in st.decided:
                    st.decided[m] = (UNAVAILABLE, None)
                    self._drop(st, m)
                    out.append(self._rec(UNAVAILABLE, key, m, detail=detail))
        return out

    def _deadline(self, key: str, st: _Key, m: datetime, now: datetime, healthy: bool) -> dict:
        # reconstruction only when the provider candle is ABSENT (design 5.2): an I1 that was received but never
        # finalised is not replaced by a tick-built bar
        rec = self._reconstruct(st, m) if healthy and m not in st.i1 else None
        if rec is not None:
            candle, prov = rec
            st.decided[m] = (FINAL, candle)
            self._drop(st, m)
            return self._rec(FINAL, key, m, candle, provenance=dict(prov, t_final=_iso(now)))
        why = (("provider candle received but not final" if m in st.i1 else "no provider candle") +
               " by the deadline" + ("" if healthy else
               "; reconstruction not attempted while a safety limit is active") +
               ("; ticks incomplete or absent" if healthy else ""))
        st.decided[m] = (UNAVAILABLE, None)
        self._drop(st, m)
        return self._rec(UNAVAILABLE, key, m, detail=why + " (S1): unavailable for live decisions this session")

    def _finalise(self, key: str, st: _Key, m: datetime, now: datetime) -> dict:
        c, t_recv = st.i1[m]
        candle = dataclasses.replace(c, complete=True)
        ticks = st.ticks.get(m, [])
        status, detail = VALIDATED if ticks else UNCHECKED, ""
        if not candle.is_sane():
            status, detail = INVALID, "invalid OHLC"
        else:
            outside = [p for _, p, _, _ in ticks if p < candle.low - PRICE_EPS or p > candle.high + PRICE_EPS]
            tv = sum(q for _, _, q, _ in ticks)
            if outside:
                status, detail = INVALID, f"{len(outside)} tick(s) outside the candle's high-low range"
            elif tv > candle.volume:
                status, detail = INVALID, f"tick volume {tv} above candle volume {candle.volume}"
        prov = {"source": "feed_I1", "t_exchange": _iso(c.start), "t_recv": _iso(t_recv), "t_final": _iso(now),
                "validation_status": status, "ticks": len(ticks), "tick_volume": sum(q for _, _, q, _ in ticks)}
        self._drop(st, m)
        if status == INVALID:
            st.decided[m] = (UNAVAILABLE, None)
            return self._rec(UNAVAILABLE, key, m, candle, provenance=prov,
                             detail=f"provider candle INVALID ({detail}): unavailable, fail closed")
        st.decided[m] = (FINAL, candle)
        return self._rec(FINAL, key, m, candle, provenance=prov)

    def _reconstruct(self, st: _Key, m: datetime):
        ticks = sorted(st.ticks.get(m, []), key=lambda x: x[0])
        if not ticks or any(v is None for *_, v in ticks):
            return None
        start = st.vtt_before.get(m)
        if start is None:
            return None
        if ticks[-1][3] - start != sum(q for _, _, q, _ in ticks):
            return None
        px = [p for _, p, _, _ in ticks]
        candle = Candle(m, px[0], max(px), min(px), px[-1], sum(q for _, _, q, _ in ticks), 0.0, 1, True)
        if not candle.is_sane():
            return None
        return candle, {"source": "tick_reconstructed", "t_exchange": _iso(ticks[-1][0]), "t_recv": None,
                        "validation_status": RECONSTRUCTED, "ticks": len(ticks),
                        "tick_volume": candle.volume, "vtt_start": start, "vtt_end": ticks[-1][3]}

    def _drop(self, st: _Key, m: datetime) -> None:
        ticks = st.ticks.pop(m, [])
        st.i1.pop(m, None)
        nxt = m + ONE
        vt = [v for *_, v in sorted(ticks, key=lambda x: x[0]) if v is not None]
        if vt:
            st.vtt_before[nxt] = vt[-1]
        st.vtt_before.pop(m, None)

    # ------------------------------------------------------------------ views

    def blocked(self, key: str) -> str | None:
        return self.k[key].blocked

    def status(self, key: str, m: datetime) -> str | None:
        d = self.k[key].decided.get(m)
        return d[0] if d else None

    def window_ready(self, T: datetime) -> bool:
        """t_ready(T): every instrument's minutes [T-5, T) are decided (final or unavailable)."""
        need = [T - ONE * i for i in range(1, 6)]
        return all(m in st.decided for st in self.k.values() for m in need if m in self.gridset)

    def unavailable_in(self, T: datetime) -> list[str]:
        """Instruments with an unavailable minute in [T-5, T) (S8)."""
        need = [T - ONE * i for i in range(1, 6)]
        return sorted(k for k, st in self.k.items()
                      if any(st.decided.get(m, (None,))[0] == UNAVAILABLE for m in need))

    @staticmethod
    def _rec(kind, key, minute, candle=None, *, provenance=None, detail="", t_recv=None) -> dict:
        return {"kind": kind, "key": key, "minute": minute, "candle": candle, "provenance": provenance,
                "detail": detail, "t_recv": t_recv}


def _same(a: Candle, b: Candle) -> bool:
    return (a.start, a.open, a.high, a.low, a.close, a.volume, a.interval_minutes) == \
           (b.start, b.open, b.high, b.low, b.close, b.volume, b.interval_minutes)


def _iso(t: datetime | None) -> str | None:
    return None if t is None else t.isoformat(timespec="milliseconds")
