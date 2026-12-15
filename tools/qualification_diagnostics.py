"""Follow-up diagnostics for the Upstox V3 qualification pilot (Stage 1.4).

About 20 targeted, read-only requests that explain findings of the pilot report
(non-midnight daily timestamps, VEDL daily/intraday disagreement, off-grid
15-minute bars, zero-volume minutes, a missing-data day, an ISIN change). Raw
rows are analysed in memory; only the findings are written to
runtime/qualification/diagnostics-<time>.json. Usage (from the project root):

    python tools/qualification_diagnostics.py
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from nse_trader import qualification as Q                      # noqa: E402
from nse_trader.__main__ import PILOT_LIMITS                   # noqa: E402
from nse_trader.clock import now_ist                           # noqa: E402
from nse_trader.marketdata import factory                      # noqa: E402

KEYS = {"ITCHOTELS": "NSE_EQ|INE379A01028", "JIOFIN": "NSE_EQ|INE758E01017", "GLAXO": "NSE_EQ|INE159A01016",
        "HDFCBANK": "NSE_EQ|INE040A01034", "VEDL": "NSE_EQ|INE205A01025", "RELIANCE": "NSE_EQ|INE002A01018",
        "DRREDDY": "NSE_EQ|INE089A01031", "HEGRAPHITE": "NSE_EQ|INE0Y9J01020", "BAJFINANCE": "NSE_EQ|INE296A01032"}


def by_day(bars):
    out = {}
    for ts, b in bars.items():
        out.setdefault(ts.date(), []).append((ts, b))
    return out


def main() -> int:
    prov = factory.build_provider({"provider": "upstox"}, limits=PILOT_LIMITS)
    req = Q.Requests(prov, now_ist)
    out: dict = {"label": "PILOT diagnostics", "started_at": now_ist().isoformat(timespec="seconds")}
    d = date.fromisoformat

    # 1. daily timestamps that are not midnight IST
    rows = req.rows(KEYS["HDFCBANK"], "days", 1, d("2000-01-01"), d("2009-12-28"), purpose="daily times")
    times = Counter(str(r[0])[10:] for r in rows)
    odd = sorted(str(r[0]) for r in rows if not str(r[0]).endswith("T00:00:00+05:30"))
    out["daily_timestamp_forms_2000_2009"] = {"forms": dict(times), "first_odd": odd[:3], "last_odd": odd[-3:],
                                              "odd_count": len(odd)}
    rows = req.rows(KEYS["HDFCBANK"], "days", 1, d("2004-05-17"), d("2004-06-25"), purpose="daily 2004 block")
    out["hdfcbank_daily_2004_05_17_to_06_25"] = sorted(str(r[0])[:10] for r in rows)

    # 2. VEDL: daily vs 1-minute by session, and the 2026-04-30 gap
    cmp = {}
    for f, t in (("2025-06-01", "2025-06-30"), ("2024-10-01", "2024-10-31"), ("2026-04-20", "2026-05-08")):
        _, db = Q.analyse(req.rows(KEYS["VEDL"], "days", 1, d(f), d(t), purpose="VEDL daily"), "days", 1)
        _, mb = Q.analyse(req.rows(KEYS["VEDL"], "minutes", 1, d(f), d(t), purpose="VEDL 1m"), "minutes", 1)
        days = by_day(mb)
        rows_out = []
        for ts, (o, h, l, c, v) in db.items():
            m = days.get(ts.date())
            if m:
                rows_out.append({"date": ts.date().isoformat(), "daily_open": o, "first_1m_open": m[0][1][0],
                                 "daily_close": c, "last_1m_close": m[-1][1][3],
                                 "daily_volume": v, "sum_1m_volume": sum(x[1][4] for x in m)})
        cmp[f"{f}..{t}"] = rows_out
    out["vedl_daily_vs_1m"] = cmp
    _, db = Q.analyse(req.rows(KEYS["VEDL"], "days", 1, d("2025-08-18"), d("2025-09-05"), purpose="VEDL dividend"),
                      "days", 1)
    out["vedl_daily_2025_08_18_to_09_05"] = [[ts.date().isoformat(), *b] for ts, b in db.items()]

    # 3. off-grid 15-minute bars and zero-volume minutes in 2026-11 (RELIANCE)
    st, b15 = Q.analyse(req.rows(KEYS["RELIANCE"], "minutes", 15, d("2026-11-01"), d("2026-11-30"),
                                 purpose="15m off grid"), "minutes", 15)
    out["reliance_15m_off_grid_2026_11"] = [[ts.isoformat(), *b] for ts, b in b15.items()
                                            if (ts.hour * 60 + ts.minute - Q.OPEN_MIN) % 15]
    st, b1 = Q.analyse(req.rows(KEYS["RELIANCE"], "minutes", 1, d("2026-11-01"), d("2026-11-30"),
                                purpose="1m zero volume"), "minutes", 1)
    zero = Counter(ts.date().isoformat() for ts, b in b1.items() if b[4] == 0)
    out["reliance_1m_zero_volume_by_day_2026_11"] = dict(zero)
    out["reliance_1m_2026_11_08"] = {"bars": sum(1 for ts in b1 if ts.date() == d("2026-11-08")),
                                     "first": next((ts.isoformat() for ts in b1 if ts.date() == d("2026-11-08")), None),
                                     "last": next((ts.isoformat() for ts in reversed(b1) if ts.date() == d("2026-11-08")), None)}
    zero_day = max(zero, key=zero.get) if zero else None
    if zero_day:
        zs = [ts for ts, b in b1.items() if ts.date().isoformat() == zero_day and b[4] == 0]
        out["reliance_1m_zero_volume_window"] = {"day": zero_day, "first": zs[0].isoformat(), "last": zs[-1].isoformat()}

    # 4. RELIANCE 2023-07-20 (demerger special pre-open): first minute bars
    st, b = Q.analyse(req.rows(KEYS["RELIANCE"], "minutes", 1, d("2023-07-20"), d("2023-07-20"),
                               purpose="demerger day"), "minutes", 1)
    out["reliance_1m_2023_07_20"] = {"bars": len(b), "first": st["earliest"], "latest": st["latest"]}

    # 5. DRREDDY 5m vs 1m: which session differs
    _, m1 = Q.analyse(req.rows(KEYS["DRREDDY"], "minutes", 1, d("2024-10-01"), d("2024-10-31"), purpose="DRREDDY 1m"),
                      "minutes", 1)
    _, m5 = Q.analyse(req.rows(KEYS["DRREDDY"], "minutes", 5, d("2024-10-01"), d("2024-10-31"), purpose="DRREDDY 5m"),
                      "minutes", 5)
    diffs = Counter()
    example = None
    for day_, bars in by_day(m5).items():
        sub = {ts: b for ts, b in m1.items() if ts.date() == day_}
        r = Q.aggregate_check(sub, dict(bars), 5)
        if r["different"]:
            diffs[day_.isoformat()] = r["different"]
            if example is None:
                ts0, b5 = bars[0]
                g = [b for ts, b in sub.items() if ts0 <= ts < ts0 + timedelta(minutes=5)]
                example = {"start": ts0.isoformat(), "bar_5m": b5, "sum_1m_volume": sum(x[4] for x in g),
                           "first_1m": g[0] if g else None}
    out["drreddy_5m_vs_1m_differing_sessions_2024_10"] = {"sessions": dict(diffs), "example": example}

    # 6. HEGRAPHITE: history under the current key, and the period before it
    st, b = Q.analyse(req.rows(KEYS["HEGRAPHITE"], "days", 1, d("2026-09-01"), d("2026-12-02"), purpose="HEG daily"),
                      "days", 1)
    out["hegraphite_current_key_daily_2026_09_to_12"] = {"sessions": st["sessions"], "earliest": st["earliest"],
                                                         "latest": st["latest"]}

    # 7. remaining daily timestamp forms (2009-12-29..2019-12-26 window)
    rows = req.rows(KEYS["HDFCBANK"], "days", 1, d("2009-12-29"), d("2019-12-26"), purpose="daily times 2")
    odd = sorted(str(r[0]) for r in rows if not str(r[0]).endswith("T00:00:00+05:30"))
    out["daily_timestamp_forms_2009_2019"] = {"forms": dict(Counter(str(r[0])[10:] for r in rows)),
                                              "first_odd": odd[:3], "last_odd": odd[-3:], "odd_count": len(odd)}

    # 8. VEDL older periods: daily vs 1-minute
    for f, t in (("2022-01-01", "2022-01-31"), ("2023-07-01", "2023-07-31")):
        _, db = Q.analyse(req.rows(KEYS["VEDL"], "days", 1, d(f), d(t), purpose="VEDL daily old"), "days", 1)
        _, mb = Q.analyse(req.rows(KEYS["VEDL"], "minutes", 1, d(f), d(t), purpose="VEDL 1m old"), "minutes", 1)
        days = by_day(mb)
        out.setdefault("vedl_daily_vs_1m_older", {})[f"{f}..{t}"] = [
            {"date": ts.date().isoformat(), "daily_open": b[0], "first_1m_open": days[ts.date()][0][1][0],
             "daily_close": b[3], "last_1m_close": days[ts.date()][-1][1][3], "ratio_open": round(b[0] / days[ts.date()][0][1][0], 4)}
            for ts, b in list(db.items())[:6] if ts.date() in days]

    # 9. the 15:15-15:28 zero-volume window: when it starts, and which stocks show it
    def window_sessions(bars):
        res = {}
        for day_, items in by_day(bars).items():
            w = [b for ts, b in items if 15 * 60 + 15 <= ts.hour * 60 + ts.minute <= 15 * 60 + 28]
            last = [b for ts, b in items if ts.hour == 15 and ts.minute == 29]
            tot = sum(b[4] for _, b in items)
            res[day_.isoformat()] = {"zero_volume_minutes_15_15_to_15_28": sum(1 for b in w if b[4] == 0),
                                     "share_of_volume_at_15_29": round(last[0][4] / tot, 4) if last and tot else None}
        return res
    months = [("2025-09-01", "2025-09-30"), ("2025-10-01", "2025-10-31"), ("2025-11-01", "2025-11-30"),
              ("2025-12-01", "2025-12-31"), ("2026-01-01", "2026-01-31"), ("2026-02-01", "2026-02-28"),
              ("2026-03-01", "2026-03-31"), ("2026-04-01", "2026-04-30"), ("2026-05-01", "2026-05-31"),
              ("2026-06-01", "2026-06-30"), ("2026-07-01", "2026-07-31"), ("2026-08-01", "2026-08-31"),
              ("2026-09-01", "2026-09-30"), ("2026-10-01", "2026-10-31")]
    first_full = None
    per_month = {}
    for f, t in months:
        _, b = Q.analyse(req.rows(KEYS["RELIANCE"], "minutes", 1, d(f), d(t), purpose="closing window"), "minutes", 1)
        ws = window_sessions(b)
        full = sorted(k for k, v in ws.items() if v["zero_volume_minutes_15_15_to_15_28"] == 14)
        per_month[f[:7]] = {"sessions": len(ws), "sessions_with_14_zero_minutes": len(full)}
        if full and first_full is None:
            first_full = full[0]
    out["reliance_closing_window_by_month"] = {"per_month": per_month, "first_session_with_pattern": first_full}
    cmp_cas = {}
    for sym in ("RELIANCE", "JIOFIN", "ITCHOTELS", "GLAXO"):
        _, b = Q.analyse(req.rows(KEYS[sym], "minutes", 1, d("2026-11-23"), d("2026-11-27"), purpose=f"cas {sym}"),
                         "minutes", 1)
        cmp_cas[sym] = window_sessions(b)
    out["closing_window_by_stock_2026_11_23_to_27"] = cmp_cas

    # 10. suspended file: how rows relate to the BOD equity rows
    from nse_trader.brokers.upstox import instruments as I
    from nse_trader import universe
    rows_s, info = I.fetch_public(I.SUSPENDED_URL)
    bod = I.load(ROOT / "data" / "instruments" / "NSE.json.gz")
    bod_eq = {r["instrument_key"]: r for r in bod if r.get("segment") == "NSE_EQ"}
    members = [m for m in universe.load(ROOT / "data" / "universe")["members"] if m.get("instrument_key")]
    sus_tokens = {(r.get("segment"), r.get("exchange_token")) for r in rows_s}
    sus_key_series = {(r.get("instrument_key"), r.get("instrument_type")) for r in rows_s}
    by_token = [m["symbol"] for m in members
                if ("NSE_EQ", (bod_eq.get(m["instrument_key"]) or {}).get("exchange_token")) in sus_tokens]
    by_key_series = [m["symbol"] for m in members if (m["instrument_key"], m.get("series")) in sus_key_series]
    tok_of = {r.get("exchange_token"): r for r in rows_s if r.get("segment") == "NSE_EQ"}
    rel = [r for r in rows_s if r.get("instrument_key") == KEYS["RELIANCE"]]
    out["suspended_file"] = {"last_modified": info["last_modified"], "rows": len(rows_s),
                             "members_whose_bod_eq_token_is_suspended": by_token,
                             "members_with_same_key_and_series_suspended": by_key_series,
                             "reliance_rows": [{k: r.get(k) for k in ("instrument_type", "exchange_token", "trading_symbol", "lot_size")} for r in rel][:10],
                             "hegraphite_like_rows": [{k: r.get(k) for k in ("name", "isin", "instrument_type", "trading_symbol")}
                                                      for r in rows_s if "HEG" in str(r.get("trading_symbol"))][:10]}

    out["finished_at"] = now_ist().isoformat(timespec="seconds")
    out["requests"] = {"count": len(req.log), "errors": [r for r in req.log if not r.get("ok")]}
    path = Q.write_report(out, ROOT / "runtime" / "qualification", now_ist(), "diagnostics")
    print(json.dumps({"file": str(path.relative_to(ROOT)), **out}, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
