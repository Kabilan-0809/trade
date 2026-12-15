"""Writes a SYNTHETIC demonstration book to runtime/portfolio/synthetic/demo.json so the
Portfolio and Risk Control pages have something clearly labelled to display.

Everything is invented: instruments are named SYNTHETIC|SYN*, prices and volumes are
formulas, signals are hand-built. It exercises the real deterministic engine (allocation,
risk gates, sizing, next-open fills with slippage, stop / target fills, date-effective
charges, accounting, persistence), but the numbers are NOT market data, NOT backtest
results and NOT evidence that any strategy works.

No network, no orders, never touches the acquisition dataset. Run:
    python tools/portfolio_demo.py
"""

from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nse_trader.clock import IST  # noqa: E402
from nse_trader.config import project_paths  # noqa: E402
from nse_trader.execution import costs as C  # noqa: E402
from nse_trader.execution import fills as F  # noqa: E402
from nse_trader.marketdata.models import Candle  # noqa: E402
from nse_trader.portfolio import book as B  # noqa: E402
from nse_trader.portfolio import meta as M  # noqa: E402
from nse_trader.portfolio import risk as K  # noqa: E402
from nse_trader.portfolio import store as ST  # noqa: E402
from nse_trader.strategy import spec as S  # noqa: E402

DAY = date(2026, 11, 30)            # a fixed date; the session itself is invented
SCENARIO = "base"
LABEL = "SYNTHETIC DEMO: invented prices, volumes and signals; not market data, not results"


def at(h, m):
    return datetime(DAY.year, DAY.month, DAY.day, h, m, tzinfo=IST)


def bars(start, end, price_fn, vol):
    out, t = [], start
    while t < end:
        o, c = price_fn(t), price_fn(t + timedelta(minutes=1))
        out.append(Candle(t, o, max(o, c) * 1.0005, min(o, c) * 0.9995, c, vol, 0.0, 1, True))
        t += timedelta(minutes=1)
    return out


def path(base, drift_per_min, t0):
    return lambda t: round(base + drift_per_min * (t - t0).total_seconds() / 60.0, 2)


def main() -> int:
    paths = project_paths()
    folder = paths.config_dir / "strategies"
    base = S.load_baselines(folder)
    refs = S.current_refs(folder, base)
    port, ex = base[refs["portfolio"]]["doc"], base[refs["execution"]]["doc"]
    bps, stop_extra = F.scenario_bps(ex, SCENARIO)
    T = at(10, 30)
    created = at(9, 15)
    meta = M.run_metadata(base, {k: refs[k] for k in ("common", "portfolio", "execution", "momentum_continuation",
                                                       "vwap_reversal")},
                          mode="synthetic", created_at=created, slippage_scenario=SCENARIO, circuit_scenario=None)
    meta["labels"].insert(0, LABEL)
    book = B.new_book(book_id="demo", mode="synthetic", strategies=["momentum_continuation", "vwap_reversal"],
                      initial_capital=port["initial_capital"], metadata=meta, created_at=created)
    B.start_day(book, DAY, created)

    # name, side, strategy, rank, price at T, stop, target, drift/min after T, volume per 1m bar, eligible
    spec = [("SYNA", "long", "momentum_continuation", 1, 500.0, 494.0, 512.0, +0.40, 40_000, True),
            ("SYNB", "long", "momentum_continuation", 2, 1200.0, 1188.0, 1224.0, -0.70, 30_000, True),
            ("SYNC", "short", "vwap_reversal", 1, 300.0, 303.0, 295.0, -0.05, 2_000, True),
            ("SYND", "short", "vwap_reversal", 2, 800.0, 808.0, 790.0, -0.10, 50_000, False),
            ("SYNE", "long", "momentum_continuation", 3, 150.0, 148.5, 153.0, +0.01, 60_000, True)]
    series, cands = {}, []
    for sym, side, strat, rank, px, stop, tgt, drift, vol, ok in spec:
        key = f"SYNTHETIC|{sym}"
        pre = bars(at(9, 15), T, path(px - 2.0, 2.0 / 75.0, at(9, 15)), vol)
        post = bars(T, at(11, 30), path(px, drift, T), vol)
        series[key] = (pre, post)
        fails = [] if ok else ["short_selling UNKNOWN: no dated short-selling eligibility evidence (SYNTHETIC)"]
        sig = {"signal": True, "side": side, "key": key, "tradability": "ASSUMED", "entry_at": T,
               "labels": [LABEL], "execution_uncertainties": ["SYNTHETIC instrument"],
               "eligibility": {"side": side, "eligible": ok, "failures": fails}}
        cands.append({"intent_id": K.intent_id(strat, key, T), "strategy": strat, "key": key, "symbol": sym,
                      "side": side, "reference_price": px, "stop": stop, "target": tgt, "rank": rank,
                      "entry_at": T, "signal": sig})

    alloc = K.allocate(book, cands, portfolio=port, now=T, kill_switch=False,
                       prior_1m_by_key={k: v[0] for k, v in series.items()})
    model_sha = base[refs["execution"]]["sha256"]
    cutoff = at(14, 30)
    by_key = {c["key"]: c for c in cands}
    for d in alloc["accepted"]:
        c = by_key[d["key"]]
        f = F.entry_fill(series[d["key"]][1], T, d["side"], bps, cutoff)
        if not f["filled"]:
            continue
        ch = C.order_charges(f["action"], d["qty"], f["price"], DAY, ex, refs["execution"], model_sha)
        B.open_position(book, intent_id=d["intent_id"], key=d["key"], symbol=d["symbol"], side=d["side"],
                        strategy=d["strategy"], qty=d["qty"], fill=f, stop=c["stop"], target=c["target"],
                        charges=ch, at=f["time"], tradability="ASSUMED", labels=[LABEL])

    now = at(11, 15)
    for key in sorted(book["positions"]):
        p = book["positions"][key]
        for b in series[key][1]:
            if b.start <= datetime.fromisoformat(p["entry_time"]) or b.start >= now:
                continue
            e = F.exit_on_bar(b, p["side"], p["stop"], p["target"], bps, stop_extra)
            if e["exit"]:
                ch = C.order_charges(e["action"], p["qty"], e["price"], DAY, ex, refs["execution"], model_sha)
                B.close_position(book, key=key, fill=e, reason=e["reason"], charges=ch, at=e["time"])
                break
    marks = {}
    for key in book["positions"]:
        last = [b for b in series[key][1] if b.end <= now][-1]
        marks[key] = {"price": last.close, "time": last.end.isoformat(timespec="minutes")}
    B.set_marks(book, marks)
    B.check_daily_loss(book, port["limits"]["max_daily_loss_pct"], now)
    book["metadata"]["demo_allocation"] = {
        "decided_at": T.isoformat(timespec="minutes"), "order": alloc["order"],
        "accepted": [{k: d[k] for k in ("symbol", "side", "strategy", "qty", "binding")} for d in alloc["accepted"]],
        "rejected": [{"symbol": d["symbol"], "side": d["side"], "reasons": d["reasons"], "binding": d["binding"]}
                     for d in alloc["rejected"]]}
    out = ST.save(book, paths.runtime / "portfolio")
    print(f"wrote {out.relative_to(ROOT)} ({LABEL})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
