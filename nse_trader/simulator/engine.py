"""Deterministic event-driven execution simulator (Phase 5). Historical replay, paper simulation
and synthetic runs only; live mode is refused. No orders are ever sent anywhere.

It connects, without re-implementing any of them: completed 5-minute strategy decisions
(signals.py over the strategy modules), 1-minute execution bars, the fill rules
(execution/fills.py), per-order charges (execution/costs.py), the virtual book
(portfolio/book.py) and the deterministic risk manager (portfolio/risk.py).

Event order for every 1-minute bar start s (09:15 .. 15:29), keys in sorted order:
 1. validate_bar: data faults that became known at s are recorded; a faulted instrument takes no
    new entries for the rest of the session. A missing, invalid or zero-volume bar is never filled.
 2. opening_gaps_and_pending_exits: pending exits fill at the open of s (market, adverse slippage);
    a position whose bar opens beyond its stop (stop_gap) or target is exited by fills.exit_on_bar.
 3. scheduled_entries_at_open: entry orders decided at T fill at the open of s (execution@2:
    T <= s < T+5; execution@3, LSRR only: T+1 <= s < T+6, a historical convention that is not verified
    live execution; both before the entry cutoff) after risk revalidation (risk.evaluate_entry; later fills of a partial
    order: risk.evaluate_continuation).
 4. intrabar_stop_target: fills.exit_on_bar on the bar (stop first when both are touched).
    4b. strategy_stop_update (only strategies whose module declares HAS_STOP_UPDATE, i.e. lsrr@1;
    additive, never called for momentum / reversal): after the bar s completed, the strategy may
    propose a stop from the position's completed 1-minute bars. The simulator accepts it only if it is
    finite, > 0, strictly more protective than the current stop and on the protective side of the
    target; it becomes the position's stop from bar s+1 (steps 2 and 4 of the next minute), so the
    bar that produced it can never trigger it. All triggering and fills stay in steps 2 and 4.
Then, if b = s + 1 minute is a decision time (the 5-minute bar [b-5, b) has just completed):
 5. completed_5m_signals: the source decides at b over a view holding only bars ending <= b.
 6. schedule_entries_next_open: accepted signals pass the simulator gates and risk.allocate; the
    resulting orders execute from the 1-minute bar starting at b (never the signal bar's close).
 7. completed_bar_time_exits: the strategy's bar_exit at b (time exit, 15:10 square-off) schedules a
    market exit at the next 1-minute open.
 8. update_portfolio_and_audit (every minute): marks at the bar's close, daily-loss check, audit.

Every executed quantity is limited by risk.exit_capacity / the risk sizing (participation of the
completed 1-minute bars before the execution bar; the bar's own volume is never used). A
remainder stays pending. Exits without full volume evidence follow the run's liquidity scenario
(strict: no fill; exploratory: the labelled reduced-lookback fallback, reported separately).
After every actual fill risk.post_fill_check re-checks open risk, gross exposure and capital with
no tolerance; a breach halts new entries for the day (positions and exits are untouched).
A position is closed only by an actual simulated fill; at the end of the session anything still
open is reported UNRESOLVED with its remaining quantity and, separately, its last known price and
valuation (never a fabricated square-off, never carried into another session).
"""

from __future__ import annotations

import bisect
import dataclasses
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path

from ..clock import IST
from ..execution import costs as CO
from ..execution import fills as F
from ..marketdata.datasets import derive
from ..marketdata.models import Candle
from ..portfolio import book as B
from ..portfolio import meta as M
from ..portfolio import risk as K
from ..portfolio import store as ST
from ..strategy import common as C
from .signals import STRATEGY_MODULES, View

SIMULATOR_VERSION = "2.0.0"
ENTRY_AFTER_DECISION = "next_1m_open_after_decision"      # execution@3 (additive; execution@2 unchanged)
EXEC3_LABEL = ("HISTORICAL ENTRY CONVENTION (execution@3): first 1-minute open strictly after the decision time; "
               "NOT verified live execution (whether a bar traded is unknown at its open)")
SIM_FORMAT = 2
SIM_SPEC_MIN_VERSION = 2
# run mode -> (book mode, strategy mode, data label)
RUN_MODES = {"synthetic": ("synthetic", "historical", "SYNTHETIC"),
             "historical": ("historical", "historical", "HISTORICAL REPLAY"),
             "paper": ("paper", "paper", "PAPER (simulated)")}
SESSION_OPEN = time(9, 15)
ONE = timedelta(minutes=1)
STOP_REASONS = ("stop", "stop_gap", "stop_same_bar_as_target")


class SimulatorError(ValueError):
    pass


@dataclass
class SessionData:
    """One session's inputs. bars_1m: per instrument key, 1-minute bars in ARRIVAL order (validated
    by the simulator). history_5m: prior sessions' 5-minute bars (indicator warm-up)."""
    day: date
    bars_1m: dict
    symbols: dict
    dataset_id: str
    history_5m: dict = field(default_factory=dict)


def _js(o):
    """JSON-safe copy (datetimes and dates as ISO strings)."""
    if isinstance(o, datetime):
        return o.isoformat(timespec="minutes")
    if isinstance(o, date):
        return o.isoformat()
    if isinstance(o, dict):
        return {str(k): _js(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_js(v) for v in o]
    if dataclasses.is_dataclass(o):
        return _js(dataclasses.asdict(o))
    return o


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def minutes_of(day: date, last: str) -> list[datetime]:
    t = datetime.combine(day, SESSION_OPEN, IST)
    end = datetime.combine(day, C.hhmm(last), IST)
    out = []
    while t <= end:
        out.append(t)
        t += ONE
    return out


def validate_feed(data: SessionData, last_bar: str) -> tuple[dict, list]:
    """Step-1 checks over the arrival-ordered feed. Returns ({key: {start: Candle}}, faults).
    A fault carries the minute it became known; duplicates that agree are only noted."""
    grid = set(minutes_of(data.day, last_bar))
    first = min(grid)
    good, faults = {}, []
    for key in sorted(data.bars_1m):
        seen, bad_minutes, last = {}, set(), None
        for b in data.bars_1m[key]:
            kind, minute = None, b.start if b.start in grid else first
            if b.interval_minutes != 1:
                kind = "wrong_interval"
            elif not b.complete:
                kind = "incomplete_bar"
            elif b.start not in grid:
                kind = "off_session_timestamp"
            elif not b.is_sane():
                kind = "invalid_ohlc"
            elif last is not None and b.start < last:
                kind, minute = "out_of_order", last          # known when it arrived, after `last`
            elif b.start in seen or b.start in bad_minutes:
                if seen.get(b.start) == b:
                    faults.append({"key": key, "minute": b.start, "kind": "duplicate_identical",
                                   "blocks_entries": False, "detail": "identical duplicate ignored"})
                    continue
                kind = "duplicate_conflicting"
                seen.pop(b.start, None)
                bad_minutes.add(b.start)
            if kind:
                faults.append({"key": key, "minute": minute, "kind": kind, "blocks_entries": True,
                               "detail": f"bar {b.start.isoformat(timespec='minutes')} {kind}: not used"})
                continue
            seen[b.start] = b
            last = b.start if last is None else max(last, b.start)
        good[key] = dict(sorted(seen.items()))
    return good, sorted(faults, key=lambda f: (f["minute"], f["key"], f["kind"]))


def _with_incomplete(bars5: list[Candle], rec: dict) -> list[Candle]:
    partial = set(rec["partial_buckets"])
    return [dataclasses.replace(b, complete=False) if b.start.strftime("%H:%M") in partial else b for b in bars5]


class Simulator:
    def __init__(self, *, data: SessionData, baselines: dict, refs: dict, source, kill_switch=lambda t: False,
                 run_id: str, mode: str, slippage_scenario: str, circuit_scenario: str | None,
                 strategies: list[str], state: dict | None = None, liquidity_scenario: str | None = None,
                 initial_capital: float | None = None, capital_source: str | None = None):
        """initial_capital: the book's capital for this session (default: the portfolio spec's). A backtest
        passes the capital it carries from the previous session under its session-boundary policy and
        names where it came from (capital_source); positions are never carried."""
        if mode not in RUN_MODES:
            raise SimulatorError(f"mode {mode!r} not allowed (only {sorted(RUN_MODES)}; live mode is refused)")
        for k in ("common", "portfolio", "execution", "simulator"):
            if k not in refs:
                raise SimulatorError(f"refs need {k}")
        self.data, self.base, self.refs, self.source, self.kill = data, baselines, refs, source, kill_switch
        self.common = baselines[refs["common"]]["doc"]
        self.port = baselines[refs["portfolio"]]["doc"]
        self.ex = baselines[refs["execution"]]["doc"]
        if self.ex.get("entry_fill") == "quote_after_order":
            raise SimulatorError(f"{refs['execution']} is quote-based paper execution: the bar simulator has no "
                                 "bid/ask and refuses it (use the paper quote-fill path)")
        self.cfg = baselines[refs["simulator"]]["doc"]
        if self.cfg["version"] < SIM_SPEC_MIN_VERSION:
            raise SimulatorError(f"{refs['simulator']} is superseded: its exit fallback filled the remaining quantity "
                                 "without volume evidence; use simulator@2 or later")
        self.liq = liquidity_scenario or self.cfg["default_liquidity_scenario"]
        if self.liq not in self.cfg["liquidity_scenarios"]:
            raise SimulatorError(f"liquidity scenario {self.liq!r}: only {sorted(self.cfg['liquidity_scenarios'])}")
        self.liq_fallback = self.cfg["liquidity_scenarios"][self.liq]
        self.ex_ref, self.ex_sha = refs["execution"], baselines[refs["execution"]]["sha256"]
        self.specs = {s: baselines[refs[s]]["doc"] for s in strategies}
        self.after = self.ex["entry_fill"] == ENTRY_AFTER_DECISION
        needs = {s: self.specs[s].get("requires_execution") for s in strategies}
        if any(needs.values()) or self.after:
            if len(strategies) != 1 or not all(needs.values()):
                raise SimulatorError(f"mixed execution run refused: {sorted(strategies)} with {refs['execution']} "
                                     "(a strategy that requires its own execution spec runs alone)")
            if refs["execution"] != needs[strategies[0]]:
                raise SimulatorError(f"{strategies[0]} requires {needs[strategies[0]]}, run uses {refs['execution']}")
        self.stop_hooks = {s for s in strategies if getattr(STRATEGY_MODULES[s], "HAS_STOP_UPDATE", False)}
        self.book_mode, self.strategy_mode, self.label = RUN_MODES[mode]
        self.bps, self.stop_extra = F.scenario_bps(self.ex, slippage_scenario)
        self.cutoff = datetime.combine(data.day, C.hhmm(self.common["entry_cutoff"]), IST)
        self.minutes = minutes_of(data.day, self.cfg["session_last_bar"])
        self.good, self.faults = validate_feed(data, self.cfg["session_last_bar"])
        self.starts = {k: list(v) for k, v in self.good.items()}
        meta_refs = {k: refs[k] for k in ("common", "portfolio", "execution") + tuple(strategies)}
        if initial_capital is not None and not (isinstance(initial_capital, (int, float)) and initial_capital > 0):
            raise SimulatorError("initial capital must be positive")
        self.capital = float(initial_capital) if initial_capital is not None else float(self.port["initial_capital"])
        metadata = M.run_metadata(baselines, meta_refs, mode=self.book_mode,
                                  created_at=self.minutes[0], slippage_scenario=slippage_scenario,
                                  circuit_scenario=circuit_scenario)
        metadata.update({
            "run_id": run_id, "dataset_id": data.dataset_id, "data_label": self.label,
            "simulator": {"ref": refs["simulator"], "sha256": baselines[refs["simulator"]]["sha256"],
                          "version": SIMULATOR_VERSION, "event_order": self.cfg["event_order"]},
            "execution_model": {"ref": self.ex_ref, "sha256": self.ex_sha,
                                **{k: self.ex[k] for k in ("entry_fill", "stop_fill", "target_fill",
                                                            "same_bar_policy", "missing_bar_policy")}},
            "strategy_versions": {s: refs[s] for s in strategies},
            "slippage_bps": {"per_side": self.bps, "stop_extra": self.stop_extra},
            "liquidity_scenario": {"name": self.liq, **self.liq_fallback},
            "post_fill_risk_check": self.cfg["post_fill_risk_check"],
            "pre_trade": {"reference": self.cfg["pre_trade_reference"],
                          "cost_projection": self.cfg["pre_trade_cost_projection"]},
            "session_end": self.cfg["session_end"],
            "session_continuation_policy": self.cfg["session_continuation_policy"],
            "initial_capital": {"value": self.capital,
                                "source": capital_source or "portfolio spec initial_capital"}})
        if self.liq == "exploratory":
            metadata["labels"].append("EXPLORATORY LIQUIDITY SCENARIO: exits may use the reduced-lookback fallback "
                                      "(LIQUIDITY ASSUMED, reported separately, not verified)")
        if mode == "synthetic":
            metadata["labels"].insert(0, "SYNTHETIC: invented data; not market data, not results")
        if self.after:
            metadata["labels"].append(EXEC3_LABEL)
        if state is None:
            book = B.new_book(book_id=run_id, mode=self.book_mode, strategies=strategies,
                              initial_capital=self.capital, metadata=metadata,
                              created_at=self.minutes[0])
            B.start_day(book, data.day, self.minutes[0])
            state = {"format": SIM_FORMAT, "run_id": run_id, "mode": mode, "data_label": self.label,
                     "day": data.day.isoformat(), "dataset_id": data.dataset_id, "status": "ready",
                     "clock": None, "started_at": None, "ended_at": None, "metadata": metadata,
                     "entries": {}, "exits": {}, "exit_history": [], "positions_meta": {}, "unresolved": [],
                     "blocked": {}, "kill_switch": False, "events": [], "seq": 0, "book": book,
                     "risk_checks": [], "unresolved_exposure": None, "equity_marks": []}
        else:
            if state.get("format") != SIM_FORMAT:
                raise SimulatorError(f"saved run format {state.get('format')!r}: this simulator reads {SIM_FORMAT}")
            if state.get("day") != data.day.isoformat():
                raise SimulatorError(
                    f"saved run is for {state.get('day')}, this data is for {data.day}: multi-session continuation "
                    f"needs an explicit continuation policy (configured: "
                    f"{self.cfg['session_continuation_policy']!r}; none is implemented). Unresolved positions are "
                    "never carried into another session")
            for k in ("dataset_id", "mode"):
                if state.get(k) != (data.dataset_id if k == "dataset_id" else mode):
                    raise SimulatorError(f"saved run {k} {state.get(k)!r} does not match this run")
            if _js(state["metadata"].get("liquidity_scenario")) != _js(metadata["liquidity_scenario"]):
                raise SimulatorError("saved run used another liquidity scenario; refusing to continue")
            if _js(state["metadata"]["specs"]) != _js(metadata["specs"]) or \
                    state["metadata"]["simulator"]["sha256"] != metadata["simulator"]["sha256"]:
                raise SimulatorError("saved run was made with different specifications; refusing to continue")
        self.st = state

    # ------------------------------------------------------------------ helpers

    @property
    def book(self) -> dict:
        return self.st["book"]

    def _ev(self, at: datetime, etype: str, step: str, key: str | None = None, **kw) -> dict:
        self.st["seq"] += 1
        rec = {"seq": self.st["seq"], "at": at.isoformat(timespec="minutes"), "step": step, "type": etype,
               "key": key, "symbol": self.data.symbols.get(key) if key else None, "strategy": None,
               "signal_ref": None, "requested_qty": None, "executed_qty": None, "price": None, "raw_price": None,
               "slippage_bps": None, "costs": None, "remaining_qty": None, "position_state": None,
               "risk_decision": None, "reason": None}
        rec.update(_js(kw))
        self.st["events"].append(rec)
        return rec

    def _bar(self, key: str, s: datetime) -> Candle | None:
        return self.good.get(key, {}).get(s)

    def _prior(self, key: str, s: datetime) -> list[Candle]:
        starts = self.starts.get(key, [])
        i = bisect.bisect_left(starts, s)
        return [self.good[key][x] for x in starts[:i]]

    def _pos_state(self, key: str) -> str:
        if key not in self.book["positions"]:
            return "closed"
        if key in self.st["exits"]:
            return "exit_pending"
        e = self._entry_for(key)
        return "open_partial_entry" if e and e["state"] == "partial" else "open"

    def _entry_for(self, key: str) -> dict | None:
        for o in self.st["entries"].values():
            if o["key"] == key and o["state"] in ("pending", "partial"):
                return o
        return None

    def _plan(self, signal: dict, price: float) -> dict:
        return STRATEGY_MODULES[signal["strategy"]].plan_exits(signal, price)

    # ------------------------------------------------------------------ incremental ingestion (paper, P1)

    def ingest(self, bars: dict, known_at: datetime | None = None) -> dict:
        """Append newly finalised 1-minute bars (per key, in arrival order) and re-run the unchanged
        validate_feed over the whole arrival-ordered feed (docs/PAPER_TRADING_DESIGN.md 5.3). No rule changes:
        streaming a session minute by minute and calling run(until=minute) after each ingest gives the same
        state as one batch run over the same arrival-ordered feed.

        Guards (fail closed, nothing is repaired):
        - only keys of this session (SessionData.bars_1m keys) are accepted;
        - `known_at` (optional): no bar may end after it (a bar is known only once it has ended);
        - nothing already processed may change: if the new feed alters any valid bar or fault at or before
          the simulator clock, the call is refused and the state is left untouched (a late or revised bar
          must be handled before the simulator, as a late / conflicting candle, never retroactively).
        Returns {"accepted": n, "faults_added": [...]}."""
        if self.st["status"] == "completed":
            raise SimulatorError("run completed: no further bars accepted")
        clock = _dt(self.st["clock"]) if self.st["clock"] else None
        new = {}
        for key in sorted(bars):
            if key not in self.data.bars_1m:
                raise SimulatorError(f"ingest: {key} is not an instrument of this session")
            lst = list(bars[key])
            for b in lst:
                if not isinstance(b, Candle):
                    raise SimulatorError(f"ingest: {key}: not a Candle")
                if known_at is not None and b.start + timedelta(minutes=b.interval_minutes) > known_at:
                    raise SimulatorError(f"ingest: {key} bar {b.start:%H:%M} ends after known_at {known_at:%H:%M} "
                                         "(lookahead refused)")
            if lst:
                new[key] = lst
        if not new:
            return {"accepted": 0, "faults_added": []}
        merged = SessionData(day=self.data.day, symbols=self.data.symbols, dataset_id=self.data.dataset_id,
                             history_5m=self.data.history_5m,
                             bars_1m={k: list(v) + new.get(k, []) for k, v in self.data.bars_1m.items()})
        good, faults = validate_feed(merged, self.cfg["session_last_bar"])
        if clock is not None:
            def past(g):
                return {k: {m: b for m, b in v.items() if m <= clock} for k, v in g.items()}

            def past_faults(fs):
                return [f for f in fs if f["minute"] <= clock]
            if past(good) != past(self.good) or past_faults(faults) != past_faults(self.faults):
                raise SimulatorError(f"ingest: the new bars would change minutes already processed (clock "
                                     f"{clock:%H:%M}); refused, nothing retroactive is applied")
        before = {(f["key"], f["minute"], f["kind"]) for f in self.faults}
        self.data.bars_1m = merged.bars_1m
        self.good, self.faults = good, faults
        self.starts = {k: list(v) for k, v in self.good.items()}
        added = [f for f in faults if (f["key"], f["minute"], f["kind"]) not in before]
        return {"accepted": sum(len(v) for v in new.values()), "faults_added": added}

    # ------------------------------------------------------------------ run control

    def run(self, until: datetime | None = None) -> dict:
        """Process minutes after the saved clock up to `until` (a bar start; inclusive) or the end."""
        if self.st["status"] == "completed":
            return self.st
        self.st["status"] = "running"
        done = _dt(self.st["clock"]) if self.st["clock"] else None
        for s in self.minutes:
            if done is not None and s <= done:
                continue
            if until is not None and s > until:
                return self.st
            if self.st["started_at"] is None:
                self.st["started_at"] = s.isoformat(timespec="minutes")
            self._minute(s)
            self.st["clock"] = s.isoformat(timespec="minutes")
        self._finish()
        return self.st

    def _minute(self, s: datetime) -> None:
        kill = bool(self.kill(s))
        if kill != self.st["kill_switch"]:
            self.st["kill_switch"] = kill
            self._ev(s, "kill_switch_on" if kill else "kill_switch_off", "validate_bar",
                     reason="runtime/KILL present: no new entries, exits continue" if kill else "kill switch cleared")
        self._step1_validate(s)
        exited = self._step2_gaps(s)
        self._step3_entries(s, kill)
        self._step4_intrabar(s, exited)
        if self.stop_hooks:
            self._step4b_stop_updates(s)
        b = s + ONE
        if C.is_decision_time(b):
            self._expire_entries(b)
            view = self._view(b)
            self._step5_6_signals(b, view, bool(self.kill(b)))
            self._step7_time_exits(b, view)
        self._step8_update(s)

    # ------------------------------------------------------------------ steps

    def _step1_validate(self, s: datetime) -> None:
        for f in self.faults:
            if f["minute"] != s:
                continue
            self._ev(s, "data_fault", "validate_bar", f["key"], reason=f"{f['kind']}: {f['detail']}")
            if f["blocks_entries"] and f["key"] not in self.st["blocked"]:
                self.st["blocked"][f["key"]] = f"{f['kind']} at {s:%H:%M}"

    def _executable(self, key: str, s: datetime, step: str, what: str, **kw) -> Candle | None:
        bar = self._bar(key, s)
        if bar is None:
            self._ev(s, f"{what}_bar_missing", step, key, reason="no valid 1-minute bar: nothing filled, retried "
                     "at the next bar (no fill invented)", **kw)
            return None
        if bar.volume == 0:
            self._ev(s, f"{what}_bar_not_executable", step, key, reason="zero-volume bar: no fill", **kw)
            return None
        return bar

    def _exit_qty(self, key: str, s: datetime, remaining: int) -> tuple[int, dict]:
        cap = K.exit_capacity(self._prior(key, s), s, self.port, scenario=self.liq, fallback=self.liq_fallback)
        return (0 if cap["qty"] is None else min(remaining, cap["qty"])), cap

    def _cost_fn(self, q: int, price: float, side: str) -> float:
        action = "buy" if side == "long" else "sell"
        return CO.order_charges(action, q, price, self.data.day, self.ex, self.ex_ref, self.ex_sha)["total"]

    def _pretrade_ref(self, price: float, side: str) -> float:
        """Reference for pre-trade sizing: the last completed close moved against the trade by the
        scenario slippage (known before the order; the execution bar's open is not used)."""
        return F.adverse(price, "buy" if side == "long" else "sell", self.bps)

    def _post_fill(self, s: datetime, key: str, step: str, what: str) -> None:
        before = {h["reason"] for h in B.active_halts(self.book)}
        r = K.post_fill_check(self.book, portfolio=self.port, at=s)
        self.st["risk_checks"].append({"at": r["at"], "key": key, "after": what, "equity": r["equity"],
                                       "open_risk": r["open_risk"], "gross_exposure": r["gross_exposure"],
                                       "breaches": r["breaches"]})
        if r["breaches"]:
            new = K.POST_FILL_HALT not in before
            self._ev(s, "risk_limit_breach", step, key, risk_decision="halt new entries" if new else "already halted",
                     reason="; ".join(b["detail"] for b in r["breaches"]) + " (actual fill prices, slippage and "
                            "costs; no tolerance). New entries halted for the day; open positions keep their stops "
                            "and exits; nothing is closed by the check",
                     breaches=r["breaches"], equity=r["equity"], open_risk=r["open_risk"],
                     gross_exposure=r["gross_exposure"])

    def _execute_exit(self, key: str, s: datetime, fill: dict, reason: str, step: str, pending: dict | None) -> None:
        pos = self.book["positions"][key]
        remaining = pending["remaining_qty"] if pending else pos["qty"]
        q, cap = self._exit_qty(key, s, remaining)
        fallback = cap["basis"] == "fallback_reduced_lookback"
        meta = self.st["positions_meta"].get(key, {})
        if pending is None:
            pending = {"key": key, "intent_id": pos["intent_id"], "strategy": pos["strategy"], "reason": reason,
                       "scheduled_at": s.isoformat(timespec="minutes"), "requested_qty": pos["qty"],
                       "filled_qty": 0, "remaining_qty": pos["qty"], "state": "pending", "fills": [], "retries": 0,
                       "stop_family": reason in STOP_REASONS}
            self.st["exits"][key] = pending
        if q < 1:
            pending["retries"] += 1
            self._ev(s, "exit_liquidity_unmeasured" if cap["qty"] is None else "exit_capacity_zero", step, key,
                     strategy=pos["strategy"], signal_ref=pos["intent_id"], requested_qty=remaining, executed_qty=0,
                     remaining_qty=remaining, position_state="exit_pending", liquidity_scenario=self.liq,
                     liquidity_basis=cap["basis"], evidence_bars=cap["evidence_bars"],
                     reason=cap["detail"] if cap["qty"] is None else
                     f"participation cap leaves 0 shares this bar ({cap['detail']}); retried at the next bar")
            return
        self._open_entry_cancel(key, s)
        ch = CO.order_charges(fill["action"], q, fill["price"], self.data.day, self.ex, self.ex_ref, self.ex_sha)
        tr = B.reduce_position(self.book, key=key, qty=q, fill=fill, reason=reason, charges=ch, at=s)
        pending["filled_qty"] += q
        pending["remaining_qty"] -= q
        pending["fills"].append({"time": s.isoformat(timespec="minutes"), "qty": q, "price": fill["price"],
                                 "raw_price": fill["raw_price"], "slippage_bps": fill["slippage_bps"],
                                 "costs": ch["total"], "net_pnl": tr["net_pnl"], "liquidity_basis": cap["basis"],
                                 "liquidity_label": cap["label"]})
        done = pending["remaining_qty"] == 0
        pending["state"] = "filled" if done else "partial"
        self._ev(s, "exit_fill" if pending["filled_qty"] == q else "exit_fill_continued", step, key,
                 strategy=pos["strategy"], signal_ref=pos["intent_id"], requested_qty=remaining, executed_qty=q,
                 price=fill["price"], raw_price=fill["raw_price"], slippage_bps=fill["slippage_bps"],
                 costs=ch["total"], remaining_qty=pending["remaining_qty"],
                 position_state="closed" if done else "exit_pending",
                 reason=f"{reason}" + (f" ({fill['detail']})" if fill.get("detail") else "")
                        + (f"; {cap['label']}" if fallback else ""),
                 gross_pnl=tr["gross_pnl"], net_pnl=tr["net_pnl"], liquidity_scenario=self.liq,
                 liquidity_basis=cap["basis"], liquidity_label=cap["label"], evidence_bars=cap["evidence_bars"])
        if done:
            self.st["exit_history"].append(self.st["exits"].pop(key))
            if meta:
                meta["closed_at"] = s.isoformat(timespec="minutes")
        self._post_fill(s, key, step, "exit_fill")

    def _open_entry_cancel(self, key: str, s: datetime) -> dict | None:
        e = self._entry_for(key)
        if e:
            e["state"] = "partial_cancelled"
            e["unfilled_qty"] = e["remaining_qty"]
            e["reasons"].append("exit started: entry remainder cancelled")
            self._ev(s, "entry_remainder_cancelled", "opening_gaps_and_pending_exits", key, strategy=e["strategy"],
                     signal_ref=e["intent_id"], requested_qty=e["requested_qty"], executed_qty=e["filled_qty"],
                     remaining_qty=0, reason="exit started before the entry order completed")
        return e

    def _step2_gaps(self, s: datetime) -> set:
        exited = set()
        for key in sorted(self.book["positions"]):
            pos = self.book["positions"][key]
            pend = self.st["exits"].get(key)
            if pend:
                bar = self._executable(key, s, "opening_gaps_and_pending_exits", "exit", strategy=pos["strategy"],
                                       signal_ref=pos["intent_id"], requested_qty=pend["remaining_qty"],
                                       remaining_qty=pend["remaining_qty"], position_state="exit_pending")
                if bar is None:
                    pend["retries"] += 1
                    continue
                bps = self.bps + (self.stop_extra if pend["stop_family"] else 0.0)
                fill = F.market_exit(bar, pos["side"], bps, pend["reason"])
                fill["detail"] = "pending exit filled at the next available open"
                self._execute_exit(key, s, fill, pend["reason"], "opening_gaps_and_pending_exits", pend)
                exited.add(key)
                continue
            bar = self._bar(key, s)
            if bar is None or bar.volume == 0:
                continue
            long = pos["side"] == "long"
            gap_stop = bar.open <= pos["stop"] if long else bar.open >= pos["stop"]
            tgt = pos["target"]
            gap_tgt = tgt is not None and (bar.open > tgt if long else bar.open < tgt)
            if gap_stop or gap_tgt:
                e = F.exit_on_bar(bar, pos["side"], pos["stop"], tgt, self.bps, self.stop_extra)
                if gap_tgt and e["reason"] == "target":
                    e["detail"] = "opened beyond the target: limit filled at the target (no price improvement assumed)"
                self._execute_exit(key, s, e, e["reason"], "opening_gaps_and_pending_exits", None)
                exited.add(key)
        return exited

    def _step3_entries(self, s: datetime, kill: bool) -> None:
        orders = sorted((o for o in self.st["entries"].values() if o["state"] in ("pending", "partial")),
                        key=lambda o: (o["decision_time"], o["alloc_seq"]))
        for o in orders:
            T, key, step = _dt(o["decision_time"]), o["key"], "scheduled_entries_at_open"
            if s < T or (self.after and s <= T):
                continue
            if s >= _dt(o["window_end"]) or s >= self.cutoff:
                self._expire(o, s, "entry window or cutoff passed")
                continue
            if key in self.st["exits"]:
                continue
            bar = self._executable(key, s, step, "entry", strategy=o["strategy"], signal_ref=o["intent_id"],
                                   requested_qty=o["remaining_qty"], remaining_qty=o["remaining_qty"],
                                   position_state=self._pos_state(key))
            if bar is None:
                continue
            prior = self._prior(key, s)
            last = prior[-1].close if prior else o["signal_price"]
            ref = self._pretrade_ref(last, o["side"])
            sig = o["signal"]
            if o["filled_qty"] == 0:
                plan = self._plan(sig, ref)
                if not plan["accepted"]:
                    self._reject(o, s, f"exit plan at the reference price: {plan['reason']}")
                    continue
                cand = {"intent_id": o["intent_id"], "strategy": o["strategy"], "key": key, "symbol": o["symbol"],
                        "side": o["side"], "reference_price": ref, "stop": plan["stop"], "rank": o["rank"],
                        "entry_at": s, "signal": o["risk_signal"]}
                d = K.evaluate_entry(self.book, cand, portfolio=self.port, now=s, kill_switch=kill, prior_1m=prior,
                                     cost_fn=self._cost_fn)
            else:
                pos = self.book["positions"][key]
                d = K.evaluate_continuation(self.book, {"intent_id": o["intent_id"], "key": key, "side": o["side"],
                                                        "reference_price": ref, "stop": pos["stop"],
                                                        "remaining_qty": o["remaining_qty"], "entry_at": s},
                                            portfolio=self.port, now=s, kill_switch=kill, prior_1m=prior,
                                            cost_fn=self._cost_fn)
            o["risk_decisions"].append({"at": s.isoformat(timespec="minutes"), "accepted": d["accepted"],
                                        "qty": d["qty"], "binding": d["binding"], "reasons": d["reasons"]})
            if not d["accepted"]:
                if o["filled_qty"] and d["binding"] == "liquidity_cap" and not any(
                        r.startswith(("kill", "halted")) for r in d["reasons"]):
                    self._ev(s, "entry_capacity_zero", step, key, strategy=o["strategy"], signal_ref=o["intent_id"],
                             requested_qty=o["remaining_qty"], executed_qty=0, remaining_qty=o["remaining_qty"],
                             position_state=self._pos_state(key), risk_decision="no capacity this bar",
                             reason="; ".join(d["reasons"]))
                    continue
                self._reject(o, s, "; ".join(d["reasons"]) or "risk rejected", risk=d)
                continue
            q = min(o["remaining_qty"], d["qty"])
            fill = (F.entry_fill_after if self.after else F.entry_fill)([bar], T, o["side"], self.bps, self.cutoff)
            if not fill["filled"]:
                self._expire(o, s, fill["reason"])
                continue
            if o["filled_qty"] == 0:
                plan = self._plan(sig, fill["price"])
                if not plan["accepted"]:
                    self._reject(o, s, f"at the fill price {fill['price']:.4f}: {plan['reason']} (not executed)")
                    continue
            else:
                pos = self.book["positions"][key]
                avg = (pos["entry_price"] * pos["qty"] + fill["price"] * q) / (pos["qty"] + q)
                plan = self._plan(sig, avg)
                if o["strategy"] in self.stop_hooks and plan["accepted"]:
                    plan = self._never_loosen(pos, plan)
            ch = CO.order_charges(fill["action"], q, fill["price"], self.data.day, self.ex, self.ex_ref, self.ex_sha)
            if o["filled_qty"] == 0:
                B.open_position(self.book, intent_id=o["intent_id"], key=key, symbol=o["symbol"], side=o["side"],
                                strategy=o["strategy"], qty=q, fill=fill, stop=plan["stop"], target=plan["target"],
                                charges=ch, at=s, tradability=o["risk_signal"]["tradability"], labels=o["labels"])
                self.st["positions_meta"][key] = {"intent_id": o["intent_id"], "strategy": o["strategy"],
                                                  "entry_time": s.isoformat(timespec="minutes"),
                                                  "decision_time": o["decision_time"]}
            else:
                B.add_fill(self.book, key=key, intent_id=o["intent_id"], qty=q, fill=fill, charges=ch, at=s,
                           stop=plan["stop"] if plan["accepted"] else None,
                           target=plan["target"] if plan["accepted"] else None)
            o["filled_qty"] += q
            o["remaining_qty"] -= q
            o["state"] = "filled" if o["remaining_qty"] == 0 else "partial"
            o["fills"].append({"time": s.isoformat(timespec="minutes"), "qty": q, "price": fill["price"],
                               "raw_price": fill["raw_price"], "slippage_bps": fill["slippage_bps"],
                               "costs": ch["total"], "delay_minutes": fill["delay_minutes"]})
            self._ev(s, "entry_fill" if o["filled_qty"] == q else "entry_fill_continued", step, key,
                     strategy=o["strategy"], signal_ref=o["intent_id"], requested_qty=o["requested_qty"],
                     executed_qty=q, price=fill["price"], raw_price=fill["raw_price"],
                     slippage_bps=fill["slippage_bps"], costs=ch["total"], remaining_qty=o["remaining_qty"],
                     position_state=self._pos_state(key), risk_decision=f"accepted ({d['binding']})",
                     reason=fill["basis"], signal_price=o["signal_price"], requested_price="market at next open",
                     pretrade_reference=ref, liquidity_basis="participation_cap",
                     stop=self.book["positions"][key]["stop"], target=self.book["positions"][key]["target"])
            self._post_fill(s, key, step, "entry_fill")

    def _step4_intrabar(self, s: datetime, exited: set) -> None:
        for key in sorted(self.book["positions"]):
            if key in exited or key in self.st["exits"]:
                continue
            pos = self.book["positions"][key]
            bar = self._bar(key, s)
            if bar is None or bar.volume == 0:
                continue
            e = F.exit_on_bar(bar, pos["side"], pos["stop"], pos["target"], self.bps, self.stop_extra)
            if e["exit"]:
                self._execute_exit(key, s, e, e["reason"], "intrabar_stop_target", None)

    @staticmethod
    def _never_loosen(pos: dict, plan: dict) -> dict:
        """Stop-update strategies: a continuation fill re-plans from the new average price but never loosens the
        working stop; if the re-planned target would no longer lie beyond that stop, the target is kept."""
        long = pos["side"] == "long"
        stop = max(plan["stop"], pos["stop"]) if long else min(plan["stop"], pos["stop"])
        target = plan["target"]
        if target is None or (target <= stop if long else target >= stop):
            target = pos["target"]
        return dict(plan, stop=stop, target=target)

    def _step4b_stop_updates(self, s: datetime) -> None:
        step = "strategy_stop_update"
        for key in sorted(self.book["positions"]):
            pos = self.book["positions"][key]
            if pos["strategy"] not in self.stop_hooks or key in self.st["exits"]:
                continue
            meta = self.st["positions_meta"][key]
            entry = _dt(meta["entry_time"])
            starts = self.starts.get(key, [])
            # only bars that traded: a zero-volume bar is never executable in steps 2-4, so its high / low can
            # neither trigger a stop nor move one (audit C1); the whole post-entry history is filtered
            held = [b for b in (self.good[key][x] for x in
                                starts[bisect.bisect_left(starts, entry):bisect.bisect_right(starts, s)])
                    if b.volume > 0]
            if not held or held[-1].start != s:
                continue                      # no traded bar at s (missing or zero volume): nothing new is known
            mod = STRATEGY_MODULES[pos["strategy"]]
            dec = self.st["entries"][pos["intent_id"]]["signal"]
            new = mod.update_stop(side=pos["side"], entry_price=pos["entry_price"], current_stop=pos["stop"],
                                  target=pos["target"], bars_1m=held, decision=dec, spec=self.specs[pos["strategy"]])
            if new is None:
                continue
            long, cur, tgt = pos["side"] == "long", pos["stop"], pos["target"]
            ok = isinstance(new, (int, float)) and not isinstance(new, bool) and new == new and \
                new not in (float("inf"), float("-inf")) and new > 0 and \
                (new > cur if long else new < cur) and (tgt is None or (new < tgt if long else new > tgt))
            if not ok:
                self._ev(s, "stop_update_rejected", step, key, strategy=pos["strategy"], signal_ref=pos["intent_id"],
                         position_state=self._pos_state(key), reason=f"proposed stop {new!r} refused (must be finite, "
                         f"> 0, more protective than {cur} and on the protective side of the target {tgt})")
                continue
            pos["stop"] = float(new)
            meta.setdefault("stop_updates", []).append({"at": (s + ONE).isoformat(timespec="minutes"),
                                                        "from": cur, "to": float(new)})
            self._ev(s, "stop_updated", step, key, strategy=pos["strategy"], signal_ref=pos["intent_id"],
                     price=float(new), position_state=self._pos_state(key), stop_from=cur, stop_to=float(new),
                     reason=f"bar {s:%H:%M} completed; new stop active from the bar starting {s + ONE:%H:%M}")

    def _view(self, b: datetime) -> View:
        b5, b1 = {}, {}
        for key in sorted(self.good):
            today = self._prior(key, b)
            b1[key] = today
            bars5, rec = derive(today, 5) if today else ([], {"partial_buckets": {}})
            b5[key] = list(self.data.history_5m.get(key, [])) + _with_incomplete(bars5, rec)
        return View(t=b, day=self.data.day, bars_5m=b5, bars_1m=b1, symbols=dict(self.data.symbols))

    def _step5_6_signals(self, b: datetime, view: View, kill: bool) -> None:
        decisions = sorted(self.source.decide(view), key=lambda d: (d["strategy"], d["key"]))
        cands, step = [], "completed_5m_signals"
        for d in decisions:
            key, sid = d["key"], d["strategy"]
            ref = f"{sid}|{key}|{b.isoformat(timespec='minutes')}"
            if d.get("decision_time") != b:
                raise SimulatorError(f"{ref}: source returned a decision for another time (lookahead guard)")
            if not d.get("signal"):
                if d.get("side") or d.get("rules"):
                    self._ev(b, "signal_rejected_by_strategy", step, key, strategy=sid, signal_ref=ref,
                             reason="; ".join(d.get("rejections", [])))
                continue
            why = None
            sb = C.signal_bar(view.bars_5m.get(key, []), b)
            last1 = view.bars_1m.get(key, [])
            if sid not in self.book["strategies"]:
                why = f"strategy {sid} does not trade in this run"
            elif b >= self.cutoff:
                why = f"no new entries at or after the entry cutoff {self.cutoff:%H:%M}"
            elif key in self.st["blocked"]:
                why = f"data fault ({self.st['blocked'][key]}): no new entries for this instrument (fail closed)"
            elif not last1 or last1[-1].end < b - timedelta(minutes=self.cfg["max_stale_minutes"]):
                why = (f"stale data: last valid 1-minute bar ends "
                       f"{last1[-1].end:%H:%M}" if last1 else "stale data: no 1-minute bars") + \
                      f" (> {self.cfg['max_stale_minutes']} min before {b:%H:%M})"
            elif sb is None:
                why = f"5-minute bar {b - C.DECISION_STEP:%H:%M} missing or incomplete (fail closed)"
            elif self._entry_for(key) or key in self.st["exits"]:
                why = "an entry or exit order is already working for this instrument"
            pre_ref = self._pretrade_ref(d["signal_bar_close"], d["side"]) if d.get("side") else None
            plan = None if why else self._plan(d, pre_ref)
            if plan is not None and not plan["accepted"]:
                why = f"exit plan at the signal price: {plan['reason']}"
            if why:
                self._ev(b, "signal_rejected", step, key, strategy=sid, signal_ref=ref, reason=why,
                         signal_price=d.get("signal_bar_close"))
                continue
            el = d["eligibility"]
            risk_sig = {"signal": True, "side": d["side"], "key": key, "tradability": d.get("tradability"),
                        "eligibility": {"side": el.get("side", d["side"]), "eligible": el.get("eligible"),
                                        "failures": el.get("failures", [])},
                        "labels": list(d.get("labels", [])),
                        "execution_uncertainties": list(d.get("execution_uncertainties", [])), "entry_at": b}
            cands.append({"intent_id": ref, "strategy": sid, "key": key, "symbol": d["symbol"], "side": d["side"],
                          "reference_price": pre_ref,
                          "stop": plan["stop"], "rank": d["rank"],
                          "entry_at": b, "signal": risk_sig, "_decision": d})
            self._ev(b, "signal_accepted", step, key, strategy=sid, signal_ref=ref, reason="strategy signal",
                     signal_price=d["signal_bar_close"], side=d["side"], rank=d["rank"])
        if not cands:
            return
        prior = {c["key"]: list(view.bars_1m.get(c["key"], [])) for c in cands}
        alloc = K.allocate(self.book, cands, portfolio=self.port, now=b, kill_switch=kill, prior_1m_by_key=prior,
                           cost_fn=self._cost_fn)
        by = {c["intent_id"]: c for c in cands}
        step = "schedule_entries_next_open"
        for dec in alloc["accepted"] + alloc["rejected"]:
            c = by[dec["intent_id"]]
            d = c["_decision"]
            o = {"intent_id": c["intent_id"], "strategy": c["strategy"], "key": c["key"], "symbol": c["symbol"],
                 "side": c["side"], "decision_time": b.isoformat(timespec="minutes"),
                 "window_end": (b + (F.ENTRY_AFTER_WINDOW[1] if self.after else
                                     timedelta(minutes=self.cfg["entry_window_minutes"]))).isoformat(timespec="minutes"),
                 "alloc_seq": alloc["order"].index(c["intent_id"]), "rank": c["rank"],
                 "signal_price": d["signal_bar_close"], "requested_qty": dec["qty"], "filled_qty": 0,
                 "remaining_qty": dec["qty"], "unfilled_qty": 0, "state": "pending" if dec["accepted"] else "rejected",
                 "fills": [], "reasons": list(dec["reasons"]), "labels": list(dec.get("labels", [])),
                 "allocation": {k: dec[k] for k in ("accepted", "qty", "binding", "constraints", "reasons")},
                 "risk_decisions": [], "risk_signal": _js(c["signal"]), "signal": _js(d)}
            self.st["entries"][c["intent_id"]] = o
            self._ev(b, "entry_scheduled" if dec["accepted"] else "entry_rejected", step, c["key"],
                     strategy=c["strategy"], signal_ref=c["intent_id"], requested_qty=dec["qty"],
                     remaining_qty=dec["qty"] if dec["accepted"] else 0,
                     risk_decision=("accepted" if dec["accepted"] else "rejected") + f" ({dec['binding']})",
                     reason="; ".join(dec["reasons"]) if dec["reasons"] else
                     (f"market order for the first 1-minute open after {b:%H:%M} (window to {o['window_end'][11:16]}; "
                      "execution@3 historical convention)" if self.after else
                      f"market order for the 1-minute open at {b:%H:%M} (window to {o['window_end'][11:16]})"),
                     signal_price=o["signal_price"])

    def _step7_time_exits(self, b: datetime, view: View) -> None:
        for key in sorted(self.book["positions"]):
            if key in self.st["exits"]:
                continue
            pos, meta = self.book["positions"][key], self.st["positions_meta"][key]
            sid = pos["strategy"]
            mod, spec = STRATEGY_MODULES[sid], self.specs[sid]
            entry_time = _dt(meta["entry_time"])
            if sid == "momentum_continuation":
                r = mod.bar_exit(side=pos["side"], entry_time=entry_time, bars_5m=view.bars_5m.get(key, []), t=b,
                                 spec=spec, common=self.common)
            else:
                r = mod.bar_exit(entry_time=entry_time, t=b, spec=spec, common=self.common)
            if not r.get("exit"):
                continue
            self.st["exits"][key] = {"key": key, "intent_id": pos["intent_id"], "strategy": sid, "reason": r["reason"],
                                     "scheduled_at": b.isoformat(timespec="minutes"), "requested_qty": pos["qty"],
                                     "filled_qty": 0, "remaining_qty": pos["qty"], "state": "pending", "fills": [],
                                     "retries": 0, "stop_family": False}
            self._open_entry_cancel(key, b)
            self._ev(b, "exit_scheduled", "completed_bar_time_exits", key, strategy=sid, signal_ref=pos["intent_id"],
                     requested_qty=pos["qty"], remaining_qty=pos["qty"], position_state="exit_pending",
                     reason=f"{r['reason']} known at {b:%H:%M}: market exit at the next 1-minute open"
                            + (f" ({r['bars_held']} bars held)" if "bars_held" in r else ""))

    def _step8_update(self, s: datetime) -> None:
        marks = {}
        for key in sorted(self.book["positions"]):
            bar = self._bar(key, s)
            if bar is not None:
                marks[key] = {"price": bar.close, "time": bar.end.isoformat(timespec="minutes")}
        if marks:
            B.set_marks(self.book, marks)
        # mark-to-market path (bar closes; unrealised included) for drawdown and exposure reports
        self.st.setdefault("equity_marks", []).append(
            [(s + ONE).isoformat(timespec="minutes"), B.equity(self.book), B.notional(self.book),
             len(self.book["positions"])])
        before = {h["reason"] for h in B.active_halts(self.book)}
        r = B.check_daily_loss(self.book, self.port["limits"]["max_daily_loss_pct"], s + ONE)
        if r["breached"] and "daily_loss_limit" not in before:
            self._ev(s, "daily_loss_halt", "update_portfolio_and_audit",
                     reason=f"loss {r['loss']:.2f} >= limit {r['limit']:.2f}: no new entries today; open positions "
                            "keep their stops and the square-off")

    # ------------------------------------------------------------------ entry bookkeeping

    def _expire(self, o: dict, s: datetime, why: str) -> None:
        o["unfilled_qty"] = o["remaining_qty"]
        o["state"] = "expired_unfilled" if o["filled_qty"] == 0 else "partial_expired"
        o["reasons"].append(why)
        self._ev(s, "entry_expired", "scheduled_entries_at_open", o["key"], strategy=o["strategy"],
                 signal_ref=o["intent_id"], requested_qty=o["requested_qty"], executed_qty=o["filled_qty"],
                 remaining_qty=0, position_state=self._pos_state(o["key"]),
                 reason=f"{why}; unfilled {o['unfilled_qty']} (no fill invented)")
        o["remaining_qty"] = 0

    def _reject(self, o: dict, s: datetime, why: str, risk: dict | None = None) -> None:
        o["unfilled_qty"] = o["remaining_qty"]
        o["state"] = "rejected" if o["filled_qty"] == 0 else "partial_cancelled"
        o["reasons"].append(why)
        self._ev(s, "entry_rejected_at_open", "scheduled_entries_at_open", o["key"], strategy=o["strategy"],
                 signal_ref=o["intent_id"], requested_qty=o["requested_qty"], executed_qty=o["filled_qty"],
                 remaining_qty=0, position_state=self._pos_state(o["key"]),
                 risk_decision="rejected" + (f" ({risk['binding']})" if risk and risk.get("binding") else ""),
                 reason=why)
        o["remaining_qty"] = 0

    def _expire_entries(self, b: datetime) -> None:
        for iid in sorted(self.st["entries"]):
            o = self.st["entries"][iid]
            if o["state"] in ("pending", "partial") and _dt(o["window_end"]) <= b:
                self._expire(o, b, f"entry window ended {o['window_end'][11:16]}")

    def _finish(self) -> None:
        end = self.minutes[-1] + ONE
        for iid in sorted(self.st["entries"]):
            o = self.st["entries"][iid]
            if o["state"] in ("pending", "partial"):
                self._expire(o, end, "session ended")
        tot = {"positions": 0, "remaining_qty": 0, "notional_at_last_price": 0.0, "unrealised_at_last_price": 0.0,
               "unpriced": []}
        for key in sorted(self.book["positions"]):
            pos = self.book["positions"][key]
            pend = self.st["exits"].get(key)
            if pend:
                pend["state"] = "unresolved"
            mark = self.book["marks"].get(key)
            sgn = 1 if pos["side"] == "long" else -1
            val = None if mark is None else {
                "last_known_price": mark["price"], "price_time": mark["time"],
                "notional": pos["qty"] * mark["price"],
                "unrealised_gross": sgn * (mark["price"] - pos["entry_price"]) * pos["qty"],
                "label": "VALUATION ONLY at the last known price: not an exit, not realised, no square-off assumed"}
            rec = {"key": key, "symbol": pos["symbol"], "strategy": pos["strategy"], "side": pos["side"],
                   "qty": pos["qty"], "remaining_qty": pos["qty"], "entry_price": pos["entry_price"],
                   "stop": pos["stop"], "intent_id": pos["intent_id"],
                   "pending_exit": dict(pend) if pend else None, "valuation": val,
                   "reason": "session ended without an executable exit fill; position remains OPEN (no square-off "
                             "fill fabricated, not carried into another session)"}
            self.st["unresolved"].append(rec)
            tot["positions"] += 1
            tot["remaining_qty"] += pos["qty"]
            if val is None:
                tot["unpriced"].append(key)
            else:
                tot["notional_at_last_price"] += val["notional"]
                tot["unrealised_at_last_price"] += val["unrealised_gross"]
            self._ev(end, "unresolved_position", "update_portfolio_and_audit", key, strategy=pos["strategy"],
                     signal_ref=pos["intent_id"], requested_qty=pend["remaining_qty"] if pend else pos["qty"],
                     executed_qty=0, remaining_qty=pos["qty"], position_state="unresolved", reason=rec["reason"],
                     price=None, last_known_price=val["last_known_price"] if val else None)
        if tot["positions"]:
            tot["label"] = (f"UNRESOLVED EXPOSURE: {tot['positions']} position(s), {tot['remaining_qty']} shares open "
                            "at session end; valuation at the last known price only, not realised")
            self.st["unresolved_exposure"] = tot
            # the book carries its own copy of the run metadata once a run has been saved and reloaded
            for md in {id(m): m for m in (self.st["metadata"], self.book["metadata"])}.values():
                md["labels"].append(tot["label"])
        self.st["status"] = "completed"
        self.st["ended_at"] = end.isoformat(timespec="minutes")


# ------------------------------------------------------------------ persistence

RUN_ID_RE = ST.ID_RE


def run_path(root: Path, mode: str, run_id: str) -> Path:
    if mode not in RUN_MODES:
        raise SimulatorError(f"mode {mode!r}")
    if not RUN_ID_RE.match(run_id):
        raise SimulatorError(f"run id {run_id!r}: lowercase letters, digits, _ and - only")
    return root / mode / f"{run_id}.json"


def save_run(state: dict, root: Path) -> Path:
    """Restart-safe checkpoint (atomic, SHA-256). The book is saved inside the run state."""
    return ST.write_checked(run_path(root, state["mode"], state["run_id"]), "run", state,
                            {"format": SIM_FORMAT, "kind": "simulator_run"})


def load_run(path: Path) -> dict:
    st, doc = ST.read_checked(path, "run")
    if doc.get("kind") != "simulator_run" or st.get("format") != SIM_FORMAT:
        raise SimulatorError(f"{path.name}: not a simulator run of format {SIM_FORMAT}")
    return st


def list_runs(root: Path) -> list[tuple[str, Path]]:
    out = []
    for mode in RUN_MODES:
        d = root / mode
        if d.is_dir():
            out += [(mode, p) for p in sorted(d.glob("*.json"))]
    return out


def liquidity_report(st: dict) -> dict:
    """Exit quantity by liquidity basis. Fallback quantities are ASSUMED, never verified liquidity."""
    exits = [ev for ev in st["events"] if ev["type"] in ("exit_fill", "exit_fill_continued")]
    tot = sum(ev["executed_qty"] for ev in exits)
    fb = [ev for ev in exits if ev.get("liquidity_basis") == "fallback_reduced_lookback"]
    fq = sum(ev["executed_qty"] for ev in fb)
    held = [ev for ev in st["events"] if ev["type"] == "exit_liquidity_unmeasured"]
    sc = st["metadata"].get("liquidity_scenario", {}).get("name")
    return {"scenario": sc, "exit_qty_total": tot, "exit_qty_participation_cap": tot - fq,
            "exit_qty_fallback_assumed": fq, "fallback_pct_of_exit_qty": (100.0 * fq / tot) if tot else 0.0,
            "fallback_fills": len(fb), "exit_bars_held_for_volume_evidence": len(held),
            "label": ("participation cap = volume proxy from prior completed bars (not verified liquidity); "
                      "fallback = LIQUIDITY ASSUMED (exploratory), not verified")}


def summary(st: dict) -> dict:
    """Read-only view for the CLI / UI (no recomputation of prices)."""
    entries = list(st["entries"].values())
    pending_entries = [e for e in entries if e["state"] in ("pending", "partial")]
    partial = [e for e in entries if e["filled_qty"] and e["state"] in ("partial", "partial_expired",
                                                                         "partial_cancelled")]
    rejected = [e for e in entries if e["state"] == "rejected"]
    fills = [ev for ev in st["events"] if ev["type"] in ("entry_fill", "entry_fill_continued", "exit_fill",
                                                         "exit_fill_continued")]
    book = st["book"]
    return {
        "run_id": st["run_id"], "mode": st["mode"], "data_label": st["data_label"], "day": st["day"],
        "dataset_id": st["dataset_id"], "status": st["status"], "clock": st["clock"],
        "started_at": st["started_at"], "ended_at": st["ended_at"], "kill_switch": st["kill_switch"],
        "blocked_instruments": st["blocked"], "halts": B.active_halts(book),
        "pending_entries": pending_entries, "partial_fills": partial, "rejected_orders": rejected,
        "open_positions": list(book["positions"].values()), "pending_exits": list(st["exits"].values()),
        "unresolved": st["unresolved"], "executed_fills": fills,
        "contains_unresolved_exposure": bool(st.get("unresolved_exposure")),
        "unresolved_exposure": st.get("unresolved_exposure"),
        "liquidity": liquidity_report(st), "risk_breaches": [ev for ev in st["events"]
                                                              if ev["type"] == "risk_limit_breach"],
        "totals": {"fills": len(fills), "costs": sum(ev["costs"] or 0 for ev in fills),
                   "entries": len(entries), "rejected": len(rejected),
                   "closed_trades": len(book["closed"]), "realised_net": B.realised_net(book),
                   "equity": B.equity(book),
                   "equity_basis": ("includes UNRESOLVED positions valued at the last known price (not realised)"
                                    if st.get("unresolved_exposure") else
                                    "open positions at the last known price" if book["positions"] else "all flat")},
        "metadata": st["metadata"], "events": len(st["events"]),
    }
