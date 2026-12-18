"""Event-driven backtester (Phase 6): chronological multi-session, multi-instrument replay that coordinates
the existing components. It contains no strategy, indicator, eligibility, sizing, risk, fill or cost logic:

  sessions (chronological) -> InputBuilder (data.py: history, previous close, dated eligibility evidence,
  all from data before the session) -> signal source (simulator.signals.StrategySignals over the strategy
  modules, or ScriptedSignals in synthetic scenario tests) -> one simulator@2 session (Simulator: 8-step
  event order, 1-minute execution, risk manager, book, costs) -> session result -> session-boundary policy.

Books: the portfolio spec's "books" decides the chains. "separate": each strategy trades its own book
with its own capital (one chain per strategy, reported separately and combined); "shared": one book for
all strategies (one chain). Chains are independent and run in a fixed order.

Session-boundary policies (explicit, backtest level; the simulator itself never continues a session):
- FLAT_AT_SESSION_END: positions must be exited inside the session. A position without an executable
  exit stays UNRESOLVED (no square-off fabricated): it goes to the run's unresolved ledger with its last
  known valuation (never realised), the capital at its entry cost is LOCKED (unavailable to later
  sessions), and the run is flagged as containing unresolved exposure. Positions are never carried.
- REJECT_UNRESOLVED: a session that ends with an unresolved position stops the chain; later sessions are
  listed as not run.
Overnight carry and next-day execution are not implemented (they need their own policy and review).

Capital: each session starts with the capital the previous session ended with on a realised basis
(initial + realised net P&L), minus locked capital; the source is recorded with the session.

Restart: `run(checkpoint=fn)` calls fn(state) after EVERY completed session; `run_checkpointed` passes a
function that commits the whole run state to disk (atomic: temp file, flush, fsync, os.replace with retries,
SHA-256 over the canonical state) before the loop moves on. The state's `progress` block names the last
completed session and the next session of every chain. A session is only ever persisted as completed after
its full result is in the state; an interrupted write leaves the previous committed checkpoint intact (the
temp file is never the checkpoint). `run(until=...)` additionally stops inside a session; the caller then
saves the state, which holds that session's simulator checkpoint. Without a checkpoint function nothing is
written during the run (the CLI always passes one). A resumed run must have the same run id, mode,
configuration hash (settings, spec hashes, data fingerprint = for historical runs the readiness-gate
fingerprint), data fingerprint and code fingerprint, and a structurally complete state; it continues at
the next uncompleted session, never re-runs a completed one, and gives the identical result.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import time as _time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time
from pathlib import Path

from .. import __version__
from ..clock import IST
from ..portfolio import book as B
from ..portfolio import store as ST
from ..simulator import engine as E
from ..simulator.signals import STRATEGY_MODULES, ScriptedSignals, StrategySignals
from ..strategy import common as C
from ..strategy import spec as S
from . import data as D

BACKTEST_VERSION = "1.0.0"
BT_FORMAT = 1
CHECKPOINT_FORMAT = 1
SESSION_POLICIES = ("FLAT_AT_SESSION_END", "REJECT_UNRESOLVED")
RUN_MODES = ("synthetic", "historical", "paper")
SIGNAL_SOURCES = ("strategy", "scripted")
CODE_MODULES = ("backtest/engine.py", "backtest/data.py", "backtest/metrics.py", "simulator/engine.py",
                "simulator/signals.py", "strategy/common.py", "strategy/momentum.py", "strategy/reversal.py",
                "strategy/lsrr.py", "strategy/spec.py", "portfolio/book.py", "portfolio/risk.py", "execution/fills.py",
                "execution/costs.py", "indicators.py", "marketdata/datasets.py")


class BacktestError(ValueError):
    """Refused configuration or run."""


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def code_fingerprint() -> str:
    root = Path(__file__).resolve().parent.parent
    h = hashlib.sha256()
    for rel in CODE_MODULES:
        h.update(rel.encode())
        h.update((root / rel).read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


@dataclass
class BacktestConfig:
    run_id: str
    mode: str = "synthetic"
    strategies: list = field(default_factory=lambda: ["momentum_continuation", "vwap_reversal"])
    experiments: list = field(default_factory=list)     # experiment ids (each replaces one component spec)
    start: str | None = None                            # first session (ISO date), inclusive
    end: str | None = None                              # last session, inclusive
    universe: list | None = None                        # instrument keys (None = the source's universe)
    capital: float | None = None                        # None = the portfolio spec's initial capital
    slippage: str = "conservative"
    circuit: str | None = "strict"                      # strict | exploratory (historical / synthetic); None in paper
    liquidity: str = "strict"                           # strict | exploratory (simulator@2)
    session_policy: str = "FLAT_AT_SESSION_END"
    signals: str = "strategy"                           # strategy | scripted (synthetic scenario tests only)
    label: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


# ------------------------------------------------------------------ resolution


def resolve(cfg: BacktestConfig, folder: Path) -> dict:
    """Validated baselines (+ the configuration's experiments as their own refs) and the refs to use."""
    if cfg.mode == "live" or cfg.mode not in RUN_MODES:
        raise BacktestError(f"mode {cfg.mode!r} refused (only {RUN_MODES}; live trading is never simulated here)")
    if cfg.session_policy not in SESSION_POLICIES:
        raise BacktestError(f"session policy {cfg.session_policy!r}: only {SESSION_POLICIES} (overnight carry is "
                            "not implemented)")
    if cfg.signals not in SIGNAL_SOURCES:
        raise BacktestError(f"signals {cfg.signals!r}")
    if cfg.signals == "scripted" and cfg.mode != "synthetic":
        raise BacktestError("scripted decisions are for synthetic scenario tests only")
    if cfg.mode == "paper" and cfg.circuit is not None:
        raise BacktestError("paper simulation has no circuit scenario (missing limits always fail closed)")
    if cfg.mode != "paper" and cfg.circuit not in C.CIRCUIT_SCENARIOS:
        raise BacktestError(f"circuit scenario {cfg.circuit!r}: one of {C.CIRCUIT_SCENARIOS}")
    if not cfg.strategies or any(s not in STRATEGY_MODULES for s in cfg.strategies) or \
            len(set(cfg.strategies)) != len(cfg.strategies):
        raise BacktestError(f"strategies {cfg.strategies!r}: a non-empty subset of {sorted(STRATEGY_MODULES)}")
    if cfg.capital is not None and not (isinstance(cfg.capital, (int, float)) and cfg.capital > 0):
        raise BacktestError("capital must be positive")
    if not E.RUN_ID_RE.match(cfg.run_id):
        raise BacktestError(f"run id {cfg.run_id!r}: lowercase letters, digits, _ and - only")
    base = S.load_baselines(folder)
    try:     # an isolated strategy (lsrr) runs alone with the execution spec it requires; mixed runs refused
        refs = S.run_refs(folder, base, list(cfg.strategies))
    except S.SpecError as e:
        raise BacktestError(str(e)) from None
    exps = S.load_experiments(folder, base) if cfg.experiments else {}
    aug = dict(base)
    applied = []
    for eid in cfg.experiments:
        if eid not in exps:
            raise BacktestError(f"unknown experiment {eid!r}")
        x = exps[eid]
        comp = x["spec"]["id"]
        if comp not in refs:
            raise BacktestError(f"experiment {eid}: component {comp} is not used by runs")
        if x["base"] != refs[comp]:
            raise BacktestError(f"experiment {eid} is based on {x['base']}, but runs use {refs[comp]}")
        if any(a["component"] == comp for a in applied):
            raise BacktestError(f"two experiments change {comp}; an experiment changes exactly one parameter")
        ref = f"{comp}@{x['base'].split('@')[1]}+{eid}"
        aug[ref] = {"doc": x["spec"], "sha256": x["sha256"], "file": f"experiments/{eid}.json"}
        refs[comp] = ref
        applied.append({"experiment": eid, "component": comp, "base": x["base"], "change": x["change"],
                        "sha256": x["sha256"]})
    if cfg.liquidity not in aug[refs["simulator"]]["doc"]["liquidity_scenarios"]:
        raise BacktestError(f"liquidity scenario {cfg.liquidity!r}")
    if cfg.slippage not in aug[refs["execution"]]["doc"]["slippage_scenarios"]:
        raise BacktestError(f"slippage scenario {cfg.slippage!r}")
    return {"baselines": aug, "refs": refs, "experiments": applied}


def config_hash(cfg: BacktestConfig, res: dict, data_fp: str, scripted_fp: str | None) -> str:
    specs = {k: {"ref": r, "sha256": res["baselines"][r]["sha256"]} for k, r in sorted(res["refs"].items())}
    return _sha({"config": cfg.to_dict() | {"run_id": None, "label": None}, "specs": specs, "data": data_fp,
                 "scripted": scripted_fp, "backtest_version": BACKTEST_VERSION})


# ------------------------------------------------------------------ signal recording


class Recording:
    """Wraps a signal source; tallies decisions (no change to them) for the circuit and rejection reports."""

    def __init__(self, inner):
        self.inner = inner
        self.records: list[dict] = []

    def decide(self, view):
        out = self.inner.decide(view)
        for d in out:
            self.records.append({k: d.get(k) for k in ("strategy", "key", "side", "signal", "eligibility",
                                                       "rules", "rejections")})
        return out

    def summary(self) -> dict:
        cc = C.circuit_counts([r for r in self.records if r.get("eligibility")])
        sig = [r for r in self.records if r.get("signal")]
        side_rej = {"long": 0, "short": 0}
        for r in self.records:
            el = r.get("eligibility") or {}
            if not r.get("signal") and el.get("side") in side_rej and not el.get("eligible") \
                    and all(x.get("pass") for x in r.get("rules") or []):
                side_rej[el["side"]] += 1
        return {"decisions": len(self.records), "signals": len(sig),
                "signals_by_side": {s: sum(1 for r in sig if r.get("side") == s) for s in ("long", "short")},
                "rules_passed_but_ineligible_by_side": side_rej, "circuit": cc}


# ------------------------------------------------------------------ the run


def _iso(x) -> str | None:
    return x.isoformat() if x is not None else None


class Backtest:
    def __init__(self, cfg: BacktestConfig, source, *, folder: Path, scripted: list[dict] | None = None,
                 state: dict | None = None):
        self.cfg, self.src = cfg, source
        self.res = resolve(cfg, folder)
        if cfg.mode == "historical" and getattr(source, "kind", None) != "historical":
            raise BacktestError("historical mode needs the readiness-gated HistoricalSource")
        if cfg.mode in ("synthetic", "paper") and getattr(source, "kind", None) != "synthetic":
            raise BacktestError(f"{cfg.mode} mode runs on a synthetic world only (paper simulation over real "
                                "history is not supported)")
        if cfg.signals == "scripted" and scripted is None:
            raise BacktestError("scripted signals need decision records")
        self.scripted = scripted or []
        base, refs = self.res["baselines"], self.res["refs"]
        self.common = base[refs["common"]]["doc"]
        self.port = base[refs["portfolio"]]["doc"]
        self.specs = {s: base[refs[s]]["doc"] for s in cfg.strategies}
        self.capital0 = float(cfg.capital) if cfg.capital is not None else float(self.port["initial_capital"])
        all_sessions = source.sessions()
        lo = date.fromisoformat(cfg.start) if cfg.start else all_sessions[0]
        hi = date.fromisoformat(cfg.end) if cfg.end else all_sessions[-1]
        self.sessions = [d for d in all_sessions if lo <= d <= hi]
        if not self.sessions:
            raise BacktestError(f"no sessions between {lo} and {hi}")
        uni = source.universe()
        keys = sorted(cfg.universe) if cfg.universe is not None else sorted(uni)
        miss = [k for k in keys if k not in uni]
        if miss:
            raise BacktestError(f"universe keys not in the source: {miss[:5]}")
        self.keys = keys
        self.symbols = {k: uni[k] for k in keys}
        hist = max(sp["indicators"]["rvol_lookback_sessions"] for sp in self.specs.values())
        if cfg.mode == "historical":
            need = max(hist, self.common["eligibility"]["avg_traded_value_sessions"])
            warm = getattr(source, "warmup_sessions", 0)
            if need > warm:
                raise BacktestError(f"the longest rolling lookback is {need} sessions but the dataset's post-event "
                                    f"warm-up is {warm}; a lookback could mix price bases (refused)")
        self.inputs = D.InputBuilder(source, self.common, hist)
        self.data_fp = source.fingerprint()
        sfp = _sha([{k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in r.items()}
                    for r in self.scripted]) if cfg.signals == "scripted" else None
        self.hash = config_hash(cfg, self.res, self.data_fp, sfp)
        self.code = code_fingerprint()
        books = self.port["books"]
        chains = [[s] for s in cfg.strategies] if books == "separate" and len(cfg.strategies) > 1 \
            else [list(cfg.strategies)]
        if state is None:
            state = self._new_state(chains)
        else:
            for k, v in (("run_id", cfg.run_id), ("mode", cfg.mode), ("config_hash", self.hash),
                         ("data_fingerprint", self.data_fp), ("code_fingerprint", self.code)):
                if state.get(k) != v:
                    raise BacktestError(f"saved backtest {k} differs; refusing to continue (start a new run)")
            self._check_resumable(state, chains)
        self.st = state
        self._update_progress()

    def _check_resumable(self, state: dict, chains: list) -> None:
        """Structural check of a saved state before resuming (the checksum already proves it is unaltered)."""
        if state.get("format") != BT_FORMAT or state.get("kind") != "backtest_run":
            raise BacktestError(f"saved state is not a backtest run of format {BT_FORMAT}; refusing to resume")
        if state.get("status") not in ("ready", "running", "completed"):
            raise BacktestError(f"saved state has status {state.get('status')!r}; refusing to resume")
        md = state.get("metadata") or {}
        rng = md.get("date_range") or {}
        if (rng.get("first"), rng.get("last"), rng.get("sessions")) != \
                (_iso(self.sessions[0]), _iso(self.sessions[-1]), len(self.sessions)):
            raise BacktestError("saved state covers another session range; refusing to resume")
        if (md.get("universe") or {}).get("keys") != self.keys:
            raise BacktestError("saved state has another universe; refusing to resume")
        saved = state.get("chains")
        if not isinstance(saved, list) or [c.get("strategies") for c in saved] != chains:
            raise BacktestError("saved state has other strategy chains; refusing to resume")
        days = [_iso(d) for d in self.sessions]
        for ch in saved:
            n = ch.get("next")
            if not isinstance(n, int) or not 0 <= n <= len(days):
                raise BacktestError(f"chain {ch.get('id')}: invalid next-session index; refusing to resume")
            if [s.get("day") for s in ch.get("sessions", [])] != days[:n]:
                raise BacktestError(f"chain {ch.get('id')}: completed sessions do not match the session list "
                                    "(incomplete or inconsistent checkpoint); refusing to resume")
            cur = ch.get("current")
            if cur is not None and (n >= len(days) or cur.get("day") != days[n]):
                raise BacktestError(f"chain {ch.get('id')}: saved in-session checkpoint is not for the next "
                                    "session; refusing to resume")
        prog = state.get("progress")
        if prog is not None and [c.get("sessions_completed") for c in prog.get("chains", [])] != [c["next"] for c in saved]:
            raise BacktestError("saved progress block disagrees with the chains; refusing to resume")

    def _update_progress(self) -> None:
        """Deterministic progress block (no wall-clock time), kept in the state."""
        days = [_iso(d) for d in self.sessions]
        out = []
        for ch in self.st["chains"]:
            n = ch["next"]
            out.append({"id": ch["id"], "sessions_completed": n, "sessions_total": len(days),
                        "last_completed_session": days[n - 1] if n else None,
                        "next_session": days[n] if n < len(days) and ch["stopped"] is None else None,
                        "in_session": (ch["current"] or {}).get("day")})
        done = sum(c["sessions_completed"] for c in out)
        self.st["progress"] = {"checkpoint_format": CHECKPOINT_FORMAT, "chains": out,
                               "sessions_completed": done, "sessions_total": len(days) * len(out)}

    def _new_state(self, chains) -> dict:
        prov = self.src.provenance()
        cfg = self.cfg
        labels = list(prov.get("labels", []))
        if cfg.mode in ("historical", "synthetic"):
            labels.append(self.common.get("tradability_assumption_label", "UNVERIFIED HISTORICAL TRADABILITY ASSUMPTION")
                          + " applies to longs; shorts need dated evidence")
        if cfg.circuit == "exploratory":
            labels.append("EXPLORATORY CIRCUIT SCENARIO: " + self.common.get("circuit_assumption_label",
                                                                             "UNVERIFIED CIRCUIT-LIMIT ASSUMPTION"))
        if cfg.liquidity == "exploratory":
            labels.append("EXPLORATORY LIQUIDITY SCENARIO: exit fallback fills are LIQUIDITY ASSUMED, not verified")
        if cfg.mode == "historical" and D.SURVIVORSHIP_WARNING not in labels:
            labels.insert(0, D.SURVIVORSHIP_WARNING)
        base, refs = self.res["baselines"], self.res["refs"]
        ex = base[refs["execution"]]["doc"]
        meta = {
            "run_id": cfg.run_id, "mode": cfg.mode,
            "data_label": {"synthetic": "SYNTHETIC", "historical": "HISTORICAL REPLAY", "paper": "PAPER (simulated)"}[cfg.mode],
            "dataset": prov, "dataset_id": prov["dataset_id"], "dataset_version": prov["dataset_version"],
            "data_fingerprint": self.data_fp,
            "strategy_versions": {s: refs[s] for s in cfg.strategies},
            "specs": {k: {"ref": r, "sha256": base[r]["sha256"]} for k, r in sorted(refs.items())},
            "experiments": self.res["experiments"],
            "simulator": {"ref": refs["simulator"], "version": E.SIMULATOR_VERSION,
                          "sha256": base[refs["simulator"]]["sha256"]},
            "execution_model": {"ref": refs["execution"], "sha256": base[refs["execution"]]["sha256"]},
            "cost_model": {"ref": refs["execution"], "sha256": base[refs["execution"]]["sha256"],
                           "schedule": ex.get("cost_schedule"),
                           "verified": all(e.get("verified") for e in ex.get("cost_schedule") or [])},
            "slippage_scenario": cfg.slippage, "slippage_bps": ex["slippage_scenarios"][cfg.slippage],
            "circuit_scenario": cfg.circuit, "liquidity_scenario": cfg.liquidity,
            "eligibility_assumptions": {
                "policy": self.common["historical_eligibility_policy"],
                "longs": "UNVERIFIED HISTORICAL TRADABILITY ASSUMPTION (labelled) unless dated evidence exists",
                "shorts": "rejected without dated short-selling / surveillance evidence for the session",
                "evidence_source": self.src.evidence.source, "never_retroactive": True},
            "capital": {"initial": self.capital0, "books": self.port["books"],
                        "label": self.port.get("initial_capital_label")},
            "date_range": {"first": _iso(self.sessions[0]), "last": _iso(self.sessions[-1]),
                           "sessions": len(self.sessions)},
            "universe": {"keys": self.keys, "size": len(self.keys)},
            "session_policy": cfg.session_policy, "signals": cfg.signals,
            "software": {"package": __version__, "backtest": BACKTEST_VERSION, "simulator": E.SIMULATOR_VERSION,
                         "code_fingerprint": self.code},
            "config": cfg.to_dict(), "config_hash": self.hash, "labels": labels}
        return {"format": BT_FORMAT, "kind": "backtest_run", "run_id": cfg.run_id, "mode": cfg.mode,
                "status": "ready", "config_hash": self.hash, "data_fingerprint": self.data_fp,
                "code_fingerprint": self.code, "metadata": meta, "started_at": None, "ended_at": None,
                "chains": [{"id": "+".join(ch), "strategies": ch, "capital": self.capital0, "next": 0,
                            "locked_capital": 0.0, "stopped": None, "sessions": [], "unresolved_ledger": [],
                            "current": None} for ch in chains]}

    # -------------------------------------------------------------- loop

    def run(self, until: datetime | None = None, checkpoint=None) -> dict:
        """Run every chain to the end of the range, or stop at `until` (a 1-minute bar start inside a session;
        the state then holds that session's simulator checkpoint). checkpoint(state), if given, is called after
        every completed session with the progress block updated; an exception from it stops the run (the
        session is then not committed and a resume runs it again)."""
        if self.st["status"] == "completed":
            return self.st
        self.st["status"] = "running"
        for ch in self.st["chains"]:
            while ch["stopped"] is None and ch["next"] < len(self.sessions):
                day = self.sessions[ch["next"]]
                if until is not None and day > until.date():
                    self._update_progress()
                    return self.st
                stop_inside = until if (until is not None and day == until.date()) else None
                done = self._session(ch, day, stop_inside)
                self._update_progress()
                if not done:
                    return self.st
                if checkpoint is not None:
                    checkpoint(self.st)
            if ch["stopped"] is not None:
                ch["not_run"] = [_iso(d) for d in self.sessions[ch["next"]:]]
        self.st["status"] = "completed"
        self._update_progress()
        return self.st

    def _sim(self, ch: dict, day: date, state: dict | None):
        cfg = self.cfg
        inp = self.inputs.build(day, self.keys)
        if cfg.mode == "historical":
            leak = sorted(k for k, b in inp.bars_1m.items() if b and not self.src.is_tradeable(k, day))
            if leak:
                raise BacktestError(f"{day}: bars of excluded or not-tradeable session(s) {leak[:5]} reached the "
                                    "replay; refused (fail closed)")
        if cfg.signals == "strategy":
            src = StrategySignals(strategies={s: self.specs[s] for s in ch["strategies"]}, common=self.common,
                                  mode="paper" if cfg.mode == "paper" else "historical", prev_by_key=inp.prev,
                                  eligibility_by_key=inp.eligibility, circuit_scenario=cfg.circuit)
        else:
            src = ScriptedSignals([r for r in self.scripted if r["decision_time"].date() == day
                                   and r["strategy"] in ch["strategies"]])
        rec = Recording(src)
        data = E.SessionData(day=day, bars_1m=inp.bars_1m, symbols=dict(self.symbols),
                             dataset_id=self.st["metadata"]["dataset_id"], history_5m=inp.history_5m)
        sim = E.Simulator(data=data, baselines=self.res["baselines"], refs=self.res["refs"], source=rec,
                          run_id=f"{self.cfg.run_id}-{ch['id'].replace('_', '')[:24]}-{day:%Y%m%d}"[:60].lower()
                          .replace("+", "-"),
                          mode="paper" if cfg.mode == "paper" else ("historical" if cfg.mode == "historical" else "synthetic"),
                          slippage_scenario=cfg.slippage, circuit_scenario=cfg.circuit, strategies=ch["strategies"],
                          liquidity_scenario=cfg.liquidity, initial_capital=ch["capital"],
                          capital_source=("backtest start" if ch["next"] == 0 else
                                          "previous session realised equity" + (" minus capital locked in UNRESOLVED "
                                                                                "positions" if ch["locked_capital"] else "")),
                          state=state)
        return sim, rec, inp

    def _session(self, ch: dict, day: date, until: datetime | None) -> bool:
        cur = ch["current"]
        sim, rec, inp = self._sim(ch, day, cur["sim"] if cur else None)
        if cur:
            rec.records = cur["decisions"]
        st = sim.run(until=until)
        if st["status"] != "completed":
            ch["current"] = {"day": _iso(day), "sim": st, "decisions": rec.records}
            return False
        ch["current"] = None
        if self.st["started_at"] is None:
            self.st["started_at"] = st["started_at"]
        self.st["ended_at"] = st["ended_at"]
        result = session_result(st, sim, rec, inp, self.common, ch)
        ch["sessions"].append(result)
        ch["next"] += 1
        book = st["book"]
        realised_eq = book["initial_capital"] + B.realised_net(book)
        if st["unresolved"]:
            if self.cfg.session_policy == "REJECT_UNRESOLVED":
                ch["stopped"] = {"at": _iso(day), "reason": f"{len(st['unresolved'])} UNRESOLVED position(s) at "
                                 "session end: continuation to the next session rejected (REJECT_UNRESOLVED)"}
            locked = sum(u["remaining_qty"] * u["entry_price"] for u in st["unresolved"])
            ch["locked_capital"] += locked
            for u in st["unresolved"]:
                ch["unresolved_ledger"].append({"day": _iso(day), **{k: u[k] for k in (
                    "key", "symbol", "strategy", "side", "remaining_qty", "entry_price", "stop", "valuation",
                    "reason")}, "locked_capital_at_entry_cost": u["remaining_qty"] * u["entry_price"]})
            ch["capital"] = realised_eq - locked
            if ch["capital"] <= 0:
                ch["stopped"] = {"at": _iso(day), "reason": "no capital left after locking UNRESOLVED positions"}
        else:
            ch["capital"] = realised_eq
        return True


# ------------------------------------------------------------------ session result


def _excursion(bars, side, entry_price, t0, t1) -> tuple[float | None, float | None]:
    win = [b for b in bars if t0 <= b.start <= t1]
    if not win:
        return None, None
    hi, lo = max(b.high for b in win), min(b.low for b in win)
    if side == "long":
        return lo - entry_price, hi - entry_price
    return entry_price - hi, entry_price - lo


def session_result(st: dict, sim, rec: Recording, inp, common: dict, ch: dict) -> dict:
    """Compact, deterministic record of one completed session (no prices recomputed except excursions,
    which come from the session's own validated bars between entry and exit)."""
    ev = st["events"]
    exit_basis = {}
    for e in ev:
        if e["type"] in ("exit_fill", "exit_fill_continued"):
            exit_basis[(e["key"], e["at"])] = e.get("liquidity_basis")
    meta = st["positions_meta"]
    trades = []
    for tr in st["book"]["closed"]:
        m = meta.get(tr["key"], {})
        if m.get("intent_id") != tr["intent_id"]:
            m = {}                                     # positions_meta holds the key's latest position only
        ent = st["entries"].get(tr["intent_id"], {})
        et = datetime.fromisoformat(tr["entry_time"])
        xt = datetime.fromisoformat(tr["exit_time"])
        mae, mfe = _excursion(list(sim.good.get(tr["key"], {}).values()), tr["side"], tr["entry_price"], et, xt)
        dt = ent.get("decision_time") or m.get("decision_time")
        if isinstance(dt, datetime):
            dt = dt.isoformat(timespec="minutes")
        trades.append({
            "day": st["day"], "chain": ch["id"], "intent_id": tr["intent_id"], "strategy": tr["strategy"],
            "symbol": tr["symbol"], "key": tr["key"], "side": tr["side"], "qty": tr["qty"],
            "entry_time": tr["entry_time"], "entry_price": tr["entry_price"], "exit_time": tr["exit_time"],
            "exit_price": tr["exit_price"], "exit_reason": tr["exit_reason"], "gross_pnl": tr["gross_pnl"],
            "costs": tr["costs"], "net_pnl": tr["net_pnl"], "partial": tr["partial"],
            "remaining_qty": tr["remaining_qty"], "decision_time": dt,
            "window": C.window_of(datetime.fromisoformat(dt), common) if dt else None,
            "tradability": tr.get("tradability"),
            "circuit_assumed": any("CIRCUIT" in x.upper() and "ASSUMPTION" in x.upper() for x in tr.get("labels", [])),
            "liquidity_basis": exit_basis.get((tr["key"], xt.isoformat(timespec="minutes"))),
            "mae_per_share": mae, "mfe_per_share": mfe,
            "mae": mae * tr["qty"] if mae is not None else None, "mfe": mfe * tr["qty"] if mfe is not None else None})
    rej_types = ("signal_rejected", "entry_rejected", "entry_rejected_at_open", "entry_expired",
                 "entry_remainder_cancelled")
    rejected = [{k: e.get(k) for k in ("at", "type", "symbol", "key", "strategy", "requested_qty", "executed_qty",
                                       "risk_decision", "reason")} for e in ev if e["type"] in rej_types]
    by_strategy = {}
    for r in rec.records:
        if not r.get("signal") and r.get("rejections"):
            head = r["rejections"][0].split(":")[0][:60]
            by_strategy[head] = by_strategy.get(head, 0) + 1
    summ = E.summary(st)
    book = st["book"]
    return {"day": st["day"], "sim_run_id": st["run_id"], "start_capital": book["initial_capital"],
            "capital_source": st["metadata"]["initial_capital"]["source"],
            "realised_gross": book["realised_gross"], "costs": book["costs_paid"],
            "realised_net": B.realised_net(book), "end_equity_realised": book["initial_capital"] + B.realised_net(book),
            "equity_marks": st["equity_marks"], "trades": trades, "unresolved": summ["unresolved"],
            "contains_unresolved_exposure": summ["contains_unresolved_exposure"],
            "liquidity": summ["liquidity"], "risk_breaches": summ["risk_breaches"], "halts": B.active_halts(book),
            "rejected": rejected, "strategy_rejections": by_strategy, "decisions": rec.summary(),
            "data_faults": [{k: e.get(k) for k in ("at", "key", "reason")} for e in ev if e["type"] == "data_fault"],
            "blocked_instruments": st["blocked"], "input_notes": inp.notes,
            "fills": summ["totals"]["fills"], "events": len(ev)}


# ------------------------------------------------------------------ persistence


def run_path(root: Path, mode: str, run_id: str) -> Path:
    if mode not in RUN_MODES:
        raise BacktestError(f"mode {mode!r}")
    if not E.RUN_ID_RE.match(run_id):
        raise BacktestError(f"run id {run_id!r}")
    return root / mode / f"{run_id}.json"


REPLACE_ATTEMPTS = 20
REPLACE_WAIT_S = 0.25


def _replace(src: Path, dst: Path) -> None:
    """os.replace (atomic on the same volume, also on Windows), retried: on Windows a reader, indexer or
    virus scanner holding the target open makes it fail transiently with PermissionError."""
    for i in range(REPLACE_ATTEMPTS):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == REPLACE_ATTEMPTS - 1:
                raise
            _time.sleep(REPLACE_WAIT_S)


def save(state: dict, root: Path) -> Path:
    """Commit the whole run state: {"format", "kind", "checkpoint_format", "sha256", "run"} written to
    <run>.json.tmp, flushed and fsynced, then moved over <run>.json. The previous file stays the valid
    checkpoint until the move; a crash before it leaves at most a stray .tmp, which is never read."""
    path = run_path(root, state["mode"], state["run_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    body = ST._canonical(state)
    doc = {"format": BT_FORMAT, "kind": "backtest_run", "checkpoint_format": CHECKPOINT_FORMAT,
           "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(), "run": state}
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(doc, indent=1, ensure_ascii=False))
        fh.flush()
        os.fsync(fh.fileno())
    _replace(tmp, path)
    return path


def load(path: Path) -> dict:
    """The committed state. Unreadable, truncated, tampered (checksum) or foreign files are refused."""
    st, doc = ST.read_checked(path, "run")
    if doc.get("kind") != "backtest_run" or st.get("format") != BT_FORMAT:
        raise BacktestError(f"{path.name}: not a backtest run of format {BT_FORMAT}")
    if doc.get("checkpoint_format", CHECKPOINT_FORMAT) != CHECKPOINT_FORMAT:
        raise BacktestError(f"{path.name}: checkpoint format {doc.get('checkpoint_format')} is not supported")
    return st


def open_run(root: Path, cfg: BacktestConfig, source, *, folder: Path, resume: bool,
             scripted: list[dict] | None = None) -> "Backtest":
    """New run, or resume from the committed checkpoint. Never silently restarts: an existing run without
    `resume`, or `resume` without a checkpoint, is refused; a corrupt or incompatible checkpoint raises."""
    pth = run_path(root, cfg.mode, cfg.run_id)
    if pth.exists() and not resume:
        raise BacktestError(f"run {cfg.run_id} exists; pass --resume to continue it or use a new run id")
    if resume and not pth.exists():
        raise BacktestError(f"--resume: no checkpoint {pth.name} for run {cfg.run_id}; refusing to start from the "
                            "beginning (omit --resume to start a new run)")
    state = None
    if resume:
        try:
            state = load(pth)
        except ValueError as e:
            raise BacktestError(f"checkpoint recovery failed for run {cfg.run_id}: {e}; the run was NOT restarted")
    return Backtest(cfg, source, folder=folder, scripted=scripted, state=state)


def describe_progress(state: dict) -> str:
    p = state.get("progress") or {}
    parts = [f"{c['id']}: {c['sessions_completed']}/{c['sessions_total']} sessions, last completed "
             f"{c['last_completed_session'] or 'none'}" for c in p.get("chains", [])]
    return "; ".join(parts) or "no progress recorded"


def run_checkpointed(bt: "Backtest", root: Path, *, until: datetime | None = None, progress=None) -> tuple[dict, Path]:
    """Run with a disk commit after every completed session and a final commit at the end or at `until`.
    progress(text), if given, is called after each commit (the CLI prints it to stderr)."""
    pth = run_path(root, bt.cfg.mode, bt.cfg.run_id)

    def commit(st: dict) -> None:
        save(st, root)
        if progress is not None:
            progress(f"checkpoint committed {pth.name}: {describe_progress(st)}")

    st = bt.run(until=until, checkpoint=commit)
    save(st, root)
    if progress is not None:
        progress(f"run {st['status']} {pth.name}: {describe_progress(st)}")
    return st, pth


def list_runs(root: Path) -> list[tuple[str, Path]]:
    out = []
    for mode in RUN_MODES:
        d = root / mode
        if d.is_dir():
            out += [(mode, p) for p in sorted(d.glob("*.json"))]
    return out
