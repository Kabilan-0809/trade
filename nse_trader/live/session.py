"""Paper session core (P4 + P5, offline): one trading session driven by feed records and an explicit clock.

P4 integration, unchanged components:
- CandleBuilder (D2/D3/S1)          -> final 1-minute candles;
- incremental Simulator (shadow)    -> strategy decisions through the unchanged historical path (its signal
                                       source is wrapped and recorded); its own bar-based fills stay in its own
                                       book and are a reference only;
- portfolio book and risk engine    -> evaluate_entry, evaluate_continuation, post_fill_check, open_position,
                                       add_fill, reduce_position, check_daily_loss (unchanged);
- depth-aware ParentOrders          -> paper entries and exits (execution@5+, Q7) with shared ledgers;
- Protection / TrailingStop         -> U5 stop timing, live-LTP triggers, S11;
- Journal                           -> every lifecycle step, hash-chained and fsynced;
- run_record.identity               -> exact versions and SHA-256s, journalled at session start.
P5 safety and recovery:
- named entry blocks (journalled raise / clear; session-long ones never clear in the session);
- valuation per open position (paper_safety@3: fresh valid bid or UNVALUED; never a fill price); daily loss (portfolio limit; loss >= limit halts
  for the rest of the session; UNKNOWN equity blocks entries);
- KILL (entries blocked, exits continue where trustworthy) and FLATTEN (paper book only) read from runtime_dir,
  never created or deleted by code;
- outages (D11): FEED_DOWN, EXIT_DATA_GAP, missed_outage decisions, OUTAGE_EXIT at the first qualifying quote,
  trades stamped before reconnection ignored, S7 reconnect conditions;
- faults (D15-D18): F2 exit-processing exceptions, F3 integrity, F4 risk monitoring, F5 storage, F1 restart;
  emergency state (no automated actions, positions UNPROTECTED, in-flight exits UNKNOWN, no flatten); durable
  fault records + CRITICAL_FAULT marker; D17 recovery restores protective management only;
- per-minute and per-fill checkpoints; restart recovery validated against the journal (D17 strict: entries
  blocked for the rest of the session); UNRESOLVED carry-over exited at the first qualifying quote.
paper_safety@2 (P5 review decisions, 2026-12-22): four carry states (live/carry.py): only CARRIED_RECONCILED is
  exited automatically; UNCERTAIN / INCONSISTENT / EXIT_OUTSTANDING block entries and are never exited, flattened or
  discarded until the user accepts them in a verified review report; preparation results are journalled; fault
  acknowledgement (live/fault_ack.py) is checked at preparation and at every session start.
paper_safety@3 (simplification decisions B1-B3, 2026-12-22): one in-process health state, HEALTHY / DEGRADED
  (named entry blocks) / EMERGENCY (any F1-F5 fault); no watchdog, supervisor or contained faults, and no claim of
  hung-process detection (a dead process is seen only at the next start: F1 + D17). Valuation is a fresh valid bid
  or UNVALUED. CARRY_OVER clears when the carried positions are flat and reconcile with the journal.
paper_safety@4 (B6, 2026-12-22): a CARRIED_RECONCILED position keeps its protective stop active from the first grid
  minute (pre-open prints ignored); its scheduled CARRY_OVER_EXIT starts at the first minute with participation
  evidence, or at the 09:25 IST deadline, never backdated. A stop trigger (or FLATTEN / outage exit) first starts
  the ordinary exit and supersedes the scheduled one: one exit per position.
Nothing is sent anywhere and no broker order route exists. This class runs Mode A only; the AI desk (D19,
desk/session.py) replaces the strategy path through the _load_rules, _plan and _decision_state hooks.
"""
from __future__ import annotations

import dataclasses
from datetime import date, datetime, time, timedelta
from pathlib import Path

from ..clock import IST
from ..execution import costs as CO
from ..execution import depth_fills as DF
from ..execution import fills as F
from ..marketdata.models import Candle, FeedTick
from ..portfolio import book as B
from ..portfolio import risk as K
from ..simulator import engine as E
from ..simulator.signals import STRATEGY_MODULES
from ..strategy import common as C
from ..strategy import spec as S
from . import candles as CB
from . import carry as CY
from . import checkpoint as CK
from . import fault_ack as FA
from . import faults as FT
from . import journal as J
from . import market_state as MS
from . import paper_orders as PO
from . import protection as PR
from . import replay as RP
from . import run_record as RR
from . import thresholds as T
from . import valuation as V

ONE = timedelta(minutes=1)
SAFETY_VERSION = 4
SESSION_LONG = {"S11", "DAILY_LOSS", "FLATTEN", "EMERGENCY", "RESTART_D17", "CARRY_UNVERIFIED", "CARRY_BLOCKED",
                "FAULTS_UNACKNOWLEDGED", "PREPARATION_MISSING"}
HEALTHY, DEGRADED, EMERGENCY = "HEALTHY", "DEGRADED", "EMERGENCY"


class SessionError(ValueError):
    pass


def js(x):
    """JSON-safe copy (datetimes as ISO, dataclasses as dicts)."""
    if isinstance(x, datetime):
        return x.isoformat(timespec="microseconds")
    if isinstance(x, date):
        return x.isoformat()
    if dataclasses.is_dataclass(x) and not isinstance(x, type):
        return js(dataclasses.asdict(x))
    if isinstance(x, dict):
        return {str(k): js(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [js(v) for v in x]
    if isinstance(x, float) and x != x:
        return None
    return x


def _dt(s):
    return None if s is None else datetime.fromisoformat(s)


def _minute(t: datetime) -> datetime:
    return t.replace(second=0, microsecond=0)


def cand_js(c: Candle) -> dict:
    return js(c)


def cand_from(d: dict) -> Candle:
    return Candle(_dt(d["start"]), d["open"], d["high"], d["low"], d["close"], d["volume"], d["oi"],
                  d["interval_minutes"], d["complete"])


def time_exit(sid: str, mod, *, side: str, entry_time: datetime, bars_5m: list, t: datetime, spec: dict,
              common: dict) -> dict:
    """The strategy's completed-bar time exit, called exactly as the simulator's step 7 calls it."""
    if sid == "momentum_continuation":
        return mod.bar_exit(side=side, entry_time=entry_time, bars_5m=bars_5m, t=t, spec=spec, common=common)
    return mod.bar_exit(entry_time=entry_time, t=t, spec=spec, common=common)


# ====================================================================== next-session preparation

def prepare_session(carry: dict | None, checks: dict, *, policy: dict, day: date, faults: dict | None) -> dict:
    """Next-session preparation (the only place S11 can clear). checks: {name: {'ok': bool, 'reason': str}} (or
    bool) for the required checks the preparation step supplies (approval, token, clock, evidence, exit processing).
    The checks in s11_reset.derived_from_previous_session are computed here from `carry` (load_carry) and `faults`
    (fault_ack.ack_status) and cannot be overridden. Blocks: S11 when it was active and any check fails;
    CARRY_BLOCKED when any carried position is UNCERTAIN, INCONSISTENT or EXIT_OUTSTANDING and FAULTS_UNACKNOWLEDGED
    when the fault check fails, both regardless of S11. The result is journalled by the session that uses it."""
    pol = policy["s11_reset"]
    if carry is not None:
        if carry.get("day") is None:
            raise SessionError("the previous session's day is unknown: preparation cannot rule out a same-session "
                               "reset")
        if str(carry["day"]) >= day.isoformat():
            raise SessionError("S11 cannot be reset within the same session (same_session_reset is false)")
    res = {}
    for name in pol["required_checks"]:
        v = checks.get(name)
        ok, why = (v.get("ok") is True, v.get("reason", "")) if isinstance(v, dict) else (v is True, "")
        res[name] = {"ok": ok, "reason": why or ("passed" if ok else "missing or failed")}
    derived = set(pol["derived_from_previous_session"])
    for name in derived & set(res):
        if name == "faults_acknowledged":
            if faults is None:
                r = {"ok": False, "reason": "fault acknowledgement status not provided"}
            else:
                r = {"ok": bool(faults["ok"]), "reason": "; ".join(faults["problems"]) or
                     "every fault acknowledged; marker consistent"}
        elif carry is None:
            r = {"ok": True, "reason": "no previous session carry"} if name in (
                "no_unresolved_positions", "no_uncertain_position_records") else res[name]
        else:
            r = dict(carry["checks"][name])
        res[name] = {"ok": r["ok"], "reason": r["reason"] + " (derived; not overridable)"}
    failed = [n for n, r in res.items() if not r["ok"]]
    block, recs = [], []
    s11 = (carry or {}).get("s11_active", False)
    if s11:
        if failed:
            block.append("S11")
            recs.append({"event": "entry_block_raised", "rule": "S11", "carried_from": carry.get("day"),
                         "checks": res, "reason": "S11 from the previous session not cleared: " +
                         "; ".join(f"{n}: {res[n]['reason']}" for n in failed)})
        else:
            recs.append({"event": "entry_block_cleared", "rule": "S11", "carried_from": carry.get("day"),
                         "checks": res, "reason": "next-session preparation: every required check passed"})
    if not (res.get("no_unresolved_positions", {}).get("ok", True) and
            res.get("no_uncertain_position_records", {}).get("ok", True)):
        block.append("CARRY_BLOCKED")
    if not res.get("faults_acknowledged", {}).get("ok", False):
        block.append("FAULTS_UNACKNOWLEDGED")
    states = {k: {"state": v["state"], "reasons": v["reasons"], "user_accepted": v["user_accepted"]}
              for k, v in ((carry or {}).get("states") or {}).items()}
    return {"entry_block": block, "records": recs, "checks": res, "failed_checks": failed, "carry_states": states,
            "carried_from": (carry or {}).get("day"), "s11_was_active": bool(s11),
            "acceptance_problems": (carry or {}).get("acceptance_problems", []),
            "faults": None if faults is None else {"ok": faults["ok"], "problems": faults["problems"],
                                                   "unacknowledged": faults["unacknowledged"]}}


def load_carry(checkpoint_path: Path, journal_path: Path, *, acceptance_report: Path | None = None) -> dict:
    """The previous session's final checkpoint and journal classified into the four carry states (live/carry.py).
    acceptance_report: a verified review report bound to these files (positions the user accepted)."""
    acc, acc_err = None, []
    if acceptance_report is not None:
        pre = CY.classify(Path(checkpoint_path), Path(journal_path))
        try:
            acc = FA.acceptance(Path(acceptance_report), checkpoint_sha=pre["sha256"],
                                journal_last_sha=pre["journal_last_sha"])
        except FA.AckError as e:
            acc_err = [f"acceptance report refused: {e}"]
    r = CY.classify(Path(checkpoint_path), Path(journal_path), accepted=acc)
    r["acceptance_problems"] = acc_err + r["acceptance_problems"]
    return r


_compare_positions = CY.compare_positions


class _Recorder:
    """Wraps the shadow simulator's signal source; keeps every decision list and the view it was made from."""

    def __init__(self, inner):
        self.inner, self.new, self.views = inner, [], {}

    def decide(self, view):
        res = self.inner.decide(view)
        self.new.append((view.t, res))
        self.views[view.t] = view
        return res


# ====================================================================== session

class PaperSession:
    """The safety core plus one decision path. The hooks a decision path overrides (desk/session.py, D19):
    _load_rules, _new_shadow, _candles, _plan, _decision_state, _restore_decisions, _s7 and the class values below.
    The path in this class (fixed strategy rules through the shadow simulator) is synthetic replay only (Mode A)."""

    MODES = ("A",)
    journal_label, book_mode = "SYNTHETIC", "synthetic"

    def __init__(self, *, mode: str, day: date, symbols: dict, strategy_ref: str, strategy_folder: Path,
                 paper_folder: Path, source, journal_path: Path, run_id: str, start: datetime,
                 tick_size_by_key: dict, runtime_dir: Path, history_5m: dict | None = None,
                 initial_capital: float | None = None, entry_block: list | None = None,
                 checkpoint_path: Path | None = None, alert_sinks=None, carry: dict | None = None,
                 resume: dict | None = None, preparation: dict | None = None):
        """resume: {'checkpoint': Path, 'operator_initiated': True} (D17 restart, a user action).
        preparation: prepare_session's result (journalled; its blocks applied); required when `carry` is given."""
        if mode not in self.MODES:
            raise SessionError(f"mode {mode!r} is not available here: only {self.MODES} (the strategy-rule path is "
                               "Mode A, synthetic or recorded replay, only)")
        self.mode = mode
        self._load_rules(mode, strategy_ref, strategy_folder, paper_folder)
        th = T.load(Path(paper_folder), "paper_thresholds", 1)["doc"]["safety"]
        self.s1, self.s2, self.s3, self.s5 = th["S1"], th["S2"], th["S3"], th["S5"]
        self.policy = T.load(Path(paper_folder), "paper_protection", 1)["doc"]
        self.safety = T.load(Path(paper_folder), "paper_safety", SAFETY_VERSION)["doc"]
        self.day, self.symbols, self.ticks = day, dict(symbols), dict(tick_size_by_key)
        self.runtime = Path(runtime_dir)
        self.history_5m, self.run_id = history_5m or {}, run_id
        self.bps = float(self.ex["additional_slippage"]["bps_per_side"])
        self.journal_path = Path(journal_path)
        self.ck_path = Path(checkpoint_path) if checkpoint_path else self.journal_path.with_name("checkpoint.json")
        self.recorder_f = FT.FaultRecorder(self.runtime, marker=self.safety["faults"]["marker"], sinks=alert_sinks)
        self.carry_blocked: set[str] = set()
        self.carry_pending: dict[str, dict] = {}         # key -> carry context while the scheduled exit waits
        self.recovered_at: datetime | None = None        # restart: feed parts stamped earlier are ignored
        self.quote_floor: dict[str, datetime] = {}       # key -> exchange time of the latest quote used
        self.j = J.Journal(self.journal_path, run_id=run_id, label=self.journal_label)
        self.records: list[dict] = []
        self.builder = CB.CandleBuilder(day=day, keys=symbols, deadline_seconds=self.s1["candle_final_deadline_seconds"])
        self.market = MS.MarketState(symbols)
        self.entries: dict[str, PO.ParentOrder] = {}
        self.orders: dict[str, PO.ParentOrder] = {}
        self.signals: dict[str, dict] = {}
        self.meta: dict[str, dict] = {}
        self.blocks: dict[str, dict] = {}
        self.emergency: dict | None = None
        self.unknown_exits: list[str] = []
        self.conn_up, self.down_since, self.up_since, self.trades_after = True, None, None, None
        self.outages: list[dict] = []
        self.flag: dict[str, dict] = {}                  # key -> {"kind": OUTAGE | CARRY_OVER, ...}: exit label
        self.val: dict[str, dict] = {}                   # key -> {"bid", "rec"}
        self.kill_on, self.flatten_done = False, False
        self.cycle_minute: datetime | None = None
        self.hb = {k: None for k in ("exit_trigger_cycle", "exit_execution_cycle", "mark", "risk_check",
                                     "checkpoint", "journal")}
        self.shadow_ops: list = []
        self.ready: datetime | None = None
        self.final: dict[str, list[Candle]] = {k: [] for k in symbols}
        self.pending_bars: list = []                     # final bars seen while in the emergency state
        self.ended = False
        self.ck_sha = None
        self.last_ck_positions: dict = {}
        self.ledger, self.depth = PO.ParticipationLedger(), DF.DepthLedger()
        self.prot = PR.Protection(policy=self.policy, execution=self.ex, ex_ref=self.ex_ref, ex_sha=self.ex_sha,
                                  s3=self.s3, day=day, portfolio=self.port, mode="C", ledger=self.ledger,
                                  depth=self.depth)
        self._new_shadow(source)
        self.safety_ref = self._safety_ref(paper_folder)
        if resume is not None:
            self._restart(resume, start, initial_capital)
            return
        if carry is not None and carry.get("body"):
            self.book = carry["body"]["book"]
        else:
            cap = initial_capital if initial_capital is not None else self.port["initial_capital"]
            self.book = B.new_book(book_id=run_id, mode=self.book_mode, strategies=[self.sid], initial_capital=cap,
                                   metadata={"identity": self.ident}, created_at=start)
        self._j("session_started", {"identity": self.ident, "paper_safety": self.safety_ref, "day": day,
                                    "mode": mode, "entry_block": list(entry_block or [])}, start)
        if preparation is not None:
            self._j("preparation", js({k: v for k, v in preparation.items() if k != "records"}), start)
        elif carry is not None:
            self._block("PREPARATION_MISSING", "a carried session started without next-session preparation", start)
        for b in list(entry_block or []) + list((preparation or {}).get("entry_block", [])):
            if b == "S11":
                if "S11" not in self.prot.entry_block:
                    self.prot.entry_block.append("S11")
                    self._j("entry_block_raised", {"rule": "S11", "reason": "carried from the previous session: "
                                                   "preparation checks did not all pass"}, start)
            else:
                self._block(b, "from next-session preparation: " + "; ".join(
                    f"{n}: {r['reason']}" for n, r in (preparation or {}).get("checks", {}).items()
                    if not r["ok"]) if preparation else "carried from next-session preparation", start)
        fa = FA.ack_status(self.runtime, marker=self.safety["faults"]["marker"])
        self._j("fault_acknowledgement_status", {"ok": fa["ok"], "problems": fa["problems"],
                                                 "unacknowledged": fa["unacknowledged"],
                                                 "acknowledgements": fa["acknowledgements"],
                                                 "marker": fa["marker"]}, start)
        if not fa["ok"]:
            self._block("FAULTS_UNACKNOWLEDGED", "D18: " + "; ".join(fa["problems"]), start)
        if carry is not None:
            self._start_carry(carry, start)
        else:
            B.start_day(self.book, day, start)
        self._checkpoint(start)

    # ------------------------------------------------------------------ setup helpers

    def _load_rules(self, mode: str, strategy_ref: str, strategy_folder: Path, paper_folder: Path) -> None:
        self.ident = RR.identity(mode=mode, strategy_ref=strategy_ref, strategy_folder=strategy_folder,
                                 paper_folder=paper_folder)
        base = S.load_baselines(Path(strategy_folder))
        self.sid = strategy_ref.split("@")[0]
        self.mod = STRATEGY_MODULES[self.sid]
        self.spec = base[strategy_ref]["doc"]
        ex_ref = self.ident["execution"]["ref"]
        self.ex, self.ex_ref, self.ex_sha = base[ex_ref]["doc"], ex_ref, base[ex_ref]["sha256"]
        self.shadow_refs = S.run_refs(Path(strategy_folder), base, [self.sid])
        self.base = base
        self.port = base[self.shadow_refs["portfolio"]]["doc"]
        self.common = base[self.shadow_refs["common"]]["doc"]

    def _safety_ref(self, folder) -> dict:
        r = T.load(Path(folder), "paper_safety", SAFETY_VERSION)
        return {"ref": r["ref"], "sha256": r["sha256"], "status": r["doc"]["status"]}

    def _new_shadow(self, source) -> None:
        self.recorder = _Recorder(source)
        data = E.SessionData(day=self.day, bars_1m={k: [] for k in self.symbols}, symbols=dict(self.symbols),
                             dataset_id="paper-session-feed", history_5m=self.history_5m)
        # the shadow's kill switch is off so its decisions replay deterministically after a restart; KILL is
        # enforced on the paper side (risk.evaluate_entry and the KILL entry block)
        self.shadow = E.Simulator(data=data, baselines=self.base, refs=self.shadow_refs, source=self.recorder,
                                  kill_switch=lambda t: False, run_id=f"{self.run_id}-shadow", mode="synthetic",
                                  slippage_scenario="base", circuit_scenario="exploratory", strategies=[self.sid])

    # ------------------------------------------------------------------ journal and blocks

    def _j(self, event: str, data: dict, at: datetime, key: str | None = None) -> dict | None:
        try:
            rec = self.j.append(event, js(data), at=at, key=key)
        except J.JournalError as e:
            self._storage_fault(f"journal append failed ({event}): {e}", at)
            return None
        self.records.append(rec)
        self.hb["journal"] = at
        return rec

    def _jr(self, recs: list[dict], at: datetime) -> None:
        for r in recs:
            d = {k: v for k, v in r.items() if k != "event"}
            self._j(r["event"], d, at, d.get("key"))

    def _block(self, name: str, reason: str, now: datetime, key: str | None = None) -> None:
        if name in self.blocks:
            return
        self.blocks[name] = {"reason": reason, "since": now, "session_long": name in SESSION_LONG}
        self._j("entry_block_raised", {"rule": name, "reason": reason, "session_long": name in SESSION_LONG}, now, key)

    def _clear(self, name: str, reason: str, now: datetime) -> None:
        b = self.blocks.get(name)
        if b is None:
            return
        if b["session_long"]:
            raise SessionError(f"{name} is session-long and never clears within the session")
        del self.blocks[name]
        self._j("entry_block_cleared", {"rule": name, "reason": reason}, now)

    def entry_blocks(self) -> list[str]:
        return sorted(set(self.blocks) | set(self.prot.entry_block))

    def can_enter(self) -> bool:
        return not self.entry_blocks() and self.emergency is None

    def health(self) -> dict:
        """In-process health only (paper_safety@3): it cannot see a hung or killed process."""
        state = EMERGENCY if self.emergency else DEGRADED if self.entry_blocks() else HEALTHY
        return {"state": state, "entry_blocks": self.entry_blocks(), "emergency": self.emergency}

    # ------------------------------------------------------------------ inputs

    def feed(self, t: FeedTick, now: datetime, *, snapshot: bool = False, healthy: bool = True) -> None:
        if now.tzinfo is None:
            raise SessionError("now must be timezone-aware")
        if self.recovered_at is not None and not snapshot:
            t = self._drop_stale(t, now)
            if t is None:
                self.advance(now, healthy=healthy)
                return
        healthy = healthy and self.conn_up
        self._candles(self.builder.on_tick(t, snapshot=snapshot, healthy=healthy), now)
        self._controls(now)
        if self.emergency is None:
            self._guard("F2", "exit processing", self._expire, now)
        if snapshot or t.key not in self.symbols:
            self._cycle(now)
            return
        self.market.update(t)
        if self.emergency is None and healthy:
            if t.depth and self._quote_in_order(t, now):
                self._quote(t, now)
            if t.ltp is not None and t.ltt is not None and (self.trades_after is None or t.ltt >= self.trades_after):
                self._guard("F2", "exit trigger", self._trade, t, now, healthy)
        self._cycle(now)

    def _stale(self, key: str, data: dict, now: datetime) -> None:
        self._j("stale_feed_ignored", data, now, key)

    def _drop_stale(self, t: FeedTick, now: datetime) -> FeedTick | None:
        """Restart: a record, or the part of one, stamped before recovery never updates candles, triggers, fills
        or valuation. Received before recovery: all of it; trade (ltt) and depth (exchange time) before it; a
        provider minute that starts before it (so the minute covering recovery too). None when nothing is left."""
        cut, te, drop = self.recovered_at, MS.exch_time(t), []
        if t.t_recv < cut:
            drop = ["trade", "depth", "i1"]
        else:
            if t.ltt is not None and t.ltt < cut:
                drop.append("trade")
            if t.depth and (te is None or te < cut):
                drop.append("depth")
            if t.i1 is not None and t.i1.start < cut:              # includes the minute covering recovery
                drop.append("i1")
        if not drop:
            return t
        self._stale(t.key, {"key": t.key, "parts": drop, "t_recv": t.t_recv, "ltt": t.ltt,
                            "t_exch": te, "i1_minute": t.i1.start if t.i1 else None,
                            "recovered_at": cut, "rule": "restart: stamped before recovery"}, now)
        t = dataclasses.replace(t, **({"ltp": None, "ltt": None, "ltq": None, "vtt": None} if "trade" in drop
                                       else {}), **({"depth": ()} if "depth" in drop else {}),
                                **({"i1": None} if "i1" in drop else {}))
        return None if t.ltp is None and not t.depth and t.i1 is None else t

    def _quote_in_order(self, t: FeedTick, now: datetime) -> bool:
        """A quote older than the latest one used for its instrument is ignored (out of order); equal times are
        allowed (the displayed-depth ledger already prevents double use of the same level)."""
        te, last = MS.exch_time(t), self.quote_floor.get(t.key)
        if te is not None and last is not None and te < last:
            self._stale(t.key, {"key": t.key, "parts": ["depth"], "t_recv": t.t_recv, "t_exch": te,
                                "latest_t_exch": last, "rule": "quote out of order"}, now)
            return False
        if te is not None:
            self.quote_floor[t.key] = te
        return True

    def advance(self, now: datetime, *, healthy: bool = True) -> None:
        healthy = healthy and self.conn_up
        self._candles(self.builder.advance(now, healthy=healthy), now)
        self._controls(now)
        if self.emergency is None:
            self._guard("F2", "exit processing", self._expire, now)
        self._cycle(now)

    def connection(self, up: bool, now: datetime) -> None:
        """S2 connection state from the feed module (DOWN / UP). D11 outage rule."""
        if not up and self.conn_up:
            self.conn_up, self.down_since = False, now
            self.outages.append({"start": now, "end": None})
            self._j("feed_down", {"reason": "connection DOWN (S2)"}, now)
            self._block("FEED_DOWN", "connection DOWN (S2): no new entries; exits wait for live data", now)
            for key in sorted(self.book["positions"]):
                self.flag.setdefault(key, {"kind": "OUTAGE", "outage_start": now})
                self._j("exit_data_gap", {"key": key, "cause": "connection_down", "since": now,
                                          "note": "no live prices: triggers and exits resume at the first live data; "
                                                  "nothing is filled from outage prices"}, now, key)
        elif up and not self.conn_up:
            self.conn_up, self.up_since, self.trades_after = True, now, now
            o = self.outages[-1]
            o["end"] = now
            mins = [m for m in self.builder.grid if o["start"] - ONE < m < now]
            self._j("outage_ended", {"start": o["start"], "end": now,
                                     "duration_seconds": (now - o["start"]).total_seconds(),
                                     "grid_minutes_in_outage": len(mins),
                                     "open_positions_affected": sorted(self.book["positions"]),
                                     "rule": "D11: minutes missed are unavailable; decision times inside are "
                                             "missed_outage; exits at the first qualifying quote; outage prices "
                                             "never used; trades stamped before reconnection ignored"}, now)
            self._clear("FEED_DOWN", "connection UP", now)
            self._block("S7", "reconnect: entries blocked until the connection has been healthy for the S2 recovery "
                              "period and a decision window was received live", now)

    def end(self, now: datetime) -> dict:
        self.advance(now)
        for o in list(self.entries.values()):
            self._jr(o.session_end(now), now)
        if self.emergency is None:
            self._jr(self.prot.session_end(now), now)
        for key, p in sorted(self.book["positions"].items()):
            self._j("unresolved", {"key": key, "qty": p["qty"], "avg_entry": p["entry_price"], "stop": p["stop"],
                                   "target": p["target"], "last_mark": self.book["marks"].get(key),
                                   "protection": "UNPROTECTED" if self.emergency else "managed until session end",
                                   "reason": "open at session end: UNRESOLVED (never squared off at a fabricated "
                                             "price)"}, now, key)
        valuation = {k: (self.val.get(k) or {}).get("rec", {}).get("status") if (self.val.get(k) or {}).get("rec")
                     else None for k in sorted(self.book["positions"])}
        carry = {"day": self.day.isoformat(), "s11_active": "S11" in self.prot.entry_block,
                 "unresolved": {k: p["qty"] for k, p in self.book["positions"].items()},
                 "valuation_at_end": valuation, "carry_blocked": sorted(self.carry_blocked),
                 "emergency": self.emergency is not None, "checkpoint": str(self.ck_path),
                 "journal": str(self.journal_path)}
        self.ended = True
        self._j("session_ended", {"carry": carry, "summary": self.summary()}, now)
        self._checkpoint(now)
        return carry

    # ------------------------------------------------------------------ guarded execution and faults

    def _guard(self, cls: str, what: str, fn, *args):
        try:
            return fn(*args)
        except SessionError:
            raise
        except Exception as e:                           # noqa: BLE001 - a failing protective step is a CSF
            now = next(a for a in reversed(args) if isinstance(a, datetime))
            self.fault(cls, f"{what} raised {type(e).__name__}: {e}", now)
            return None

    def _storage_fault(self, condition: str, now: datetime) -> None:
        if getattr(self, "_in_storage_fault", False):
            return
        self._in_storage_fault = True
        try:
            self.fault("F5", condition, now)
        finally:
            self._in_storage_fault = False

    def fault(self, cls: str, condition: str, now: datetime) -> dict:
        """Raise a critical system fault: every class is an emergency (paper_safety@3)."""
        c = self.safety["faults"]["classes"].get(cls)
        if c is None:
            raise SessionError(f"unknown fault class {cls!r}")
        positions = {k: {"qty": p["qty"], "avg_entry": p["entry_price"], "stop": p["stop"], "target": p["target"],
                         "valuation": (self.val.get(k) or {}).get("rec")} for k, p in self.book["positions"].items()}
        rec = {"class": cls, "name": c["name"], "condition": condition, "group": "emergency",
               "detected_at": now, "last_protective_steps": dict(self.hb),
               "positions_from_last_verified_checkpoint": self.last_ck_positions,
               "positions_now": positions, "positions_status": "UNPROTECTED",
               "automated_actions": ["none: no automated trading action in the emergency state; no flatten"]}
        res = self.recorder_f.record(js(rec), now)
        self._j("fault", rec, now)
        self._j("fault_record_written" if res["recorded"] else "fault_record_failed",
                {"class": cls, "path": res["path"], "sha256": res["sha256"], "problem": res["problem"],
                 "alert": res["alert"]["message"]}, now)
        self._enter_emergency(cls, condition, now)
        return {"group": "emergency", "record": res}

    def _enter_emergency(self, cls: str, condition: str, now: datetime) -> None:
        if self.emergency is not None:
            return
        self.emergency = {"class": cls, "condition": condition, "since": now}
        self.blocks["EMERGENCY"] = {"reason": f"{cls}: {condition}", "since": now, "session_long": True}
        self.unknown_exits = sorted(o.id for o in self.prot.exits.values() if o.open)
        self._j("emergency_state", {"class": cls, "condition": condition,
                                    "positions": {k: "UNPROTECTED" for k in sorted(self.book["positions"])},
                                    "in_flight_exits": {i: "UNKNOWN" for i in self.unknown_exits},
                                    "rules": "no automated trading action, no flatten, no invented fills; entries "
                                             "blocked for the rest of the session (D16, D17)"}, now)
        for oid in self.unknown_exits:
            self._j("exit_status_unknown", {"order_id": oid, "status": "UNKNOWN",
                                            "reason": "in flight at the emergency: never assumed filled or unfilled"},
                    now, self.orders[oid].key if oid in self.orders else None)
        for o in self.entries.values():
            if o.open:
                o.state = "cancelled"
                self._j("order_cancelled", {"order_id": o.id, "intent_id": o.intent_id, "kind": "entry",
                                            "unfilled_qty": o.remaining, "reason": "emergency state"}, now, o.key)

    def recover_protection(self, now: datetime, *, operator_initiated: bool) -> dict:
        """D17 `paper recover` (a user action): clean integrity checks restore protective management only. Entries
        stay blocked for the rest of the session."""
        if not operator_initiated:
            raise SessionError("recovery is a user action (D17)")
        if self.emergency is None:
            return {"recovered": False, "reasons": ["not in the emergency state"]}
        why = self._integrity_problems()
        if why:
            self._j("recovery", {"recovered": False, "reasons": why, "emergency": self.emergency}, now)
            return {"recovered": False, "reasons": why}
        was = self.emergency
        self.emergency = None
        for o in self.prot.exits.values():
            if o.open:
                o.attempt_start = now
        for key, c, _t in self.pending_bars:            # stops from bars missed while frozen: active from now
            self._stop_bar(key, c, now)
        self.pending_bars = []
        self._j("recovery", {"recovered": True, "from": was, "restored": self.safety["restart"]["restores"],
                             "entries": "blocked for the rest of the session (D17)",
                             "in_flight_exits_settled": {i: self.orders[i].state for i in self.unknown_exits
                                                         if i in self.orders}}, now)
        self.unknown_exits = []
        return {"recovered": True, "reasons": []}

    def _integrity_problems(self) -> list[str]:
        return self._reconcile_with_journal()[0]

    def _reconcile_with_journal(self) -> tuple[list[str], dict | None]:
        """(problems, journal-only replay or None): the one position / order / charge / P&L / S11 reconciliation
        used by D17 recovery, CARRY_OVER clearing and the after-close report."""
        v = J.verify(self.journal_path)
        if not v["ok"]:
            return [f"journal chain broken: {v['problem']}"], None
        try:
            rp = RP.reconstruct(self.journal_path)
        except (RP.ReplayError, KeyError, ValueError) as e:
            return [f"journal replay failed: {e}"], None
        orders = {i: {"kind": o.kind, "requested": o.requested, "filled": o.filled, "state": o.state,
                      "charges": o.charges_booked, "consecutive_expired": o.consecutive_expired}
                  for i, o in self.orders.items()}
        return CY.compare_state(positions=self.book["positions"], orders=orders,
                                realised_gross=self.book["realised_gross"], costs_paid=self.book["costs_paid"],
                                s11="S11" in self.prot.entry_block, rp=rp), rp

    # ------------------------------------------------------------------ per-minute cycle

    def _cycle(self, now: datetime) -> None:
        self._guard("F2", "carry exit scheduling", self._start_due_carry_exits, now)
        changed = self._guard("F4", "valuation", self._valuate, now)
        m = _minute(now)
        if self.cycle_minute is not None and m <= self.cycle_minute:
            if changed:                                  # a valuation status change re-runs the daily-loss check
                self._guard("F4", "risk monitoring", self._risk_cycle, now)
            return
        self.cycle_minute = m
        if self.emergency is None:
            self.hb["exit_trigger_cycle"] = self.hb["exit_execution_cycle"] = now
        self._guard("F4", "risk monitoring", self._risk_cycle, now)
        self._s7(now)
        self._try_clear_carry(now)
        self._checkpoint(now)

    def _valuate(self, now: datetime) -> bool:
        """VALUED from a fresh valid bid, else UNVALUED (mark removed: daily loss UNKNOWN). Exits are unaffected."""
        if self.emergency is not None:
            return False
        changed = False
        for key in sorted(self.book["positions"]):
            st = self.val.setdefault(key, {})
            r = V.value(key=key, last_bid=st.get("bid"), now=now, s3=self.s3)
            prev = st.get("rec")
            st["rec"] = r
            if r["status"] == V.UNVALUED:
                self.book["marks"].pop(key, None)
            else:
                B.set_marks(self.book, {key: {"price": r["price"], "time": now.isoformat(timespec="seconds"),
                                              "status": r["status"]}})
            self.hb["mark"] = now
            if prev is None or prev["status"] != r["status"]:
                changed = True
                self._j("valuation" if r["status"] == V.VALUED else "unvalued_alert",
                        dict(r, severity="urgent" if r["status"] == V.UNVALUED else None), now, key)
        bad = sorted(k for k in self.book["positions"] if (self.val.get(k) or {}).get("rec") and
                     self.val[k]["rec"]["status"] != V.VALUED)
        if bad:
            self._block("VALUATION", "positions UNVALUED (no fresh valid bid): " + ", ".join(bad), now)
        elif "VALUATION" in self.blocks:
            self._clear("VALUATION", "every open position VALUED", now)
        return changed

    def _risk_cycle(self, now: datetime) -> None:
        if self.emergency is not None:
            return
        pct = self.port["limits"]["max_daily_loss_pct"]
        r = B.check_daily_loss(self.book, pct, now)
        self.hb["risk_check"] = now
        if r["breached"] is None:
            self._block("DAILY_LOSS_UNKNOWN", "daily-loss check UNKNOWN: " + r["detail"], now)
            return
        if "DAILY_LOSS_UNKNOWN" in self.blocks:
            self._clear("DAILY_LOSS_UNKNOWN", "equity known again", now)
        if r["breached"] and "DAILY_LOSS" not in self.blocks:
            self._j("daily_loss_halt", {"loss": r["loss"], "limit": r["limit"], "equity": r["equity"],
                                        "limit_pct": pct, "rule": "loss >= limit: new entries halted for the rest of "
                                        "the session; exits continue"}, now)
            self._block("DAILY_LOSS", f"daily loss {r['loss']:.2f} >= limit {r['limit']:.2f}", now)

    def _s7(self, now: datetime) -> None:
        if "S7" not in self.blocks or not self.conn_up:
            return
        if (now - self.up_since).total_seconds() < self.s2["recovery_healthy_seconds"]:
            return
        first_live = _minute(self.up_since) + (ONE if self.up_since > _minute(self.up_since) else timedelta(0))
        for T_ in self.builder.grid:
            if T_ - 5 * ONE < first_live or not C.is_decision_time(T_):
                continue
            if all(self.builder.status(k, T_ - ONE * i) == CB.FINAL for k in self.symbols for i in range(1, 6)):
                self._clear("S7", f"healthy for {self.s2['recovery_healthy_seconds']} s and the decision window to "
                                  f"{T_:%H:%M} was received live", now)
                return

    def _controls(self, now: datetime) -> None:
        c = self.safety["controls"]
        kill = (self.runtime / c["kill_file"]).exists()
        if kill and not self.kill_on:
            self.kill_on = True
            self._j("kill_seen", {"file": c["kill_file"], "effect": "no new entries; exits continue where "
                                  "trustworthy" + ("; EMERGENCY: no automated actions" if self.emergency else "")}, now)
            self._block("KILL", "runtime KILL present", now)
        elif not kill and self.kill_on:
            self.kill_on = False
            self._j("kill_cleared", {"file": c["kill_file"], "reason": "KILL removed by the user"}, now)
            self._clear("KILL", "KILL removed by the user", now)
        if (self.runtime / c["flatten_file"]).exists() and not self.flatten_done:
            self.flatten_done = True
            self._j("flatten_seen", {"file": c["flatten_file"], "positions": sorted(self.book["positions"])}, now)
            self._block("FLATTEN", "runtime FLATTEN present: in force until the next session", now)
            if self.emergency is not None:
                self._j("flatten_refused", {"reason": "emergency state: flatten would rely on the untrusted exit "
                                            "path (D16); positions stay UNPROTECTED"}, now)
                return
            for o in self.entries.values():
                if o.open:
                    o.state = "cancelled"
                    self._j("order_cancelled", {"order_id": o.id, "intent_id": o.intent_id, "kind": "entry",
                                                "unfilled_qty": o.remaining, "reason": "FLATTEN"}, now, o.key)
            for key in sorted(self.book["positions"]):
                if key in self.carry_blocked:
                    self._j("flatten_skipped", {"key": key, "reason": "carried position awaiting the user's review "
                                                "(paper review): FLATTEN never replaces that review "
                                                "(paper_safety@2 carry_over.flatten_applies_to_blocked_states)"},
                            now, key)
                    continue
                if key not in self.prot.exits:
                    if self._guard("F2", "flatten exit", self._open_exit, key, now, "flatten", now) is not None:
                        self._j("flatten_exit", {"key": key, "qty": self.book["positions"][key]["qty"],
                                                 "execution": self.ex_ref, "route": "paper book only (no broker "
                                                 "route exists)"}, now, key)

    # ------------------------------------------------------------------ candles and decisions

    def _candles(self, recs: list[dict], now: datetime) -> None:
        new = {}
        for r in recs:
            kind, key = r["kind"], r["key"]
            if kind == CB.FINAL:
                c = r["candle"]
                self.final[key].append(c)
                new.setdefault(key, []).append(c)
                self._j("candle_final", {"key": key, "candle": c, "provenance": r["provenance"]}, now, key)
                if self.emergency is None:
                    self._stop_bar(key, c, now)
                else:
                    self.pending_bars.append((key, c, now))
            elif kind == CB.UNAVAILABLE:
                self._j("candle_unavailable", {"key": key, "minute": r["minute"], "detail": r["detail"]}, now, key)
                if key in self.book["positions"]:
                    self._j("exit_data_gap", {"key": key, "cause": "candle_unavailable", "minute": r["minute"],
                                              "note": "no stop update from this minute; triggers still use live "
                                                      "trades"}, now, key)
            elif kind == CB.LATE:
                self._j("candle_late", {"key": key, "minute": r["minute"], "detail": r["detail"]}, now, key)
            elif kind == CB.CONFLICT:
                self._j("candle_conflict", {"key": key, "minute": r["minute"], "detail": r["detail"]}, now, key)
        if new:
            self.shadow.ingest(new, known_at=now)
            self.shadow_ops.append(["ingest", {k: [cand_js(c) for c in v] for k, v in new.items()}, js(now)])
        m = self._ready_minute()
        if m is not None and (self.ready is None or m > self.ready):
            self.ready = m
            self.shadow.run(until=m)
            self.shadow_ops.append(["run", js(m)])
            decisions, self.recorder.new = self.recorder.new, []
            for b, ds in decisions:
                self._decisions(b, ds, now)

    def _stop_bar(self, key: str, c: Candle, now: datetime) -> None:
        for u in self.prot.on_final_bar(key, c, now):
            if u["event"] == "stop_updated" and key in self.book["positions"]:
                self.book["positions"][key]["stop"] = u["stop_to"]      # open risk uses the live stop
            self._jr([u], now)
            if u["event"] == "stop_updated":
                self._checkpoint(now)                    # a protective level change is never only in memory

    def _ready_minute(self) -> datetime | None:
        last = None
        for m in self.builder.grid:
            if all(self.builder.status(k, m) is not None for k in self.symbols):
                last = m
            else:
                break
        return last

    def _in_outage(self, b: datetime) -> bool:
        """The decision window [b-5, b) overlaps an outage."""
        for o in self.outages:
            if o["start"] < b and (o["end"] is None or o["end"] > b - 5 * ONE):
                return True
        return False

    def _decisions(self, b: datetime, ds: list[dict], now: datetime) -> None:
        for d in ds:
            self._j("decision", {"decision_time": b, "key": d.get("key"), "signal": bool(d.get("signal")),
                                 "rejections": d.get("rejections", [])}, now, d.get("key"))
        if self.emergency is None:
            self._guard("F2", "time exits", self._time_exits, b, now)
        for d in sorted((x for x in ds if x.get("signal")), key=lambda x: (x.get("rank") or 0, x["key"])):
            if self._in_outage(b):
                self._j("signal_rejected", {"intent_id": K.intent_id(self.sid, d["key"], b), "decision_time": b,
                                            "reasons": ["missed_outage: the decision window overlapped a "
                                                        "connection outage (D11); no order"]}, now, d["key"])
                continue
            self._entry(b, d, now)

    def _time_exits(self, b: datetime, now: datetime) -> None:
        view = self.recorder.views.get(b)
        for key in sorted(self.book["positions"]):
            if key in self.prot.exits or key not in self.meta or self.meta[key].get("entry_time") is None:
                continue
            m = self.meta[key]
            r = time_exit(self.sid, self.mod, side="long", entry_time=m["entry_time"],
                          bars_5m=view.bars_5m.get(key, []) if view else [], t=b, spec=self.spec, common=self.common)
            if r.get("exit"):
                self._open_exit(key, now, r["reason"], b)

    def _entry(self, b: datetime, d: dict, now: datetime) -> None:
        key = d["key"]
        iid = K.intent_id(self.sid, key, b)
        why = []
        if not self.can_enter():
            why.append("entry block active: " + ", ".join(self.entry_blocks()))
        if self.kill_on:
            why.append("kill switch active")
        if key in self.book["positions"] or (key in self.entries and self.entries[key].open) or key in self.prot.exits:
            why.append("a position or order already exists for this instrument")
        if self.builder.blocked(key):
            why.append(f"instrument blocked: {self.builder.blocked(key)}")
        deadline = b + timedelta(seconds=self.s5["signal_validity_seconds"])
        if now >= deadline:
            why.append("signal validity window (S5) already over when the decision became available")
        prior = self.final[key]
        if not prior:
            why.append("no final 1-minute bar to reference")
        if why:
            self._j("signal_rejected", {"intent_id": iid, "decision_time": b, "reasons": why}, now, key)
            return
        ref = F.adverse(prior[-1].close, "buy", self.bps)
        plan = self.mod.plan_exits(d, ref)
        if not plan["accepted"]:
            self._j("signal_rejected", {"intent_id": iid, "decision_time": b,
                                        "reasons": [f"exit plan at the reference price: {plan['reason']}"]}, now, key)
            return
        el = d.get("eligibility") or {}
        risk_sig = {"signal": True, "side": d["side"], "key": key, "tradability": d.get("tradability"),
                    "eligibility": {"side": el.get("side", d["side"]), "eligible": el.get("eligible"),
                                    "failures": el.get("failures", [])}, "labels": list(d.get("labels", [])),
                    "execution_uncertainties": list(d.get("execution_uncertainties", []))}
        cand = {"intent_id": iid, "strategy": self.sid, "key": key, "symbol": self.symbols[key], "side": d["side"],
                "reference_price": ref, "stop": plan["stop"], "rank": d.get("rank", 1), "entry_at": _minute(now),
                "signal": risk_sig}
        r = K.evaluate_entry(self.book, cand, portfolio=self.port, now=now, kill_switch=self.kill_on,
                             prior_1m=prior, cost_fn=self._cost_fn)
        self._j("risk_check", {"intent_id": iid, "stage": "entry", "accepted": r["accepted"], "qty": r["qty"],
                               "binding": r["binding"], "reasons": r["reasons"], "reference_price": ref,
                               "planned_stop": plan["stop"], "planned_target": plan["target"]}, now, key)
        if not r["accepted"]:
            self._j("signal_rejected", {"intent_id": iid, "decision_time": b, "reasons": r["reasons"]}, now, key)
            return
        self._j("signal", {"intent_id": iid, "decision_time": b, "side": d["side"], "rank": d.get("rank"),
                           "signal_bar_close": d.get("signal_bar_close")}, now, key)
        self._create_entry(iid, key, int(r["qty"]), decision=d, decision_time=b, ref=ref, deadline=deadline, now=now)

    def _create_entry(self, iid: str, key: str, qty: int, *, decision: dict, decision_time: datetime, ref: float,
                      deadline: datetime, now: datetime) -> PO.ParentOrder:
        """The paper entry order for an already accepted risk decision (both decision paths)."""
        self.signals[iid] = {"decision": decision, "decision_time": decision_time, "reference_price": ref}
        o = PO.ParentOrder(order_id=f"entry|{iid}", kind=PO.ENTRY, key=key, qty=qty, t_order=now,
                           execution=self.ex, ex_ref=self.ex_ref, ex_sha=self.ex_sha, s3=self.s3,
                           tick_size=self.ticks.get(key), day=self.day, deadline=deadline, reason="signal")
        o.intent_id = iid
        self.entries[key] = o
        self.orders[o.id] = o
        self._j("order_created", {"order_id": o.id, "intent_id": iid, "kind": "entry", "requested_qty": o.requested,
                                  "t_order": now, "deadline": deadline, "reference_price": ref}, now, key)
        return o

    # ------------------------------------------------------------------ quotes, fills and triggers

    def _cap(self, key: str, now: datetime) -> int | None:
        return PO.participation_cap(self.final[key], _minute(now), self.port)

    def _cost_fn(self, q: int, price: float, side: str) -> float:
        return CO.order_charges("buy" if side == "long" else "sell", q, price, self.day, self.ex, self.ex_ref,
                                self.ex_sha)["total"]

    def _note_bid(self, t: FeedTick, now: datetime) -> None:
        """Remember the last S3-valid bid (valuation only)."""
        key = t.key
        q = MS.qualify(t, t_order=t.t_recv - timedelta(microseconds=1), now=now, s3=self.s3,
                       tick_size=self.ticks.get(key))
        if q["ok"]:
            te = q["t_exch"]
            self.val.setdefault(key, {})["bid"] = (q["bid"], _dt(te) if isinstance(te, str) else te)

    def _quote(self, t: FeedTick, now: datetime) -> None:
        key = t.key
        self._note_bid(t, now)
        o = self.entries.get(key)
        if o is not None and o.open:
            recs = o.on_quote(t, now, cap=self._cap(key, now), ledger=self.ledger, depth=self.depth,
                              risk_check=lambda order: self._continuation_risk(order, now))
            self._order_records(o, recs, now)
        if key in self.prot.exits:
            self._guard("F2", "exit execution", self._exit_quote, t, now)

    def _exit_quote(self, t: FeedTick, now: datetime) -> None:
        o = self.prot.exits[t.key]
        recs = self.prot.on_quote(t, now, cap=self._cap(t.key, now))
        self.hb["exit_execution_cycle"] = now
        self._order_records(o, recs, now)

    def _continuation_risk(self, o: PO.ParentOrder, now: datetime) -> dict:
        if not self.can_enter():
            return {"accepted": False, "qty": 0, "binding": "entry_block",
                    "reasons": ["entry block active: " + ", ".join(self.entry_blocks())]}
        pos = self.book["positions"].get(o.key)
        prior = self.final[o.key]
        ref = F.adverse(prior[-1].close, "buy", self.bps) if prior else None
        d = K.evaluate_continuation(self.book, {"intent_id": o.intent_id, "key": o.key, "side": "long",
                                                "reference_price": ref, "stop": pos["stop"] if pos else None,
                                                "remaining_qty": o.remaining, "entry_at": _minute(now)},
                                    portfolio=self.port, now=now, kill_switch=self.kill_on, prior_1m=prior,
                                    cost_fn=self._cost_fn)
        return {"accepted": d["accepted"], "qty": d["qty"], "binding": d["binding"], "reasons": d["reasons"]}

    def _order_records(self, o: PO.ParentOrder, recs: list[dict], now: datetime) -> None:
        filled = False
        for r in recs:
            data = {k: v for k, v in r.items() if k != "event"}
            data["intent_id"] = getattr(o, "intent_id", None)
            self._j(r["event"], data, now, o.key)            # the fill first; its book effects follow
            if r["event"] in ("fill", "fill_partial"):
                filled = True
                if o.kind == PO.ENTRY:
                    self._entry_fill(o, r, now)
                else:
                    self._exit_fill(o, r, now)
                self._integrity(o.key, now)
        if filled:
            self._guard("F4", "risk monitoring", self._risk_cycle, now)
            self._checkpoint(now)

    def _integrity(self, key: str, now: datetime) -> None:
        bought = sum(o.filled for o in self.orders.values() if o.key == key and o.kind == PO.ENTRY)
        sold = sum(o.filled for o in self.orders.values() if o.key == key and o.kind == PO.EXIT)
        carried = (self.meta.get(key) or {}).get("carried_qty", 0)
        held = self.book["positions"].get(key, {}).get("qty", 0)
        if held < 0 or held != carried + bought - sold:
            self.fault("F3", f"{key}: book quantity {held} != carried {carried} + bought {bought} - sold {sold}", now)

    def _plan(self, decision: dict, price: float) -> dict:
        """Stop and target for a fill at `price`: {"accepted", "stop", "target", "reason"}."""
        return self.mod.plan_exits(decision, price)

    def _entry_fill(self, o: PO.ParentOrder, r: dict, now: datetime) -> None:
        key, q, px = o.key, r["qty"], r["price"]
        raw = sum(x["price"] * x["taken_qty"] for x in r["levels"] if x["taken_qty"]) / q
        fill = {"time": now, "price": px, "raw_price": raw}
        ch = {"total": r["charges_increment"], "parent_order": o.id, "parent_total": r["parent_charges_total"]}
        sig = self.signals[o.intent_id]["decision"]
        if key not in self.book["positions"]:
            plan = self._plan(sig, px)
            if not plan["accepted"]:
                plan = self._plan(sig, self.signals[o.intent_id]["reference_price"])
            B.open_position(self.book, intent_id=o.intent_id, key=key, symbol=self.symbols[key], side="long",
                            strategy=self.sid, qty=q, fill=fill, stop=plan["stop"], target=plan["target"], charges=ch,
                            at=now, tradability=sig.get("tradability") or "ASSUMED", labels=list(sig.get("labels", [])))
            self.meta[key] = {"intent_id": o.intent_id, "entry_time": _minute(now),
                              "decision_time": self.signals[o.intent_id]["decision_time"]}
            ts = PR.TrailingStop(key=key, side="long", entry_price=px, entry_fill_time=now, stop=plan["stop"],
                                 target=plan["target"], decision=sig, spec=self.spec, policy=self.policy,
                                 trail=getattr(self.mod, "HAS_STOP_UPDATE", False))
            self.prot.add_position(ts, q)
            self._j("position_opened", {"intent_id": o.intent_id, "qty": q, "avg_entry": px, "stop": plan["stop"],
                                        "target": plan["target"]}, now, key)
        else:
            pos = self.book["positions"][key]
            avg = (pos["entry_price"] * pos["qty"] + px * q) / (pos["qty"] + q)
            plan = self._plan(sig, avg)
            if plan["accepted"]:
                plan = E.Simulator._never_loosen(pos, plan)
                stop, target = plan["stop"], plan["target"]
            else:
                stop, target = pos["stop"], pos["target"]
            B.add_fill(self.book, key=key, intent_id=o.intent_id, qty=q, fill=fill, charges=ch, at=now, stop=stop,
                       target=target)
            rec = self.prot.positions[key].replan(entry_price=self.book["positions"][key]["entry_price"], stop=stop,
                                                  target=target, at=now)
            self.prot.qty[key] = self.book["positions"][key]["qty"]
            if rec:
                self._jr([rec], now)
        chk = K.post_fill_check(self.book, portfolio=self.port, at=now)
        self._j("risk_check", {"stage": "post_fill", "intent_id": o.intent_id, "order_id": o.id,
                               "equity": chk["equity"], "open_risk": chk["open_risk"],
                               "gross_exposure": chk["gross_exposure"], "breaches": chk["breaches"],
                               "limits": chk.get("limits"), "position": self._pos(key)}, now, key)

    def _exit_fill(self, o: PO.ParentOrder, r: dict, now: datetime) -> None:
        key, q, px = o.key, r["qty"], r["price"]
        raw = sum(x["price"] * x["taken_qty"] for x in r["levels"] if x["taken_qty"]) / q
        trade = B.reduce_position(self.book, key=key, qty=q, fill={"time": now, "price": px, "raw_price": raw},
                                  reason=o.reason, charges={"total": r["charges_increment"], "parent_order": o.id},
                                  at=now)
        data = {"order_id": o.id, "intent_id": trade["intent_id"], "qty": q, "exit_price": px,
                "avg_entry": trade["entry_price"], "gross_pnl": trade["gross_pnl"], "costs": trade["costs"],
                "net_pnl": trade["net_pnl"], "partial": trade["partial"], "remaining_qty": trade["remaining_qty"],
                "reason": o.reason}
        fl = getattr(o, "label", None)
        if fl:
            due = fl.get("level_due")
            data[fl["kind"].lower()] = dict(fl, fill_price=px, additional_loss_vs_level=None if due is None else
                                            max(0.0, (due - px) * q))
        self._j("position_closed", data, now, key)
        if trade["remaining_qty"] == 0:
            self.prot.remove(key)
            self.flag.pop(key, None)
            self._try_clear_carry(now)
        else:
            self.prot.qty[key] = trade["remaining_qty"]
        chk = K.post_fill_check(self.book, portfolio=self.port, at=now)
        self._j("risk_check", {"stage": "post_fill", "intent_id": o.intent_id, "order_id": o.id,
                               "equity": chk["equity"], "open_risk": chk["open_risk"],
                               "gross_exposure": chk["gross_exposure"], "breaches": chk["breaches"],
                               "realised_net": B.realised_net(self.book), "position": self._pos(key)}, now, key)

    def _trade(self, t: FeedTick, now: datetime, healthy: bool) -> None:
        key = t.key
        self.hb["exit_trigger_cycle"] = now
        if key not in self.book["positions"] or key in self.prot.exits:
            return
        recs = self.prot.on_trade(t, healthy=healthy, now=now, tick_size=self.ticks.get(key),
                                  qty=self.book["positions"][key]["qty"])
        if recs:
            trig = recs[0]
            if key in self.flag:
                o = self.prot.exits[key]
                o.label = dict(self.flag[key], level_due=trig.get("level"), trigger=trig["trigger"])
                o.reason = self.flag[key]["kind"] + "_EXIT"
            elif key in self.carry_pending:                  # protective stop while the carry exit waits (B6)
                self.prot.exits[key].label = dict(self.carry_pending[key], level_due=trig.get("level"),
                                                  trigger=trig["trigger"])
            self._after_exit_created(key, recs, now)

    def _open_exit(self, key: str, now: datetime, reason: str, due_at: datetime, *,
                   t_order: datetime | None = None) -> PO.ParentOrder:
        ts = self.prot.positions[key]
        ts.frozen = {"event": "exit_due", "key": key, "reason": reason, "due_at": due_at}
        lab = self.flag.get(key)
        if (lab and lab["kind"] == "OUTAGE") or not self.conn_up:
            lab = dict(lab or {"kind": "OUTAGE"}, level_due=None, due=reason)
            reason = f"OUTAGE_EXIT ({reason})"
        o = PO.ParentOrder(order_id=f"exit-{key}-{now:%H%M%S%f}", kind=PO.EXIT, key=key,
                           qty=self.book["positions"][key]["qty"], t_order=t_order or now, execution=self.ex,
                           ex_ref=self.ex_ref, ex_sha=self.ex_sha, s3=self.s3, tick_size=self.ticks.get(key),
                           day=self.day, alert_after=self.prot.alert_after, reason=reason)
        if lab:
            o.label = lab
        self.prot.exits[key] = o
        self._after_exit_created(key, [dict(ts.frozen), o._rec("order_created", now, reason=reason)], now)
        return o

    def _after_exit_created(self, key: str, recs: list[dict], now: datetime) -> None:
        o = self.prot.exits[key]
        self.orders[o.id] = o
        o.intent_id = self.meta[key]["intent_id"]
        self._jr(recs, now)
        if key in self.carry_pending:                        # any exit started first supersedes the scheduled one
            if getattr(o, "label", None) is None:
                o.label = dict(self.carry_pending[key], trigger=o.reason)
            self._supersede_carry(key, now)
        e = self.entries.get(key)
        if e is not None and e.open:
            e.state = "cancelled"
            self._j("order_cancelled", {"order_id": e.id, "intent_id": e.intent_id, "kind": "entry",
                                        "unfilled_qty": e.remaining, "reason": "exit started before the entry order "
                                        "completed"}, now, key)

    def _expire(self, now: datetime) -> None:
        for o in list(self.entries.values()):
            if o.open:
                for r in o.advance(now):
                    self._j(r["event"], dict({k: v for k, v in r.items() if k != "event"}, intent_id=o.intent_id),
                            now, o.key)
        for key in sorted(self.prot.exits):
            o = self.prot.exits[key]
            recs = self.prot._after(o.advance(now), now)
            self._order_records(o, recs, now)
        self.hb["exit_execution_cycle"] = now

    # ------------------------------------------------------------------ carry-over (user decision 2026-12-21)

    def _start_carry(self, carry: dict, now: datetime) -> None:
        states = carry.get("states") or {}
        st_js = {k: {f: v.get(f) for f in ("state", "reasons", "qty", "avg_entry", "stop", "target", "entry_costs_open",
                                            "replaces_order_id", "from_day", "user_accepted", "accepted_from")}
                 for k, v in states.items()}
        if not carry.get("ok"):
            if carry.get("body") and self.book["positions"]:
                B.start_day_with_carry(self.book, self.day, now)
            elif not self.book["positions"]:
                B.start_day(self.book, self.day, now)
            self._j("carry_loaded", {"ok": False, "problems": carry.get("problems"), "states": st_js,
                                     "positions_from_journal": sorted((carry.get("replay") or {}).get("positions", {})),
                                     "protection": "UNPROTECTED: no automatic exit, flatten or discard"}, now)
            self.carry_blocked = set(states) | set(self.book["positions"])
            self._block("CARRY_UNVERIFIED", "previous session's state could not be verified", now)
            self.fault("F3", "carry-over verification failed: " + "; ".join(carry.get("problems", [])), now)
            return
        body = carry["body"]
        keys = B.start_day_with_carry(self.book, self.day, now)
        missing = sorted(set(keys) ^ set(states))
        if missing:
            raise SessionError(f"carry classification does not cover the book's positions: {missing}")
        self._j("carry_loaded", {"ok": True, "from_day": body["day"], "checkpoint_sha": carry.get("sha256"),
                                 "positions": {k: self._pos(k) for k in keys}, "s11_active": body.get("s11"),
                                 "states": st_js, "book_realised_gross": self.book["realised_gross"],
                                 "book_costs_paid": self.book["costs_paid"],
                                 "policy": self.safety["carry_over"]["policy"]}, now)
        blocked = sorted(k for k in keys if states[k]["state"] != CY.RECONCILED)
        managed = sorted(k for k in keys if states[k]["state"] == CY.RECONCILED)
        if blocked:
            self.carry_blocked = set(blocked)
            self._block("CARRY_BLOCKED", "carried positions awaiting the user's review: " + ", ".join(
                f"{k} {states[k]['state']}" for k in blocked), now)
            for k in blocked:
                self._j("carry_position_blocked", {"key": k, "state": states[k]["state"],
                                                   "reasons": states[k]["reasons"], "position": self._pos(k),
                                                   "replaces_order_id": states[k].get("replaces_order_id"),
                                                   "protection": "UNPROTECTED: no automatic exit, flatten or "
                                                                 "discard until accepted in a verified review "
                                                                 "report"}, now, k)
        if not managed:
            return
        self._block("CARRY_OVER", "carried positions from " + body["day"] + ": entries blocked until they are flat "
                                  "and reconcile with the journal", now)
        t0 = max(now, self.builder.grid[0])
        for key in managed:
            p = self.book["positions"][key]
            prev = body["meta"].get(key, {})
            self.meta[key] = {"intent_id": p["intent_id"], "entry_time": None,
                              "decision_time": _dt(prev.get("decision_time")), "carried_qty": p["qty"],
                              "carried_from": body["day"]}
            ts = PR.TrailingStop(key=key, side="long", entry_price=p["entry_price"], entry_fill_time=t0,
                                 stop=p["stop"], target=p["target"], decision={}, spec=self.spec, policy=self.policy,
                                 trail=False)                # active from t0: earlier (pre-open) prints are ignored
            self.prot.add_position(ts, p["qty"])
            self.carry_pending[key] = {
                "kind": "CARRY_OVER", "from_day": body["day"], "level_due": p["stop"],
                "last_mark": (body["book"].get("marks") or {}).get(key),
                "replaces_order_id": states[key].get("replaces_order_id"),
                "user_accepted": states[key].get("user_accepted", False),
                "accepted_from": states[key].get("accepted_from")}
            self._j("carry_exit_waiting", {"key": key, "stop": p["stop"], "stop_active_from": t0,
                                           "deadline": self._carry_deadline(),
                                           "rule": "scheduled CARRY_OVER_EXIT at the first minute with participation "
                                                   "evidence or at the deadline; the protective stop stays active "
                                                   "and takes priority"}, now, key)

    def _carry_deadline(self) -> datetime:
        hh, mm = self.safety["carry_over"]["exit_start"]["deadline_ist"].split(":")
        return datetime.combine(self.day, time(int(hh), int(mm)), IST)

    def _start_due_carry_exits(self, now: datetime) -> None:
        """B6: start each waiting scheduled carry exit at the first minute with participation evidence, or at the
        deadline. Only creates the order (t_order = now, never backdated); fills stay subject to every safeguard."""
        if not self.carry_pending or self.emergency is not None or now < self.builder.grid[0]:
            return
        for key in sorted(self.carry_pending):
            if key not in self.book["positions"] or key in self.prot.exits:
                self._supersede_carry(key, now)
                continue
            cap = self._cap(key, now)
            trigger = "participation_evidence" if cap is not None else (
                "deadline" if now >= self._carry_deadline() else None)
            if trigger is None:
                continue
            lab = dict(self.carry_pending.pop(key), trigger=trigger)
            self.flag.setdefault(key, lab)
            o = self._open_exit(key, now, "CARRY_OVER_EXIT", now)
            if self.flag[key] is lab:
                o.label = dict(lab)
            self._j("carry_exit_started", {"key": key, "order_id": o.id, "trigger": trigger, "participation_cap": cap,
                                           "t_order": o.t_order}, now, key)
            self._checkpoint(now)

    def _supersede_carry(self, key: str, now: datetime) -> None:
        ctx = self.carry_pending.pop(key, None)
        if ctx is None:
            return
        o = self.prot.exits.get(key)
        self._j("carry_exit_superseded", {"key": key, "by_order": o.id if o else None,
                                          "by_reason": o.reason if o else "position no longer open",
                                          "rule": "one exit per position: the scheduled carry exit is not created"},
                now, key)

    def _try_clear_carry(self, now: datetime) -> None:
        """CARRY_OVER clears when every managed carried position is flat and the state reconciles with the journal
        (paper_safety@3). A reconciliation failure is F3."""
        if "CARRY_OVER" not in self.blocks or self.emergency is not None:
            return
        if any((self.meta.get(k) or {}).get("carried_qty") for k in self.book["positions"]
               if k not in self.carry_blocked):
            return
        probs = self._integrity_problems()
        if probs:
            self.fault("F3", "carry-over reconciliation failed: " + "; ".join(probs), now)
            return
        self._clear("CARRY_OVER", "carried positions flat and reconciled with the journal", now)

    # ------------------------------------------------------------------ checkpoints and restart

    def _state(self) -> dict:
        return js({"run_id": self.run_id, "day": self.day, "ended": self.ended, "journal_seq": self.j.seq,
                   "journal_sha": self.j.prev, "book": self.book,
                   "orders": {i: _order_js(o) for i, o in self.orders.items()},
                   "entries": {k: o.id for k, o in self.entries.items()},
                   "exits": {k: o.id for k, o in self.prot.exits.items()},
                   "closed_exits": [o.id for o in self.prot.closed_exits],
                   "stops": {k: _ts_js(ts) for k, ts in self.prot.positions.items()},
                   "prot_qty": self.prot.qty, "s11": "S11" in self.prot.entry_block,
                   "participation": [[k, m, q] for (k, m), q in self.ledger.used.items()],
                   "depth": [list(k) + [q] for k, q in self.depth.used.items()],
                   "meta": self.meta, "blocks": self.blocks, "emergency": self.emergency,
                   **self._decision_state(), "outages": self.outages,
                   "conn_up": self.conn_up, "flag": self.flag, "kill_on": self.kill_on,
                   "flatten_done": self.flatten_done, "cycle_minute": self.cycle_minute,
                   "labels": {o.id: getattr(o, "label", None) for o in self.orders.values()},
                   "carry_blocked": sorted(self.carry_blocked), "carry_pending": self.carry_pending})

    def _decision_state(self) -> dict:
        return {"signals": {i: {"decision": s["decision"], "decision_time": s["decision_time"],
                                "reference_price": s["reference_price"]} for i, s in self.signals.items()},
                "final": {k: [cand_js(c) for c in v] for k, v in self.final.items()},
                "decided": {k: [[m, st[0]] for m, st in sorted(self.builder.k[k].decided.items())]
                            for k in self.symbols},
                "shadow_ops": self.shadow_ops, "ready": self.ready}

    def _checkpoint(self, now: datetime) -> bool:
        body = self._state()
        try:
            self.ck_sha = CK.write(self.ck_path, body)
        except CK.CheckpointError as e:
            self._j("checkpoint_failed", {"path": str(self.ck_path), "problem": str(e)}, now)
            self._block("S6", f"checkpoint write failed: {e}", now)
            self._storage_fault(f"checkpoint not durably written: {e}", now)
            return False
        self.hb["checkpoint"] = now
        self.last_ck_positions = body["book"]["positions"]
        if "S6" in self.blocks:
            self._clear("S6", "a minute was processed and its checkpoint committed", now)
        return True

    def _restart(self, resume: dict, now: datetime, initial_capital) -> None:
        """D17 strict restart: restore from the checkpoint, rebuild the shadow, validate against the journal.
        Entries are blocked for the rest of the session. Any problem -> emergency (F3), positions UNPROTECTED."""
        if resume.get("operator_initiated") is not True:
            raise SessionError("restart recovery is a user action (D17)")
        probs, body = [], None
        try:
            body = CK.read(Path(resume["checkpoint"]))["body"]
        except CK.CheckpointError as e:
            probs.append(str(e))
        if body is not None:
            if body.get("run_id") != self.run_id or body.get("day") != self.day.isoformat():
                probs.append("checkpoint belongs to another run or day")
            else:
                try:
                    self._restore(body)
                except (KeyError, TypeError, ValueError, AttributeError, PO.PaperOrderError,
                        PR.ProtectionError) as e:
                    probs.append(f"checkpoint incomplete: {type(e).__name__}: {e}")
        self.blocks["RESTART_D17"] = {"reason": "restart: entries blocked for the rest of the session (D17)",
                                      "since": now, "session_long": True}
        self.recovered_at = self.trades_after = now
        gap = self.builder.discard_before(now, "restart: minute before or covering recovery (never used live, "
                                               "never reconstructed)")
        if probs:
            rp = None
            try:
                rp = RP.reconstruct(self.journal_path)
            except (RP.ReplayError, KeyError, ValueError):
                pass
            if not hasattr(self, "book") or body is None:
                self.book = B.new_book(book_id=self.run_id, mode=self.book_mode, strategies=[self.sid],
                                       initial_capital=initial_capital or self.port["initial_capital"], metadata={},
                                       created_at=now)
            self._j("restart_recovery", {"recovered": False, "problems": probs, "policy": "D17_strict",
                                         "feed_cutoff": now, "positions_from_journal": (rp or {}).get("positions"),
                                         "note": "state NOT restored; nothing discarded: the journal keeps every "
                                                 "position, and they are UNPROTECTED"}, now)
            self._candles(gap, now)
            self.fault("F3", "restart recovery refused: " + "; ".join(probs), now)
            return
        jv = J.verify(self.journal_path)
        if not jv["ok"]:
            probs.append(f"journal chain broken: {jv['problem']}")
        elif jv["last_seq"] < body["journal_seq"]:
            probs.append(f"journal ends at seq {jv['last_seq']} before the checkpoint's {body['journal_seq']}")
        elif body["journal_seq"]:
            at = J.read(self.journal_path, since=body["journal_seq"] - 1, limit=1)["records"]
            if not at or at[0]["sha"] != body["journal_sha"]:
                probs.append("the checkpoint's journal position does not match the journal")
        rolled = self._roll_forward() if not probs else []
        probs += self._integrity_problems()
        self._j("restart_recovery", {"checkpoint_seq": body["journal_seq"], "journal_last_seq": jv["last_seq"],
                                     "problems": probs, "policy": "D17_strict", "rolled_forward": rolled,
                                     "feed_cutoff": now,
                                     "positions": {k: self._pos(k) for k in sorted(self.book["positions"])},
                                     "orders": {i: order_state(o) for i, o in sorted(self.orders.items())}}, now)
        self._candles(gap, now)
        res = self.recorder_f.record(js({"class": "F1", "condition": "engine restarted (the previous process was "
                                         "gone)", "detected_at": now, "problems": probs,
                                         "positions_status": "UNPROTECTED until recovery completes"}), now)
        self._j("fault", {"class": "F1", "condition": "engine restarted (the previous process was gone)",
                          "group": "emergency", "record_written": res["recorded"], "problem": res["problem"],
                          "path": res["path"], "sha256": res["sha256"]}, now)
        if probs:
            self.fault("F3", "restart: state inconsistent with the journal: " + "; ".join(probs), now)
            return
        for o in self.entries.values():
            if o.open:
                o.state = "cancelled"
                self._j("order_cancelled", {"order_id": o.id, "intent_id": o.intent_id, "kind": "entry",
                                            "unfilled_qty": o.remaining, "reason": "restart: entries blocked (D17)"},
                        now, o.key)
        for key, o in sorted(self.prot.exits.items()):
            if o.open:
                o.attempt_start = now
                self._j("exit_attempt", {"order_id": o.id, "key": key, "attempt": o.attempt_no,
                                         "reason": "restart: attempt window restarted at recovery (no attempts are "
                                                   "counted for the time the engine was down)",
                                         "consecutive_expired": o.consecutive_expired}, now, key)
        self._j("recovery", {"recovered": True, "restored": self.safety["restart"]["restores"],
                             "entries": "blocked for the rest of the session (D17)"}, now)
        self._checkpoint(now)

    def _roll_forward(self) -> list[str]:
        """Journal records after the checkpoint that only make the state STRICTER are applied: exit-attempt
        expiry counts, S11, and orders cancelled / unresolved without new fills. Anything else (fills, new orders,
        position changes) is left for the integrity check, which then fails closed."""
        try:
            rp = RP.reconstruct(self.journal_path)
        except (RP.ReplayError, KeyError, ValueError):
            return []
        out = []
        for oid, o in sorted(self.orders.items()):
            r = rp["orders"].get(oid)
            if r is None or r["filled"] != o.filled:
                continue
            if o.kind == PO.EXIT and r["consecutive_expired"] > o.consecutive_expired:
                out.append(f"{oid}: consecutive expired attempts {o.consecutive_expired} -> {r['consecutive_expired']}")
                o.consecutive_expired = r["consecutive_expired"]
                o.alerted = o.alerted or o.consecutive_expired >= o.alert_after
            if r["state"] in ("cancelled", "unresolved") and o.open:
                out.append(f"{oid}: state {o.state} -> {r['state']}")
                o.state = r["state"]
        if rp["s11"] and "S11" not in self.prot.entry_block:
            self.prot.entry_block.append("S11")
            out.append("S11 raised after the checkpoint")
        return out

    def _restore(self, b: dict) -> None:
        if b["emergency"]:
            raise ValueError("the checkpoint was taken in the emergency state: recovery must go through "
                             "recover_protection, not a restart")
        self.book = b["book"]
        self._restore_decisions(b)
        self.meta = {k: {**v, "entry_time": _dt(v.get("entry_time")), "decision_time": _dt(v.get("decision_time"))}
                     for k, v in b["meta"].items()}
        for oid, d in b["orders"].items():
            o = _order_from(d, self)
            if b["labels"].get(oid):
                o.label = b["labels"][oid]
            self.orders[oid] = o
        self.entries = {k: self.orders[i] for k, i in b["entries"].items()}
        self.prot.exits = {k: self.orders[i] for k, i in b["exits"].items()}
        self.prot.closed_exits = [self.orders[i] for i in b["closed_exits"]]
        for k, d in b["stops"].items():
            iid = self.meta[k]["intent_id"]
            self.prot.positions[k] = _ts_from(d, self.signals[iid]["decision"] if iid in self.signals else {}, self)
        self.prot.qty = dict(b["prot_qty"])
        if b["s11"]:
            self.prot.entry_block.append("S11")
        for k, m, q in b["participation"]:
            self.ledger.used[(k, _dt(m))] = q
        for row in b["depth"]:
            self.depth.used[tuple(row[:4])] = row[4]
        self.blocks = {n: {**v, "since": _dt(v["since"])} for n, v in b["blocks"].items()}
        self.outages = [{"start": _dt(o["start"]), "end": _dt(o["end"])} for o in b["outages"]]
        self.flag = b["flag"]
        self.kill_on, self.flatten_done = b["kill_on"], b["flatten_done"]
        self.cycle_minute = _dt(b["cycle_minute"])
        self.carry_blocked = set(b["carry_blocked"])
        self.carry_pending = b["carry_pending"]
        both = sorted(set(self.carry_pending) & set(self.prot.exits))
        if both:
            raise ValueError(f"carry exit both waiting and started for {both}")
        self.last_ck_positions = b["book"]["positions"]

    def _restore_decisions(self, b: dict) -> None:
        for k, rows in b["decided"].items():
            st = self.builder.k[k]
            finals = {c["start"]: cand_from(c) for c in b["final"][k]}
            for m, kind in rows:
                st.decided[_dt(m)] = (kind, finals.get(m))
        self.final = {k: [cand_from(c) for c in v] for k, v in b["final"].items()}
        for op in b["shadow_ops"]:                      # deterministic rebuild of the decision source
            if op[0] == "ingest":
                self.shadow.ingest({k: [cand_from(c) for c in v] for k, v in op[1].items()}, known_at=_dt(op[2]))
            else:
                self.shadow.run(until=_dt(op[1]))
        self.shadow_ops = b["shadow_ops"]
        self.ready = _dt(b["ready"])
        rebuilt = {}
        for t, ds in self.recorder.new:
            for d in ds:
                if d.get("signal"):
                    rebuilt[K.intent_id(self.sid, d["key"], t)] = d
        self.recorder.new = []
        for iid, s in b["signals"].items():
            if iid not in rebuilt or js(rebuilt[iid]) != s["decision"]:
                raise ValueError(f"signal {iid} not reproduced by the shadow rebuild")
            self.signals[iid] = {"decision": rebuilt[iid], "decision_time": _dt(s["decision_time"]),
                                 "reference_price": s["reference_price"]}

    # ------------------------------------------------------------------ views

    def _pos(self, key: str) -> dict:
        p = self.book["positions"].get(key)
        if p is None:
            return {"key": key, "qty": 0}
        mark = self.book["marks"].get(key)
        return {"key": key, "qty": p["qty"], "avg_entry": p["entry_price"], "stop": p["stop"], "target": p["target"],
                "entry_costs_open": p.get("entry_costs_open"), "mark": mark,
                "unrealised": None if mark is None else (mark["price"] - p["entry_price"]) * p["qty"]}

    def summary(self) -> dict:
        un = B.unrealised(self.book)
        return {"realised_gross": self.book["realised_gross"], "costs_paid": self.book["costs_paid"],
                "realised_net": B.realised_net(self.book), "unrealised": un, "equity": B.equity(self.book),
                "open_risk": B.open_risk(self.book), "positions": {k: self._pos(k) for k in sorted(self.book["positions"])},
                "entry_block": self.entry_blocks(), "emergency": self.emergency, "health": self.health()["state"],
                "orders": {oid: order_state(o) for oid, o in sorted(self.orders.items())}}


def order_state(o: PO.ParentOrder) -> dict:
    return {"kind": o.kind, "key": o.key, "requested": o.requested, "filled": o.filled, "remaining": o.remaining,
            "state": o.state, "fills": len(o.fills), "charges": o.charges_booked,
            "consecutive_expired": o.consecutive_expired}


def _order_js(o: PO.ParentOrder) -> dict:
    return {"id": o.id, "kind": o.kind, "key": o.key, "requested": o.requested, "t_order": o.t_order,
            "attempt_start": o.attempt_start, "attempt_no": o.attempt_no, "deadline": o.deadline,
            "alert_after": o.alert_after, "reason": o.reason, "filled": o.filled, "turnover": o.turnover,
            "fills": o.fills, "consumed": [list(c) for c in sorted(o.consumed)],
            "consecutive_expired": o.consecutive_expired, "alerted": o.alerted, "state": o.state,
            "charges_booked": o.charges_booked, "intent_id": getattr(o, "intent_id", None), "tick_size": o.tick_size}


def _order_from(d: dict, s: PaperSession) -> PO.ParentOrder:
    o = PO.ParentOrder(order_id=d["id"], kind=d["kind"], key=d["key"], qty=d["requested"], t_order=_dt(d["t_order"]),
                       execution=s.ex, ex_ref=s.ex_ref, ex_sha=s.ex_sha, s3=s.s3, tick_size=d["tick_size"], day=s.day,
                       deadline=_dt(d["deadline"]), alert_after=d["alert_after"], reason=d["reason"])
    o.attempt_start, o.attempt_no = _dt(d["attempt_start"]), d["attempt_no"]
    o.filled, o.turnover, o.fills = d["filled"], d["turnover"], d["fills"]
    o.consumed = {tuple(c) for c in d["consumed"]}
    o.consecutive_expired, o.alerted, o.state = d["consecutive_expired"], d["alerted"], d["state"]
    o.charges_booked, o.intent_id = d["charges_booked"], d["intent_id"]
    return o


def _ts_js(ts: PR.TrailingStop) -> dict:
    return {"key": ts.key, "entry_price": ts.entry_price, "t_fill": ts.t_fill, "target": ts.target,
            "trail": ts.trail, "stops": ts.stops, "held": [cand_js(c) for c in ts.held], "frozen": ts.frozen}


def _ts_from(d: dict, decision: dict, s: PaperSession) -> PR.TrailingStop:
    st = [{"t_active": _dt(x["t_active"]), "stop": x["stop"], "source_minute": _dt(x["source_minute"])}
          for x in d["stops"]]
    ts = PR.TrailingStop(key=d["key"], side="long", entry_price=d["entry_price"], entry_fill_time=_dt(d["t_fill"]),
                         stop=st[0]["stop"], target=d["target"], decision=decision, spec=s.spec, policy=s.policy,
                         trail=d["trail"])
    ts.stops, ts.held, ts.frozen = st, [cand_from(c) for c in d["held"]], d["frozen"]
    return ts
