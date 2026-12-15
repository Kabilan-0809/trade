"""Assess stocks: data quality + trading eligibility, one code path for live
and replay. The only source-specific input is the evidence about how the
source represents intervals without trades (`emits_zero_volume_bars`)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .. import corporate_actions as CA
from .. import window
from ..clock import Calendar, session
from ..marketdata import daily
from ..marketdata.history import HistoryCache
from ..marketdata.provider import MarketDataProvider
from . import eligibility, quality
from . import restrictions as R


def declaration(provider: MarketDataProvider, cfg: dict) -> tuple[bool | None, str]:
    """(emits_zero_volume_bars, where it came from). How the source represents
    intervals without trades:
    - a replay provider: ONLY the dataset's recorded provenance
      (`manifest`), never this machine's config;
    - a live provider: the config entry for its exact name
      (`quality.provider_emits_zero_volume_bars`, e.g. {"upstox": true});
      providers not listed are None (unknown).
    The value only changes how an ABSENT bar is read (true: missing data;
    false: no trade; None: unknown). Bars the source returned are classified
    from their own OHLC and volume, whatever the value."""
    prov = getattr(provider, "provenance", None)
    if prov is not None:
        return prov["declarations"]["emits_zero_volume_bars"], \
            "manifest" + (" (old synthetic format)" if prov.get("legacy") else "")
    if provider.name.startswith("replay"):
        return None, "none (replay without provenance)"
    by_provider = cfg["quality"].get("provider_emits_zero_volume_bars") or {}
    return by_provider.get(provider.name), f"config:{provider.name}"


def reference_for(provider: MarketDataProvider, m: dict, now: datetime, today: list) -> dict | None:
    """Point-in-time reference facts when the replay was given --reference
    (attached as `provider.reference`); None otherwise (behaviour unchanged)."""
    store = getattr(provider, "reference", None)
    if store is None:
        return None
    from ..reference import limits
    done = [b for b in today if b.complete and b.end <= now]
    return limits.resolve(store, m, now, done)


def restriction_cfg(cfg: dict) -> dict:
    return dict(R.DEFAULTS, **(cfg.get("restrictions") or {}))


def prepare_daily(provider: MarketDataProvider, key: str, dwin: dict, now: datetime, cal: Calendar,
                  cfg: dict) -> dict:
    """Corporate-action resolution for the daily window (before any use of it).
    Adjusted bars and previous close replace the raw ones only when every event is a
    supported type with a verified factor and no unexplained jump remains. The cache
    itself is never changed. Idempotent."""
    if "corporate_actions" in dwin:
        return dwin
    rc = restriction_cfg(cfg)
    decl, src, as_of = CA.declaration(provider, key)
    res = CA.resolve(decl, src, as_of, dwin.get("expected") or [], now.date())
    bars = CA.adjust_daily(dwin["bars"], res)
    res = CA.check_gaps(res, bars, None, now.date(), rc["max_unexplained_gap_pct"])
    if res["status"] == CA.ADJUSTED:
        dwin = dict(dwin, bars=bars, previous_close=daily.previous_close(bars, now.date(), cal))
    return dict(dwin, corporate_actions=res)


def emits_zero_volume_bars(provider: MarketDataProvider, cfg: dict) -> bool | None:
    return declaration(provider, cfg)[0]


def assess_members(members: list[dict], cache: HistoryCache, provider: MarketDataProvider,
                   now: datetime, cal: Calendar, cfg: dict) -> dict:
    phase = session(now, cal)["phase"]
    emits, emits_from = declaration(provider, cfg)
    keys = [m["instrument_key"] for m in members if m.get("instrument_key")]
    quotes = provider.quotes(keys, now) if keys else {}
    results = [assess_one(m, cache, provider, now, cal, cfg, phase, emits,
                          quotes.get(m.get("instrument_key")))[0] for m in members]
    return {"as_of": now.isoformat(timespec="seconds"), "phase": phase,
            "source": provider.name, "emits_zero_volume_bars": emits, "declaration_source": emits_from,
            "config_version": cfg["version"], "summary": summarise(results), "results": results}


def assess_one(m: dict, cache: HistoryCache, provider: MarketDataProvider, now: datetime,
               cal: Calendar, cfg: dict, phase: str, emits: bool | None, q,
               dwin: dict | None = None) -> tuple[dict, dict | None]:
    """Quality + eligibility for one member. Returns (result, window or None)."""
    key = m.get("instrument_key")
    rc = restriction_cfg(cfg)
    if not key:
        ca = CA.resolve(None, "none: no instrument key", None, [], now.date())
        elig, side = _decide(m, provider, [], {"bars": [], "expected": []}, None, {"expected": 0}, now,
                             cfg, rc, reference_for(provider, m, now, []), ca)
        return ({"symbol": m.get("symbol"), "instrument_key": None, "series": m.get("series"),
                 "data_quality": {"status": "no_data", "failed": ["no_data"],
                                  "checks": [{"check": "instrument_key", "status": "fail",
                                              "detail": "no broker instrument key"}]},
                 "trading_eligibility": elig, "side_eligibility": side,
                 "candidate_ready": False, "long_ready": False, "short_ready": False}, None)
    win = window.build(cache, provider, key, now, cal, cfg)
    if dwin is None:
        dwin = window.daily_window(cache, key, now, cal, cfg)
    dwin = prepare_daily(provider, key, dwin, now, cal, cfg)
    ca = dwin["corporate_actions"]
    if ca["status"] == CA.ADJUSTED:
        win = dict(win, bars=CA.adjust_candles(win["bars"], ca))
    dq = quality.assess(win, q, now, phase, cfg["quality"], emits)
    today = [b for b in win["bars"] if b.start.date() == now.date()]
    first_open = next((b.open for b in today if b.complete), None)
    ca = CA.check_gaps(ca, dwin["bars"], first_open, now.date(), rc["max_unexplained_gap_pct"])
    ref = reference_for(provider, m, now, today)
    elig, side = _decide(m, provider, today, dwin, q, dq["intervals"]["counts"], now, cfg, rc, ref, ca)
    dq_ok = dq["status"] == quality.OK
    out = {"symbol": m.get("symbol"), "instrument_key": key, "series": m.get("series"),
           "data_quality": dq, "trading_eligibility": elig, "side_eligibility": side,
           "corporate_actions": {k: v for k, v in ca.items() if k != "factors"},
           "price_basis": ca["price_basis"],
           "candidate_ready": dq_ok and elig["status"] == eligibility.ELIGIBLE,
           "long_ready": dq_ok and side[R.LONG]["status"] == eligibility.ELIGIBLE,
           "short_ready": dq_ok and side[R.SHORT]["status"] == eligibility.ELIGIBLE}
    if ref is not None:
        out["reference"] = ref
    return out, win


def _decide(m, provider, today, dwin, q, counts, now, cfg, rc, ref, ca) -> tuple[dict, dict]:
    """Common eligibility (existing checks + series source + MIS + corporate actions)
    and the separate long / short decisions (surveillance per side; short selling)."""
    facts, fsrc, fas_of = R.declared_facts(provider, m.get("instrument_key"))
    series = R.series_info(provider, m, now, rc, cfg["eligibility"]["allowed_series"])
    elig = eligibility.assess(m, today, dwin, q, counts, now, cfg["eligibility"], ref, series,
                              [R.mis(facts, fsrc, fas_of), CA.control(ca)], price_source=provider.name)
    surv = R.surveillance(facts, fsrc, fas_of)
    side = R.sides(elig, {R.LONG: [surv[R.LONG]],
                          R.SHORT: [surv[R.SHORT], R.short_selling(facts, fsrc, fas_of)]})
    return elig, side


def summarise(results: list[dict]) -> dict:
    dq: dict[str, int] = {}
    el: dict[str, int] = {}
    reasons: dict[str, int] = {}
    for r in results:
        dq[r["data_quality"]["status"]] = dq.get(r["data_quality"]["status"], 0) + 1
        el[r["trading_eligibility"]["status"]] = el.get(r["trading_eligibility"]["status"], 0) + 1
        for f in r["trading_eligibility"]["failed"]:
            reasons[f] = reasons.get(f, 0) + 1
    return {"stocks": len(results), "data_quality": dq, "trading_eligibility": el,
            "eligibility_failures": dict(sorted(reasons.items())),
            "candidate_ready": sum(1 for r in results if r["candidate_ready"]),
            "long_ready": sum(1 for r in results if r.get("long_ready")),
            "short_ready": sum(1 for r in results if r.get("short_ready"))}


def brief(result: dict) -> dict:
    """Same record with only non-passing checks (the audit file keeps everything)."""
    out = dict(result)
    for part in ("data_quality", "trading_eligibility"):
        p = dict(result[part])
        p["checks"] = [c for c in p.get("checks", []) if c["status"] not in ("pass",)]
        out[part] = p
    return out


def write_audit(report: dict, runtime_dir: Path, now: datetime) -> Path:
    folder = runtime_dir / "audit"
    folder.mkdir(parents=True, exist_ok=True)
    tag = report["source"].replace(":", "-")
    path = folder / f"quality-{now:%Y%m%d-%H%M}-{tag}.json"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    tmp.replace(path)
    return path
