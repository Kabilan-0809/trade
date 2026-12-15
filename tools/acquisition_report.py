"""Stage 1.5 report generator: computes the dataset findings in Python and writes
them (a) as JSON to runtime/acquisition/report-<time>.json and (b) as the
generated sections of docs/HISTORICAL_DATA_ACQUISITION.md between
<!-- generated:NAME:start --> and <!-- generated:NAME:end --> markers.
No network. Run: python tools/acquisition_report.py [--version V]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nse_trader import acquisition as A  # noqa: E402
from nse_trader.brokers.upstox import instruments as I  # noqa: E402
from nse_trader.clock import now_ist  # noqa: E402
from nse_trader.config import project_paths  # noqa: E402
from nse_trader.marketdata.datasets import Dataset  # noqa: E402

DOC = ROOT / "docs" / "HISTORICAL_DATA_ACQUISITION.md"


def fmt(n):
    return "—" if n is None else f"{n:,}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version")
    args = ap.parse_args()
    paths = project_paths()
    base = paths.history_dir / "versions"
    versions = Dataset.versions(base)
    ds = Dataset(base / (args.version or versions[-1]))
    an = json.loads((paths.config_dir / "data_anomalies.json").read_text(encoding="utf-8"))
    st = A.status(ds, an)
    records, _ = ds.journal()
    units = ds.unit_state(records)
    man = ds.manifest()

    # closing-window pattern by month and stock; CAS flag from the BOD file
    bod = {r["instrument_key"]: r for r in I.load(paths.instruments_nse)
           if r.get("segment") == "NSE_EQ" and r.get("instrument_key")}
    cw_month, cw_stocks, cw_first = Counter(), defaultdict(int), {}
    sessions_month = Counter()
    off_reference, special = Counter(), Counter()
    for (key, month), r in units.items():
        if r.get("status") != "validated" or key.startswith("NSE_INDEX"):
            continue
        for d, s in r["sessions"].items():
            if s.get("b"):
                sessions_month[d[:7]] += 1
            if s.get("cw"):
                cw_month[d[:7]] += 1
                cw_stocks[r["symbol"]] += 1
                cw_first[r["symbol"]] = min(cw_first.get(r["symbol"], d), d)
            if s.get("off_reference"):
                off_reference[d] += 1
            if s["s"] == "invalid":
                special[(d, (s.get("p") or ["?"])[0][:60])] += 1
    flagged = set(cw_stocks)
    inst = {i["symbol"]: i for i in man["instruments"]}
    cas = {s for s, i in inst.items() if i["kind"] == "equity" and bod.get(i["instrument_key"], {}).get("cas_eligible")}
    done = {r["symbol"] for r in st["instruments"] if r["state"] == "complete" and r["kind"] == "equity"}
    closing = {
        "sessions_flagged": sum(cw_month.values()),
        "stocks_flagged": len(flagged),
        "first_flagged_session": min(cw_first.values()) if cw_first else None,
        "by_month": {m: {"flagged": cw_month[m], "stock_sessions": sessions_month[m]} for m in sorted(cw_month)},
        "completed_stocks": len(done),
        "completed_cas_eligible": len(done & cas),
        "completed_cas_eligible_flagged": len(done & cas & flagged),
        "completed_not_cas_flagged": sorted(done & flagged - cas),
        "completed_cas_never_flagged": sorted((done & cas) - flagged),
    }
    index_invalid = {}
    for (key, month), r in units.items():
        if key.startswith("NSE_INDEX") and r.get("status") == "validated":
            for d, s in r["sessions"].items():
                if s["s"] == "invalid":
                    index_invalid.setdefault(r["symbol"], Counter())[(s.get("p") or ["?"])[0].split(":")[0]
                                                                     if "off grid" in (s.get("p") or [""])[0]
                                                                     else (s.get("p") or ["?"])[0]] += 1
    gaps = [e for e in st["exceptions"] if e["type"] == "unexplained_gap"]
    rows = sorted((r for r in st["instruments"]), key=lambda r: (r["kind"] != "index", r["symbol"]))
    eligible_reasons = Counter()
    for r in rows:
        for k, v in r["eligibility"].items():
            if k.startswith("reason: "):
                eligible_reasons[k[8:]] += v
    summary = {
        "generated_at": now_ist().isoformat(timespec="seconds"), "dataset_version": st["dataset_version"],
        "totals": st["totals"], "requests": st["requests"], "runs": st["runs"], "run_count": st["run_count"],
        "download_hours": st["download_hours"], "storage_gb": st["storage_gb"],
        "failed_request_count": st["failed_request_count"], "failed_requests": st["failed_requests"],
        "closing_window": closing, "index_invalid_sessions": {k: dict(v) for k, v in index_invalid.items()},
        "stock_invalid_sessions": {f"{d} {p}": n for (d, p), n in sorted(special.items())},
        "off_reference_sessions": dict(off_reference),
        "unexplained_gaps": gaps, "exclusion_reasons": dict(eligible_reasons),
        "listing": {"first_bar_after_start": sorted((r["symbol"], r["first_daily_bar"]) for r in rows
                                                     if r["first_daily_bar"] and r["first_daily_bar"] > "2022-01-03")},
    }
    out = paths.runtime / "acquisition" / f"report-{now_ist():%Y%m%d-%H%M}.json"
    out.write_text(json.dumps(summary, indent=1), encoding="utf-8")

    # ---- markdown sections
    t = st["totals"]
    sec = {}
    sec["totals"] = "\n".join([
        f"Generated {summary['generated_at']} from `{st['dataset_version']}` by `tools/acquisition_report.py` "
        f"(JSON: `{out.relative_to(ROOT).as_posix()}`).",
        "",
        "| measure | value |", "| --- | --- |",
        f"| instruments in the version | {fmt(t.get('instruments'))} (501 stocks + 3 indices) |",
        f"| complete / in progress / pending | {fmt(t.get('state_complete', 0))} / {fmt(t.get('state_in_progress', 0))} / {fmt(t.get('state_pending', 0))} |",
        f"| probe failed / no data in range | {fmt(t.get('state_probe_failed', 0))} / {fmt(t.get('state_no_data_in_range', 0))} |",
        f"| units (instrument-months) downloaded / validated / validation failed | {fmt(t.get('units_downloaded', 0))} / {fmt(t.get('units_validated', 0))} / {fmt(t.get('units_validation_failed', 0))} |",
        f"| units whose latest request failed | {fmt(t.get('units_failed_latest', 0))} |",
        f"| API requests (candle + listing probe) | {fmt(st['requests'])} in {st['run_count']} run(s) |",
        f"| download time (sum of runs) | {st['download_hours']} h |",
        f"| failed requests (all records) | {fmt(st['failed_request_count'])} |",
        f"| 1m candles received / expected | {fmt(t.get('candles_received', 0))} / {fmt(t.get('candles_expected', 0))} |",
        f"| missing minutes (in sessions with data) | {fmt(t.get('missing_minutes', 0))} |",
        f"| sessions downloaded / backtest-eligible | {fmt(t.get('sessions_downloaded', 0))} / {fmt(t.get('sessions_backtest_eligible', 0))} |",
        f"| sessions with the closing-window pattern | {fmt(t.get('sessions_closing_window', 0))} |",
        f"| storage (version folder, incl. raw responses and derived 5m/15m) | {st['storage_gb']} GB |",
    ])
    sec["exclusions"] = "\n".join(["| reason a session is not backtest-eligible | sessions |", "| --- | --- |"] +
                                  [f"| {k} | {fmt(v)} |" for k, v in eligible_reasons.most_common()] +
                                  ["", "Index sessions marked invalid, by first problem:", ""] +
                                  [f"- {k}: " + ", ".join(f"{p} ×{n}" for p, n in Counter(v).most_common())
                                   for k, v in sorted(summary["index_invalid_sessions"].items())] +
                                  ["", "Stock sessions marked invalid (date, first problem: stock count):", ""] +
                                  [f"- {k}: {v}" for k, v in list(summary["stock_invalid_sessions"].items())[:40]] +
                                  ["", f"Unexplained gaps > 20 % (first 40 of {len(gaps)}):", ""] +
                                  [f"- {g['symbol']} {g['date']}: {g['detail']}" for g in gaps[:40]] +
                                  ["", "Failed requests (latest 20):", ""] +
                                  [f"- {f['symbol']} {f['month']} {f['at']}: {f['code']} {f['error']}"
                                   for f in st["failed_requests"][-20:]] + (["- none"] if not st["failed_requests"] else []))
    cwm = closing["by_month"]
    sec["closing"] = "\n".join([
        f"- Sessions flagged: {fmt(closing['sessions_flagged'])}, in {closing['stocks_flagged']} stocks; first flagged session {closing['first_flagged_session']}.",
        f"- Completed stocks: {closing['completed_stocks']}; of these `cas_eligible` in the current BOD file: {closing['completed_cas_eligible']}, "
        f"flagged at least once: {closing['completed_cas_eligible_flagged']}.",
        f"- Flagged but not `cas_eligible`: {', '.join(closing['completed_not_cas_flagged']) or 'none'}.",
        f"- `cas_eligible` but never flagged: {', '.join(closing['completed_cas_never_flagged'][:30]) or 'none'}"
        + (" …" if len(closing['completed_cas_never_flagged']) > 30 else "") + ".",
        "", "| month | flagged stock-sessions | stock-sessions with data |", "| --- | --- | --- |"] +
        [f"| {m} | {fmt(v['flagged'])} | {fmt(v['stock_sessions'])} |" for m, v in cwm.items()])
    cov = ["| symbol | state | first daily bar | first · last 1m session | sessions | eligible | candles received / expected | missing min | missing sessions | closing-window | pending months |",
           "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        pend = ", ".join(a if a == b else f"{a}…{b}" for a, b in r["pending_ranges"]) or "—"
        cov.append(f"| {r['symbol']}{' (index)' if r['kind'] == 'index' else ''} | {r['state']} | {r['first_daily_bar'] or '—'} | "
                   f"{r['first_session'] or '—'} · {r['last_session'] or '—'} | {fmt(r['sessions'])} | {fmt(r['backtest_eligible_sessions'])} | "
                   f"{fmt(r['candles_received'])} / {fmt(r['candles_expected'])} | {fmt(r['missing_minutes'])} | {fmt(r['missing_sessions'])} | "
                   f"{fmt(r['closing_window_sessions'])} | {pend} |")
    sec["coverage"] = "\n".join(cov)
    late = summary["listing"]["first_bar_after_start"]
    sec["listing"] = f"{len(late)} instruments have a first daily bar after 2022-01-03 (listed or re-identified later): " + \
        ", ".join(f"{s} {d}" for s, d in late) + "."
    if DOC.exists():
        text = DOC.read_text(encoding="utf-8")
        for name, body in sec.items():
            pat = re.compile(rf"(<!-- generated:{name}:start -->\n).*?(\n<!-- generated:{name}:end -->)", re.S)
            text, n = pat.subn(lambda m: m.group(1) + body + m.group(2), text)
            if not n:
                print(f"warning: no generated:{name} markers in the doc", file=sys.stderr)
        DOC.write_text(text, encoding="utf-8")
    print(json.dumps({"report": out.relative_to(ROOT).as_posix(), "totals": t, "closing": {k: closing[k] for k in (
        "sessions_flagged", "stocks_flagged", "first_flagged_session", "completed_stocks", "completed_cas_eligible",
        "completed_cas_eligible_flagged", "completed_not_cas_flagged")}, "gaps": len(gaps),
        "exclusions": dict(eligible_reasons)}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
