"""Cash-equity readiness audit (read only).

What this module does:
- Reports, for each control needed to trade NSE cash equities intraday (long
  and short) or to backtest that, what exists in the code. The report covers
  the data source, whether the data is current or historical, whether it was
  tested with real data, whether it fails closed and what remains to build.
- Probes the local files (universe snapshot, Upstox instrument master,
  history cache, calendar, permission registry, reference datasets) so that
  coverage numbers come from what is on disk, not from memory.

What this module does not do:
- It never downloads anything and never writes a file.
- It changes no rule. The facts in `CONTROLS` are the audit of 2026-12-03,
  with evidence pointers. Where the files change, the dynamic parts update.

Statuses (one per control):
  implemented_verified    IMPLEMENTED AND VERIFIED   code exists and was checked
                          against real data (scope stated in `tested_with_real_data`)
  implemented_unverified  IMPLEMENTED BUT UNVERIFIED code exists; not checked with
                          real data, or the check failed or is incomplete
  missing                 MISSING                    no code (whatever the data source)
  blocked_by_permission   BLOCKED BY PERMISSION      code exists; its only data source
                          needs written permission or a licence that is not recorded
  not_applicable          NOT APPLICABLE             outside the agreed scope

The overall status is READY only when every critical control is
implemented_verified or not_applicable. It can never be READY while a
critical control is unresolved.
"""

from __future__ import annotations

import gzip
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from .clock import IST, TRADING_DAY, CALENDAR_UNVERIFIED, Calendar

AUDIT_DATE = "2026-12-03"
VERIFIED, UNVERIFIED, MISSING, BLOCKED, NA = (
    "implemented_verified", "implemented_unverified", "missing", "blocked_by_permission",
    "not_applicable")
LABELS = {
    VERIFIED: "IMPLEMENTED AND VERIFIED",
    UNVERIFIED: "IMPLEMENTED BUT UNVERIFIED",
    MISSING: "MISSING",
    BLOCKED: "BLOCKED BY PERMISSION",
    NA: "NOT APPLICABLE",
}
RESOLVED = frozenset({VERIFIED, NA})
LIVE, BACKTEST = "live_intraday", "backtest"
AREAS = ("eligibility", "historical_data", "backtest", "risk")
UPSTOX_INTRADAY_FROM = date(2022, 1, 1)     # documented (SYSTEM_CAPABILITIES 5.1), not tested at depth
RESTRICTION_WORDS = ("mis", "intraday", "short", "asm", "gsm", "surveil", "margin", "leverage", "ban")
NOT_RESTRICTIONS = frozenset({"short_name"})   # the security's short name, not a short-selling flag


def _c(id, area, name, status, critical_for, implementation, data_source, timeliness,
       tested_with_real_data, fails_closed, remaining, evidence, facts=(), assumptions=(),
       source_status=None):
    return {"id": id, "area": area, "name": name, "status": status,
            "critical_for": list(critical_for), "implementation": implementation,
            "data_source": data_source, "source_status": source_status, "data_timeliness": timeliness,
            "tested_with_real_data": tested_with_real_data, "fails_closed": fails_closed,
            "remaining": remaining, "evidence": evidence,
            "verified_facts": list(facts), "assumptions": list(assumptions)}


# The audit itself. Each entry is a code or document fact with its evidence.
CONTROLS = [
    # ---------------------------------------------------------------- eligibility
    _c("series_current", "eligibility", "Series eligibility (EQ only; BE, RR and others fail), current session",
       UNVERIFIED, [LIVE],
       "live: series from the Upstox instrument file, used only with a fetch record (NSE.meta.json, SHA-256 "
       "checked) showing a download on the session date at or after restrictions.series_master_fresh_after "
       "(06:30 IST); the key must be in the file, its ISIN and symbol must match the universe, and its series "
       "must equal the universe snapshot's. Missing, stale or conflicting information fails (Stage 1.3)",
       "Upstox instrument file + its fetch record; universe snapshot for the cross-check", "current",
       "the cross-check matched for all 501 members on 2026-12-03 (one day; not proof of permanent agreement). "
       "The file on disk has no fetch record, so live series currently fail as UNKNOWN",
       {"value": "yes", "detail": "missing, stale, conflicting or unmapped series fail the common check"},
       "run `instruments refresh` (writes the fetch record) on each session day before live use; observe the "
       "agreement over many sessions",
       "nse_trader/scanner/restrictions.py verify_current_series; brokers/upstox/instruments.py read_meta",
       facts=["the index list holds 495 EQ, 3 BE (HEGRAPHITE, HFCL, STLTECH) and 3 RR (BAGMANE, BIRET, EMBASSY) members",
              "in the Upstox instrument master cached 2026-12-03, instrument_type equals the index list's series for "
              "all 501 members"],
       assumptions=["that the instrument master's instrument_type is the series the stock trades in that day "
                    "(observed on one day only, not documented by Upstox)",
                    "that Upstox publishes the day's file by 06:30 IST (documented as around 06:00)"]),
    _c("series_point_in_time", "eligibility", "Series eligibility, point in time (replay and backtest)",
       BLOCKED, [BACKTEST],
       "reference store (`--reference`) supplies the series in force at 09:15 of the replayed session; "
       "an absent record makes the series unknown and the check fails",
       "none: candidate NSE files (CM security master from 2024-07-08, sec_bhavdata_full from 2020) need written "
       "permission", "historical",
       "no: synthetic fixtures only",
       {"value": "yes", "detail": "without a reference dataset, a real replay takes the series from today's "
                                  "snapshot (a known point-in-time error, listed in historical_data)"},
       "a permitted or licensed source of daily series per security; an importer for its format",
       "nse_trader/reference/store.py, limits.py; SYSTEM_CAPABILITIES 5.5, 10.7",
       source_status="BLOCKED BY PERMISSION"),
    _c("surveillance_asm_gsm", "eligibility", "Surveillance restrictions (ASM / GSM / ESM stages)",
       BLOCKED, [LIVE, BACKTEST],
       "per-side control (Stage 1.3): unknown status fails both sides; \"none\" passes; a listed stage is "
       "interpreted through a rule table (restriction text and a separate long/short effect). Every rule in the "
       "table is unverified (no NSE circular recorded), so a listed stock fails closed on both sides",
       "none for real data: NSE ASM/GSM lists and sec_list Remarks need written permission; Upstox has no field. "
       "Synthetic datasets declare it by construction",
       "none", "synthetic declarations only",
       {"value": "yes", "detail": "UNKNOWN and UNVERIFIED block the side"},
       "a permitted source; each rule verified from the current NSE circular before it can allow a trade",
       "nse_trader/scanner/restrictions.py surveillance, SURVEILLANCE_RULES",
       facts=["the Upstox instrument master cached 2026-12-03 has no surveillance field "
              "(see instrument_master.restriction_fields_found)"],
       source_status="BLOCKED BY PERMISSION"),
    _c("circuit_live_fixed_band", "eligibility",
       "Circuit limits, current session, stocks without derivatives (fixed bands)",
       VERIFIED, [LIVE],
       "eligibility check `circuit`: band from the live quote's lower/upper_circuit_limit; proximity rule; "
       "unknown fails because require_circuit_data is true",
       "Upstox full quote (live)", "current",
       "yes, one session: on 2026-12-03 the Upstox limits equalled NSE's published PricRg for the next session "
       "for the stocks compared (SYSTEM_CAPABILITIES 5.5)",
       {"value": "yes", "detail": "a missing or unreadable band fails the check"},
       "repeat the comparison on more sessions and stocks, including a band-change day",
       "nse_trader/scanner/eligibility.py; nse_trader/brokers/upstox/marketdata.py:149-150",
       facts=["the comparison used one day; band changes during a session were not observed"]),
    _c("circuit_live_dynamic", "eligibility",
       "Circuit limits, current session, cash stocks that have derivatives (dynamic ranges, blocker B1)",
       UNVERIFIED, [LIVE],
       "the same check reads the same quote fields",
       "Upstox full quote (live)", "current",
       "partly: on 2026-12-03 RELIANCE's fields equalled NSE's starting range; whether Upstox updates them "
       "when NSE widens the range intraday is not established",
       {"value": "no", "detail": "a stale starting range would pass; live scanning stays blocked instead "
                                 "(SYSTEM_CAPABILITIES 10.7 B1)"},
       "verify in market hours on a widening day, or fail these stocks closed live (needs a point-in-time list "
       "of stocks with derivatives, which does not exist)",
       "SYSTEM_CAPABILITIES 10.7 B1; nse_trader/scanner/scan.py LIVE_BLOCKED"),
    _c("circuit_historical", "eligibility", "Circuit limits, historical sessions (replay and backtest)",
       BLOCKED, [BACKTEST],
       "reference store with point-in-time bands (published by 09:15; corrections after the open make the "
       "security unknown); stocks with derivatives fail unless a complete widening record exists",
       "none: NSE CM security master (absolute PricRg, from 2024-07-08) and sec_list (band %, from 2020) need "
       "written permission; NSE DAL is licensed; Upstox has no history",
       "historical", "no: synthetic fixtures only",
       {"value": "yes", "detail": "every real-replay stock fails `circuit` (no bands)"},
       "permission or licence recorded by the user; importer; data from 2024-07-08 only (earlier sessions stay "
       "unknown by policy)",
       "nse_trader/reference/; SYSTEM_CAPABILITIES 5.5, 10.6 item 3, 10.7",
       source_status="BLOCKED BY PERMISSION"),
    _c("short_selling", "eligibility", "Short-selling restrictions (intraday cash shorts)",
       UNVERIFIED, [LIVE, BACKTEST],
       "short-side control (Stage 1.3): only a recorded \"allowed\" passes; unknown or not allowed blocks the "
       "short side without blocking an otherwise eligible long",
       "none identified for real data: no Upstox field or endpoint found; the regulatory rules have not been "
       "read from a current SEBI/NSE circular in this project. Synthetic datasets declare it",
       "none", "synthetic declarations only",
       {"value": "yes", "detail": "every real short is blocked (UNKNOWN)"},
       "read the current rules (SEBI/NSE circulars, Upstox product terms); find a per-stock source",
       "nse_trader/scanner/restrictions.py short_selling",
       assumptions=["retail intraday short selling of EQ-series stocks is generally possible when squared off "
                    "the same day; BE (trade-for-trade) cannot be shorted intraday. Both unverified here"]),
    _c("mis_availability", "eligibility", "Upstox intraday product (MIS / product I) availability per stock",
       UNVERIFIED, [LIVE],
       "common control (Stage 1.3): only a recorded \"allowed\" passes; unknown blocks both long and short",
       "none verified for real data: the instrument master has no MIS or margin field; an Upstox margin endpoint "
       "has not been researched. Synthetic datasets declare it", "none", "synthetic declarations only",
       {"value": "yes", "detail": "every real stock is blocked for intraday (UNKNOWN)"},
       "find a documented Upstox source of per-stock intraday availability; verify it live (read only)",
       "nse_trader/scanner/restrictions.py mis; data/instruments/NSE.json.gz",
       facts=["no instrument-master field name contains mis, intraday, short, margin, leverage, asm, gsm or ban "
              "(see instrument_master)"]),
    _c("corporate_actions", "eligibility", "Corporate actions (splits, bonuses, demergers, rights)",
       BLOCKED, [BACKTEST, LIVE],
       "guard (Stage 1.3): a declaration must cover the whole calculation window. Split and bonus events with a "
       "verified factor are adjusted in memory only (cache unchanged); demergers, rights, dividends, mergers, "
       "other types and unverified factors are unresolved; an open beyond 20 % of the previous close with no "
       "verified event is a suspected event. Unresolved and unknown block both sides; an unresolved stock is "
       "not ranked",
       "none for real data: candidate NSE MCP get_corporate_actions is interactive only (storage and simulation "
       "use need written permission). Synthetic datasets declare none by construction", "historical",
       "synthetic only",
       {"value": "yes", "detail": "real data has no declaration, so every real stock fails as UNKNOWN"},
       "a permitted source with complete coverage; a decision on dividends (unresolved today)",
       "nse_trader/corporate_actions.py; scanner/assess.py prepare_daily",
       source_status="BLOCKED BY PERMISSION"),
    _c("liquidity_price", "eligibility", "Price, liquidity and turnover filters",
       VERIFIED, [LIVE, BACKTEST],
       "eligibility checks min_price, avg_daily_traded_value, avg_daily_volume, current_traded_value, "
       "no_trade_fraction",
       "Upstox daily and intraday candles", "current and historical (cache)",
       "one stock (RELIANCE) live on 2026-12-03; hand-calculated offline tests",
       {"value": "yes", "detail": "unknown values fail (e.g. current traded value before 09:45)"},
       "run over the whole universe with real data",
       "nse_trader/scanner/eligibility.py; tests/test_quality.py"),
    _c("data_quality", "eligibility", "Data quality (missing, stale, invalid bars; zero-volume rule)",
       VERIFIED, [LIVE, BACKTEST],
       "quality.classify_intervals; provider declaration emits_zero_volume_bars (config 0.6.0)",
       "Upstox candles and quotes", "current and historical",
       "yes: Upstox's zero-volume bars observed live on 2026-12-03 (SYSTEM_CAPABILITIES 9.2)",
       {"value": "yes", "detail": "unknown intervals fail quality"},
       "none for this milestone",
       "nse_trader/scanner/quality.py; SYSTEM_CAPABILITIES 9.2"),
    _c("index_instruments", "eligibility", "Series and circuit eligibility for NSE indices",
       NA, [],
       "indices are context only (breadth, regime); they are not traded, so no eligibility applies",
       "-", "-", "-", {"value": "n/a", "detail": "not a tradable instrument"}, "none",
       "docs/ARCHITECTURE.md 0"),
    _c("fo_widening", "eligibility", "F&O contracts and F&O range-widening history",
       NA, [],
       "F&O is out of scope (2026-12-03). Cash stocks with derivatives stay fail-closed where their "
       "range is unknown (see circuit_live_dynamic and circuit_historical)",
       "-", "-", "-", {"value": "n/a", "detail": "out of scope"}, "none", "SYSTEM_CAPABILITIES 10.7"),

    # ---------------------------------------------------------------- backtest prerequisites
    _c("pit_universe", "backtest", "Point-in-time universe (dated Nifty 500 constituents)",
       MISSING, [BACKTEST],
       "none: one current snapshot only",
       "none found: niftyindices.com publishes the current list only; NSE MCP has no constituents",
       "current only", "no", {"value": "no", "detail": "a backtest would use today's members (survivorship bias)"},
       "a dated constituent source (licensed) or a documented, accepted survivorship bias",
       "SYSTEM_CAPABILITIES 10.6 item 5"),
    _c("adjusted_prices", "backtest", "Corporate-action-adjusted prices",
       BLOCKED, [BACKTEST], "split and bonus adjustment with verified factors only, in memory (Stage 1.3)",
       "see corporate_actions", "historical", "synthetic tests only",
       {"value": "yes", "detail": "anything not adjustable blocks the stock"},
       "a permitted corporate-action source", "nse_trader/corporate_actions.py",
       assumptions=["Upstox does not document adjustment; the Stage 1.4 pilot (20 stocks, 9 events) observed "
                    "splits and bonuses back-adjusted as of the download date in daily and intraday candles, and "
                    "dividends and demergers not adjusted (docs/UPSTOX_V3_DATA_QUALIFICATION.md 4); the Stage 1.3 "
                    "guard still describes cached prices as unadjusted: a price-basis decision is pending"],
       source_status="BLOCKED BY PERMISSION"),
    _c("intraday_completeness", "backtest", "Intraday completeness (every session, every bar)",
       UNVERIFIED, [BACKTEST],
       "history cache validates sessions (complete / incomplete / invalid / empty) against the calendar grid",
       "Upstox historical candles (documented from Jan 2022)", "historical",
       "one stock (RELIANCE, 10 sessions); the universe is not downloaded",
       {"value": "yes", "detail": "incomplete sessions and unverified calendar years degrade the scan"},
       "a universe-wide `history prepare` (needs the user's go-ahead); verified calendars for every year",
       "nse_trader/marketdata/history.py; see historical_data"),
    _c("lookahead", "backtest", "Lookahead prevention",
       VERIFIED, [BACKTEST],
       "replay serves only bars complete by --now; future-bar mutation tests at seven decision points",
       "replay datasets", "historical",
       "synthetic data only (no real end-to-end replay with bands)",
       {"value": "yes", "detail": "forming and future bars are excluded"},
       "repeat the mutation test on a real replay once data exists; series and bands must be point in time "
       "(blocked, see above)",
       "SYSTEM_CAPABILITIES 9.1, 10.6"),
    _c("survivorship", "backtest", "Survivorship-bias prevention",
       MISSING, [BACKTEST], "none", "see pit_universe", "-", "no",
       {"value": "no", "detail": "not detected"}, "see pit_universe", "SYSTEM_CAPABILITIES 10.6 item 5"),
    _c("execution_model", "backtest", "Entry and exit execution assumptions (fill price, timing, square-off)",
       MISSING, [BACKTEST], "none: the scanner lists candidates, it does not trade", "-", "-", "no",
       {"value": "n/a", "detail": "nothing executes"},
       "an agreed fill model (next-bar open or worse, no fills beyond circuit, square-off time)",
       "SYSTEM_CAPABILITIES 10"),
    _c("costs", "backtest", "Brokerage, STT, exchange, SEBI, stamp duty and GST",
       MISSING, [BACKTEST, LIVE], "none", "Upstox tariff and statutory rates (not yet read or recorded)", "-", "no",
       {"value": "n/a", "detail": "no P&L exists"},
       "a versioned cost model with sources and effective dates; tests with hand-calculated contract notes",
       "SYSTEM_CAPABILITIES 10"),
    _c("slippage", "backtest", "Slippage and spread",
       MISSING, [BACKTEST], "none", "no bid/ask history (candles only)", "-", "no",
       {"value": "n/a", "detail": "no P&L exists"},
       "an agreed conservative model (e.g. by liquidity bucket); no tick or depth data is available",
       "SYSTEM_CAPABILITIES 10"),
    _c("short_feasibility", "backtest", "Short-selling feasibility in the backtest",
       UNVERIFIED, [BACKTEST], "short eligibility requires recorded permission and a passing surveillance "
       "rule (Stage 1.3); no real source exists", "see short_selling and surveillance_asm_gsm", "-", "no",
       {"value": "yes", "detail": "real shorts are blocked"},
       "point-in-time short eligibility, or a long-only first backtest", "see short_selling"),

    # ---------------------------------------------------------------- risk controls
    _c("paper_mode", "risk", "Paper mode only",
       VERIFIED, [LIVE, BACKTEST], "settings: any mode other than \"paper\" is a configuration error",
       "config/settings.json", "-", "offline tests",
       {"value": "yes", "detail": "a non-paper mode stops every command"}, "none", "nse_trader/config.py"),
    _c("kill_switch", "risk", "Kill-switch enforcement before new entries (runtime/KILL)",
       MISSING, [LIVE], "status reports whether runtime/KILL exists; nothing enforces it, because no "
       "engine or order path exists yet",
       "runtime/KILL", "current", "-",
       {"value": "n/a", "detail": "nothing trades yet"},
       "enforce it in the future engine before every new entry", "nse_trader/__main__.py cmd_status"),
    _c("position_sizing", "risk", "Position sizing", MISSING, [LIVE, BACKTEST], "none", "-", "-", "no",
       {"value": "n/a", "detail": "nothing trades"}, "a sizing rule from risk per trade and stop distance",
       "SYSTEM_CAPABILITIES 10"),
    _c("risk_limits", "risk", "Risk limits (per trade, per day, exposure, open positions)",
       MISSING, [LIVE, BACKTEST], "none", "-", "-", "no",
       {"value": "n/a", "detail": "nothing trades"},
       "limits agreed with the user, enforced in Python, never loosened automatically", "SYSTEM_CAPABILITIES 10"),
    _c("square_off", "risk", "Intraday square-off before the broker's cut-off",
       MISSING, [LIVE, BACKTEST], "none", "-", "-", "no", {"value": "n/a", "detail": "nothing trades"},
       "a square-off time before Upstox's auto square-off, independent of Claude being available",
       "docs/ARCHITECTURE.md 1"),
    _c("orders", "risk", "Broker order path", NA, [],
       "out of scope for this phase: no order code exists (paper only; live orders need the user's decision "
       "and a human confirmation step)", "-", "-", "-", {"value": "n/a", "detail": "no order code"}, "none",
       "CLAUDE.md Safety"),
]


# ------------------------------------------------------------------ probes

def _universe(paths, max_age_days: int, now: datetime) -> dict:
    from . import universe
    try:
        snap = universe.load(paths.universe_dir)
    except (universe.UniverseError, OSError) as e:
        return {"present": False, "detail": str(e), "members": []}
    series: dict[str, int] = {}
    for m in snap["members"]:
        series[m.get("series") or "unknown"] = series.get(m.get("series") or "unknown", 0) + 1
    return {"present": True, "index": snap["index"], "count": snap["count"], "fetched_at": snap["fetched_at"],
            "age": universe.age(snap, now, max_age_days), "series_counts": series,
            "point_in_time": False, "members": snap["members"]}


def _instrument_master(paths, members: list[dict]) -> dict:
    p = paths.instruments_nse
    if not p.exists():
        return {"present": False}
    try:
        rows = json.loads(gzip.decompress(p.read_bytes()))
    except (OSError, ValueError) as e:
        return {"present": True, "readable": False, "detail": f"{type(e).__name__}"}
    eq = {r["instrument_key"]: r for r in rows
          if isinstance(r, dict) and str(r.get("instrument_key", "")).startswith("NSE_EQ|")}
    fields = sorted({k for r in eq.values() for k in r})
    found = [f for f in fields if f not in NOT_RESTRICTIONS
             and any(w in part for part in f.lower().split("_") for w in RESTRICTION_WORDS)]
    agree = disagree = absent = 0
    for m in members:
        r = eq.get(m.get("instrument_key") or "")
        if r is None:
            absent += 1
        elif r.get("instrument_type") == m.get("series"):
            agree += 1
        else:
            disagree += 1
    modified = datetime.fromtimestamp(p.stat().st_mtime, IST)
    return {"present": True, "readable": True, "file_modified_at": modified.isoformat(timespec="minutes"),
            "nse_eq_rows": len(eq), "fields": fields, "restriction_fields_found": found,
            "series_vs_universe": {"agree": agree, "disagree": disagree, "not_in_master": absent}}


def _coverage(paths, cal: Calendar, members: list[dict], interval: int, now: datetime) -> dict:
    from .marketdata.history import HistoryCache, CacheError
    cache = HistoryCache(paths.history_dir, "real")
    out = {"cache_root": "data/history", "members": len(members), "intraday_interval_minutes": interval}
    per_symbol, unreadable = [], []
    counts = {"intraday": 0, "daily": 0}
    for m in members:
        key = m.get("instrument_key")
        if not key:
            continue
        row = {"symbol": m["symbol"], "instrument_key": key}
        any_cached = False
        for kind, iv in (("intraday", interval), ("daily", None)):
            try:
                s = cache.summary(key, iv)
            except CacheError as e:
                unreadable.append(f"{m['symbol']} {kind}: {type(e).__name__}")
                continue
            if not s["cached"]:
                continue
            any_cached = True
            counts[kind] += 1
            row[kind] = {"date_range": s["date_range"], "sessions": s["sessions"], "by_status": s["by_status"],
                         "sources": s["sources"], **_missing_sessions(cache, key, iv, s, cal)}
        if any_cached:
            per_symbol.append(row)
    out.update({"with_intraday": counts["intraday"], "with_daily": counts["daily"],
                "without_any": len(members) - len(per_symbol), "per_symbol": per_symbol,
                "unreadable": unreadable})
    return out


def _missing_sessions(cache, key, interval, summary, cal: Calendar) -> dict:
    """Weekdays inside the cached range that the calendar calls trading days but the cache lacks."""
    if not summary["date_range"]:
        return {"missing_sessions": [], "calendar_unverified_days": 0}
    have = set(cache.sessions(key, interval))
    d, end = date.fromisoformat(summary["date_range"][0]), date.fromisoformat(summary["date_range"][1])
    missing, unverified = [], 0
    while d <= end:
        st = cal.day_status(d)
        if st == TRADING_DAY and d.isoformat() not in have:
            missing.append(d.isoformat())
        elif st == CALENDAR_UNVERIFIED:
            unverified += 1
        d += timedelta(days=1)
    return {"missing_sessions": missing, "calendar_unverified_days": unverified}


def _calendar(cal: Calendar, now: datetime) -> dict:
    years = {str(y): cal.year_status(y) for y in range(UPSTOX_INTRADAY_FROM.year, now.year + 2)}
    return {"years": years, "verified_years": [y for y, s in years.items() if s == "verified"],
            "note": "verified = cross-checked with the NSE circular; provider = Upstox holiday API only"}


def _permissions(paths, now: datetime) -> dict:
    from .reference import permissions
    try:
        reg = permissions.Registry.load(paths.permissions_registry)
    except permissions.RegistryError as e:
        return {"present": True, "readable": False, "detail": str(e), "valid_records": 0}
    valid = [r for r in reg.summary(now) if r["state"] == "valid"]
    return {"present": reg.present, "readable": True, "records": len(reg.records), "valid_records": len(valid),
            "problems": reg.problems,
            "note": "read only: permission records are created only by the user, from evidence the user holds"}


def _reference(paths) -> dict:
    root = paths.reference_dir
    sets = []
    if root.exists():
        for d in sorted(p for p in root.iterdir() if p.is_dir()):
            kind = None
            try:
                kind = json.loads((d / "manifest.json").read_text(encoding="utf-8")).get("kind")
            except (OSError, ValueError):
                pass
            sets.append({"name": d.name, "kind": kind})
    return {"root": "data/reference", "datasets": sets,
            "licensed": sum(1 for s in sets if s["kind"] == "licensed")}


def _history_provenance(paths) -> dict:
    p = paths.history_dir / "manifest.json"
    if not p.exists():
        return {"present": False}
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"present": True, "readable": False}
    prov = m.get("provenance") or {}
    return {"present": True, "readable": True, "kind": m.get("kind"), "provider": prov.get("provider"),
            "declarations": prov.get("declarations"), "adopted": prov.get("adopted")}


def _series_master(paths, scanner_cfg: dict, now: datetime) -> dict:
    """Freshness of the live series source, by the same function the eligibility check uses."""
    from .scanner import restrictions as R
    m = R.load_master(paths.instruments_nse)
    rc = dict(R.DEFAULTS, **(scanner_cfg.get("restrictions") or {}))
    fr = R.master_freshness(m["meta"], m["problem"], now, rc["series_master_fresh_after"])
    state = {"fresh": R.VERIFIED, "unknown": R.UNKNOWN}.get(fr["status"], R.UNVERIFIED)
    return {"file": "data/instruments/NSE.json.gz", "nse_eq_rows": len(m["index"]),
            "fetch_record": m["meta"] is not None, "fresh_after": rc["series_master_fresh_after"],
            "freshness": fr, "state": state,
            "effect": "live series pass only with a fresh file" if state != R.VERIFIED
            else "live series can be verified per stock (mapping and universe cross-check still apply)"}


class _Probe:
    """A stand-in data source, so the probe calls the real decision functions."""
    def __init__(self, name):
        self.name, self.manifest, self._meta = name, None, {}


def _restriction_sources(now: datetime) -> dict:
    """What each per-stock control decides today for live data and real replays
    (no stock data needed: these sources declare nothing for any stock)."""
    from . import corporate_actions as CA
    from .scanner import restrictions as R
    rows = []
    for name, applies, effect in (
            ("mis", "long and short", "blocks long and short intraday"),
            ("surveillance", "long and short (separate effect per side)", "blocks the side"),
            ("short_selling", "short only", "blocks shorts; longs unaffected"),
            ("corporate_actions", "long and short", "blocks long and short; not ranked if unresolved")):
        row = {"control": name, "applies_to": applies, "effect_when_not_verified": effect,
               "synthetic_replay": "declared per instrument by the dataset manifest (generator v4)"}
        for label, src_name in (("live", "upstox"), ("real_replay", "replay:real")):
            prov = _Probe(src_name)
            facts, src, as_of = R.declared_facts(prov, "probe")
            if name == "mis":
                c = R.mis(facts, src, as_of)
            elif name == "short_selling":
                c = R.short_selling(facts, src, as_of)
            elif name == "surveillance":
                c = R.surveillance(facts, src, as_of)[R.LONG]
            else:
                decl, csrc, cas = CA.declaration(prov, "probe")
                c = CA.control(CA.resolve(decl, csrc, cas, [], now.date()))
            row[label] = {"state": c["state"], "passes": c["status"] == "pass", "detail": c["detail"],
                          "source": c["source"]}
        rows.append(row)
    rules = [{"classification": k, "restriction": v["restriction"], "effect": v["effect"],
              "verified": v["verified"], "source": v["source"]} for k, v in R.SURVEILLANCE_RULES.items()]
    return {"controls": rows, "surveillance_rules": rules,
            "corporate_actions": {"supported_types": sorted(CA.SUPPORTED),
                                  "adjustment": "verified factor only, in memory; the cache is never changed",
                                  "unresolved": "every other type (demerger, rights, dividend, merger, ...), "
                                                "unverified factors, unexplained jumps"}}


# ------------------------------------------------------------------ assembly

def _apply_dynamic(controls: list[dict], probes: dict) -> None:
    """Make statuses follow what is on disk, never looser than the audit."""
    by = {c["id"]: c for c in controls}
    cov = probes["coverage"]
    full = cov["members"] and cov["with_intraday"] == cov["members"] and cov["with_daily"] == cov["members"]
    if not full:
        by["intraday_completeness"]["status"] = UNVERIFIED if cov["with_intraday"] else MISSING
    if probes["permissions"].get("valid_records", 0) == 0 or probes["reference"]["licensed"] == 0:
        for cid in ("series_point_in_time", "circuit_historical"):
            if by[cid]["status"] in (VERIFIED, UNVERIFIED):
                by[cid]["status"] = BLOCKED
    if probes["instrument_master"].get("restriction_fields_found"):
        by["mis_availability"]["remaining"] += ("; restriction-like fields now exist in the instrument master: "
                                                + ", ".join(probes["instrument_master"]["restriction_fields_found"]))
    if probes["universe"].get("age", {}).get("status") != "fresh":
        by["series_current"]["status"] = UNVERIFIED


def _decision(controls: list[dict], scope: str) -> dict:
    relevant = [c for c in controls if scope in c["critical_for"]]
    open_ = [c for c in relevant if c["status"] not in RESOLVED]
    by_status = {LABELS[s]: sum(1 for c in open_ if c["status"] == s) for s in (UNVERIFIED, MISSING, BLOCKED)}
    return {"status": "NOT READY" if open_ else "READY", "critical_controls": len(relevant),
            "unresolved": len(open_), "unresolved_by_status": by_status,
            "unresolved_ids": [c["id"] for c in open_]}


def historical_facts(probes: dict) -> dict:
    """The historical-data audit: what is verified on disk vs documented vs assumed."""
    cov = probes["coverage"]
    cal = probes["calendar"]
    unverified_years = [y for y, s in cal["years"].items() if s != "verified"]
    return {
        "verified_on_disk": [
            f"{cov['with_intraday']} of {cov['members']} universe members have cached "
            f"{cov['intraday_interval_minutes']}-minute bars; {cov['with_daily']} have cached daily bars; "
            f"{cov['without_any']} have nothing",
            f"calendar years without a verified NSE calendar: {', '.join(unverified_years) or 'none'}",
            f"permission registry present: {probes['permissions'].get('present')}; valid records: "
            f"{probes['permissions'].get('valid_records', 0)}",
            f"licensed reference datasets: {probes['reference']['licensed']}",
            "the universe is a single current snapshot (no dated constituents)",
        ],
        "documented_not_verified": [
            "Upstox historical minute candles from January 2022 (pilot: confirmed on 20 stocks, >= 99.84 % "
            "complete per sampled month); daily candles documented from January 2000 but most pilot stocks start "
            "in 2003 (SYSTEM_CAPABILITIES 5.3a); only RELIANCE is stored in the cache",
            "NSE CM security master with absolute price ranges from 2024-07-08; sec_list band % from 2020 "
            "(probed 2026-12-03, files deleted; storage needs written permission)",
        ],
        "assumptions_and_unknowns": [
            "Upstox corporate-action adjustment is undocumented; observed on a 20-stock pilot only: splits and "
            "bonuses adjusted as of the download date, dividends and demergers not (UPSTOX_V3_DATA_QUALIFICATION 4)",
            "whether Upstox returns every historical minute bar including zero-volume ones for older years: "
            "unknown (verified for recent sessions only)",
            "historical circuit limits for stocks with derivatives cannot be reconstructed: no source records "
            "intraday widening",
            "absolute circuit limits before 2024-07-08 cannot be reconstructed reliably from band % alone "
            "(base price and rounding rules unverified); policy: unknown",
        ],
        "answers": {
            "coverage_per_symbol": "see coverage.per_symbol (cached members only)",
            "daily_and_intraday_sufficient": False,
            "corporate_actions_adjusted": "unknown",
            "historical_constituents_available": False,
            "historical_circuit_limits_reconstructable": "not without permission; never for derivative stocks; "
                                                         "not before 2024-07-08",
            "provenance_and_permissions_adequate": "provenance yes (dataset manifest); permissions no "
                                                   "(no registry record)",
        },
    }


def audit(paths, scanner_cfg: dict, now: datetime) -> dict:
    cal = Calendar.load(paths.holidays)
    uni = _universe(paths, int(scanner_cfg["universe"]["max_age_days"]), now)
    members = uni.pop("members", [])
    probes = {
        "universe": uni,
        "instrument_master": _instrument_master(paths, members),
        "coverage": _coverage(paths, cal, members, int(scanner_cfg["indicators"]["interval_minutes"]), now),
        "calendar": _calendar(cal, now),
        "permissions": _permissions(paths, now),
        "reference": _reference(paths),
        "history_provenance": _history_provenance(paths),
        "series_master": _series_master(paths, scanner_cfg, now),
        "restriction_sources": _restriction_sources(now),
    }
    controls = [dict(c, verified_facts=list(c["verified_facts"]), assumptions=list(c["assumptions"]),
                     critical_for=list(c["critical_for"]), fails_closed=dict(c["fails_closed"]))
                for c in CONTROLS]
    _apply_dynamic(controls, probes)
    for c in controls:
        c["status_label"] = LABELS[c["status"]]
        c["critical"] = bool(c["critical_for"])
    live, back = _decision(controls, LIVE), _decision(controls, BACKTEST)
    overall = "NOT READY" if "NOT READY" in (live["status"], back["status"]) else "READY"
    counts = {LABELS[s]: sum(1 for c in controls if c["status"] == s) for s in LABELS}
    return {
        "audit_date": AUDIT_DATE, "scope": "NSE cash equities (Nifty 500) and NSE indices; intraday long and "
                                           "short; F&O out of scope; no scanning, paper or real orders",
        "overall": {"status": overall, "live_intraday": live, "backtest": back,
                    "rule": "READY only when every critical control is IMPLEMENTED AND VERIFIED or NOT "
                            "APPLICABLE; READY would still need the user's recorded decision"},
        "status_labels": LABELS, "status_counts": counts, "controls": controls,
        "historical_data": historical_facts(probes), "probes": probes,
        "document": "docs/CASH_EQUITY_READINESS_AUDIT.md",
    }
