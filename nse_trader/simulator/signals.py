"""Signal sources for the simulator. A source is asked once per decision time T with a view that
holds only data ending at or before T (the simulator builds the view; nothing later exists in it).

- StrategySignals runs the existing strategy modules (momentum.evaluate / reversal.evaluate) over
  the view: universe ranking at T (common.rank_universe), strategy decisions, then candidate
  ranking (common.rank_candidates). No strategy logic lives here. LSRR (lsrr@N, additive) is
  registered here too; only modules declaring ACCEPTS_TICK receive the optional per-instrument tick
  record (tick_by_key), so the momentum / reversal calls are unchanged.
- ScriptedSignals replays pre-built decision records at their decision time (synthetic scenario
  tests only). The simulator applies the same gates, risk checks and fills to both.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from ..strategy import common as C
from ..strategy import lsrr as LSRR
from ..strategy import momentum as MOM
from ..strategy import reversal as REV

STRATEGY_MODULES = {MOM.STRATEGY_ID: MOM, REV.STRATEGY_ID: REV, LSRR.STRATEGY_ID: LSRR}


@dataclass(frozen=True)
class View:
    """Everything a decision at T may use. bars_5m: prior sessions + today's derived 5-minute bars
    ending <= T (bars built from fewer than five valid minutes are marked incomplete)."""
    t: datetime
    day: date
    bars_5m: dict
    bars_1m: dict
    symbols: dict


class StrategySignals:
    def __init__(self, *, strategies: dict[str, dict], common: dict, mode: str, prev_by_key: dict,
                 eligibility_by_key: dict, circuit_scenario: str | None, tick_by_key: dict | None = None):
        """strategies: {strategy_id: spec}. mode: the strategy mode ('historical' or 'paper').
        tick_by_key (optional): {key: {"value", "source", "verified", "units", "effective_from"[, "effective_to"]}}
        per-instrument tick-size references; LSRR uses one only with complete provenance (lsrr.tick_reference_problem),
        else its labelled assumption. Passed only to
        strategy modules that declare ACCEPTS_TICK; a missing key means no validated value."""
        for sid in strategies:
            if sid not in STRATEGY_MODULES:
                raise ValueError(f"unknown strategy {sid}")
        C.check_mode(mode)
        self.strategies, self.common, self.mode = strategies, common, mode
        self.prev, self.el, self.circuit = prev_by_key, eligibility_by_key, circuit_scenario
        self.tick = dict(tick_by_key or {})

    def decide(self, view: View) -> list[dict]:
        rows = []
        for key in sorted(view.bars_5m):
            bar = C.signal_bar(view.bars_5m[key], view.t)
            prev = self.prev.get(key)
            chg = C.session_change_pct(bar.close, prev) if (bar is not None and prev) else None
            rows.append({"symbol": view.symbols.get(key, key), "key": key, "change_pct": chg})
        membership = C.rank_universe(rows, self.common["universe"]["top_n"])
        out = []
        for sid in sorted(self.strategies):
            spec, mod = self.strategies[sid], STRATEGY_MODULES[sid]
            takes_tick = getattr(mod, "ACCEPTS_TICK", False)
            decided = []
            for key in sorted(view.bars_5m):
                if key not in self.prev or key not in self.el:
                    decided.append({"strategy": sid, "key": key, "symbol": view.symbols.get(key, key),
                                    "decision_time": view.t, "signal": False,
                                    "rejections": ["no previous close or eligibility evidence supplied (fail closed)"]})
                    continue
                decided.append(mod.evaluate(symbol=view.symbols.get(key, key), key=key, bars_5m=view.bars_5m[key],
                                            t=view.t, prev=self.prev[key], membership=membership,
                                            eligibility=self.el[key], spec=spec, common=self.common, mode=self.mode,
                                            circuit_scenario=self.circuit,
                                            **({"tick": self.tick.get(key)} if takes_tick else {})))
            acc = [d for d in decided if d.get("signal")]
            ranked = {d["key"]: d for d in C.rank_candidates(acc, spec["ranking"])} if acc else {}
            out += [ranked.get(d["key"], d) if d.get("signal") else d for d in decided]
        return out


class ScriptedSignals:
    """Pre-built decision records, each released only at its own decision_time."""

    def __init__(self, records: list[dict]):
        for r in records:
            if not isinstance(r.get("decision_time"), datetime):
                raise ValueError("scripted signals need a decision_time")
        self.records = list(records)

    def decide(self, view: View) -> list[dict]:
        return [r for r in self.records if r["decision_time"] == view.t]
