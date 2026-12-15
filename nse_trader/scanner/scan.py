"""Stage 5 scanner: ranking, trend classification, long/short candidate lists.

Two stages (docs/ARCHITECTURE.md 3b):
  1. Ranking from a price snapshot only: one batched quote call plus each
     stock's previous close from cached daily bars. % change = (quote last price
     - daily previous close) / daily previous close. Gainers are > 0, losers < 0,
     sorted by % change, ties broken by symbol then instrument key.
  2. For the shortlist (everyone when `scan.shortlist_per_side` is null): Stage 4
     data quality and trading eligibility, indicators over the fixed window,
     classification and candidate rules.

Classification (only for data quality `ok` and all required indicators valid),
all thresholds from config `scan`:
  trending_up    EMA fast > EMA slow; last completed close > VWAP; EMA slow slope
                 > min_ema_slope; (EMA fast - EMA slow) >= min_ema_separation_atr x ATR;
                 efficiency ratio >= min_efficiency_ratio; VWAP crossings <= max_vwap_crossings
  trending_down  the mirror image
  sideways_or_no_confirmed_trend  everything else
Candidates (Stage 1.3: also need eligibility for THAT side):
  long   trending_up, % change > min_abs_change_pct, relative volume >= min_relative_volume,
         long eligibility `eligible`
  short  trending_down, % change < -min_abs_change_pct, same relative volume rule,
         short eligibility `eligible`
Long and short eligibility (scanner/restrictions.py) each need every common check
(the Stage 4 checks, the series from a verified source, MIS availability, the
corporate-action guard) plus their own: surveillance interpreted per side, and
short-selling permission for shorts. UNKNOWN, UNVERIFIED and BLOCKED all fail, so
missing information blocks. Every stock assessed in stage 2 records both
decisions with the failed controls, their evidence source and time. A stock with
an unresolved corporate action in its window is not ranked (its % change would
mix pre- and post-event prices). A top gainer or loser is never a candidate by
rank alone. Zero candidates is a valid result.

Measurements and rule matches only: no orders, no sizing, no profitability claim.
Live scanning is refused until the user lifts the block (SYSTEM_CAPABILITIES 9.2, 10.7).
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime
from pathlib import Path

from .. import __version__, indicators, window
from ..clock import Calendar, session
from ..indicators import round_half_up
from ..marketdata.freshness import quote_freshness
from ..indicators import IndicatorInputError
from ..marketdata.history import CacheError, HistoryCache
from ..marketdata.provider import MarketDataProvider, ProviderError
from .. import corporate_actions as CA
from . import assess as A
from . import eligibility, quality
from . import restrictions as R

TRENDING_UP, TRENDING_DOWN = "trending_up", "trending_down"
SIDEWAYS = "sideways_or_no_confirmed_trend"
LONG, SHORT = "long", "short"
STAGE_ORDER = ("ranking", "shortlist", "data_quality", "trading_eligibility", "indicators",
               "classification", "momentum")

LIVE_BLOCKED = ("live scanning is blocked: the live market-data read path was verified on "
                "2026-12-03 (SYSTEM_CAPABILITIES 9.2), but lifting the block is a recorded decision "
                "by the user after the open points in 9.2, and the live F&O circuit-limit blocker "
                "(10.7) must be resolved first; use --replay with a cached or synthetic dataset")

NOT_ASSESSED = {"status": "not_assessed", "failed": [],
                "note": "not assessed: the stock did not reach stage 2 (see exclusion stages)"}


SOURCE_ERROR = "source_error"
SOURCE_ERRORS = (CacheError, ProviderError, IndicatorInputError, OSError)
SYNTHETIC_LABEL = "SYNTHETIC DATA - not NSE market data"
REAL_REPLAY_LABEL = "replay of cached NSE data (historical, not live)"


class ScanError(ValueError):
    pass


def _r(x, d=4):
    return round_half_up(x, d) if isinstance(x, float) else x


# ------------------------------------------------------------------ stage 1

def price_change(quote, prev: dict, now: datetime, phase: str, max_age: int) -> dict:
    """% change for ranking. Needs a quote (fresh while open) and an `ok` daily previous close."""
    out = {"last_price": None, "previous_close": prev.get("value"),
           "previous_close_date": prev.get("date"), "previous_close_status": prev.get("status"),
           "change": None, "change_pct": None}
    if quote is None or quote.last_price is None:
        return dict(out, status="no_quote", detail="no quote")
    out["last_price"] = quote.last_price
    if phase == "open":
        fr = quote_freshness(quote, now, phase, max_age)
        if fr["status"] != "fresh":
            return dict(out, status="stale_quote", detail=f"quote {fr['status']}, age {fr['age_seconds']} s")
    if prev.get("status") != "ok" or not prev.get("value"):
        return dict(out, status="no_previous_close",
                    detail=f"daily previous close {prev.get('status')}: {prev.get('detail', '')}".strip())
    change = quote.last_price - prev["value"]
    return dict(out, status="ok", detail="", change=change, change_pct=change / prev["value"] * 100.0)


def rank(rows: list[dict], top_n: int) -> tuple[list[dict], list[dict]]:
    """rows: {symbol, instrument_key, change_pct}. Deterministic: % change, then symbol, then key."""
    ok = [r for r in rows if r["change_pct"] is not None]
    gainers = sorted((r for r in ok if r["change_pct"] > 0),
                     key=lambda r: (-r["change_pct"], r["symbol"] or "", r["instrument_key"]))
    losers = sorted((r for r in ok if r["change_pct"] < 0),
                    key=lambda r: (r["change_pct"], r["symbol"] or "", r["instrument_key"]))
    return gainers[:top_n], losers[:top_n]


# ------------------------------------------------------------------ stage 2 rules

def required_indicators(ind_cfg: dict) -> dict:
    c = dict(indicators.DEFAULTS, **ind_cfg)
    return {"ema_fast": f"ema_{c['ema_fast']}", "ema_slow": f"ema_{c['ema_slow']}", "vwap": "vwap",
            "atr": f"atr_{c['atr_period']}", "er": f"efficiency_ratio_{c['er_periods']}",
            "slope": f"ema_{c['ema_slow']}_slope_{c['ema_slope_bars']}",
            "crossings": f"vwap_crossings_{c['vwap_cross_lookback']}"}


def _rule(name, ok, value, threshold, text):
    return {"rule": name, "pass": bool(ok), "value": _r(value), "threshold": _r(threshold), "text": text}


def classify(v: dict, sc: dict, names: dict | None = None) -> dict:
    """v: ema_fast, ema_slow, vwap, atr, er, slope, crossings, close (floats).
    Pure; returns the classification plus every rule for both directions."""
    n = names or {"ema_fast": "EMA fast", "ema_slow": "EMA slow"}
    ef, es, vw, atr, close = v["ema_fast"], v["ema_slow"], v["vwap"], v["atr"], v["close"]
    sep = ef - es
    sep_atr = sep / atr if atr > 0 else None
    k = sc["min_ema_separation_atr"]
    er_ok = v["er"] >= sc["min_efficiency_ratio"]
    cross_ok = v["crossings"] <= sc["max_vwap_crossings"]
    er_rule = _rule("efficiency_ratio", er_ok, v["er"], sc["min_efficiency_ratio"],
                    f"efficiency ratio {v['er']:.3f} {'>=' if er_ok else '<'} {sc['min_efficiency_ratio']}")
    cross_rule = _rule("vwap_crossings", cross_ok, v["crossings"], sc["max_vwap_crossings"],
                       f"{int(v['crossings'])} VWAP crossing(s) {'<=' if cross_ok else '>'} "
                       f"{sc['max_vwap_crossings']}" + ("" if cross_ok else " (choppy)"))

    def sep_rule(signed):
        ok = signed >= k * atr
        return _rule("ema_separation_atr", ok, (signed / atr) if atr > 0 else None, k,
                     f"EMA separation {signed / atr if atr > 0 else float('nan'):.3f} ATR "
                     f"{'>=' if ok else '<'} {k} ATR")

    up = [
        _rule("ema_direction", ef > es, ef, es, f"{n['ema_fast']} {ef:.2f} {'>' if ef > es else '<='} "
                                                f"{n['ema_slow']} {es:.2f}"),
        _rule("price_vs_vwap", close > vw, close, vw, f"close {close:.2f} {'>' if close > vw else '<='} VWAP {vw:.2f}"),
        _rule("ema_slow_slope", v["slope"] > sc["min_ema_slope"], v["slope"], sc["min_ema_slope"],
              f"{n['ema_slow']} slope {v['slope']:+.4f} {'>' if v['slope'] > sc['min_ema_slope'] else '<='} "
              f"{sc['min_ema_slope']}"),
        sep_rule(sep), er_rule, cross_rule,
    ]
    neg_slope = 0.0 - sc["min_ema_slope"]            # avoids printing -0.0
    down = [
        _rule("ema_direction", ef < es, ef, es, f"{n['ema_fast']} {ef:.2f} {'<' if ef < es else '>='} "
                                                f"{n['ema_slow']} {es:.2f}"),
        _rule("price_vs_vwap", close < vw, close, vw, f"close {close:.2f} {'<' if close < vw else '>='} VWAP {vw:.2f}"),
        _rule("ema_slow_slope", v["slope"] < neg_slope, v["slope"], neg_slope,
              f"{n['ema_slow']} slope {v['slope']:+.4f} {'<' if v['slope'] < neg_slope else '>='} {neg_slope}"),
        sep_rule(-sep), er_rule, cross_rule,
    ]
    if all(r["pass"] for r in up):
        cls, reasons = TRENDING_UP, ["trending up: " + "; ".join(r["text"] for r in up)]
    elif all(r["pass"] for r in down):
        cls, reasons = TRENDING_DOWN, ["trending down: " + "; ".join(r["text"] for r in down)]
    else:
        cls = SIDEWAYS
        reasons = ["not trending up: " + "; ".join(r["text"] for r in up if not r["pass"]),
                   "not trending down: " + "; ".join(r["text"] for r in down if not r["pass"])]
    return {"classification": cls, "ema_separation_atr": _r(sep_atr), "rules_up": up,
            "rules_down": down, "reasons": reasons}


def momentum(cls: str, change_pct: float | None, rvol, sc: dict) -> dict:
    """Candidate side and the rules behind it. rvol: Indicator or None."""
    side = LONG if cls == TRENDING_UP else SHORT if cls == TRENDING_DOWN else None
    rules = []
    if side is None:
        return {"side": None, "rules": [], "reasons": ["no confirmed trend, so no candidate side"]}
    m = sc["min_abs_change_pct"]
    if change_pct is None:
        rules.append(_rule("price_direction", False, None, m, "no % change available"))
    elif side == LONG:
        ok = change_pct > m
        rules.append(_rule("price_direction", ok, change_pct, m,
                           f"change {change_pct:+.2f}% {'>' if ok else '<='} +{m}% (up trend needs a rising day)"))
    else:
        ok = change_pct < -m
        rules.append(_rule("price_direction", ok, change_pct, -m,
                           f"change {change_pct:+.2f}% {'<' if ok else '>='} -{m}% (down trend needs a falling day)"))
    mr = sc["min_relative_volume"]
    if rvol is None or not rvol.valid:
        rules.append(_rule("relative_volume", False, None, mr,
                           f"relative volume {rvol.status if rvol else 'missing'}"
                           + (f": {rvol.detail}" if rvol and rvol.detail else "")))
    else:
        ok = rvol.value >= mr
        rules.append(_rule("relative_volume", ok, rvol.value, mr,
                           f"relative volume {rvol.value:.2f} {'>=' if ok else '<'} {mr}"))
    passed = all(r["pass"] for r in rules)
    return {"side": side if passed else None, "rules": rules,
            "reasons": [r["text"] for r in rules]}


# ------------------------------------------------------------------ the scan

def run_scan(members: list[dict], cache: HistoryCache, provider: MarketDataProvider, now: datetime,
             cal: Calendar, cfg: dict, timings: dict | None = None) -> dict:
    """One scan at `now`. Raises ScanError for an invalid scan (live provider, snapshot
    unavailable). Per-stock source failures (corrupt cache, provider error, inconsistent
    bars) are isolated: that stock gets data quality `source_error` and the scan goes on.
    `timings` (optional) receives per-stage durations; they are never part of the report."""
    if not provider.name.startswith("replay"):
        raise ScanError(LIVE_BLOCKED)
    t = timings if timings is not None else {}
    clock = time.perf_counter
    t0 = clock()
    sc, ind_cfg = cfg["scan"], cfg["indicators"]
    sess = session(now, cal)
    phase = sess["phase"]
    emits = A.emits_zero_volume_bars(provider, cfg)
    names = required_indicators(ind_cfg)

    # stage 1: snapshot ranking
    keys = [m["instrument_key"] for m in members if m.get("instrument_key")]
    try:
        quotes = provider.quotes(keys, now) if keys else {}
    except (ProviderError, CacheError, OSError) as e:
        raise ScanError(f"price snapshot unavailable: {type(e).__name__}: {e}") from None
    t1 = clock()
    stocks: dict[str, dict] = {}
    dwins: dict[str, dict] = {}
    source_errors: dict[str, str] = {}
    for m in members:
        key = m.get("instrument_key")
        rec = {"symbol": m.get("symbol"), "instrument_key": key, "series": m.get("series"),
               "exclusion_stages": [], "reasons": []}
        if key:
            ca = None
            try:
                dwins[key] = A.prepare_daily(provider, key, window.daily_window(cache, key, now, cal, cfg),
                                             now, cal, cfg)
                prev = dwins[key]["previous_close"]
                ca = dwins[key]["corporate_actions"]
            except SOURCE_ERRORS as e:
                source_errors[key] = f"{type(e).__name__}: {e}"
                prev = {"status": "source_error", "value": None, "detail": source_errors[key]}
            rec["price"] = price_change(quotes.get(key), prev, now, phase,
                                        cfg["quality"]["quote_max_age_seconds"])
            if ca is not None:
                rec["price"]["price_basis"] = ca["price_basis"]
                if ca["status"] == CA.UNRESOLVED:
                    rec["price"].update(status="corporate_action_unresolved", change=None, change_pct=None,
                                        detail=ca["detail"])
        else:
            rec["price"] = {"status": "no_instrument_key", "detail": "no broker instrument key",
                            "change_pct": None}
        stocks[key or f"?{m.get('symbol')}"] = rec
    rows = [{"symbol": r["symbol"], "instrument_key": k, "change_pct": r["price"]["change_pct"]}
            for k, r in stocks.items()]
    gainers, losers = rank(rows, sc["top_n"])
    for i, g in enumerate(gainers, 1):
        stocks[g["instrument_key"]]["gainer_rank"] = i
    for i, g in enumerate(losers, 1):
        stocks[g["instrument_key"]]["loser_rank"] = i
    for k, r in stocks.items():
        if r["price"]["status"] != "ok":
            r["exclusion_stages"].append("ranking")
            r["reasons"].append(f"no % change: {r['price']['status']} ({r['price']['detail']})")

    if sc["shortlist_per_side"] is None:
        shortlist = set(stocks)
    else:
        g2, l2 = rank(rows, sc["shortlist_per_side"])
        shortlist = {r["instrument_key"] for r in g2 + l2}
    for k, r in stocks.items():
        if k not in shortlist:
            r["exclusion_stages"].append("shortlist")
            r["reasons"].append(f"not in the top {sc['shortlist_per_side']} gainers/losers shortlist")
    t2 = clock()

    # stage 2
    member_by_key = {m.get("instrument_key") or f"?{m.get('symbol')}": m for m in members}
    spent = {"stage2_quality_eligibility": 0.0, "stage2_indicators": 0.0, "stage2_classification": 0.0}
    for k in sorted(shortlist):
        r = stocks[k]
        try:
            if k in source_errors:
                raise _Isolated(source_errors[k])
            _stage2(r, member_by_key[k], cache, provider, now, cal, cfg, phase, emits, quotes,
                    dwins, names, spent, clock)
        except (_Isolated, *SOURCE_ERRORS) as e:
            detail = str(e) if isinstance(e, _Isolated) else f"{type(e).__name__}: {e}"
            for f in ("data_quality", "trading_eligibility", "indicators", "classification",
                      "momentum", "candidate", "restrictions", "short_selling", "reference",
                      "side_eligibility", "corporate_actions", "price_basis"):
                r.pop(f, None)
            r["data_quality"] = {"status": SOURCE_ERROR, "failed": [SOURCE_ERROR],
                                 "checks": [{"check": "source", "status": "fail", "detail": detail}]}
            r["trading_eligibility"] = {"status": eligibility.INELIGIBLE, "failed": ["source"],
                                        "checks": [{"check": "source", "status": "unknown",
                                                    "detail": "not assessed: source error"}]}
            fail = {"status": eligibility.INELIGIBLE, "controls": [],
                    "failed": [{"check": "source", "state": R.UNKNOWN, "status": "unknown",
                                "reason": f"not assessed: source error: {detail}", "source": provider.name,
                                "as_of": now.isoformat(timespec="minutes"), "value": None, "threshold": None}]}
            r["side_eligibility"] = {LONG: fail, SHORT: dict(fail)}
            r["exclusion_stages"] = [x for x in r["exclusion_stages"] if x in ("ranking", "shortlist")]
            r["exclusion_stages"].append("data_quality")
            r["reasons"] = [x for x in r["reasons"] if x.startswith(("no % change", "not in the top"))]
            r["reasons"].append(f"data quality {SOURCE_ERROR}: {detail}")
    t3 = clock()
    report = _report(stocks, gainers, losers, now, sess, cal, provider, emits, cfg)
    t4 = clock()
    t.update({"stage1_quotes": t1 - t0, "stage1_daily_and_ranking": t2 - t1, **spent,
              "stage2_total": t3 - t2, "report": t4 - t3, "total": t4 - t0})
    return report


class _Isolated(Exception):
    pass


def _stage2(r, m, cache, provider, now, cal, cfg, phase, emits, quotes, dwins, names, spent, clock):
    sc, ind_cfg = cfg["scan"], cfg["indicators"]
    label = {"ema_fast": f"EMA {ind_cfg['ema_fast']}", "ema_slow": f"EMA {ind_cfg['ema_slow']}"}
    a = clock()
    res, win = A.assess_one(m, cache, provider, now, cal, cfg, phase, emits,
                            quotes.get(m.get("instrument_key")), dwins.get(m.get("instrument_key")))
    b = clock()
    spent["stage2_quality_eligibility"] += b - a
    r["data_quality"], r["trading_eligibility"] = res["data_quality"], res["trading_eligibility"]
    r["side_eligibility"] = res["side_eligibility"]
    if "corporate_actions" in res:
        r["corporate_actions"], r["price_basis"] = res["corporate_actions"], res["price_basis"]
    if "reference" in res:
        r["reference"] = res["reference"]
    dq_ok = res["data_quality"]["status"] == quality.OK
    el_ok = res["trading_eligibility"]["status"] == eligibility.ELIGIBLE
    if not dq_ok:
        r["exclusion_stages"].append("data_quality")
        r["reasons"].append("data quality " + res["data_quality"]["status"] + ": " + "; ".join(
            c["detail"] for c in res["data_quality"]["checks"] if c["status"] == "fail"))
    if not el_ok:
        r["exclusion_stages"].append("trading_eligibility")
        r["reasons"] += [_elig_reason(c) for c in res["trading_eligibility"]["checks"]
                         if c["status"] not in ("pass", "not_required")]
    if win is None:
        return
    ind = indicators.compute(win["bars"], now, ind_cfg)
    r["indicators"] = indicators.to_dict(ind, ind_cfg["output_decimals"])["indicators"]
    c = clock()
    spent["stage2_indicators"] += c - b
    try:
        last_bar = ind["last_completed_bar"]
        today = last_bar is not None and last_bar.date() == now.date()
        last_close = next((x.close for x in reversed(win["bars"]) if x.start == last_bar), None) \
            if last_bar else None
        r["last_completed_close"] = last_close
        if not dq_ok:
            return                         # classification only on trusted data
        bad = [f"{nm} {ind['indicators'][nm].status}" + (f" ({ind['indicators'][nm].detail})"
                                                          if ind['indicators'][nm].detail else "")
               for nm in names.values() if not ind["indicators"][nm].valid]
        if bad or last_close is None or not today:
            r["exclusion_stages"].append("indicators")
            r["reasons"].append("cannot classify: " + ("; ".join(bad) or "no completed bar today"))
            return
        vals = {key: ind["indicators"][nm].value for key, nm in names.items()}
        vals["close"] = last_close
        cls = classify(vals, sc, label)
        r["classification"] = cls
        mo = momentum(cls["classification"], r["price"].get("change_pct"),
                      ind["indicators"].get("relative_volume"), sc)
        r["momentum"] = mo
        if cls["classification"] == SIDEWAYS:
            r["exclusion_stages"].append("classification")
            r["reasons"] += cls["reasons"]
            return
        if mo["side"] is None:
            r["exclusion_stages"].append("momentum")
            r["reasons"] += cls["reasons"] + [t for t, rule in zip(mo["reasons"], mo["rules"])
                                              if not rule["pass"]]
            return
        side = res["side_eligibility"][mo["side"]]
        if side["status"] != eligibility.ELIGIBLE:
            if el_ok:                       # common checks passed; this side's own controls did not
                r["exclusion_stages"].append("trading_eligibility")
                r["reasons"] += [f"{mo['side']} not eligible: {f['check']} {f['state']}: {f['reason']}"
                                 for f in side["failed"]]
            return
        r["candidate"] = mo["side"]
        r["reasons"] = cls["reasons"] + mo["reasons"] + ["data quality ok",
                                                         f"{mo['side']} eligibility: all checks pass"]
        common = {c["check"]: c for c in res["trading_eligibility"]["checks"]}
        r["restrictions"] = [common["mis"]] + [c for c in side["controls"] if c["check"] == "surveillance"]
        if mo["side"] == SHORT:
            r["short_selling"] = next(c for c in side["controls"] if c["check"] == "short_selling")
    finally:
        spent["stage2_classification"] += clock() - c


def _elig_reason(c: dict) -> str:
    extra = ""
    if c.get("value") is not None or c.get("threshold") is not None:
        extra = f" (value {_r(c.get('value'))}, threshold {_r(c.get('threshold'))})"
    return f"not eligible: {c['check']} {c['status']}: {c['detail']}{extra}"


def _brief(r: dict, dec: int = 4) -> dict:
    p = r.get("price", {})
    ind = r.get("indicators", {})
    return {"symbol": r["symbol"], "instrument_key": r["instrument_key"],
            "change_pct": _r(p.get("change_pct"), dec), "last_price": p.get("last_price"),
            "classification": (r.get("classification") or {}).get("classification"),
            "efficiency_ratio": (next((v["value"] for k, v in ind.items() if k.startswith("efficiency")), None)),
            "relative_volume": (ind.get("relative_volume") or {}).get("value"),
            "candidate": r.get("candidate"),
            "data_quality": (r.get("data_quality") or {}).get("status"),
            "trading_eligibility": (r.get("trading_eligibility") or {}).get("status"),
            "long_eligibility": _side_of(r, LONG)["status"], "short_eligibility": _side_of(r, SHORT)["status"]}


def _side_of(r: dict, side: str) -> dict:
    return (r.get("side_eligibility") or {}).get(side) or NOT_ASSESSED


def _report(stocks, gainers, losers, now, sess, cal, provider, emits, cfg) -> dict:
    phase = sess["phase"]
    sc = cfg["scan"]
    recs = sorted(stocks.values(), key=lambda r: (r["symbol"] or "", r["instrument_key"] or ""))
    for r in recs:
        r["exclusion_stages"] = sorted(set(r["exclusion_stages"]), key=STAGE_ORDER.index)
        p = r["price"]
        p["change_pct_display"] = _r(p.get("change_pct"), 4)

    def cls_of(r):
        return (r.get("classification") or {}).get("classification")

    longs = sorted((r for r in recs if r.get("candidate") == LONG),
                   key=lambda r: (-r["price"]["change_pct"], r["symbol"] or "", r["instrument_key"]))
    shorts = sorted((r for r in recs if r.get("candidate") == SHORT),
                    key=lambda r: (r["price"]["change_pct"], r["symbol"] or "", r["instrument_key"]))
    assessed = [r for r in recs if "data_quality" in r]
    unusable = [r for r in assessed if r["data_quality"]["status"] != quality.OK]
    frac = len(unusable) / len(assessed) if assessed else 1.0
    problems = []
    day_status = cal.day_status(now.date())
    if day_status != "trading_day":
        problems.append(f"today is {day_status}: entries need a verified regular trading day")
    if phase != "open":
        problems.append(f"market phase {phase}: entries only during the open session")
    if not assessed:
        problems.append("no stock reached stage 2")
    elif frac > sc["max_unusable_fraction"]:
        problems.append(f"{len(unusable)} of {len(assessed)} assessed stocks failed data quality "
                        f"({frac:.0%} > {sc['max_unusable_fraction']:.0%})")
    status = "degraded" if problems else "ok"
    by_key = {r["instrument_key"]: r for r in recs}

    def ranked(lst, field):
        return [dict(_brief(by_key[g["instrument_key"]]), rank=i,
                     not_a_candidate_reason=None if by_key[g["instrument_key"]].get("candidate")
                     else "; ".join(by_key[g["instrument_key"]]["reasons"][:3]) or "not shortlisted")
                for i, g in enumerate(lst, 1)]

    out = {
        "as_of": now.isoformat(timespec="seconds"), "phase": phase, "day_status": day_status,
        "source": provider.name,
        "data_label": SYNTHETIC_LABEL if provider.name == "replay:synthetic" else REAL_REPLAY_LABEL,
        "status": status, "entries_allowed": status == "ok", "problems": problems,
        "config_version": cfg["version"], "code_version": __version__,
        "emits_zero_volume_bars": emits,
        "declaration_source": A.declaration(provider, cfg)[1],
        "summary": {"stocks": len(recs), "assessed": len(assessed), "unusable": len(unusable),
                    "top_gainers": len(gainers), "top_losers": len(losers),
                    "trending_up": sum(1 for r in recs if cls_of(r) == TRENDING_UP),
                    "trending_down": sum(1 for r in recs if cls_of(r) == TRENDING_DOWN),
                    "sideways": sum(1 for r in recs if cls_of(r) == SIDEWAYS),
                    "long_candidates": len(longs), "short_candidates": len(shorts),
                    "long_eligible": sum(1 for r in assessed if _side_of(r, LONG)["status"] == eligibility.ELIGIBLE),
                    "short_eligible": sum(1 for r in assessed if _side_of(r, SHORT)["status"] == eligibility.ELIGIBLE),
                    "excluded": sum(1 for r in recs if not r.get("candidate"))},
        "top_gainers": ranked(gainers, "gainer_rank"),
        "top_losers": ranked(losers, "loser_rank"),
        "trending_up": [_brief(r) for r in recs if cls_of(r) == TRENDING_UP],
        "trending_down": [_brief(r) for r in recs if cls_of(r) == TRENDING_DOWN],
        "sideways": [_brief(r) for r in recs if cls_of(r) == SIDEWAYS],
        "long_candidates": longs,
        "short_candidates": shorts,
        "excluded": [{"symbol": r["symbol"], "instrument_key": r["instrument_key"],
                      "stages": r["exclusion_stages"], "reasons": r["reasons"],
                      "long_eligibility": _side_of(r, LONG), "short_eligibility": _side_of(r, SHORT)}
                     for r in recs if not r.get("candidate")],
        "stocks": recs,
    }
    ref = getattr(provider, "reference", None)
    if ref is not None:
        out["reference_dataset"] = ref.identity()
    return out


def config_hash(cfg: dict) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True).encode("utf-8")).hexdigest()


def write_audit(report: dict, cfg: dict, runtime_dir: Path, now: datetime,
                dataset: dict | None) -> tuple[Path, str]:
    """Full scan + exact configuration, atomically, for reproducibility.
    Returns (path, status): "new", "identical_existing" (duplicate run, nothing written)
    or "new_suffixed" (same name held a different record, which is kept)."""
    h = config_hash(cfg)
    folder = runtime_dir / "scans" / now.strftime("%Y-%m-%d")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{now:%H%M}-{report['source'].replace(':', '-')}-{h[:8]}.json"
    doc = dict(report, config=cfg, config_sha256=h, dataset=dataset)
    text = json.dumps(doc, indent=1, default=str, sort_keys=True)
    wanted = path
    path, status = _claim(path, text)
    if status == "identical_existing":
        return path, status
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return path, "new" if path == wanted else "new_suffixed"


def _claim(path: Path, text: str) -> tuple[Path, str]:
    """Duplicate runs: an identical existing record is reused (idempotent); a different
    record under the same name is kept and the new one gets a numbered suffix."""
    n, cand = 1, path
    while cand.exists():
        try:
            if cand.read_text(encoding="utf-8") == text:
                return cand, "identical_existing"
        except OSError:
            pass
        n += 1
        cand = path.with_name(f"{path.stem}-{n}{path.suffix}")
    return cand, "new"


def compact(report: dict) -> dict:
    """CLI view: everything except the per-stock audit records."""
    return {k: v for k, v in report.items() if k != "stocks"}
