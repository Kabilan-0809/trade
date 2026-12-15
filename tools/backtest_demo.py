"""Writes SYNTHETIC backtest runs and studies for the Backtesting Lab (runtime/backtest/synthetic/):

runs
- demo-both:      both strategies, separate books, exploratory circuit scenario (preset 'demo')
- demo-shared:    both strategies on one shared-capital book (experiment portfolio_shared_capital)
- demo-strict:    as demo-both under the STRICT circuit scenario: no dated circuit evidence, so every signal is
                  excluded and no trade happens (fail closed, by design)
- demo-shorts:    preset 'demo_short_evidence': dated short-selling evidence for SYN|BBB only, so only its
                  shorts may trade
- demo-severe-liq: severe slippage, exploratory circuit and exploratory liquidity
studies
- demo-compare:   strategy x side comparison
- demo-validate:  in-sample / validation / out-of-sample (out-of-sample lock written to runtime/backtest/oos_locks)
- demo-wf:        walk-forward, train 6 / test 3 sessions

Everything is invented (instruments SYN|*, formula prices). It exercises the real strategy, indicator,
eligibility, book, risk, simulator and cost code; the numbers are NOT market data, NOT backtest results and
NOT evidence that any strategy works. No network, no orders, never touches the acquisition dataset.
Run: python tools/backtest_demo.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nse_trader.backtest import data as D  # noqa: E402
from nse_trader.backtest import engine as BE  # noqa: E402
from nse_trader.backtest import experiments as X  # noqa: E402
from nse_trader.backtest import metrics as M  # noqa: E402
from nse_trader.config import project_paths  # noqa: E402

FOLDER = ROOT / "config" / "strategies"


def main() -> int:
    root = project_paths().runtime / "backtest"
    demo = D.preset_world("demo")
    first = D.preset_first_session("demo").isoformat()
    runs = [
        (BE.BacktestConfig(run_id="demo-both", start=first, circuit="exploratory", label="both, separate books"), demo),
        (BE.BacktestConfig(run_id="demo-shared", start=first, circuit="exploratory",
                           experiments=["portfolio_shared_capital"], label="both, shared capital"), demo),
        (BE.BacktestConfig(run_id="demo-strict", start=first, circuit="strict", label="strict circuit scenario"), demo),
        (BE.BacktestConfig(run_id="demo-shorts", start=first, circuit="exploratory",
                           label="dated short evidence for SYN|BBB"), D.preset_world("demo_short_evidence")),
        (BE.BacktestConfig(run_id="demo-severe-liq", start=first, circuit="exploratory", slippage="severe",
                           liquidity="exploratory", label="severe slippage, exploratory liquidity"), demo),
    ]
    for cfg, src in runs:
        st = BE.Backtest(cfg, src, folder=FOLDER).run()
        p = BE.save(st, root)
        s = M.report(st)["summary"]
        print(f"{cfg.run_id}: {s['trades']} trades, {s['sessions']} sessions -> {p.relative_to(ROOT)}")
    base = BE.BacktestConfig(run_id="demo-compare", start=first, circuit="exploratory")
    sd = X.compare(base, {"strategy": ["momentum_only", "reversal_only", "both_separate", "both_shared"],
                          "side": ["all", "long_only", "short_only"]}, demo, FOLDER)
    print("demo-compare ->", X.save_study(sd, root).relative_to(ROOT))
    cands = X.matrix(BE.BacktestConfig(run_id="demo-validate", start=first, circuit="exploratory"),
                     {"strategy": ["momentum_only", "reversal_only", "both_separate"]})
    sd = X.validate(BE.BacktestConfig(run_id="demo-validate", start=first, circuit="exploratory"), cands, demo,
                    FOLDER, lock_root=root)
    print("demo-validate ->", X.save_study(sd, root).relative_to(ROOT), "selected", sd["selection"]["selected"])
    wbase = BE.BacktestConfig(run_id="demo-wf", start=first, circuit="exploratory")
    sd = X.walk_forward(wbase, X.matrix(wbase, {"strategy": ["momentum_only", "reversal_only"]}), demo, FOLDER,
                        train=6, test=3)
    print("demo-wf ->", X.save_study(sd, root).relative_to(ROOT), sd["aggregate_test_only"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
