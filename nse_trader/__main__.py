"""Command line entry point: python -m nse_trader <command> [options].

Every command prints one JSON envelope to stdout:
  {"ok", "command", "as_of", "data", "warnings", "errors"}
Exit codes: 0 success, 1 a valid "no" (unhealthy / stale / nothing found), 2 error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path

from . import __version__
from .clock import IST, Calendar, ClockError, now_ist, parse_ist, session
from .config import (ConfigError, load_scanner_settings, load_settings, market_data_settings,
                     project_paths)
from .marketdata import factory
from .marketdata.freshness import candle_freshness, quote_freshness
from .marketdata.provider import ProviderError

EXIT_OK, EXIT_NO, EXIT_ERROR = 0, 1, 2
COMMAND_NAMES = ["clock", "status", "md-health", "quote", "candles", "instruments", "universe", "calendar", "daily", "history", "synthetic",
                 "indicators", "quality", "scan", "replay-session", "reference", "readiness", "qualify", "acquire", "mis", "strategy",
                 "portfolio", "risk", "simulator", "backtest", "feed", "paper", "desk"]


def _emit(command: str, as_of, data=None, warnings=None, errors=None, exit_code=None) -> int:
    errors = errors or []
    envelope = {
        "ok": not errors,
        "command": command,
        "as_of": as_of.isoformat(timespec="seconds"),
        "data": data or {},
        "warnings": warnings or [],
        "errors": errors,
    }
    print(json.dumps(envelope, indent=2))
    if errors:
        return EXIT_ERROR
    return EXIT_OK if exit_code is None else exit_code


def _calendar_warnings(snapshot: dict) -> list[str]:
    status = snapshot["calendar_status"]
    year = snapshot["date"][:4]
    out = []
    if status == "provider":
        out.append(f"NSE holiday calendar for {year} comes from the Upstox holiday API "
                   "and has not been cross-checked with the NSE circular")
    elif status != "verified":
        out.append(f"NSE holiday calendar for {year} is {status}; "
                   "is_trading_day ignores holidays not in config/nse_holidays.json")
    if snapshot.get("special_session"):
        sp = snapshot["special_session"]
        out.append(f"special session today: {sp.get('name')} {sp.get('open')}-{sp.get('close')} IST "
                   "(not modelled as a regular session)")
    return out


def _context(now):
    paths = project_paths()
    settings, warnings = load_settings(paths)
    snap = session(now, Calendar.load(paths.holidays))
    return paths, settings, snap, warnings + _calendar_warnings(snap)


def cmd_clock(args, now) -> int:
    paths = project_paths()
    snap = session(now, Calendar.load(paths.holidays))
    return _emit("clock", now, snap, _calendar_warnings(snap))


def cmd_status(args, now) -> int:
    from .verification import live_verification
    paths, settings, snap, warnings = _context(now)
    md = market_data_settings(settings)
    kill = paths.kill_switch.exists()
    if kill:
        warnings.append("kill switch is ON (runtime/KILL exists)")
    data = {
        "version": __version__,
        "mode": settings["mode"],
        "kill_switch": kill,
        "clock": snap,
        "capabilities": COMMAND_NAMES,
        "broker": None,
        "market_data": {
            "provider": md["provider"],
            "token_present": bool(os.environ.get("UPSTOX_ACCESS_TOKEN", "").strip()),
            "instrument_file": paths.instruments_nse.exists(),
            "live_verification": live_verification(md["provider"]),
        },
    }
    return _emit("status", now, data, warnings)


def cmd_md_health(args, now) -> int:
    paths, settings, snap, warnings = _context(now)
    provider = factory.build_provider(market_data_settings(settings))
    health = provider.health(now)
    return _emit("md-health", now, health.to_dict(), warnings,
                 exit_code=EXIT_OK if health.healthy else EXIT_NO)


def _live_note(provider_name: str) -> str:
    """Past verification evidence for live data (SYSTEM_CAPABILITIES 9.2), never current health."""
    from .verification import live_data_note
    return live_data_note(provider_name)


def _replay(args):
    """ReplayProvider for --replay DIR, or None for the live provider."""
    if not getattr(args, "replay", None):
        return None
    from .marketdata.replay import ReplayProvider
    root = Path(args.replay)
    if not root.is_dir():
        raise ValueError(f"replay dataset {root} does not exist")
    return ReplayProvider.open(root)


LIVE_FO_CIRCUIT = (
    "live circuit check is unverified for F&O stocks: Upstox circuit fields matched NSE's F&O "
    "STARTING range on 2026-12-03 and it is not established whether they follow intraday "
    "widening (mandatory blocker, SYSTEM_CAPABILITIES 10.7); do not treat a live 'circuit' "
    "pass for an F&O stock as verified")


def _attach_reference(args, rp, paths) -> list[str]:
    """--reference DIR: attach a point-in-time reference dataset to a replay.
    Permissions are checked against the real clock, not --now."""
    if not getattr(args, "reference", None):
        return []
    if rp is None:
        raise ValueError("--reference needs --replay: reference data is for replays only")
    from .reference import permissions, store
    reg = permissions.Registry.load(paths.permissions_registry)
    root = Path(args.reference)
    if not root.is_dir():
        raise ValueError(f"reference dataset {root} does not exist")
    rp.reference = store.open_for_replay(root, rp.cache.kind, reg, now_ist())
    out = [f"permission registry: {p}" for p in reg.problems]
    if rp.reference.kind == "synthetic":
        out.append("SYNTHETIC REFERENCE DATA: series and price bands are not NSE data")
    return out


def _provider(args, md):
    rp = _replay(args)
    return rp if rp is not None else factory.build_provider(md)


def _data_warnings(provider) -> list[str]:
    if provider.name == "replay:synthetic":
        return ["SYNTHETIC DATA: not NSE market data"]
    if provider.name.startswith("replay"):
        return []
    return [_live_note(provider.name)]


def _keys_from_args(args, paths) -> tuple[dict[str, str], list[str]]:
    """Return ({label: instrument_key}, warnings)."""
    if args.keys:
        return {k: k for k in args.keys.split(",") if k}, []
    rp = _replay(args)
    if rp is not None and rp.manifest.get("instruments"):
        by_symbol = {i["symbol"].upper(): i["instrument_key"] for i in rp.manifest["instruments"]}
        wanted = [x.strip().upper() for x in args.symbols.split(",") if x.strip()]
        return ({x: by_symbol[x] for x in wanted if x in by_symbol},
                [f"symbol not in replay dataset: {x}" for x in wanted if x not in by_symbol])
    from .brokers.upstox import instruments
    rows = instruments.load(paths.instruments_nse)
    mapping, missing = instruments.resolve_keys(rows, args.symbols.split(","))
    return mapping, [f"symbol not found in NSE_EQ: {s}" for s in missing]


def cmd_quote(args, now) -> int:
    paths, settings, snap, warnings = _context(now)
    md = market_data_settings(settings)
    labels, w = _keys_from_args(args, paths)
    warnings += w
    provider = _provider(args, md)
    warnings += _data_warnings(provider)
    quotes = provider.quotes(list(labels.values()), now)
    out, any_stale = [], False
    for label, key in labels.items():
        q = quotes.get(key)
        if q is None:
            warnings.append(f"no quote returned for {label} ({key})")
            any_stale = True
            continue
        fresh = quote_freshness(q, now, snap["phase"], md["quote_max_age_seconds"])
        any_stale |= fresh["status"] in ("stale", "no_timestamp")
        out.append({"label": label, **q.to_dict(), "freshness": fresh})
    data = {"phase": snap["phase"], "quotes": out}
    return _emit("quote", now, data, warnings, exit_code=EXIT_NO if any_stale or not out else EXIT_OK)


def cmd_candles(args, now) -> int:
    paths, settings, snap, warnings = _context(now)
    md = market_data_settings(settings)
    labels, w = _keys_from_args(args, paths)
    warnings += w
    if len(labels) != 1:
        return _emit("candles", now, errors=["give exactly one --symbol or --key"])
    label, key = next(iter(labels.items()))
    provider = _provider(args, md)
    warnings += _data_warnings(provider)
    if args.from_date:
        frm = date.fromisoformat(args.from_date)
        to = date.fromisoformat(args.to_date) if args.to_date else now.date()
        candles = provider.historical_candles(key, args.interval, frm, to, now)
        fresh = None
    else:
        candles = provider.intraday_candles(key, args.interval, now)
        fresh = candle_freshness(candles, args.interval, now, snap["phase"], md["candle_grace_seconds"])
    shown = candles[-args.last:] if args.last else candles
    data = {
        "label": label, "instrument_key": key, "interval_minutes": args.interval,
        "count": len(candles), "freshness": fresh,
        "candles": [c.to_dict() for c in shown],
    }
    stale = fresh is not None and fresh["status"] == "stale"
    return _emit("candles", now, data, warnings, exit_code=EXIT_NO if stale or not candles else EXIT_OK)


def cmd_instruments(args, now) -> int:
    from .brokers.upstox import instruments
    paths = project_paths()
    if args.action == "refresh":
        size = instruments.download(paths.instruments_nse, fetched_at=now_ist())
        return _emit("instruments", now, {"file": str(paths.instruments_nse), "bytes": size,
                                          "fetch_record": str(instruments.meta_path(paths.instruments_nse))})
    if not args.symbols:
        return _emit("instruments", now, errors=["find needs --symbols"])
    rows = instruments.load(paths.instruments_nse)
    found = {s.upper(): instruments.find(rows, s) for s in args.symbols.split(",")}
    nothing = not any(found.values())
    return _emit("instruments", now, {"matches": found}, exit_code=EXIT_NO if nothing else EXIT_OK)


def _universe_summary(snap: dict, now, max_age_days: int) -> dict:
    from . import universe
    return {
        "index": snap["index"], "source": snap.get("source"), "fetched_at": snap["fetched_at"],
        "age": universe.age(snap, now, max_age_days), "sha256": snap["sha256"],
        "count": snap["count"], "mapped": snap.get("mapped"), "unmapped": snap.get("unmapped", []),
    }


def cmd_universe(args, now) -> int:
    from . import universe
    from .brokers.upstox import instruments
    paths = project_paths()
    cfg, warnings = load_scanner_settings(paths)
    ucfg = cfg["universe"]
    if args.action in ("refresh", "import"):
        if args.action == "import":
            if not args.file:
                return _emit("universe", now, errors=["import needs --file <path to ind_nifty500list.csv>"])
            path = os.path.abspath(args.file)
            with open(path, "rb") as fh:
                raw = fh.read()
            source = f"file:{os.path.basename(path)}"
            warnings.append("imported file: no permission for storing NSE/NSE Indices content is "
                            "recorded in config/data_permissions.json; both sites' terms restrict "
                            "storage without written permission")
        else:
            from .reference import permissions
            reg = permissions.Registry.load(paths.permissions_registry)
            warnings += [f"permission registry: {p}" for p in reg.problems]
            raw, source = universe.fetch(universe.source_status(reg, now))
        isin_map = instruments.keys_by_isin(instruments.load(paths.instruments_nse))
        snap = universe.build_snapshot(raw, source, now, isin_map, ucfg)
        universe.save(snap, raw, paths.universe_dir)
        data = _universe_summary(snap, now, ucfg["max_age_days"])
        data["config_version"] = cfg["version"]
        return _emit("universe", now, data, warnings + snap["warnings"])
    snap = universe.load(paths.universe_dir)
    data = _universe_summary(snap, now, ucfg["max_age_days"])
    data["config_version"] = cfg["version"]
    warnings += snap.get("warnings", [])
    if args.symbols:
        want = {s.strip().upper() for s in args.symbols.split(",") if s.strip()}
        data["members"] = [m for m in snap["members"] if m["symbol"] in want]
        absent = sorted(want - {m["symbol"] for m in data["members"]})
        if absent:
            warnings.append(f"not in {snap['index']}: {', '.join(absent)}")
    if data["age"]["status"] != "fresh":
        warnings.append(f"universe is {data['age']['status']} "
                        f"({data['age']['age_days']} days; max {ucfg['max_age_days']}); refresh it")
        return _emit("universe", now, data, warnings, exit_code=EXIT_NO)
    return _emit("universe", now, data, warnings)


def cmd_calendar(args, now) -> int:
    from . import calendar_sync
    paths = project_paths()
    warnings: list[str] = []
    if args.action == "refresh":
        from .brokers.upstox import calendar as upstox_calendar
        normalised = upstox_calendar.normalise_nse(upstox_calendar.fetch_holidays())
        doc = json.loads(paths.holidays.read_text(encoding="utf-8")) if paths.holidays.exists() else {}
        doc, updated, warnings = calendar_sync.merge(doc, normalised, now)
        if updated:
            calendar_sync.write(paths.holidays, doc)
        summary = {y: {"holidays": len(normalised[int(y)]["holidays"]),
                       "special_sessions": len(normalised[int(y)]["special_sessions"])} for y in updated}
        return _emit("calendar", now, {"updated_years": updated, "summary": summary,
                                       "source": calendar_sync.SOURCE}, warnings)
    cal = Calendar.load(paths.holidays)
    start = date.fromisoformat(args.date) if args.date else now.date()
    days = []
    for i in range(args.days):
        d = date.fromordinal(start.toordinal() + i)
        days.append({"date": d.isoformat(), "weekday": d.strftime("%a"),
                     "day_status": cal.day_status(d), "calendar_status": cal.year_status(d.year),
                     "holiday": cal.holiday_name(d), "special_session": cal.special_sessions.get(d)})
    unusable = sorted({x["date"][:4] for x in days if x["calendar_status"] not in ("verified", "provider")})
    if unusable:
        warnings.append(f"calendar not usable for {', '.join(unusable)}: weekdays are calendar_unverified")
    return _emit("calendar", now, {"days": days}, warnings,
                 exit_code=EXIT_NO if unusable else EXIT_OK)


def cmd_daily(args, now) -> int:
    from .marketdata import daily
    paths, settings, snap, warnings = _context(now)
    md = market_data_settings(settings)
    labels, w = _keys_from_args(args, paths)
    warnings += w
    if len(labels) != 1:
        return _emit("daily", now, errors=["give exactly one --symbols or --keys"])
    label, key = next(iter(labels.items()))
    frm = date.fromisoformat(args.from_date)
    to = date.fromisoformat(args.to_date) if args.to_date else now.date()
    provider = _provider(args, md)
    warnings += _data_warnings(provider)
    bars = provider.daily_candles(key, frm, to, now)
    prev = daily.previous_close(bars, now.date(), Calendar.load(paths.holidays))
    if prev["status"] != daily.OK:
        warnings.append(f"previous close {prev['status']}: {prev['detail']}")
    data = {"label": label, "instrument_key": key, "count": len(bars),
            "previous_close": prev, "bars": [b.to_dict() for b in bars]}
    return _emit("daily", now, data, warnings,
                 exit_code=EXIT_OK if prev["status"] == daily.OK else EXIT_NO)


def cmd_history(args, now) -> int:
    from . import window
    from .marketdata.history import HistoryCache
    paths, settings, snap, warnings = _context(now)
    cfg, w = load_scanner_settings(paths)
    warnings += w
    cal = Calendar.load(paths.holidays)
    if args.action == "prepare":
        if args.replay:
            return _emit("history", now, errors=["prepare downloads real data; --replay is not allowed"])
        if args.universe:
            from . import universe
            snapu = universe.load(paths.universe_dir)
            keys = [m["instrument_key"] for m in snapu["members"] if m.get("instrument_key")]
        else:
            labels, w = _keys_from_args(args, paths)
            warnings += w
            keys = list(labels.values())
        if not keys:
            return _emit("history", now, errors=["no instruments: give --symbols, --keys or --universe"])
        provider = factory.build_provider(market_data_settings(settings))
        warnings.append(_live_note(provider.name))
        out = window.prepare(provider, HistoryCache(paths.history_dir, "real"), keys, now, cal, cfg)
        failed = [k for k, r in out["results"].items() if r["errors"]]
        warnings += out["warnings"]
        return _emit("history", now, out, warnings, exit_code=EXIT_NO if failed else EXIT_OK)
    if args.universe:
        return _emit("history", now, errors=["show needs --symbols or --keys"])
    rp = _replay(args)
    cache = rp.cache if rp is not None else HistoryCache(paths.history_dir, "real")
    labels, w = _keys_from_args(args, paths)
    warnings += w
    data = {label: {"intraday": cache.summary(key, cfg["indicators"]["interval_minutes"]),
                    "daily": cache.summary(key, None)} for label, key in labels.items()}
    if rp is not None:
        warnings += _data_warnings(rp)
    return _emit("history", now, {"cache_root": str(cache.root), "kind": cache.kind,
                                  "datasets": data}, warnings)


def cmd_synthetic(args, now) -> int:
    from . import synthetic
    paths = project_paths()
    name = args.name
    if not name or any(c in name for c in "/\\:."):
        return _emit("synthetic", now, errors=["--name must be a simple folder name"])
    root = paths.synthetic_dir / name
    if paths.history_dir.resolve() in root.resolve().parents:
        return _emit("synthetic", now, errors=["refusing to write synthetic data under data/history"])
    scenarios = tuple(args.scenarios.split(",")) if args.scenarios else synthetic.SCENARIOS
    manifest = synthetic.generate(root, name, args.seed, date.fromisoformat(args.end),
                                  Calendar.load(paths.holidays), args.sessions,
                                  args.daily_sessions, scenarios, args.size)
    data = {"root": str(root), "kind": "synthetic", "seed": args.seed,
            "intraday_sessions": manifest["intraday_sessions"],
            "instruments": [{"symbol": i["symbol"], "instrument_key": i["instrument_key"],
                             "scenario": i["scenario"]} for i in manifest["instruments"]]}
    return _emit("synthetic", now, data, ["SYNTHETIC DATA: not NSE market data"]
                 + manifest["calendar_warnings"])


def cmd_indicators(args, now) -> int:
    from . import indicators, window
    from .marketdata.history import HistoryCache
    paths, settings, snap, warnings = _context(now)
    cfg, w = load_scanner_settings(paths)
    warnings += w
    labels, w = _keys_from_args(args, paths)
    warnings += w
    if not labels:
        return _emit("indicators", now, errors=["no instruments resolved"])
    provider = _provider(args, market_data_settings(settings))
    warnings += _data_warnings(provider)
    if provider.name.startswith("replay"):
        cache = provider.cache
    else:
        cache = HistoryCache(paths.history_dir, "real")
    cal = Calendar.load(paths.holidays)
    out, any_incomplete = [], False
    for label, key in labels.items():
        win = window.build(cache, provider, key, now, cal, cfg)
        dwin = window.daily_window(cache, key, now, cal, cfg)
        res = indicators.compute(win["bars"], now, cfg["indicators"])
        any_incomplete |= win["status"] != "complete"
        decimals = cfg["indicators"]["output_decimals"]
        item = {"label": label, "instrument_key": key,
                "window": {k: v for k, v in win.items() if k != "bars"},
                "previous_close": dwin["previous_close"],
                "daily_missing": dwin["missing"],
                # indicators use the cache exactly as stored: never presented as adjusted
                "price_basis": "unadjusted (cached prices as stored; corporate actions are checked by "
                               "quality and scan, not applied here)",
                **indicators.to_dict(res, decimals)}
        if getattr(args, "series", False):
            # same window, same functions: each point is the indicator as of that bar's close
            item["series"] = indicators.series_to_dict(
                indicators.session_series(win["bars"], now, cfg["indicators"]), decimals)
        out.append(item)
        warnings += [f"{label}: window {p}" for p in win["problems"]]
    data = {"config_version": cfg["version"], "provider": provider.name,
            "lookback_sessions": cfg["history"]["lookback_sessions"], "results": out}
    unique = list(dict.fromkeys(warnings))
    return _emit("indicators", now, data, unique,
                 exit_code=EXIT_NO if any_incomplete else EXIT_OK)


def _members(args, paths, rp) -> tuple[list[dict], list[str]]:
    """Members with symbol, series and instrument key, from the replay manifest
    (synthetic) or the Nifty 500 universe snapshot."""
    warnings: list[str] = []
    if rp is not None and rp.manifest.get("instruments"):
        pool = [dict({"symbol": i["symbol"], "series": i.get("series"),
                      "instrument_key": i["instrument_key"]},
                     **({"isin": i["isin"]} if i.get("isin") else {}))
                for i in rp.manifest["instruments"]]
        source = "replay manifest"
    else:
        from . import universe
        pool = universe.load(paths.universe_dir)["members"]
        source = "Nifty 500 universe"
    if args.universe:
        return pool, warnings
    by_sym = {m["symbol"].upper(): m for m in pool}
    by_key = {m.get("instrument_key"): m for m in pool if m.get("instrument_key")}
    out = []
    if args.keys:
        for k in [x for x in args.keys.split(",") if x]:
            if k in by_key:
                out.append(by_key[k])
            else:
                out.append({"symbol": None, "series": None, "instrument_key": k})
                warnings.append(f"{k} not in the {source}: series unknown")
    else:
        for sym in [x.strip().upper() for x in args.symbols.split(",") if x.strip()]:
            if sym in by_sym:
                out.append(by_sym[sym])
            else:
                warnings.append(f"{sym} not in the {source}")
    return out, warnings


def cmd_quality(args, now) -> int:
    from .marketdata.history import HistoryCache
    from .scanner import assess
    paths, settings, snap, warnings = _context(now)
    cfg, w = load_scanner_settings(paths)
    warnings += w
    rp = _replay(args)
    if args.universe and rp is None:
        return _emit("quality", now, errors=[
            "quality --universe needs --replay: live universe-wide candle requests are the "
            "scanner's job (two-stage design)"])
    warnings += _attach_reference(args, rp, paths)
    members, w = _members(args, paths, rp)
    warnings += w
    if not members:
        return _emit("quality", now, errors=["no instruments resolved"])
    provider = rp if rp is not None else factory.build_provider(market_data_settings(settings))
    warnings += _data_warnings(provider)
    if rp is None:
        warnings.append(LIVE_FO_CIRCUIT)
        from .scanner import restrictions
        provider.series_master = restrictions.load_master(paths.instruments_nse)
    cache = provider.cache if rp is not None else HistoryCache(paths.history_dir, "real")
    report = assess.assess_members(members, cache, provider, now, Calendar.load(paths.holidays), cfg)
    audit = assess.write_audit(report, paths.runtime, now)
    data = dict(report, audit_file=str(audit))
    if args.brief:
        data["results"] = [assess.brief(r) for r in report["results"]]
    return _emit("quality", now, data, warnings)


def cmd_scan(args, now) -> int:
    from .scanner import scan
    paths, settings, snap, warnings = _context(now)
    cfg, w = load_scanner_settings(paths)
    warnings += w
    rp = _replay(args)
    if rp is None:
        return _emit("scan", now, errors=[scan.LIVE_BLOCKED])
    warnings += _attach_reference(args, rp, paths)
    args.universe = not (args.symbols or args.keys)
    members, w = _members(args, paths, rp)
    warnings += w + _data_warnings(rp)
    if not members:
        return _emit("scan", now, errors=["no instruments resolved"])
    timings: dict = {}
    try:
        report = scan.run_scan(members, rp.cache, rp, now, Calendar.load(paths.holidays), cfg, timings)
    except scan.ScanError as e:
        return _emit("scan", now, {"status": "invalid", "entries_allowed": False}, warnings,
                     errors=[f"invalid scan, no entries: {e}"])
    man = rp.manifest or {}
    dataset = {"root": str(Path(args.replay)), "kind": man.get("kind"), "name": man.get("name"),
               "seed": man.get("seed"), "generator_version": man.get("generator_version"),
               "end_date": man.get("end_date")}
    if rp.reference is not None:
        dataset["reference"] = rp.reference.identity()
    audit, audit_state = scan.write_audit(report, cfg, paths.runtime, now, dataset)
    data = report if args.full else scan.compact(report)
    data = dict(data, audit_file=str(audit), audit_status=audit_state, dataset=dataset,
                timings_seconds={k: round(v, 4) for k, v in timings.items()})
    if audit_state == "identical_existing":
        warnings.append(f"duplicate scan: identical record already saved as {audit.name}")
    elif audit_state == "new_suffixed":
        warnings.append(f"a different scan record already used this name; saved as {audit.name}")
    warnings += [f"scan degraded: {p}" for p in report["problems"]]
    return _emit("scan", now, data, warnings,
                 exit_code=EXIT_OK if report["status"] == "ok" else EXIT_NO)


def cmd_replay_session(args, now) -> int:
    from . import session_replay as SR
    from .scanner import scan
    paths, settings, snap, warnings = _context(now)
    cfg, w = load_scanner_settings(paths)
    warnings += w
    rp = _replay(args)
    if rp is None:
        return _emit("replay-session", now, errors=["--replay DIR is required: " + scan.LIVE_BLOCKED])
    warnings += _attach_reference(args, rp, paths)
    day = date.fromisoformat(args.date) if args.date else \
        date.fromisoformat((rp.manifest or {}).get("end_date", ""))
    args.universe = not (args.symbols or args.keys)
    members, w = _members(args, paths, rp)
    warnings += w + _data_warnings(rp)
    if not members:
        return _emit("replay-session", now, errors=["no instruments resolved"])
    ident = SR.identity(rp, members, day, cfg, args.interval)
    name = (rp.manifest or {}).get("name") or Path(args.replay).name
    run_dir = paths.runtime / "replays" / f"{name}-{day:%Y%m%d}-{SR.sha(ident)[:10]}"
    summary = SR.run_session(members, rp, day, Calendar.load(paths.holidays), cfg, run_dir,
                             args.interval, fresh=args.fresh)
    data = {k: v for k, v in summary.items() if k != "per_point"} if not args.points else summary
    data = dict(data, run_dir=str(run_dir))
    invalid = summary["statuses"].get("invalid", 0)
    if invalid:
        warnings.append(f"{invalid} decision point(s) were invalid scans (no entries)")
    return _emit("replay-session", now, data, warnings, exit_code=EXIT_NO if invalid else EXIT_OK)


def cmd_reference(args, now) -> int:
    """permissions: validate and list the user's permission registry (read only).
    sources: automated-retrieval status of each universe source.
    check --dataset DIR: validate a reference dataset."""
    from . import universe
    from .reference import permissions, store
    paths = project_paths()
    reg = permissions.Registry.load(paths.permissions_registry)
    warnings = [f"permission registry: {p}" for p in reg.problems]
    if args.action == "permissions":
        data = {"registry": str(paths.permissions_registry), "present": reg.present,
                "records": reg.summary(now), "invalid": reg.problems,
                "note": "read only: permission records are created or changed only by the user, "
                        "from evidence the user holds"}
        return _emit("reference", now, data, warnings, exit_code=EXIT_NO if reg.problems else EXIT_OK)
    if args.action == "sources":
        status = universe.source_status(reg, now)
        data = {"universe_sources": status,
                "paused": [s["id"] for s in status if s["automated_retrieval"] == "paused"]}
        return _emit("reference", now, data, warnings)
    if not args.dataset:
        return _emit("reference", now, errors=["check needs --dataset DIR"])
    st = store.ReferenceStore.open(Path(args.dataset))
    report = st.check()
    data = {"dataset": st.identity(), "manifest": st.manifest, **report}
    if st.kind == "licensed":
        ok, why = reg.permits(st.manifest["permission_id"], "local_storage",
                              st.manifest["dataset_id"], now)
        data["storage_permission"] = {"permitted": ok, "detail": why}
        if not ok:
            warnings.append(f"storage not permitted at {now:%Y-%m-%d}: {why}")
    else:
        warnings.append("SYNTHETIC REFERENCE DATA: not NSE data")
    bad = report["problems"] or (st.kind == "licensed" and not data["storage_permission"]["permitted"])
    return _emit("reference", now, data, warnings, exit_code=EXIT_NO if bad else EXIT_OK)


def cmd_readiness(args, now) -> int:
    """Cash-equity readiness audit: read only, no downloads, changes no rule.
    Exit 1 (a valid "no") while any critical control is unresolved."""
    from . import readiness
    paths = project_paths()
    cfg, warnings = load_scanner_settings(paths)
    data = readiness.audit(paths, cfg, now)
    if data["overall"]["status"] != "READY":
        warnings.append("NOT READY: " + str(data["overall"]["live_intraday"]["unresolved"]) +
                        " critical controls unresolved for live intraday trading, " +
                        str(data["overall"]["backtest"]["unresolved"]) + " for backtesting "
                        "(docs/CASH_EQUITY_READINESS_AUDIT.md)")
    return _emit("readiness", now, data, warnings,
                 exit_code=EXIT_OK if data["overall"]["status"] == "READY" else EXIT_NO)


def _rel(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()

def _bytes_per_bar(paths) -> float:
    """Measured on the existing 5-minute history cache (bytes per stored bar)."""
    sizes = bars = 0
    for f in sorted((paths.history_dir / "5m").glob("*.json")):
        doc = json.loads(f.read_text(encoding="utf-8"))
        sizes += f.stat().st_size
        bars += sum(len(s.get("bars", [])) for s in doc.get("sessions", {}).values())
    if not bars:
        raise ValueError("no cached 5-minute bars to measure storage per bar")
    return sizes / bars

PILOT_LIMITS = ((1.0, 5), (60.0, 200), (1800.0, 1500))   # well inside Upstox's 50/s, 500/min, 2,000/30 min


def cmd_qualify(args, now) -> int:
    """Upstox V3 historical-data qualification pilot (Stage 1.4). `plan`: request
    estimate, no network. `run`: the pilot (live, read-only, about 400 requests;
    raw candles are not stored). `show`: the latest saved report."""
    from . import qualification as Q
    from . import universe
    from .brokers.upstox import instruments as I
    from .brokers.upstox.marketdata import DAILY_DATA_FLOOR, daily_windows
    paths, settings, snap, warnings = _context(now)
    folder = paths.runtime / "qualification"
    if args.action == "show":
        rep, path = Q.latest_report(folder)
        if rep is None:
            return _emit("qualify", now, {"report": None, "note": "no qualification report yet"}, warnings,
                         exit_code=EXIT_NO)
        body = {k: rep[k] for k in ("label", "format", "plan_name", "started_at", "finished_at", "requests",
                                    "selection_snapshot", "session_reference", "adjustment_summary",
                                    "raw_value_checks", "probes", "reference_files", "indices") if k in rep}
        body.update(Q.summary_view(rep), report_file=_rel(path, paths.root))
        body["full_download_estimate"] = Q.download_estimate(
            rep, len([m for m in universe.load(paths.universe_dir)["members"] if m.get("instrument_key")]),
            _bytes_per_bar(paths), now)
        return _emit("qualify", now, body, warnings)
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    windows = daily_windows(DAILY_DATA_FLOOR, now.date())
    n_stocks = len(plan["stocks"]) + sum(r["count"] for r in plan.get("selected_by_rule", []))
    estimate = Q.plan_requests(plan, n_stocks, len(windows))
    if args.action == "plan":
        return _emit("qualify", now, {"plan": plan["name"], "stocks": n_stocks, "requests": estimate,
                                      "daily_windows": [[f.isoformat(), t.isoformat()] for f, t in windows],
                                      "client_limits": PILOT_LIMITS}, warnings)
    md = market_data_settings(settings)
    if md["provider"] != "upstox":
        return _emit("qualify", now, errors=["the pilot qualifies Upstox V3; provider is not upstox"])
    provider = factory.build_provider(md, limits=PILOT_LIMITS)
    snapu = universe.load(paths.universe_dir)
    members = [m for m in snapu["members"] if m.get("instrument_key")]
    bod = I.load(paths.instruments_nse)
    derivatives = {r.get("underlying_key") for r in bod if r.get("segment") == "NSE_FO"
                   and r.get("instrument_type") == "FUT" and r.get("underlying_type") == "EQUITY"}
    clock = now_ist
    started = clock()
    quotes = provider.quotes([m["instrument_key"] for m in members], now)
    traded = {k: q.last_price * float(q.volume) for k, q in quotes.items() if q.volume}
    stocks = Q.select_stocks(plan, members, derivatives, traded)
    req = Q.Requests(provider, clock)
    cache_daily = {}
    from .marketdata.history import HistoryCache
    cache = HistoryCache(paths.history_dir, "real")
    for s in stocks:
        sess = cache.sessions(s["instrument_key"], None)
        bars = {}
        for d in sess:
            for b in cache.bars(s["instrument_key"], None, date.fromisoformat(d))[0]:
                bars[datetime.combine(b.day, time(0), IST)] = (b.open, b.high, b.low, b.close, float(b.volume))
        if bars:
            cache_daily[s["symbol"]] = bars
    cal = Calendar.load(paths.holidays)
    cal_days = {}
    d = date(now.year, 1, 1)
    while d < now.date():
        cal_days[d.isoformat()] = cal.day_status(d)
        d += timedelta(days=1)
    body = Q.run_pilot(provider, plan, stocks, now, req, windows, cache_daily, cal_days)
    ref_files = {}
    bod_index = I.series_index(bod)
    for name, url in (("mis", I.MIS_URL), ("suspended", I.SUSPENDED_URL)):
        try:
            rows, info = I.fetch_public(url)
            ref_files[name] = dict(info, fetched_at=clock().isoformat(timespec="seconds"),
                                   summary=Q.reference_file_summary(rows, members, bod_index),
                                   sample=[r for r in rows if r.get("segment") == "NSE_EQ"][:2],
                                   pilot_stocks_in_file=sorted(s["symbol"] for s in stocks
                                                               if any(r.get("instrument_key") == s["instrument_key"]
                                                                      for r in rows)))
        except (OSError, ValueError, ProviderError) as e:
            ref_files[name] = {"url": url, "error": f"{type(e).__name__}: {e}"}
    try:
        ref_files["bod_remote"] = I.head_info(I.NSE_URL)
    except OSError as e:
        ref_files["bod_remote"] = {"url": I.NSE_URL, "error": str(e)}
    meta, problem = I.read_meta(paths.instruments_nse)
    ref_files["bod_local"] = {"file": "data/instruments/NSE.json.gz", "rows": len(bod),
                              "fetch_record": meta, "fetch_record_problem": problem}
    finished = clock()
    ok = sum(1 for r in req.log if r.get("ok"))
    report = {"format": Q.REPORT_FORMAT, "label": "PILOT - not Nifty 500 readiness",
              "plan_name": plan["name"], "plan": plan, "provider": "upstox", "api": "V3 historical-candle",
              "started_at": started.isoformat(timespec="seconds"),
              "finished_at": finished.isoformat(timespec="seconds"),
              "requests": {"candle_requests": len(req.log), "ok": ok, "errors": len(req.log) - ok,
                           "quote_requests": (len(members) + 499) // 500,
                           "retries_used": getattr(getattr(provider, "client", None), "retries_used", None),
                           "client_limits": PILOT_LIMITS, "estimate": estimate,
                           "seconds": round((finished - started).total_seconds(), 1),
                           "error_codes": dict(Counter(r.get("code") for r in req.log if not r.get("ok")))},
              "selection_snapshot": {"quotes": len(quotes), "with_volume": len(traded),
                                     "derivative_underlyings_in_bod": len(derivatives),
                                     "measure": plan.get("liquidity_measure")},
              **body, "reference_files": ref_files, "request_log": req.log}
    path = Q.write_report(report, folder, started, plan["name"])
    out = {k: report[k] for k in ("label", "started_at", "finished_at", "requests", "session_reference",
                                  "adjustment_summary")}
    out.update(Q.summary_view(report), report_file=_rel(path, paths.root))
    warnings.append("pilot of 20 stocks; not evidence of Nifty 500 readiness")
    return _emit("qualify", now, out, warnings)


def _anomalies(paths) -> tuple[dict, str]:
    import hashlib
    raw = (paths.config_dir / "data_anomalies.json").read_bytes()
    return json.loads(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest()


def _dataset(paths, version: str | None):
    from .marketdata.datasets import Dataset
    base = paths.history_dir / "versions"
    versions = Dataset.versions(base)
    if version:
        if version not in versions:
            raise ValueError(f"dataset version {version!r} not found")
        return Dataset(base / version)
    return Dataset(base / versions[-1]) if versions else None


def cmd_acquire(args, now) -> int:
    """Stage 1.5 historical acquisition. plan (no network) | volume-basis (live,
    about 12 requests) | init (new dataset version) | run (live download, resumable)
    | status | verify (re-hash every validated file)."""
    import hashlib
    import shutil
    from . import acquisition as A
    from . import universe
    from .marketdata.datasets import Dataset, file_sha256
    paths, settings, snap, warnings = _context(now)
    cal = Calendar.load(paths.holidays)
    folder = paths.runtime / "acquisition"
    snapu = universe.load(paths.universe_dir)
    members = [m for m in snapu["members"] if m.get("instrument_key")]
    end = now.date() - timedelta(days=1)
    if args.action == "plan":
        rep_path = sorted((paths.runtime / "qualification").glob("upstox-v3-pilot-*.json"))
        spm = 21.0
        if rep_path:
            from . import qualification as Q
            spm = Q.download_estimate(json.loads(rep_path[-1].read_text(encoding="utf-8")), len(members),
                                      _bytes_per_bar(paths), now).get("sessions_per_month", spm)
        free = shutil.disk_usage(paths.history_dir).free
        body = A.plan(members, A.START, end, free, _bytes_per_bar(paths), spm)
        body["latest_version"] = (_dataset(paths, None) or type("x", (), {"version": None})).version
        body["universe"] = {k: snapu.get(k) for k in ("index", "fetched_at", "sha256", "count")}
        return _emit("acquire", now, body, warnings, exit_code=EXIT_OK if body["disk_ok"] else EXIT_NO)
    if args.action == "status":
        ds = _dataset(paths, args.version)
        if ds is None:
            return _emit("acquire", now, {"dataset": None, "note": "no dataset version yet"}, warnings,
                         exit_code=EXIT_NO)
        an, _ = _anomalies(paths)
        body = A.status(ds, an)
        body["dataset_root"] = _rel(ds.root, paths.root)
        body["versions"] = Dataset.versions(paths.history_dir / "versions")
        body["disk_free_bytes"] = shutil.disk_usage(paths.history_dir).free
        vb = sorted(folder.glob("volume-basis-*.json"))
        body["volume_basis_file"] = _rel(vb[-1], paths.root) if vb else None
        return _emit("acquire", now, body, warnings)
    if args.action == "verify":
        ds = _dataset(paths, args.version)
        if ds is None:
            return _emit("acquire", now, errors=["no dataset version"])
        ds.manifest()
        units = ds.unit_state()
        checked, bad, listing = 0, [], []
        for (key, month), r in sorted(units.items()):
            if r.get("status") != "validated":
                continue
            for iv, f in sorted(r["files"].items()):
                p = ds.root / f["file"]
                checked += 1
                sha = file_sha256(p) if p.exists() else None
                listing.append(f"{f['file']}:{sha}")
                if sha != f["sha256"]:
                    bad.append({"file": f["file"], "expected": f["sha256"], "actual": sha})
        body = {"dataset_version": ds.version, "files_checked": checked, "mismatches": bad[:100],
                "mismatch_count": len(bad),
                "dataset_checksum": hashlib.sha256("\n".join(listing).encode()).hexdigest(),
                "checksum_rule": "sha256 over sorted 'file:sha256' lines of every validated unit file"}
        return _emit("acquire", now, body, warnings, exit_code=EXIT_NO if bad else EXIT_OK)
    md = market_data_settings(settings)
    if md["provider"] != "upstox":
        return _emit("acquire", now, errors=["acquisition uses Upstox V3; provider is not upstox"])
    if args.action == "volume-basis":
        return _volume_basis(args, now, paths, members, folder, warnings, md)
    if args.action == "init":
        vb = sorted(folder.glob("volume-basis-*.json"))
        if not vb:
            return _emit("acquire", now, errors=["run 'acquire volume-basis' first: the volume basis must "
                                                 "be investigated and recorded before downloading"])
        vdoc = json.loads(vb[-1].read_text(encoding="utf-8"))
        an, an_sha = _anomalies(paths)
        volume_basis = dict(vdoc["classification"], evidence_file=_rel(vb[-1], paths.root),
                            evidence_sha256=file_sha256(vb[-1]), investigated_at=vdoc["at"])
        body = A.manifest_body(members, snapu, A.START, end, now, volume_basis, an, an_sha)
        ds = Dataset.create(paths.history_dir / "versions", A.VERSION_PREFIX, body)
        return _emit("acquire", now, {"dataset_version": ds.version, "dataset_root": _rel(ds.root, paths.root),
                                      "requested_range": body["requested_range"],
                                      "instruments": len(body["instruments"]),
                                      "price_basis": body["price_basis"],
                                      "volume_basis": volume_basis["classification"]}, warnings)
    # run
    from .brokers.upstox.token import TokenInfo
    ds = _dataset(paths, args.version)
    if ds is None:
        return _emit("acquire", now, errors=["no dataset version: run 'acquire init' first"])
    provider = factory.build_provider(md, limits=A.ACQ_LIMITS, backoff=A.ACQ_BACKOFF)
    stop_at = parse_ist(args.stop_at) if args.stop_at else TokenInfo.from_env().stop_at(now_ist())
    symbols = [s.strip().upper() for s in args.symbols.split(",")] if args.symbols else None
    summary = A.run(ds, provider, cal, now_ist, symbols=symbols, max_requests=args.max_requests,
                    stop_at=stop_at)
    if summary["stopped"]:
        warnings.append(f"run stopped: {summary['stopped']}; run again to resume")
    summary["dataset_version"] = ds.version
    return _emit("acquire", now, summary, warnings,
                 exit_code=EXIT_NO if summary["stopped"] or summary["units"].get("failed") else EXIT_OK)


def _volume_basis(args, now, paths, members, folder, warnings, md) -> int:
    """Live check of whether Upstox volume is split/bonus adjusted (daily and 1m)."""
    from . import acquisition as A
    from . import qualification as Q
    from .brokers.upstox.marketdata import parse_daily
    from .marketdata.datasets import analyse_rows, month_bounds, months_between
    plan = json.loads((paths.config_dir / "qualification_pilot.json").read_text(encoding="utf-8"))
    events = [e for e in plan["events"] if e.get("price_factor") and
              any(t in e["type"] for t in ("split", "bonus"))]
    keys = {m["symbol"]: m["instrument_key"] for m in members}
    provider = factory.build_provider(md, limits=PILOT_LIMITS, backoff=A.ACQ_BACKOFF)
    results, log = [], []
    for e in events:
        key = keys[e["symbol"]]
        ex = date.fromisoformat(e["ex_date"])
        frm, to = ex - timedelta(days=45), ex + timedelta(days=45)
        rows = provider.candle_rows(key, "days", 1, to, frm)
        log.append({"symbol": e["symbol"], "unit": "days", "from": frm.isoformat(), "to": to.isoformat(),
                    "rows": len(rows)})
        daily = {b.day: (b.open, b.high, b.low, b.close, float(b.volume)) for b in parse_daily(rows, now)}
        mvol = {}
        for month in months_between(ex - timedelta(days=30), ex + timedelta(days=30)):
            a, b = month_bounds(month)
            r = provider.candle_rows(key, "minutes", 1, b, a)
            log.append({"symbol": e["symbol"], "unit": "minutes/1", "month": month, "rows": len(r)})
            by_date, _ = analyse_rows(r, a, b)
            for d, bars in by_date.items():
                mvol[d] = sum(x.volume for x in bars)
        results.append(dict(A.volume_basis_event(e, daily, mvol), source=e["source"], instrument_key=key))
    cls = A.volume_basis_classification(results)
    doc = {"at": now_ist().isoformat(timespec="seconds"), "method": A.volume_basis_event.__doc__.strip(),
           "classification": cls, "events": results, "requests": log}
    path = Q.write_report(doc, folder, now, "volume-basis")
    return _emit("acquire", now, {"classification": cls, "events": results, "report_file": _rel(path, paths.root)},
                 warnings)


def feed_instruments(paths) -> dict:
    """The approved Full-mode universe (U1): every mapped universe member plus the three dataset indices."""
    from . import universe
    from .acquisition import INDICES
    snap = universe.load(paths.universe_dir)
    inst = {i["instrument_key"]: {"symbol": i["symbol"], "kind": "index"} for i in INDICES}
    for m in snap["members"]:
        if m.get("instrument_key"):
            inst[m["instrument_key"]] = {"symbol": m["symbol"], "kind": "equity"}
    return inst, {"fetched_at": snap["fetched_at"], "count": snap["count"],
                  "unmapped": [m["symbol"] for m in snap["members"] if not m.get("instrument_key")]}


def cmd_feed(args, now) -> int:
    """Live Upstox V3 market-data feed, observation only (P3): run (network; real clock) | status (read-only)."""
    from .live import observe as O
    from .live import thresholds as T
    paths, settings, snap, warnings = _context(now)
    out = paths.runtime / "live" / "feed"
    if args.action == "status":
        st = O.read_status(out, now)
        if args.summary:
            st.pop("rows", None)
        return _emit("feed", now, st, warnings, exit_code=EXIT_OK if st.get("up") else EXIT_NO)
    if args.now is not None:
        return _emit("feed", now, errors=["feed run uses the real IST clock; --now is not accepted"])
    import asyncio
    import time as _t
    from .brokers.upstox import client as UC
    from .brokers.upstox import feed as F
    folder = paths.root / "config" / "paper"
    subs = T.load(folder, "paper_subscriptions", 1)["doc"]
    safety = T.load(folder, "paper_thresholds", 1)["doc"]["safety"]
    inst, uni = feed_instruments(paths)
    if args.limit:
        eq = sorted(k for k, v in inst.items() if v["kind"] == "equity")[:args.limit]
        inst = {k: v for k, v in inst.items() if v["kind"] == "index" or k in eq}
    if len(inst) > subs["max_full_keys"]:
        return _emit("feed", now, errors=[f"{len(inst)} keys exceed max_full_keys {subs['max_full_keys']}"])
    obs = O.Observer(instruments=inst, day=now.date(), deadline_seconds=safety["S1"]["candle_final_deadline_seconds"],
                     out_dir=out, universe=uni)
    stop_file = out / "STOP"
    stop_file.unlink(missing_ok=True)
    try:
        F.messages()                                    # proto pinned and protobuf present, before connecting
        client = UC.UpstoxClient.from_env()
    except ProviderError as e:                          # recorded as this run's failed outcome (never a stale file)
        obs.finish("failed", F.redact(str(e)), now_ist())
        return _emit("feed", now_ist(), {"outcome": "failed"}, warnings, [F.redact(str(e))])
    end = _t.monotonic() + args.minutes * 60 if args.minutes else None

    def stop() -> bool:
        return (end is not None and _t.monotonic() >= end) or stop_file.exists()

    def on_frame(frame: bytes) -> None:
        t = now_ist()
        try:
            obs.on_decoded(F.decode(frame, t), t)
        except F.FeedDecodeError:
            obs.on_decode_error(t)

    async def run() -> None:
        async def ticker():
            while True:
                obs.advance(now_ist())
                obs.write(now_ist())
                await asyncio.sleep(1.0)
        tk = asyncio.create_task(ticker())
        try:
            await F.stream(authorize_fn=lambda: F.authorize(client),
                           connect=lambda u: F.ws_connect(u, ping_interval=safety["S2"]["client_ping_interval_seconds"],
                                                          ping_timeout=safety["S2"]["pong_timeout_seconds"]),
                           keys=sorted(inst), on_frame=on_frame, on_state=lambda s, r: obs.on_state(s, r, now_ist()),
                           stop=stop, backoff=subs["resubscribe_backoff_seconds"],
                           requests_per_second=subs["max_change_requests_per_second"],
                           per_request=subs["max_keys_per_request"])
        finally:
            tk.cancel()

    errors = []
    try:
        asyncio.run(run())
        obs.finish("completed", None, now_ist())
    except KeyboardInterrupt:
        obs.finish("interrupted", "interrupted by the user", now_ist())
    except F.FeedError as e:
        errors.append(F.redact(str(e)))
        obs.finish("failed", F.redact(str(e)), now_ist())
    body = {k: v for k, v in obs.snapshot(now_ist()).items() if k != "rows"}
    return _emit("feed", now_ist(), body, warnings + ["observation only: no orders, no paper fills"], errors)


def cmd_mis(args, now) -> int:
    """Upstox MIS instruments file: refresh (public download) | show (freshness and
    per-stock MIS control; no orders, no live-scan change)."""
    from . import universe
    from .brokers.upstox import instruments as I
    from .brokers.upstox import mis as M
    from .scanner.restrictions import mis_from_file
    paths, settings, snap, warnings = _context(now)
    folder = paths.instruments_nse.parent
    if args.action == "refresh":
        out = M.refresh(folder, now_ist())
        return _emit("mis", now, {"files": out}, warnings)
    facts = M.mis_facts(folder, now)
    members = [m for m in universe.load(paths.universe_dir)["members"] if m.get("instrument_key")]
    if args.symbols:
        want = {s.strip().upper() for s in args.symbols.split(",")}
        members = [m for m in members if m["symbol"] in want]
    bod = I.load(paths.instruments_nse)
    bod_by_key = {r["instrument_key"]: r for r in bod if r.get("segment") == "NSE_EQ" and r.get("instrument_key")}
    live = args.now is None
    controls = {m["symbol"]: mis_from_file(m, bod_by_key.get(m["instrument_key"]), facts, live) for m in members}
    srows, smeta, sproblem = M.load(folder, M.SUSPENDED_FILE)
    body = {"mis_file": {k: v for k, v in facts.items() if k != "by_key"},
            "states": dict(Counter(c["state"] for c in controls.values())),
            "members": len(members),
            "not_in_file": sorted(s for s, c in controls.items() if c["state"] == "UNKNOWN"
                                  and "not in today" in c["detail"]),
            "controls": controls if args.symbols else None,
            "suspended": {"file": {k: smeta.get(k) for k in ("fetched_at", "last_modified", "rows", "sha256")}
                          if smeta else None, "problem": sproblem or None,
                          "members_suspended_by_exchange_token": M.suspended_by_token(srows, bod, members)
                          if srows is not None else None},
            "interpretation": "presence = MIS available on Upstox for today's session only; absence = unknown; "
                              "margin/leverage are not guarantees; no short-selling inference; never applied "
                              "to past sessions; not consumed by the live scan in this milestone"}
    if not live:
        warnings.append("--now given: the current MIS file is not applied to a pinned or past time")
    return _emit("mis", now, body, warnings, exit_code=EXIT_OK if facts.get("fresh") and live else EXIT_NO)



def cmd_strategy(args, now) -> int:
    """Read-only: list / show / validate the versioned research specifications."""
    from .strategy import spec as S
    folder = project_paths().config_dir / "strategies"
    try:
        base = S.load_baselines(folder)
        exps = S.load_experiments(folder, base)
    except S.SpecError as e:
        return _emit("strategy", now, errors=[f"SpecError: {e}"])
    cur = S.current_refs(folder, base)
    ex, common = base[cur["execution"]]["doc"], base[cur["common"]]["doc"]
    warn = []
    if ex["version"] >= 2:
        if not all(e["verified"] for e in ex["cost_schedule"]):
            warn.append("transaction costs are UNVERIFIED (cost_schedule entries not verified); dates before an "
                        "entry's established_from are labelled assumptions")
        warn.append("slippage scenarios are PROVISIONAL and UNVERIFIED")
    elif not ex["costs"]["verified"]:
        warn.append("transaction costs are UNVERIFIED (execution.costs.verified = false)")
    if not ex["tick_size"]["verified"]:
        warn.append("tick size is UNVERIFIED")
    pol = common["historical_eligibility_policy"]
    if pol == "fail_closed":
        warn.append("historical_eligibility_policy is fail_closed: with no dated MIS / short-selling / "
                    "circuit evidence, real-data backtests would take no trades")
    elif pol == "longs_assumed_shorts_rejected":
        warn.append(f"historical longs run under the {common.get('tradability_assumption_label', 'UNVERIFIED')}; "
                    "historical shorts without dated short-selling evidence are rejected")
    if args.action == "validate":
        return _emit("strategy", now, {"valid": True, "current": cur,
                                       "baselines": {k: r["sha256"] for k, r in base.items()},
                                       "experiments": {k: r["sha256"] for k, r in exps.items()}}, warn)
    if args.action == "list":
        return _emit("strategy", now, {
            "current": cur,
            "baselines": [{"ref": k, "kind": r["doc"]["kind"], "file": r["file"], "sha256": r["sha256"],
                           "description": r["doc"].get("description")} for k, r in sorted(base.items())],
            "experiments": [{"id": k, "base": r["base"], "purpose": r["purpose"], "change": r["change"],
                             "sha256": r["sha256"]} for k, r in sorted(exps.items())]}, warn)
    ref = args.ref
    if not ref:
        return _emit("strategy", now, errors=["show needs --ref <id@version> or an experiment id"])
    if ref in base:
        r = base[ref]
        return _emit("strategy", now, {"ref": ref, "sha256": r["sha256"], "spec": r["doc"]}, warn)
    if ref in exps:
        return _emit("strategy", now, exps[ref], warn)
    return _emit("strategy", now, {"ref": ref, "found": False}, warn, exit_code=EXIT_NO)


def _portfolio_context():
    from .strategy import spec as S
    paths = project_paths()
    folder = paths.config_dir / "strategies"
    base = S.load_baselines(folder)
    ref = S.current_refs(folder, base)["portfolio"]
    return paths, ref, base[ref]["doc"]


def cmd_portfolio(args, now) -> int:
    """Read-only: virtual books under runtime/portfolio/<mode>/ (historical, paper, synthetic)."""
    from .portfolio import report as R
    from .strategy.spec import SpecError
    try:
        paths, ref, port = _portfolio_context()
    except SpecError as e:
        return _emit("portfolio", now, errors=[f"SpecError: {e}"])
    root = paths.runtime / "portfolio"
    res = R.scan_books(root, port["limits"])
    warn = [f"{r['mode']}/{r['file']} refused: {r['error']}" for r in res["refused"]]
    for b in res["books"]:
        if b["mode"] == "synthetic":
            warn.append(f"book {b['book_id']} is SYNTHETIC: demonstration numbers, not market data or results")
        if b["unmarked"]:
            warn.append(f"book {b['book_id']}: unmarked positions {b['unmarked']}: equity unknown (fail closed)")
    data = {"portfolio_spec": ref, "books_root": "runtime/portfolio", "live_trading": False,
            "books": res["books"], "refused": res["refused"],
            "capital_label": port.get("initial_capital_label")}
    if not res["books"]:
        warn.append("no portfolio books exist yet (no backtest or paper session has run)")
        return _emit("portfolio", now, data, warn, exit_code=EXIT_NO)
    return _emit("portfolio", now, data, warn)


def cmd_risk(args, now) -> int:
    """Read-only: the deterministic risk limits, safety rules, kill switch and per-book usage."""
    from .portfolio import report as R
    from .strategy.spec import SpecError
    try:
        paths, ref, port = _portfolio_context()
    except SpecError as e:
        return _emit("risk", now, errors=[f"SpecError: {e}"])
    kill = paths.kill_switch.exists()
    res = R.scan_books(paths.runtime / "portfolio", port["limits"])
    warn = ["limits are research defaults, not approved real-money risk settings"]
    if kill:
        warn.append("kill switch ACTIVE (runtime/KILL): no new entries")
    return _emit("risk", now, {
        "portfolio_spec": ref, "limits": port["limits"], "sizing": port["sizing"],
        "initial_capital": port["initial_capital"], "capital_label": port.get("initial_capital_label"),
        "kill_switch": {"active": kill, "file": "runtime/KILL", "managed_by": "human only"},
        "safety_rules": R.SAFETY_RULES, "overridable": False, "live_trading": False,
        "books": [{"book_id": b["book_id"], "mode": b["mode"], "data_label": b["data_label"],
                   "equity": b["equity"], "usage": b["usage"], "halts": b["halts"], "unmarked": b["unmarked"]}
                  for b in res["books"]],
        "refused": res["refused"]}, warn)


def cmd_simulator(args, now) -> int:
    """Read-only: simulator runs under runtime/simulator/<mode>/ (synthetic, historical, paper)."""
    from .portfolio.book import BookError
    from .simulator import engine as E
    root = project_paths().runtime / "simulator"
    runs, refused, warn = [], [], []
    for mode, path in E.list_runs(root):
        try:
            runs.append(E.summary(E.load_run(path)))
        except (BookError, E.SimulatorError) as e:
            refused.append({"mode": mode, "file": path.name, "error": str(e)})
            warn.append(f"{mode}/{path.name} refused: {e}")
    for r in runs:
        if r["mode"] == "synthetic":
            warn.append(f"run {r['run_id']} is SYNTHETIC: invented data, not market data or results")
        if r["unresolved"]:
            warn.append(f"run {r['run_id']}: UNRESOLVED EXPOSURE, {len(r['unresolved'])} position(s) open at "
                        "session end (valued at the last known price only; not realised, not squared off)")
        liq = r["liquidity"]
        if liq["exit_qty_fallback_assumed"]:
            warn.append(f"run {r['run_id']}: {liq['exit_qty_fallback_assumed']} exit shares "
                        f"({liq['fallback_pct_of_exit_qty']:.1f} %) filled under the exploratory LIQUIDITY ASSUMED "
                        "fallback (not verified)")
        if r["risk_breaches"]:
            warn.append(f"run {r['run_id']}: {len(r['risk_breaches'])} post-fill risk-limit breach(es); new entries "
                        "were halted")
    data = {"runs_root": "runtime/simulator", "live_trading": False, "runs": runs, "refused": refused}
    if not runs:
        warn.append("no simulator runs exist yet")
        return _emit("simulator", now, data, warn, exit_code=EXIT_NO)
    return _emit("simulator", now, data, warn)


def _bt_cfg(args, mode: str, start_default: str | None):
    from .backtest import engine as BE
    split = lambda v: [x.strip() for x in v.split(",") if x.strip()] if v else None
    return BE.BacktestConfig(
        run_id=args.run_id, mode=mode,
        strategies=split(args.strategies) or ["momentum_continuation", "vwap_reversal"],
        experiments=split(args.experiments) or [], start=args.start or start_default, end=args.end,
        universe=split(args.universe), capital=args.capital, slippage=args.slippage,
        circuit=None if mode == "paper" else args.circuit, liquidity=args.liquidity,
        session_policy=args.session_policy, label=args.label or "")


def _progress(text: str) -> None:
    """Progress line on stderr (stdout carries only the JSON envelope)."""
    print(f"[{now_ist().isoformat(timespec='seconds')}] {text}", file=sys.stderr, flush=True)


def _bt_source(args, paths, mode: str):
    """(source, default first session, warnings). Historical needs a PASSED readiness report for the
    exact dataset state; the report is never produced here."""
    from .backtest import data as D
    from .backtest import readiness as R
    if mode in ("synthetic", "paper"):
        if not args.preset:
            raise ValueError("synthetic / paper runs need --preset (" + ", ".join(D.PRESETS) + ")")
        return D.preset_world(args.preset), D.preset_first_session(args.preset).isoformat(), \
            [f"SYNTHETIC preset {args.preset}: invented data, not market data; results are no evidence about any "
             "strategy"]
    if not args.dataset:
        raise ValueError("historical runs need --dataset VERSION")
    rp = R.report_path(paths.runtime, args.dataset)
    if not rp.exists():
        raise ValueError(f"historical replay refused: no readiness report for {args.dataset} (run `backtest "
                         "readiness` once the acquisition is complete)")
    rep = json.loads(rp.read_text(encoding="utf-8"))
    if rep.get("passed") is not True:
        raise ValueError(f"historical replay refused: dataset {args.dataset} did not pass the readiness gate")
    ds = _dataset(paths, args.dataset)
    an, _ = _anomalies(paths)
    return D.HistoricalSource(ds, rep, an), None, [D.SURVIVORSHIP_WARNING, D.ELIGIBILITY_WARNING]


def cmd_backtest(args, now) -> int:
    """Phase 6 backtests. show (read-only) | experiments (read-only) | run | study | readiness."""
    from .backtest import data as D
    from .backtest import engine as BE
    from .backtest import experiments as X
    from .backtest import metrics as M
    from .backtest import readiness as R
    from .portfolio.book import BookError
    paths = project_paths()
    root = paths.runtime / "backtest"
    folder = paths.root / "config" / "strategies"
    warn: list[str] = []
    if args.action == "experiments":
        from .strategy import spec as S
        base = S.load_baselines(folder)
        exps = S.load_experiments(folder, base)
        return _emit("backtest", now, {
            "dimensions": {k: list(v) for k, v in X.DIMENSIONS.items()},
            "selection_metrics": list(X.SELECTION_METRICS),
            "experiments": [{"id": k, "base": v["base"], "change": v["change"], "sha256": v["sha256"]}
                            for k, v in sorted(exps.items())],
            "presets": list(D.PRESETS)}, warn)
    if args.action == "show":
        runs, studies, refused = [], [], []
        for mode, pth in BE.list_runs(root):
            try:
                st = BE.load(pth)
            except (BookError, BE.BacktestError) as e:
                refused.append({"mode": mode, "file": pth.name, "error": str(e)})
                continue
            if args.run and st["run_id"] != args.run:
                continue
            rep = M.report(st)
            if args.run:
                runs.append(rep)
            else:
                runs.append({k: rep[k] for k in ("run_id", "mode", "data_label", "status", "labels", "summary")}
                            | {"config_hash": st["config_hash"], "date_range": st["metadata"]["date_range"],
                               "scenario": {k: st["metadata"]["config"][k] for k in (
                                   "strategies", "experiments", "slippage", "circuit", "liquidity", "capital",
                                   "session_policy", "universe")} | {"initial_capital": st["metadata"]["capital"]["initial"]}})
        for mode, pth in X.list_studies(root):
            try:
                sd = X.load_study(pth)
            except (BookError, X.StudyError) as e:
                refused.append({"mode": mode, "file": pth.name, "error": str(e)})
                continue
            studies.append(sd if args.run == sd["study_id"] else
                           {k: sd.get(k) for k in ("study_id", "kind", "mode", "data_label", "dataset_id", "labels")})
        for e in refused:
            warn.append(f"{e['mode']}/{e['file']} refused: {e['error']}")
        for r in runs:
            warn += [f"{r['run_id']}: {lab}" for lab in r["labels"][:2]]
        data = {"runs_root": "runtime/backtest", "live_trading": False, "runs": runs, "studies": studies,
                "refused": refused}
        if not runs and not studies:
            warn.append("no backtest runs exist yet" if not args.run else f"no run or study {args.run!r}")
            return _emit("backtest", now, data, warn, exit_code=EXIT_NO)
        return _emit("backtest", now, data, warn)
    if args.action == "readiness":
        if not args.dataset:
            raise ValueError("readiness needs --dataset VERSION")
        ds = _dataset(paths, args.dataset)
        if ds is None:
            raise ValueError(f"no dataset version {args.dataset}")
        an, _ = _anomalies(paths)
        rep = R.evaluate(ds, an, R.load_review(paths.runtime, args.dataset), now)
        rp = R.report_path(paths.runtime, args.dataset)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(rep, indent=2, default=str), encoding="utf-8")
        failed = [c["check"] for c in rep["checks"] if c["status"] != "passed"]
        if failed:
            warn.append("historical replay stays REFUSED: " + ", ".join(failed[:6]))
        return _emit("backtest", now, rep | {"report": _rel(rp, paths.root)}, warn,
                     exit_code=EXIT_OK if rep["passed"] else EXIT_NO)
    mode = args.mode
    if mode == "live":
        raise ValueError("live mode is refused: backtests never trade live")
    src, first, w = _bt_source(args, paths, mode)
    warn += w
    if not args.run_id:
        raise ValueError("--run-id is required")
    cfg = _bt_cfg(args, mode, first)
    if args.action == "run":
        until = parse_ist(args.until) if args.until else None
        bt = BE.open_run(root, cfg, src, folder=folder, resume=bool(args.resume))
        pth = BE.run_path(root, mode, args.run_id)
        if args.resume:
            _progress(f"resuming {pth.name} from the committed checkpoint: {BE.describe_progress(bt.st)}")
        try:
            st, pth = BE.run_checkpointed(bt, root, until=until, progress=_progress)
        except Exception as e:                 # every failure: exit 2 with the last committed checkpoint named
            last = BE.describe_progress(BE.load(pth)) if pth.exists() else "none (no session was committed)"
            return _emit("backtest", now, {"run_id": args.run_id, "saved": _rel(pth, paths.root),
                                           "last_committed_checkpoint": last},
                         warn, errors=[f"run stopped: {type(e).__name__}: {e}; last committed checkpoint: {last}; "
                                       "continue with --resume"])
        rep = M.report(st)
        warn += rep["labels"]
        return _emit("backtest", now, {k: rep[k] for k in ("run_id", "mode", "data_label", "status", "summary",
                                                           "by_side", "by_strategy", "by_window", "signals",
                                                           "circuit", "rejections", "unresolved")}
                     | {"config_hash": st["config_hash"], "saved": _rel(pth, paths.root),
                        "progress": st.get("progress"),
                        "metadata": st["metadata"]}, warn)
    # study
    dims = json.loads(args.dimensions) if args.dimensions else {"strategy": ["momentum_only", "reversal_only"]}
    if args.kind == "compare":
        sd = X.compare(cfg, dims, src, folder)
    else:
        cands = X.matrix(cfg, dims)
        if args.kind == "validate":
            sd = X.validate(cfg, cands, src, folder, lock_root=root, metric=args.metric)
        else:
            sd = X.walk_forward(cfg, cands, src, folder, train=args.train, test=args.test, step=args.step,
                                anchored=args.anchored, metric=args.metric)
    pth = X.save_study(sd, root)
    warn += sd["labels"]
    return _emit("backtest", now, sd | {"saved": _rel(pth, paths.root)}, warn)



def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def cmd_paper(args, now) -> int:
    """Paper-session faults (D17 / D18; paper_safety@3), offline and file based.
    status: read-only. acknowledge: one user action (interactive terminal only) that verifies, shows the recovery
    report, writes the acknowledgement durably and only then deletes the CRITICAL_FAULT marker. Nothing here
    flattens, sends or trades anything; no broker route exists."""
    import getpass
    from .live import fault_ack as FA
    from .live import session as SS
    from .live import thresholds as T
    pol = T.load(project_paths().root / "config" / "paper", "paper_safety", SS.SAFETY_VERSION)["doc"]
    marker = pol["faults"]["marker"]
    runtime = Path(args.runtime) if args.runtime else project_paths().runtime
    journals = [args.journal] if args.journal else []
    if args.action == "status":
        st = FA.ack_status(runtime, marker=marker, journals=journals)
        data = {"faults_acknowledged": st["ok"], "problems": st["problems"], "unacknowledged": st["unacknowledged"],
                "fault_records": st["records"], "journal_faults": st["journal_faults"], "marker": st["marker"],
                "acknowledgements": st["acknowledgements"]}
        if args.journal and args.checkpoint:
            c = SS.load_carry(Path(args.checkpoint), Path(args.journal))
            data["carry"] = {"states": {k: {f: v[f] for f in ("state", "reasons", "qty", "avg_entry", "stop", "target",
                                                               "replaces_order_id")} for k, v in c["states"].items()},
                             "checks": c["checks"], "problems": c["problems"]}
        warn = [] if st["ok"] else ["new entries in a later session stay blocked until `paper acknowledge` succeeds"]
        return _emit("paper", now, data, warn, exit_code=0 if st["ok"] else 1)
    if not _interactive():
        return _emit("paper", now, errors=[f"paper {args.action} is a user action: it needs an interactive terminal"])
    accept = [k for k in (args.accept or "").split(",") if k]

    def confirm(report: dict) -> bool:
        show = {k: report[k] for k in ("fault_records", "journal_faults", "marker", "carry", "protection", "accepted",
                                       "to_acknowledge")}
        sys.stderr.write(json.dumps(show, indent=2, default=str) + "\n")
        if accept:
            phrase = "ACCEPT " + ",".join(accept)
            if input(f"Type '{phrase}' to accept these carried positions at their journal values: ").strip() != phrase:
                return False
        return input("Type 'I HAVE REVIEWED THE REPORT' to acknowledge every fault listed and delete the marker: "
                     ).strip() == "I HAVE REVIEWED THE REPORT"

    try:
        user = getpass.getuser()
    except Exception:                                    # noqa: BLE001 - the operator name is best effort
        user = None
    try:
        r = FA.review_and_acknowledge(runtime, marker=marker, now=now, operator_initiated=True,
                                      session_running=False, confirm=confirm,
                                      journal=Path(args.journal) if args.journal else None,
                                      checkpoint=Path(args.checkpoint) if args.checkpoint else None,
                                      accept=accept, operator=user)
    except FA.AckError as e:
        return _emit("paper", now, errors=[str(e)])
    return _emit("paper", now, r, ["no paper session runner exists yet, so 'no session running' is the user's "
                                   "statement"])

def cmd_desk(args, now) -> int:
    """The AI paper-trading desk (D19): nse_trader/desk/cli.py."""
    from .desk import cli
    return cli.run(args, now, project_paths(), _emit, _interactive)


COMMANDS = {
    "clock": cmd_clock, "status": cmd_status, "md-health": cmd_md_health,
    "quote": cmd_quote, "candles": cmd_candles, "instruments": cmd_instruments,
    "universe": cmd_universe, "calendar": cmd_calendar,
    "daily": cmd_daily, "history": cmd_history, "synthetic": cmd_synthetic,
    "indicators": cmd_indicators, "quality": cmd_quality, "scan": cmd_scan,
    "replay-session": cmd_replay_session, "reference": cmd_reference,
    "readiness": cmd_readiness, "qualify": cmd_qualify, "acquire": cmd_acquire, "mis": cmd_mis, "feed": cmd_feed,
    "strategy": cmd_strategy, "portfolio": cmd_portfolio, "risk": cmd_risk,
    "simulator": cmd_simulator, "backtest": cmd_backtest, "paper": cmd_paper, "desk": cmd_desk,
}

def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m nse_trader")
    p.add_argument("--now", help="pin the clock: 'YYYY-MM-DD HH:MM' IST")
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("clock", "status", "md-health", "readiness"):
        s = sub.add_parser(name)
        s.add_argument("--now", default=argparse.SUPPRESS)
    for name in ("quote", "candles"):
        s = sub.add_parser(name)
        s.add_argument("--now", default=argparse.SUPPRESS)
        g = s.add_mutually_exclusive_group(required=True)
        g.add_argument("--symbols", help="NSE symbols, comma separated (needs instrument file)")
        g.add_argument("--keys", help="instrument keys, e.g. NSE_EQ|INE002A01018")
        s.add_argument("--replay", help="replay dataset folder instead of live data")
        if name == "candles":
            s.add_argument("--interval", type=int, default=5, help="minutes (1-300)")
            s.add_argument("--from", dest="from_date", help="YYYY-MM-DD: historical instead of today")
            s.add_argument("--to", dest="to_date", help="YYYY-MM-DD (default today)")
            s.add_argument("--last", type=int, default=20, help="show only the last N (0 = all)")
    s = sub.add_parser("portfolio", help="virtual books (historical / paper / synthetic): show (read-only)")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["show"])
    s = sub.add_parser("simulator", help="execution simulator runs (synthetic / historical / paper): show (read-only)")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["show"])
    s = sub.add_parser("backtest", help="backtests: show | experiments (read-only) | run | study | readiness")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["show", "experiments", "run", "study", "readiness"])
    s.add_argument("--mode", default="synthetic", help="synthetic | historical | paper (live is refused)")
    s.add_argument("--preset", help="synthetic world preset (synthetic / paper)")
    s.add_argument("--dataset", help="historical dataset version (readiness-gated)")
    s.add_argument("--run", help="show: one run id or study id")
    s.add_argument("--run-id", dest="run_id", help="run / study id")
    s.add_argument("--strategies", help="comma separated strategy ids")
    s.add_argument("--experiments", help="comma separated experiment ids")
    s.add_argument("--start")
    s.add_argument("--end")
    s.add_argument("--universe", help="comma separated instrument keys")
    s.add_argument("--capital", type=float)
    s.add_argument("--slippage", default="conservative")
    s.add_argument("--circuit", default="strict")
    s.add_argument("--liquidity", default="strict")
    s.add_argument("--session-policy", dest="session_policy", default="FLAT_AT_SESSION_END")
    s.add_argument("--label")
    s.add_argument("--until", help="run: stop at 'YYYY-MM-DD HH:MM' IST (checkpoint)")
    s.add_argument("--resume", action="store_true", help="run: continue a saved run")
    s.add_argument("--kind", default="compare", choices=["compare", "validate", "walk_forward"])
    s.add_argument("--dimensions", help='study: JSON, e.g. {"strategy": ["momentum_only", "reversal_only"]}')
    s.add_argument("--metric", default="net_pnl")
    s.add_argument("--train", type=int, default=6)
    s.add_argument("--test", type=int, default=3)
    s.add_argument("--step", type=int)
    s.add_argument("--anchored", action="store_true")
    s = sub.add_parser("paper", help="paper faults: status (read-only) | acknowledge (interactive: review, "
                                     "acknowledge, delete the marker)")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["status", "acknowledge"])
    s.add_argument("--runtime", help="runtime folder (default: the project runtime/)")
    s.add_argument("--journal", help="the previous session's journal")
    s.add_argument("--checkpoint", help="the previous session's final checkpoint")
    s.add_argument("--accept", help="carried keys to accept, comma separated (UNCERTAIN / EXIT_OUTSTANDING)")
    s = sub.add_parser("risk", help="deterministic risk limits, kill switch and usage: show (read-only)")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["show"])
    s = sub.add_parser("strategy", help="research specifications: list | show --ref X | validate (read-only)")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["list", "show", "validate"])
    s.add_argument("--ref", help="show: baseline 'id@version' or experiment id")
    s = sub.add_parser("instruments")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["refresh", "find"])
    s.add_argument("--symbols")
    s = sub.add_parser("universe", help="Nifty 500 constituents: refresh | import | show")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["refresh", "import", "show"])
    s.add_argument("--file", help="import: path to a manually downloaded ind_nifty500list.csv")
    s.add_argument("--symbols", help="show: list these members")
    s = sub.add_parser("daily", help="read-only daily bars and previous close")
    s.add_argument("--now", default=argparse.SUPPRESS)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--symbols")
    g.add_argument("--keys")
    s.add_argument("--from", dest="from_date", required=True, help="YYYY-MM-DD")
    s.add_argument("--to", dest="to_date", help="YYYY-MM-DD (default today)")
    s.add_argument("--replay", help="replay dataset folder instead of live data")
    s = sub.add_parser("history", help="history cache: prepare (live download) | show")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["prepare", "show"])
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--symbols")
    g.add_argument("--keys")
    g.add_argument("--universe", action="store_true", help="prepare: all mapped Nifty 500 members")
    s.add_argument("--replay", help="show: a replay dataset folder instead of data/history")
    s = sub.add_parser("synthetic", help="generate a SYNTHETIC dataset under data/synthetic/<name>")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["generate"])
    s.add_argument("--name", required=True)
    s.add_argument("--seed", type=int, required=True)
    s.add_argument("--end", required=True, help="last session YYYY-MM-DD (the replay day)")
    s.add_argument("--sessions", type=int, default=12)
    s.add_argument("--daily-sessions", dest="daily_sessions", type=int, default=40)
    s.add_argument("--scenarios", help="comma separated (default: all)")
    s.add_argument("--size", type=int, help="number of instruments (scenarios repeated; default one each)")
    s = sub.add_parser("indicators", help="indicators over the fixed lookback window (no signals)")
    s.add_argument("--now", default=argparse.SUPPRESS)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--symbols")
    g.add_argument("--keys")
    s.add_argument("--replay", help="replay dataset folder instead of live data")
    s.add_argument("--series", action="store_true",
                   help="also return EMA fast/slow and VWAP as of each completed bar of the session")
    s = sub.add_parser("replay-session",
                       help="scan every decision point of one session from a replay dataset (resumable)")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("--replay", required=True, help="replay dataset folder")
    s.add_argument("--date", help="session date YYYY-MM-DD (default: dataset end_date)")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--symbols")
    g.add_argument("--keys")
    s.add_argument("--interval", type=int, default=5, help="minutes between decision points")
    s.add_argument("--fresh", action="store_true", help="discard saved points and start again")
    s.add_argument("--reference", help="point-in-time reference dataset folder (series, price bands)")
    s.add_argument("--points", action="store_true", help="include the per-point table")
    s = sub.add_parser("scan", help="rank, classify, long/short candidate lists (replay only; no orders)")
    s.add_argument("--now", default=argparse.SUPPRESS)
    g = s.add_mutually_exclusive_group()
    g.add_argument("--symbols", help="subset of the dataset (default: all members)")
    g.add_argument("--keys")
    s.add_argument("--replay", help="replay dataset folder (required: live scanning is blocked)")
    s.add_argument("--full", action="store_true", help="include every per-stock record (audit file always has them)")
    s.add_argument("--reference", help="point-in-time reference dataset folder (series, price bands)")
    s = sub.add_parser("quality", help="per-stock data quality and trading eligibility (no signals)")
    s.add_argument("--now", default=argparse.SUPPRESS)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--symbols")
    g.add_argument("--keys")
    g.add_argument("--universe", action="store_true", help="all members (replay only)")
    s.add_argument("--replay", help="replay dataset folder instead of live data")
    s.add_argument("--brief", action="store_true", help="show only non-passing checks")
    s.add_argument("--reference", help="replay only: point-in-time reference dataset folder")
    s = sub.add_parser("reference", help="data permissions (read only), universe source status, "
                                         "reference dataset check")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["permissions", "sources", "check"])
    s.add_argument("--dataset", help="check: reference dataset folder")
    s = sub.add_parser("qualify", help="Upstox V3 historical-data qualification pilot: plan | run | show")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["plan", "run", "show"])
    s.add_argument("--plan", default="config/qualification_pilot.json", help="pilot plan file")
    s = sub.add_parser("acquire", help="historical 1m acquisition: plan | volume-basis | init | run | status | verify")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["plan", "volume-basis", "init", "run", "status", "verify"])
    s.add_argument("--version", help="dataset version (default: the latest)")
    s.add_argument("--symbols", help="run: only these symbols (comma separated; the reference index always runs)")
    s.add_argument("--max-requests", type=int, help="run: stop after this many requests")
    s.add_argument("--stop-at", help="run: stop time 'YYYY-MM-DD HH:MM' IST (default 10 minutes before token expiry; none for an ANALYTICS token with unknown expiry)")
    s = sub.add_parser("mis", help="Upstox MIS instruments file: refresh | show (freshness, per-stock MIS control)")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["refresh", "show"])
    s.add_argument("--symbols", help="show: these symbols only, with their controls")
    s = sub.add_parser("feed", help="live Upstox V3 market-data feed, observation only: run (network) | status")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["run", "status"])
    s.add_argument("--minutes", type=float, help="run: stop after this many minutes (default: until STOP / Ctrl+C)")
    s.add_argument("--limit", type=int, help="run: only the first N equities (plus the indices), for a trial")
    s.add_argument("--summary", action="store_true", help="status: omit the per-instrument rows")
    from .desk.cli import add_parser as desk_parser
    desk_parser(sub, argparse)
    s = sub.add_parser("calendar", help="NSE trading calendar: refresh (Upstox public API) | show")
    s.add_argument("--now", default=argparse.SUPPRESS)
    s.add_argument("action", choices=["refresh", "show"])
    s.add_argument("--date", help="show: first date YYYY-MM-DD (default today)")
    s.add_argument("--days", type=int, default=7, help="show: number of days")
    return p


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        now = parse_ist(args.now) if args.now else now_ist()
    except ClockError as e:
        return _emit(args.command, now_ist(), errors=[str(e)])
    try:
        return COMMANDS[args.command](args, now)
    except (ConfigError, ClockError, ProviderError, ValueError, OSError) as e:
        return _emit(args.command, now, errors=[f"{type(e).__name__}: {e}"])


if __name__ == "__main__":
    sys.exit(main())
