"""Writes SYNTHETIC simulator runs for the Portfolio and Risk Control pages:

- runtime/simulator/synthetic/demo-session.json: a complete invented session with concurrent positions
  (target, stop, partial stop exit, delayed time exit, a max-long rejection, a missing-short-eligibility
  rejection, a data fault, a square-off whose bars are missing -> UNRESOLVED).
- runtime/simulator/synthetic/demo-checkpoint.json: the same session stopped at 10:56 (pending exit,
  partial fill and pending entries visible), as a restart checkpoint would be.
The books are also written to runtime/portfolio/synthetic/.

Everything is invented (instruments SYNTHETIC|*, formula prices, scripted decisions). It exercises the
real simulator, fill, cost, book and risk code; the numbers are NOT market data, NOT backtest results
and NOT evidence that any strategy works. No network, no orders, never touches the acquisition dataset.
Run: python tools/simulator_demo.py
"""

from __future__ import annotations

import dataclasses
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nse_trader.clock import IST  # noqa: E402
from nse_trader.config import project_paths  # noqa: E402
from nse_trader.marketdata.models import Candle  # noqa: E402
from nse_trader.portfolio import store as ST  # noqa: E402
from nse_trader.simulator import engine as E  # noqa: E402
from nse_trader.simulator.signals import ScriptedSignals  # noqa: E402
from nse_trader.strategy import spec as S  # noqa: E402

DAY = date(2026, 11, 30)
DATASET = "synthetic-demo-session-v1"


def t(hhmm):
    return datetime.combine(DAY, time(int(hhmm[:2]), int(hhmm[3:])), IST)


def flat(price, vol=50_000):
    out, s = [], t("09:15")
    while s <= t("15:29"):
        out.append(Candle(s, price, price + 0.05, price - 0.05, price, vol, 0.0, 1, True))
        s += timedelta(minutes=1)
    return out


def edit(bars, hhmm=None, frm=None, **kw):
    return [dataclasses.replace(b, **kw) if (hhmm and b.start == t(hhmm)) or (frm and b.start >= t(frm)) else b
            for b in bars]


def drop(bars, *hhmm):
    gone = {t(h) for h in hhmm}
    return [b for b in bars if b.start not in gone]


def decision(strategy, key, T, side, close, rank, *, atr=1.0, stop=None, vwap=None, eligible=True, failures=()):
    plan = ({"atr": atr, "stop_atr": 1.2, "target_r": 2.0, "time_exit_bars": 12} if strategy == "momentum_continuation"
            else {"atr": atr, "stop": stop, "swing_extreme": stop, "target_vwap_at_signal": vwap, "target_r": None,
                  "min_reward_r": 1.0, "time_exit_bars": 6})
    return {"strategy": strategy, "version": 2, "symbol": key.split("|")[1], "key": key, "decision_time": T,
            "side": side, "signal": True, "signal_bar_close": close, "rank": rank,
            "tradability": "ASSUMED" if eligible else None,
            "eligibility": {"side": side, "eligible": eligible, "failures": list(failures)},
            "labels": ["SYNTHETIC scripted decision"], "execution_uncertainties": ["SYNTHETIC instrument"],
            "rules": [], "exit_plan": plan}


def session():
    k = {n: f"SYNTHETIC|{n}" for n in ("SYNA", "SYNB", "SYNC", "SYND", "SYNE", "SYNF", "SYNG", "SYNH")}
    bars = {
        k["SYNA"]: edit(flat(100.0), "10:52", high=102.6),                                   # long target
        k["SYNB"]: edit(flat(200.0), "11:05", high=203.0),                                   # short stop
        k["SYNC"]: edit(edit(flat(150.0), frm="10:40", volume=4_000), "10:55", low=147.5),   # stop, partial exit
        k["SYND"]: drop(flat(100.0), "11:00"),                                               # time exit delayed
        k["SYNE"]: flat(120.0),                                                              # max longs
        k["SYNF"]: flat(80.0),                                                               # short ineligible
        k["SYNG"]: edit(flat(250.0), "10:12", high=240.0),                                   # invalid OHLC fault
        k["SYNH"]: drop(flat(90.0), *[f"15:{m:02d}" for m in range(10, 30)]),                # unresolved
    }
    sigs = [decision("momentum_continuation", k["SYNA"], t("10:30"), "long", 100.0, 1),
            decision("momentum_continuation", k["SYNB"], t("10:30"), "short", 200.0, 2, atr=2.0),
            decision("momentum_continuation", k["SYNC"], t("10:30"), "long", 150.0, 3, atr=1.5),
            decision("vwap_reversal", k["SYND"], t("10:30"), "long", 100.0, 1, stop=98.0, vwap=103.0),
            decision("momentum_continuation", k["SYNE"], t("10:35"), "long", 120.0, 1),
            decision("momentum_continuation", k["SYNF"], t("10:35"), "short", 80.0, 2, eligible=False,
                     failures=["short_selling UNKNOWN: no dated short-selling eligibility evidence (SYNTHETIC)"]),
            decision("momentum_continuation", k["SYNG"], t("10:30"), "long", 250.0, 4, atr=2.0),
            decision("momentum_continuation", k["SYNH"], t("14:25"), "long", 90.0, 1)]
    return bars, sigs


def make(run_id, bars, sigs):
    folder = project_paths().config_dir / "strategies"
    base = S.load_baselines(folder)
    refs = S.current_refs(folder, base)
    data = E.SessionData(day=DAY, bars_1m=bars, symbols={key: key.split("|")[1] for key in bars}, dataset_id=DATASET)
    return E.Simulator(data=data, baselines=base, refs=refs, source=ScriptedSignals(sigs), run_id=run_id,
                       mode="synthetic", slippage_scenario="conservative", circuit_scenario="exploratory",
                       strategies=["momentum_continuation", "vwap_reversal"])


def main() -> int:
    paths = project_paths()
    bars, sigs = session()
    for run_id, until in (("demo-session", None), ("demo-checkpoint", t("10:56"))):
        st = make(run_id, bars, sigs).run(until=until)
        p = E.save_run(st, paths.runtime / "simulator")
        ST.save(st["book"], paths.runtime / "portfolio")
        s = E.summary(st)
        print(f"wrote {p.relative_to(ROOT)}: status {s['status']} at {s['clock']}, fills {s['totals']['fills']}, "
              f"rejected {s['totals']['rejected']}, unresolved {len(s['unresolved'])} (SYNTHETIC)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
