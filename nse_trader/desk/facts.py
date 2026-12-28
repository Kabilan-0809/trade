"""Measured facts for Claude: per stock, sectors, market and radar lenses. Pure; no scores, verdicts or trade ranks.

A lens is a disclosed filter sorted by one named measurement. It says "these match", never "buy these".
Live values use final feed candles and the latest feed tick only. Daily values use completed previous sessions.
"""
from __future__ import annotations

from datetime import date, timedelta
from statistics import mean, median

NIFTY50, NIFTY500 = "NSE_INDEX|Nifty 50", "NSE_INDEX|Nifty 500"


def _pct(a, b):
    return None if a is None or not b else round((a / b - 1.0) * 100.0, 2)


def _r(x, n=2):
    return None if x is None else round(x, n)


def daily_facts(bars: list, expected_last: date) -> dict:
    """bars: completed DailyBar rows, oldest first. `current` is False when the last expected session is missing."""
    if not bars:
        return {"current": False, "sessions": 0}
    c, hi, lo, v = [b.close for b in bars], [b.high for b in bars], [b.low for b in bars], [b.volume for b in bars]
    n = len(c)
    w = slice(-252, None)
    h52, l52 = max(hi[w]), min(lo[w])
    base = n - len(hi[w])
    i_h = base + max(range(len(hi[w])), key=lambda i: (hi[w][i], i))
    i_l = base + max(range(len(lo[w])), key=lambda i: (-lo[w][i], i))
    out = {"current": bars[-1].day == expected_last, "last_session": bars[-1].day.isoformat(), "sessions": n,
           "close": c[-1], "high_252d": h52, "low_252d": l52, "drawdown_pct": _pct(c[-1], h52),
           "sessions_since_high": n - 1 - i_h, "above_low_pct": _pct(c[-1], l52), "sessions_since_low": n - 1 - i_l}
    for k in (5, 20, 60):
        out[f"return_{k}d_pct"] = _pct(c[-1], c[-1 - k]) if n > k else None
    for k in (20, 50, 200):
        s = mean(c[-k:]) if n >= k else None
        out[f"sma{k}"], out[f"vs_sma{k}_pct"] = _r(s), _pct(c[-1], s)
    if n >= 21:
        tr = [max(hi[i], c[i - 1]) - min(lo[i], c[i - 1]) for i in range(n - 14, n)]
        out["mean_true_range_14d_pct"] = _r(mean(tr) / c[-1] * 100.0)
        out["high_20d"], out["low_20d"] = max(hi[-20:]), min(lo[-20:])
        out["avg_volume_20d"] = mean(v[-20:])
        out["avg_traded_value_20d"] = mean((hi[i] + lo[i] + c[i]) / 3.0 * v[i] for i in range(n - 20, n))
        up = sum(v[i] for i in range(n - 20, n) if c[i] > c[i - 1])
        dn = sum(v[i] for i in range(n - 20, n) if c[i] < c[i - 1])
        out["up_down_volume_ratio_20d"] = _r(up / dn) if dn else None
        out["higher_low_10d"] = min(lo[-10:]) > min(lo[-20:-10])
        crossed = [i for i in range(n - 5, n) if i >= 20 and c[i] > mean(c[i - 19:i + 1]) and
                   c[i - 1] <= mean(c[i - 20:i])]
        out["reclaimed_sma20_in_5d"] = bool(crossed) and c[-1] > mean(c[-20:])
    if n >= 50:
        r50 = max(hi[-50:]) - min(lo[-50:])
        out["range_10d_vs_50d"] = _r((max(hi[-10:]) - min(lo[-10:])) / r50) if r50 else None
    big = [bars[i].day.isoformat() for i in range(max(1, n - 252), n) if abs(c[i] / c[i - 1] - 1) > 0.25]
    out["possible_corporate_action"] = big[-3:]          # one-day moves above 25 %: the history may not be adjusted
    return out


def stock_facts(bars: list, tick, daily: dict | None, now, *, whole_day: bool = True) -> dict:
    """bars: today's FINAL 1-minute candles, oldest first. tick: the latest feed tick or None. whole_day False: the
    engine was not running from the open, so day high / low, VWAP, volume and range are withheld, not guessed."""
    d = daily or {}
    ltp = tick.ltp if tick is not None and tick.ltp is not None else (bars[-1].close if bars else None)
    prev = tick.cp if tick is not None and tick.cp else None
    out = {"ltp": ltp, "prev_close": prev, "change_pct": _pct(ltp, prev), "minutes": len(bars),
           "last_minute": bars[-1].start.strftime("%H:%M") if bars else None,
           "trade_age_s": _r((now - tick.ltt).total_seconds(), 1) if tick is not None and tick.ltt else None}
    best = tick.depth[0] if tick is not None and tick.depth else None
    if best and best.bid_price and best.ask_price:
        out.update(bid=best.bid_price, ask=best.ask_price,
                   spread_bps=_r((best.ask_price - best.bid_price) / best.ask_price * 1e4, 1))
    if ltp is None or not bars:
        return out
    out["missing_minutes"] = max(0, int((bars[-1].start - bars[-1].start.replace(hour=9, minute=15)
                                         ).total_seconds() // 60) + 1 - len(bars))
    hi, lo = max(b.high for b in bars), min(b.low for b in bars)
    vol = sum(b.volume for b in bars)
    pv = sum((b.high + b.low + b.close) / 3.0 * b.volume for b in bars)
    out.update(day_high=hi, day_low=lo, gap_pct=_pct(bars[0].open, prev) if bars[0].start.strftime("%H:%M") == "09:15"
               else None, volume=vol, traded_value=_r(pv, 0),
               range_position=_r((ltp - lo) / (hi - lo)) if hi > lo else None)
    if vol:
        out["vwap"] = _r(pv / vol)
        out["vs_vwap_pct"] = _pct(ltp, pv / vol)

    def back(mins):                                   # close at least `mins` minutes ago; None if not observed
        t = now - timedelta(minutes=mins)
        x = [b for b in bars[-(mins + 5):] if b.start + timedelta(minutes=1) <= t]
        return x[-1].close if x else None
    for k in (5, 15, 60):
        out[f"return_{k}m_pct"] = _pct(ltp, back(k))
    if len(bars) >= 25:
        old = mean(b.volume for b in bars[:-5])
        out["volume_surge"] = _r(mean(b.volume for b in bars[-5:]) / old) if old else None
    if len(bars) >= 45 and hi > lo:
        out["range_30m_vs_day"] = _r((max(b.high for b in bars[-30:]) - min(b.low for b in bars[-30:])) / (hi - lo))
        lows = [min(b.low for b in bars[i:i + 15]) for i in range(len(bars) - 45, len(bars), 15)]
        out["rising_lows_45m"] = lows[0] < lows[1] < lows[2]
    if d.get("avg_volume_20d"):
        out["volume_vs_20d_avg"] = _r(vol / d["avg_volume_20d"])
    if not whole_day:
        for k in ("day_high", "day_low", "volume", "traded_value", "range_position", "vwap", "vs_vwap_pct",
                  "range_30m_vs_day", "volume_vs_20d_avg"):
            out.pop(k, None)
        out["partial_day"] = "the engine was not running from the open: day figures are withheld"
        hi = None
    h20 = d.get("high_20d")
    res = [(x, n) for x, n in ((hi, "day high"), (h20, "20-session high"), (d.get("high_252d"), "252-session high"))
           if x and x >= ltp]
    if res:
        x, n = min(res)
        out.update(resistance=x, resistance_is=n, below_resistance_pct=_r((x / ltp - 1) * 100))
    return out


def market(rows: dict[str, dict], sectors: dict[str, str], indices: dict[str, dict]) -> dict:
    """rows: symbol -> facts (equities). indices: name -> facts."""
    ch = {s: r["change_pct"] for s, r in rows.items() if r.get("change_pct") is not None}
    vw = [r["vs_vwap_pct"] for r in rows.values() if r.get("vs_vwap_pct") is not None]
    out = {"indices": {n: {k: f.get(k) for k in ("ltp", "change_pct", "range_position", "return_15m_pct",
                                                 "return_60m_pct", "range_30m_vs_day", "trade_age_s")}
                       for n, f in indices.items()},
           "stocks_with_price": len(ch), "advancing": sum(x > 0 for x in ch.values()),
           "declining": sum(x < 0 for x in ch.values()), "median_change_pct": _r(median(ch.values())) if ch else None,
           "above_vwap_pct": _r(100.0 * sum(x > 0 for x in vw) / len(vw), 1) if vw else None}
    g: dict[str, list] = {}
    for s in ch:
        g.setdefault(sectors.get(s) or "unknown", []).append(s)
    out["sectors"] = sorted(({"sector": k, "stocks": len(v), "median_change_pct": _r(median(ch[s] for s in v)),
                              "advancing_pct": _r(100.0 * sum(ch[s] > 0 for s in v) / len(v), 0),
                              "median_return_60m_pct": _r(median(x)) if (x := [rows[s]["return_60m_pct"] for s in v
                                                          if rows[s].get("return_60m_pct") is not None]) else None,
                              "strongest": max(v, key=lambda s: ch[s]), "weakest": min(v, key=lambda s: ch[s])}
                             for k, v in g.items()), key=lambda x: -x["median_change_pct"])
    return out


SHOW = ("symbol", "sector", "ltp", "change_pct", "vs_vwap_pct", "return_15m_pct", "volume_surge", "volume_vs_20d_avg",
        "range_30m_vs_day", "resistance", "resistance_is", "below_resistance_pct", "relative_to_nifty_pct",
        "relative_to_sector_pct", "spread_bps")
SHOW_DAILY = ("drawdown_pct", "sessions_since_high", "sessions_since_low", "above_low_pct", "return_20d_pct",
              "vs_sma20_pct", "vs_sma50_pct", "vs_sma200_pct", "reclaimed_sma20_in_5d", "higher_low_10d",
              "up_down_volume_ratio_20d", "range_10d_vs_50d", "possible_corporate_action")


def radar(rows: dict[str, dict], daily: dict[str, dict], sectors: dict[str, str], mkt: dict, cfg: dict) -> dict:
    """lens -> {"filter", "sorted_by", "matches": [...]}. Relative strength is measured, not judged."""
    n50 = (mkt["indices"].get("NIFTY 50") or {}).get("change_pct")
    sec = {x["sector"]: x["median_change_pct"] for x in mkt["sectors"]}
    full = []
    for s, r in rows.items():
        if r.get("change_pct") is None:
            continue
        x = dict(r, symbol=s, sector=sectors.get(s) or "unknown")
        x["relative_to_nifty_pct"] = None if n50 is None else _r(x["change_pct"] - n50)
        x["relative_to_sector_pct"] = _r(x["change_pct"] - sec[x["sector"]])
        full.append(x)

    def lens(text, by, keep, reverse=True, show=SHOW):
        m = sorted((x for x in full if x.get(by) is not None and keep(x)), key=lambda x: (x[by], x["symbol"]),
                   reverse=reverse)
        return {"filter": text, "sorted_by": by, "matches": [{k: x[k] for k in show if x.get(k) is not None} for x in m]}

    p, u, e, v = cfg["pre_breakout"], cfg["unusual_volume"], cfg["early_move"], cfg["reversal"]
    out = {
        "pre_breakout": lens(f"within {p['max_below_resistance_pct']} % below resistance; last 30 minutes' range at most "
                             f"{p['max_range_ratio']} of the day's", "range_30m_vs_day",
                             lambda x: x.get("below_resistance_pct") is not None and x["below_resistance_pct"] <=
                             p["max_below_resistance_pct"] and x["range_30m_vs_day"] <= p["max_range_ratio"], False),
        "unusual_volume": lens(f"last 5 minutes' mean volume at least {u['min_volume_surge']} x the earlier mean today",
                               "volume_surge", lambda x: x["volume_surge"] >= u["min_volume_surge"]),
        "early_move": lens(f"up {e['min_return_15m_pct']} % or more in 15 minutes, day change at most "
                           f"{e['max_change_pct']} %, above VWAP", "return_15m_pct",
                           lambda x: x["return_15m_pct"] >= e["min_return_15m_pct"] and x["change_pct"] <=
                           e["max_change_pct"] and (x.get("vs_vwap_pct") or 0) > 0),
        "strong_vs_weak": lens("rising while the NIFTY 50 or the stock's sector median is falling",
                               "relative_to_nifty_pct", lambda x: x["change_pct"] > 0 and
                               ((n50 is not None and n50 < 0) or sec[x["sector"]] < 0))}
    for x in full:
        d = daily.get(x["symbol"]) or {}
        x.update({k: d.get(k) for k in SHOW_DAILY} if d.get("current") else {})
    out["reversal"] = lens(f"at least {v['min_drawdown_pct']} % below the 252-session high, with a higher 10-session low "
                           "or a recent close back above the 20-session average. A large fall alone is not a reason to "
                           "buy", "up_down_volume_ratio_20d",
                           lambda x: x.get("drawdown_pct") is not None and x["drawdown_pct"] <= -v["min_drawdown_pct"]
                           and (x.get("higher_low_10d") or x.get("reclaimed_sma20_in_5d")),
                           show=("symbol", "sector", "ltp", "change_pct", "relative_to_sector_pct") + SHOW_DAILY)
    return out
