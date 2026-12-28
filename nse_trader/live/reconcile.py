"""After-close reconciliation of stop processing (P4): live-style U5 versus the historical bar-based rule.

Both models get the same position (entry price, initial stop, target, LSRR decision) and the same market data
(final 1-minute candles with their finalisation times, and the trades inside them). Nothing is forced to match:
- historical (simulator steps 4 / 4b, unchanged rules): the entry fills at the open of bar e; every bar from e on
  is checked with fills.exit_on_bar against the stop active for that bar; after each traded bar the stop is
  recomputed from bars e..s and applies from bar s+1 (it covers the WHOLE of bar s+1);
- live (paper_protection@1): TrailingStop with the entry minute excluded and each new stop active only from its
  candle's finalisation time; triggers are individual trades checked against the stop active at their trade time.
Every difference in the stop path or the exit trigger is listed and classified:
- entry_minute_excluded: the historical stop used the entry bar's high (live never does, U5.3);
- activation_timing: the historical rule applied a stop from the start of a minute, live only from its
  candle's finalisation inside that minute (U5.4, never retroactive);
- unexplained: anything else (a defect to investigate; tests require 0).
Fill prices are not compared here: historical fills at the stop / open with scenario slippage, live fills at the
next qualifying quote (execution@5); that model difference is structural and reported separately.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta

from ..execution import fills as F
from ..marketdata.models import FeedTick
from ..strategy import lsrr as L
from . import protection as PR

ONE = timedelta(minutes=1)


def _hist(bars, entry_price, stop, target, decision, spec, *, include_entry_bar=True):
    """Historical path: {minute: stop applied to that bar}, exit or None."""
    path, held, exit_ = {}, [], None
    cur = stop
    e = bars[0].start
    for b in bars:
        path[b.start] = cur
        if b.volume > 0:
            r = F.exit_on_bar(b, "long", cur, target, 0.0, 0.0)
            if r["exit"]:
                exit_ = {"minute": b.start, "reason": r["reason"], "level": cur if r["reason"] != "target" else target,
                         "bar_low": b.low, "bar_high": b.high}
                break
            if include_entry_bar or b.start != e:
                held.append(b)
            if held:
                new = L.update_stop(side="long", entry_price=entry_price, current_stop=cur, target=target,
                                    bars_1m=list(held), decision=decision, spec=spec)
                if new is not None and new > cur and (target is None or new < target):
                    cur = new
    return path, exit_


def compare_stop_models(*, key: str, entry_price: float, stop: float, target: float | None, decision: dict,
                        spec: dict, policy: dict, bars: list, t_final: dict, trades: list[tuple[datetime, float]]) -> dict:
    """bars: final 1-minute candles from the entry bar on; t_final: {bar start: finalisation time};
    trades: [(trade time, price)] sorted. The live entry fills at the entry bar's start (same price)."""
    e = bars[0].start
    h_path, h_exit = _hist(bars, entry_price, stop, target, decision, spec)
    h_wo_path, _ = _hist(bars, entry_price, stop, target, decision, spec, include_entry_bar=False)
    ts = PR.TrailingStop(key=key, side="long", entry_price=entry_price, entry_fill_time=e, stop=stop, target=target,
                         decision=decision, spec=spec, policy=policy)
    events = [(t_final[b.start], 0, b) for b in bars] + [(t, 1, p) for t, p in trades]
    l_exit = None
    for when, kind, x in sorted(events, key=lambda z: (z[0], z[1])):
        if kind == 0:
            ts.on_final_bar(x, when)
        else:
            r = ts.on_trade(FeedTick(key=key, mode="full", t_recv=when, ltp=x, ltt=when, ltq=1), healthy=True)
            if r:
                l_exit = {"time": when, "minute": when.replace(second=0, microsecond=0), "reason": r["trigger"],
                          "level": r["level"], "ltp": x}
                break
    end = min([z["minute"] for z in (h_exit, l_exit) if z] or [bars[-1].start])
    diffs = []
    for b in bars:
        s = b.start
        if s > end:
            break
        hs, l_start, l_end = h_path[s], ts.stop_at(s), ts.stop_at(s + ONE - timedelta(microseconds=1))
        if hs == l_start:
            continue
        if h_wo_path.get(s) != hs:
            kind = "entry_minute_excluded"
            why = (f"historical stop {hs} for {s:%H:%M} includes the entry bar's high; live excludes the entry minute "
                   f"(live {l_start} at the minute start)")
        elif l_end == hs:
            act = next(x["t_active"] for x in ts.stops if x["stop"] == hs)
            kind = "activation_timing"
            why = (f"historical applies {hs} to the whole {s:%H:%M} bar; live activates it only at "
                   f"{act:%H:%M:%S} when its source candle became final (before that {l_start})")
        else:
            kind, why = "unexplained", f"historical {hs}, live {l_start}..{l_end} at {s:%H:%M}"
        diffs.append({"kind": kind, "scope": "stop_path", "minute": s, "historical": hs, "live_at_start": l_start,
                      "live_at_end": l_end, "explanation": why})
    hx = None if h_exit is None else (h_exit["minute"], "stop" if h_exit["reason"].startswith("stop") else "target")
    lx = None if l_exit is None else (l_exit["minute"], l_exit["reason"])
    if hx != lx:
        cause = [d for d in diffs if h_exit and d["minute"] == h_exit["minute"]]
        if cause and cause[0]["kind"] != "unexplained":
            kind = cause[0]["kind"]
            low_trades = [(t, p) for t, p in trades if t.replace(second=0, microsecond=0) == h_exit["minute"]
                          and p <= h_exit["level"]]
            why = (f"historical exit {h_exit['reason']} at {h_exit['minute']:%H:%M} on level {h_exit['level']} "
                   f"(bar low {h_exit['bar_low']}); live " + (
                       f"stop at those trades ({', '.join(f'{t:%H:%M:%S}@{p}' for t, p in low_trades)}) was "
                       f"{ts.stop_at(low_trades[0][0]) if low_trades else cause[0]['live_at_start']}"
                       if low_trades else "had a lower stop then") +
                   (f"; live exited {l_exit['reason']} at {l_exit['time']:%H:%M:%S}" if l_exit else
                    "; live did not exit in the data") + f" ({kind})")
        else:
            kind, why = "unexplained", f"historical exit {hx}, live exit {lx}"
        diffs.append({"kind": kind, "scope": "exit", "historical": h_exit, "live": l_exit, "explanation": why})
    counts = Counter(d["kind"] for d in diffs)
    return {"historical": {"exit": h_exit, "path": h_path}, "live": {"exit": l_exit, "stops": ts.stops},
            "differences": diffs, "counts": dict(counts), "unexplained": counts.get("unexplained", 0),
            "note": "fill prices differ by model (historical: stop or open with scenario slippage; live: next "
                    "qualifying quote under execution@5) and are not compared here"}
