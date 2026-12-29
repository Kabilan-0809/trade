"""The AI desk session (D19): Claude's decisions executed on the paper safety core (live/session.PaperSession).

Claude chooses the stock, setup, entry, stop, target and exit. This class never proposes, ranks or replaces a trade.
It refuses requests that break an objective rule, sizes accepted ones, waits for the trigger Claude chose, simulates
fills from live quotes, and protects open positions whether or not Claude is running.

Differences from the strategy-rule path of the base class:
- decisions arrive through request(); there is no strategy, shadow simulator or trailing rule;
- sizing uses Claude's max_price as the entry price, so the real risk is never above the sized risk, and a quote that
  would fill above max_price is skipped;
- S7 / S8 use the traded stock's own last five minutes (all must be final live candles received since the last
  reconnection); five or more stocks with an unavailable minute in that window block every entry (S8);
- positions are squared off from the configured time, and every plan expires, so a silent Claude leaves no open plan;
- candles of stocks without a plan, order or position are counted, not journalled (the feed files keep them all).
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from pathlib import Path

from ..clock import IST
from ..execution import fills as F
from ..live import candles as CB
from ..live import paper_orders as PO
from ..live import run_record as RR
from ..live import thresholds as T
from ..live.session import PaperSession, SessionError, _dt, _minute, cand_from, cand_js, order_state
from ..portfolio import book as B
from ..portfolio import risk as K
from ..strategy import spec as S
from . import contract as C

ONE = timedelta(minutes=1)
STRATEGY = "claude_intraday"
WAITING, TRIGGERED, CLOSED = "waiting", "triggered", "closed"


def identity(mode: str, strategy_folder: Path, paper_folder: Path) -> dict:
    base = S.load_baselines(Path(strategy_folder))
    files = {}
    desk = T.load_current(Path(paper_folder), "ai_desk")
    for ident, r in [(i, T.load(Path(paper_folder), i, v)) for i, v in RR.PAPER_FILES] + [("ai_desk", desk)]:
        files[ident] = {"ref": r["ref"], "sha256": r["sha256"]}
    refs = desk["doc"]["refs"]
    return {"mode": mode, "decision_maker": "claude (discretionary, D19)", "paper": files,
            **{k: {"ref": v, "sha256": base[v]["sha256"]} for k, v in refs.items()}}


class DeskSession(PaperSession):
    MODES = ("A", "C")                                  # A: synthetic or recorded feed; C: live feed, paper fills

    def __init__(self, *, mode: str, equities: set, eligibility, daily: dict | None = None, **kw):
        """eligibility(symbol, price, now) -> {"eligible", "failures", ...}; it must fail closed by itself."""
        self.journal_label, self.book_mode = (("SYNTHETIC", "synthetic") if mode == "A" else
                                              ("PAPER (simulated)", "paper"))
        jp = Path(kw["journal_path"])
        if kw.get("resume") is None and jp.exists() and jp.stat().st_size:
            raise SessionError(f"{jp} already holds a session: recover it, never start over it")
        self.equities, self.eligibility, self.daily = set(equities), eligibility, daily or {}
        self.plans: dict[str, dict] = {}
        self.responses: dict[str, dict] = {}
        self.closed_trades: list[dict] = []
        self.candle_records: list[dict] = []             # drained by the engine into the feed's candle file
        self.missing: dict[datetime, set] = {}
        self.stale_ignored = 0                           # outdated messages of unwatched stocks after a restart
        super().__init__(mode=mode, strategy_ref=STRATEGY, source=None, **kw)
        self.by_symbol = {s: k for k, s in self.symbols.items()}

    # ------------------------------------------------------------------ hooks of the safety core

    def _load_rules(self, mode, strategy_ref, strategy_folder, paper_folder) -> None:
        self.ident = identity(mode, strategy_folder, paper_folder)
        base = S.load_baselines(Path(strategy_folder))
        self.desk = T.load_current(Path(paper_folder), "ai_desk")["doc"]
        self.s8_limit = T.load(Path(paper_folder), "paper_thresholds", 1)["doc"]["safety"]["S8"][
            "systemic_unavailable_instruments"]
        self.rules = self.desk["books"]["intraday"]
        self.sid, self.mod, self.spec = STRATEGY, None, None
        ex = self.ident["execution"]["ref"]
        self.ex, self.ex_ref, self.ex_sha = base[ex]["doc"], ex, base[ex]["sha256"]
        self.base = base
        self.port = base[self.ident["portfolio"]["ref"]]["doc"]
        self.common = base[self.ident["eligibility"]["ref"]]["doc"]

    def _new_shadow(self, source) -> None:
        self.shadow = self.recorder = None

    def _plan(self, decision: dict, price: float) -> dict:
        return {"accepted": True, "stop": decision["stop"], "target": decision["target"], "reason": None}

    def _watched(self, key: str) -> bool:
        e = self.entries.get(key)
        return key in self.book["positions"] or key in self.prot.exits or (e is not None and e.open) or \
            any(p["key"] == key and p["state"] == WAITING for p in self.plans.values())

    def _stale(self, key: str, data: dict, now: datetime) -> None:
        """Ignored for every stock. Journalled (a synced disk write each) only where money is involved: after a restart
        the feed repeats the recovery minute for 500 stocks many times a second, which kept the engine from catching up."""
        if self._watched(key):
            super()._stale(key, data, now)
        else:
            self.stale_ignored += 1

    def _candles(self, recs: list[dict], now: datetime) -> None:
        touched = False
        for r in recs:
            kind, key = r["kind"], r["key"]
            if kind == CB.IGNORED:
                continue
            touched = True
            self.candle_records.append(r)
            if kind == CB.FINAL:
                self.final[key].append(r["candle"])
            elif kind == CB.UNAVAILABLE and key in self.equities:
                self.missing.setdefault(r["minute"], set()).add(key)
            if not self._watched(key):
                continue
            data = {"key": key, "minute": r["minute"], "detail": r["detail"]}
            if kind == CB.FINAL:
                self._j("candle_final", {"key": key, "candle": r["candle"], "provenance": r["provenance"]}, now, key)
            else:
                self._j({CB.UNAVAILABLE: "candle_unavailable", CB.LATE: "candle_late",
                         CB.CONFLICT: "candle_conflict"}[kind], data, now, key)
                if kind == CB.UNAVAILABLE and key in self.book["positions"]:
                    self._j("exit_data_gap", dict(data, cause="candle_unavailable",
                                                  note="stop and target still use live trades"), now, key)
        if touched and (self.missing or "S8" in self.blocks):
            self._s8(now)

    def _s8(self, now: datetime) -> None:
        newest = max(list(self.missing) + [c[-1].start for c in self.final.values() if c])
        keys = set().union(*(v for m, v in self.missing.items() if m > newest - 5 * ONE))
        for m in [m for m in self.missing if m <= newest - 5 * ONE]:
            del self.missing[m]
        self.condition("S8", len(keys) >= self.s8_limit, f"{len(keys)} stocks have an unavailable minute in the last "
                                                         f"five (limit {self.s8_limit})", now)

    def condition(self, name: str, bad: bool, reason: str, now: datetime) -> None:
        """Raise or clear a named entry block from a monitored condition (S4, S8, S9, S10)."""
        if bad:
            self._block(name, reason, now)
        elif name in self.blocks:
            self._clear(name, "condition over", now)

    def _s7(self, now: datetime) -> None:
        """The recovery period here; the live decision window is checked per stock at entry (_window_problem)."""
        if "S7" in self.blocks and self.conn_up and \
                (now - self.up_since).total_seconds() >= self.s2["recovery_healthy_seconds"]:
            self._clear("S7", f"healthy for {self.s2['recovery_healthy_seconds']} s; each entry still needs the stock's "
                              "own live five-minute window", now)

    def _decision_state(self) -> dict:
        near = {k for k in self.symbols if self._watched(k)}
        return {"signals": self.signals, "plans": self.plans, "responses": self.responses,
                "closed_trades": self.closed_trades, "final": {k: [cand_js(c) for c in self.final[k][-10:]] for k in near}}

    def _restore_decisions(self, b: dict) -> None:
        self.signals = {i: dict(s, decision_time=_dt(s["decision_time"])) for i, s in b["signals"].items()}
        self.responses, self.closed_trades = b["responses"], b["closed_trades"]
        for k, v in b["final"].items():
            self.final[k] = [cand_from(c) for c in v]
        self.plans = {i: dict(p, expires=_dt(p["expires"]), created=_dt(p["created"])) for i, p in b["plans"].items()}
        for p in self.plans.values():
            if p["state"] == WAITING:
                p.update(state=CLOSED, outcome="cancelled", why=["engine restart: entries blocked for the session"])

    # ------------------------------------------------------------------ inputs

    def feed(self, t, now: datetime, *, snapshot: bool = False, healthy: bool = True) -> None:
        """Every tick builds candles and the latest price; only watched stocks go through the full protective path.
        The engine calls advance() several times a second for time-based work."""
        if self.recovered_at is not None or self._watched(t.key):
            super().feed(t, now, snapshot=snapshot, healthy=healthy)
            if snapshot and t.key in self.symbols:
                self.market.update(t)
            return
        self._candles(self.builder.on_tick(t, snapshot=snapshot, healthy=healthy and self.conn_up), now)
        if t.key in self.symbols and (t.ltp is not None or t.depth or t.cp is not None):
            self.market.update(t)

    def _trade(self, t, now: datetime, healthy: bool) -> None:
        p = self.book["positions"].get(t.key)
        if p is not None and p.get("desk") and t.ltt >= self.prot.positions[t.key].t_fill:
            p["desk"]["high"], p["desk"]["low"] = max(p["desk"]["high"], t.ltp), min(p["desk"]["low"], t.ltp)
        super()._trade(t, now, healthy)
        for plan in [x for x in self.plans.values() if x["key"] == t.key and x["state"] == WAITING]:
            if t.ltt < plan["created"]:
                continue
            if t.ltp <= plan["stop"]:
                self._close_plan(plan, "invalidated", [f"traded at {t.ltp}, at or below the stop, before entry"], now)
            elif (plan["type"] == "breakout" and t.ltp >= plan["level"]) or \
                    (plan["type"] == "pullback" and t.ltp <= plan["level"]):
                self._fire(plan, now, f"traded at {t.ltp}")

    def _quote(self, t, now: datetime) -> None:
        o = self.entries.get(t.key)
        ask = t.depth[0].ask_price if t.depth else None
        if o is not None and o.open and ask:
            top = self.signals[o.intent_id]["decision"]["max_price"]
            if F.adverse(ask, "buy", self.bps) > top + 1e-9:
                self._note_bid(t, now)
                if not getattr(o, "above_noted", False):
                    o.above_noted = True
                    self._j("fill_rejected", {"order_id": o.id, "intent_id": o.intent_id, "reasons": [
                        f"ask {ask} plus slippage is above max_price {top}: waiting within the order window"]}, now, t.key)
                return
        super()._quote(t, now)

    def _expire(self, now: datetime) -> None:
        super()._expire(now)
        for p in list(self.plans.values()):
            if p["state"] == WAITING and now >= p["expires"]:
                self._close_plan(p, "expired", ["the trigger did not trade before expires_at"], now)
        if now >= self._at("square_off"):
            for key in sorted(self.book["positions"]):
                if key not in self.prot.exits and key not in self.carry_blocked:
                    self._open_exit(key, now, "SQUARE_OFF", self._at("square_off"))

    def _at(self, name: str) -> datetime:
        return datetime.combine(self.day, time.fromisoformat(self.rules[name]), IST)

    # ------------------------------------------------------------------ requests from Claude

    def request(self, rid: str, doc: dict, now: datetime) -> dict:
        """Execute one validated decision. The same id always returns its first answer and is never executed twice."""
        if rid in self.responses:
            return dict(self.responses[rid], repeated=True)
        self._controls(now)
        why = C.validate(doc)
        if not why and doc["action"] not in C.ENGINE_ACTIONS:
            why = [f"{doc['action']} is recorded only; the engine has nothing to execute"]
        sym = doc.get("symbol") if isinstance(doc, dict) else None
        self._j("ai_request", {"id": rid, "decision": doc}, now, self._key(sym))
        if not why and doc["book"] != "intraday":
            why = [f"swing book: {self.desk['books']['swing']['why_disabled']}"]
        key = self._key(sym)
        if not why and key not in self.equities:
            why = [f"{doc['symbol']} is not a tradable stock in this session"]
        if not why and self.emergency is not None:
            why = [f"emergency state ({self.emergency['class']}): no automated action; the user must recover"]
        if not why and self.ended:
            why = ["the session has ended"]
        res = {"accepted": False, "reasons": why} if why else getattr(self, "_do_" + doc["action"])(rid, key, doc, now)
        res = {"id": rid, "action": doc.get("action") if isinstance(doc, dict) else None, "symbol": sym,
               "at": now.isoformat(timespec="seconds"), **res}
        if self.emergency is not None and res["accepted"]:
            res = dict(res, accepted=False, reasons=["a storage or integrity fault occurred while processing"])
        self.responses[rid] = res
        self._j("ai_response", res, now, key)
        self._checkpoint(now)
        return res

    def _key(self, symbol) -> str | None:
        return self.by_symbol.get(symbol) if isinstance(symbol, str) else None

    def _entry_problems(self, key: str, stop: float, now: datetime, *, own_plan: str | None = None) -> list[str]:
        """Every objective reason this stock cannot be entered now, portfolio limits excepted."""
        out = [f"entries blocked: {n}: {self.blocks[n]['reason'] if n in self.blocks else 'exit attempts failing'}"
               for n in self.entry_blocks()]
        if not self._at("entry_start") <= now < self._at("entry_cutoff"):
            out.append(f"entries only from {self.rules['entry_start']} to {self.rules['entry_cutoff']}")
        e = self.entries.get(key)
        if key in self.book["positions"] or key in self.prot.exits or (e is not None and e.open):
            out.append("a position or order in this stock already exists (one position per stock, no adding)")
        if any(p["key"] == key and p["state"] == WAITING and p["id"] != own_plan for p in self.plans.values()):
            out.append("a waiting plan for this stock already exists: cancel it first")
        used = [o for o in self.orders.values() if o.kind == PO.ENTRY and (o.open or o.filled)]
        n = len(used) + sum(p["state"] == WAITING and p["id"] != own_plan for p in self.plans.values())
        if n >= self.rules["max_entries_per_day"]:
            out.append(f"{n} entries used or waiting today; the limit is {self.rules['max_entries_per_day']}")
        m = sum(o.key == key for o in used)
        if m >= self.rules["max_entries_per_symbol_per_day"]:
            out.append(f"{m} entries in this stock today; the limit is {self.rules['max_entries_per_symbol_per_day']}")
        w = self._window_problem(key, now)
        if w:
            out.append(w)
        t = self.market.latest.get(key)
        ltp = t.ltp if t is not None else None
        if ltp is None:
            out.append("no live trade price")
        elif ltp <= stop:
            out.append(f"the stock trades at {ltp}, already at or below the stop {stop}")
        el = self.eligibility(self.symbols[key], ltp, now)
        if not el.get("eligible"):
            out += [f"not eligible: {f}" for f in el.get("failures") or ["no eligibility evidence"]]
        return out

    def _window_problem(self, key: str, now: datetime) -> str | None:
        if self.builder.blocked(key):
            return f"candle data blocked: {self.builder.blocked(key)}"
        last = _minute(now) - ONE
        if self.builder.status(key, last) is None:
            last -= ONE                                  # the newest minute may still be inside its S1 deadline
        need = [last - i * ONE for i in range(self.desk["live_window_minutes"])]
        bad = [m for m in need if self.builder.status(key, m) != CB.FINAL or
               (self.up_since is not None and m < self.up_since)]
        return None if not bad else ("the last five minutes were not all received live: " +
                                     ", ".join(f"{m:%H:%M}" for m in sorted(bad)))

    def _size(self, plan: dict, now: datetime) -> dict:
        sig = {"signal": True, "side": "long", "key": plan["key"], "tradability": "VERIFIED",
               "eligibility": {"side": "long", "eligible": True, "failures": []}}      # checked in _entry_problems
        others = [{"intent_id": o.intent_id, "key": o.key, "side": "long", "qty": o.remaining,
                   "reference_price": (s := self.signals[o.intent_id])["reference_price"],
                   "risk_per_share": s["reference_price"] - s["decision"]["stop"]}
                  for o in self.entries.values() if o.open]
        r = K.evaluate_entry(self.book, {"intent_id": plan["id"], "strategy": self.sid, "key": plan["key"],
                                         "symbol": plan["symbol"], "side": "long", "reference_price": plan["max_price"],
                                         "stop": plan["stop"], "entry_at": _minute(now), "signal": sig},
                             portfolio=self.port, now=now, kill_switch=self.kill_on, prior_1m=self.final[plan["key"]],
                             reserved=others, cost_fn=self._cost_fn)
        out = {"accepted": r["accepted"], "quantity": r["qty"], "limited_by": r["binding"], "reasons": r["reasons"]}
        if r["accepted"]:
            q, mx, st, tg = r["qty"], plan["max_price"], plan["stop"], plan["target"]
            buy = self._cost_fn(q, mx, "long")
            loss = q * (mx - st) + buy + self._cost_fn(q, st, "short")
            out.update(value=round(q * mx, 2), loss_at_stop_with_costs=round(loss, 2),
                       note="at max_price, the worst accepted entry; a stop can fill below its level")
            if tg is not None:
                gain = q * (tg - mx) - buy - self._cost_fn(q, tg, "short")
                out.update(gain_at_target_after_costs=round(gain, 2), reward_to_risk_after_costs=round(gain / loss, 2))
        return out

    def _new_plan(self, rid: str, key: str, d: dict, now: datetime) -> tuple[dict | None, list[str]]:
        try:
            exp = datetime.combine(self.day, time.fromisoformat(d["expires_at"]), IST)
        except ValueError:
            return None, [f"expires_at {d['expires_at']!r}: HH:MM IST"]
        latest = min(now + timedelta(minutes=self.rules["plan_expiry_max_minutes"]), self._at("entry_cutoff"))
        if not now < exp <= latest:
            return None, [f"expires_at must be after now and not later than {latest:%H:%M}"]
        e = d["entry"]
        return {"id": rid, "key": key, "symbol": d["symbol"], "setup": d["setup"], "type": e["type"],
                "level": e.get("level"), "max_price": float(e["max_price"]), "stop": float(d["stop"]),
                "target": None if d.get("target") is None else float(d["target"]), "created": now, "expires": exp,
                "state": WAITING, "outcome": None, "why": []}, []

    def preview(self, doc: dict, now: datetime) -> dict:
        """The same checks and sizing as an entry request; changes nothing."""
        self._controls(now)
        why = C.validate(doc)
        key = self._key(doc.get("symbol") if isinstance(doc, dict) else None)
        if not why and (doc["action"] != "enter" or doc["book"] != "intraday" or key not in self.equities):
            why = ["a preview needs an intraday enter decision for a tradable stock"]
        if why:
            return {"accepted": False, "reasons": why}
        plan, why = self._new_plan("preview", key, doc, now)
        if why:
            return {"accepted": False, "reasons": why}
        why = self._entry_problems(key, plan["stop"], now)
        s = self._size(plan, now)
        return dict(s, accepted=s["accepted"] and not why, reasons=why + s["reasons"])

    def _do_enter(self, rid: str, key: str, d: dict, now: datetime) -> dict:
        plan, why = self._new_plan(rid, key, d, now)
        if why:
            return {"accepted": False, "reasons": why}
        why = self._entry_problems(key, plan["stop"], now)
        size = self._size(plan, now)
        if why or not size["accepted"]:
            return {"accepted": False, "reasons": why + size["reasons"], "sizing": size}
        self.plans[rid] = plan
        self._j("plan_created", plan, now, key)
        if plan["type"] == "now":
            self._fire(plan, now, "enter now")
            if plan["state"] == CLOSED:
                return {"accepted": False, "reasons": plan["why"], "sizing": size}
            return {"accepted": True, "reasons": [], "plan_id": rid, "state": "order working: it fills only at live "
                    f"quotes up to max_price within {self.s5['signal_validity_seconds']} s", "sizing": size}
        return {"accepted": True, "reasons": [], "plan_id": rid, "sizing": size,
                "state": f"waiting for the {plan['type']} at {plan['level']} until {plan['expires']:%H:%M}; every check "
                         "and the quantity are repeated at the trigger"}

    def _fire(self, plan: dict, now: datetime, trigger: str) -> None:
        self._controls(now)
        why = self._entry_problems(plan["key"], plan["stop"], now, own_plan=plan["id"])
        size = self._size(plan, now)
        self._j("risk_check", dict(size, intent_id=plan["id"], stage="entry", trigger=trigger, problems=why), now,
                plan["key"])
        if why or not size["accepted"]:
            self._close_plan(plan, "refused_at_trigger", why + size["reasons"], now)
            return
        plan.update(state=TRIGGERED, outcome="order_created", why=[trigger])
        self._j("plan_triggered", {"id": plan["id"], "trigger": trigger}, now, plan["key"])
        self._create_entry(plan["id"], plan["key"], size["quantity"],
                           decision={k: plan[k] for k in ("stop", "target", "max_price", "setup")} |
                           {"tradability": "VERIFIED" if self.mode == "C" else "ASSUMED", "labels": [self.journal_label]},
                           decision_time=plan["created"], ref=plan["max_price"],
                           deadline=now + timedelta(seconds=self.s5["signal_validity_seconds"]), now=now)

    def _close_plan(self, plan: dict, outcome: str, why: list[str], now: datetime) -> None:
        plan.update(state=CLOSED, outcome=outcome, why=why)
        self._j("plan_closed", {"id": plan["id"], "outcome": outcome, "reasons": why}, now, plan["key"])

    def _continuation_risk(self, o: PO.ParentOrder, now: datetime) -> dict:
        if not self.can_enter():
            return {"accepted": False, "qty": 0, "binding": "entry_block",
                    "reasons": ["entry block active: " + ", ".join(self.entry_blocks())]}
        pos = self.book["positions"].get(o.key)
        d = K.evaluate_continuation(self.book, {
            "intent_id": o.intent_id, "key": o.key, "side": "long", "stop": pos["stop"] if pos else None,
            "reference_price": self.signals[o.intent_id]["reference_price"], "remaining_qty": o.remaining,
            "entry_at": _minute(now)}, portfolio=self.port, now=now, kill_switch=self.kill_on,
            prior_1m=self.final[o.key], cost_fn=self._cost_fn)
        return {k: d[k] for k in ("accepted", "qty", "binding", "reasons")}

    def _do_exit(self, rid: str, key: str, d: dict, now: datetime) -> dict:
        if key in self.carry_blocked:
            return {"accepted": False, "reasons": ["this carried position waits for the user's review"]}
        if key in self.prot.exits:
            return {"accepted": False, "reasons": [f"an exit is already working: {self.prot.exits[key].reason}"]}
        if key not in self.book["positions"]:
            return {"accepted": False, "reasons": ["no open position in this stock"]}
        self._j("exit_requested", {"id": rid}, now, key)
        o = self._open_exit(key, now, "CLAUDE_EXIT", now)
        return {"accepted": True, "reasons": [], "order_id": o.id,
                "state": "exit working: it fills at live bids and is retried until filled or the session ends"}

    def _do_cancel(self, rid: str, key: str, d: dict, now: datetime) -> dict:
        p = self.plans.get(d["plan_id"])
        if p is None or p["key"] != key:
            return {"accepted": False, "reasons": [f"no plan {d['plan_id']} for this stock"]}
        if p["state"] == WAITING:
            self._close_plan(p, "cancelled", ["cancelled by Claude"], now)
            return {"accepted": True, "reasons": [], "state": "plan cancelled"}
        o = self.orders.get(f"entry|{p['id']}")
        if o is None or not o.open:
            return {"accepted": False, "reasons": ["nothing left to cancel; use exit for an open position"]}
        o.state = "cancelled"
        self._j("order_cancelled", {"order_id": o.id, "intent_id": o.intent_id, "kind": "entry",
                                    "unfilled_qty": o.remaining, "reason": "cancelled by Claude"}, now, key)
        return {"accepted": True, "reasons": [], "state": f"unfilled {o.remaining} cancelled; {o.filled} already filled"}

    def _do_modify(self, rid: str, key: str, d: dict, now: datetime) -> dict:
        ts, pos = self.prot.positions.get(key), self.book["positions"].get(key)
        if pos is None or ts is None or key in self.prot.exits or key in self.carry_blocked:
            return {"accepted": False, "reasons": ["no open position that can be modified (none, or already exiting)"]}
        t = self.market.latest.get(key)
        ltp = t.ltp if t is not None else None
        stop = float(d["stop"]) if d.get("stop") is not None else ts.latest_stop
        target = float(d["target"]) if d.get("target") is not None else ts.target
        why = []
        if stop < ts.latest_stop:
            why.append(f"a stop is never loosened: it is {ts.latest_stop}")
        if ltp is None:
            why.append("no live trade price")
        elif stop >= ltp:
            why.append(f"stop {stop} is at or above the last trade {ltp}: use exit to leave now")
        elif target is not None and target <= ltp:
            why.append(f"target {target} is at or below the last trade {ltp}: use exit to leave now")
        if stop == ts.latest_stop and target == ts.target:
            why.append("nothing would change")
        if why:
            return {"accepted": False, "reasons": why}
        rec = ts.replan(entry_price=ts.entry_price, stop=stop, target=target, at=now)
        if rec is None:
            return {"accepted": False, "reasons": ["the position is already exiting"]}
        rec["reason"] = f"requested by Claude ({rid})"
        pos["stop"], pos["target"] = stop, target
        self._jr([rec], now)
        self._j("protection_changed", {"id": rid, "stop": stop, "target": target}, now, key)
        return {"accepted": True, "reasons": [], "stop": stop, "target": target, "state": "active now"}

    # ------------------------------------------------------------------ fills and results

    def _entry_fill(self, o: PO.ParentOrder, r: dict, now: datetime) -> None:
        new = o.key not in self.book["positions"]
        super()._entry_fill(o, r, now)
        if new and o.key in self.book["positions"]:
            p = self.book["positions"][o.key]
            p["desk"] = {"initial_stop": self.signals[o.intent_id]["decision"]["stop"], "high": p["entry_price"],
                         "low": p["entry_price"]}

    def _exit_fill(self, o: PO.ParentOrder, r: dict, now: datetime) -> None:
        super()._exit_fill(o, r, now)
        if o.key not in self.book["positions"]:
            self.closed_trades.append(self._result(self.book["closed"][-1], now))

    def _result(self, last: dict, now: datetime) -> dict:
        parts = [x for x in self.book["closed"] if x["intent_id"] == last["intent_id"]]
        q = sum(x["qty"] for x in parts)
        net, entry, dk = sum(x["net_pnl"] for x in parts), last["entry_price"], last.get("desk") or {}
        risk = (entry - dk["initial_stop"]) * q if dk else 0.0
        t0 = datetime.fromisoformat(last["entry_time"])
        of = self.orders.get(f"entry|{last['intent_id']}")
        fills = [f for x in self.orders.values() if x.key == last["key"] and getattr(x, "intent_id", None) ==
                 last["intent_id"] for f in x.fills]
        return {"id": last["intent_id"], "book": "intraday", "label": self.journal_label, "symbol": last["symbol"],
                "opened_at": last["entry_time"], "closed_at": now.isoformat(timespec="seconds"),
                "holding_minutes": round((now - t0).total_seconds() / 60.0, 1), "quantity": q, "avg_entry": entry,
                "avg_exit": sum(x["exit_price"] * x["qty"] for x in parts) / q, "initial_stop": dk.get("initial_stop"),
                "final_stop": last["stop"], "target": last["target"], "exit_reasons": sorted({x["exit_reason"] for x in parts}),
                "gross_pnl": sum(x["gross_pnl"] for x in parts), "costs": sum(x["costs"] for x in parts), "net_pnl": net,
                "r_multiple": net / risk if risk > 0 else None,
                "max_favourable": dk["high"] - entry if dk else None, "max_adverse": entry - dk["low"] if dk else None,
                "spread_cost": sum(f["spread_cost"] for f in fills),
                "slippage_cost": sum(f["additional_slippage"] + f["depth_walk_cost"] for f in fills),
                "entry_fully_filled": None if of is None else of.remaining == 0,
                "journal": str(self.journal_path)}

    def portfolio(self, now: datetime) -> dict:
        lim, eq = self.port["limits"], B.equity(self.book)
        pos = []
        for k, p in sorted(self.book["positions"].items()):
            x, dk = self._pos(k), p.get("desk") or {}
            r0 = p["entry_price"] - dk["initial_stop"] if dk else 0
            mark = (x["mark"] or {}).get("price")
            pos.append({"symbol": self.symbols[k], "decision_id": p["intent_id"], "opened_at": p["entry_time"], **x,
                        "initial_stop": dk.get("initial_stop"), "high_since_entry": dk.get("high"),
                        "low_since_entry": dk.get("low"), "r_now": round((mark - p["entry_price"]) / r0, 2)
                        if mark and r0 > 0 else None,
                        "status": "UNPROTECTED" if self.emergency or k in self.carry_blocked else
                        "exiting" if k in self.prot.exits else "protected by the engine"})
        return {"book": "intraday", "label": self.journal_label, "at": now.isoformat(timespec="seconds"),
                "health": self.health()["state"], "entry_blocks": {n: self.blocks.get(n, {}).get("reason", "exit attempts "
                                                                   "failing") for n in self.entry_blocks()},
                "emergency": self.emergency, "equity": eq, "realised_net_today": self.book["day_realised_net"],
                "open_risk": B.open_risk(self.book), "exposure": B.notional(self.book), "positions": pos,
                "limits": {k: lim[k] for k in ("risk_per_trade_pct", "max_open_risk_pct", "max_daily_loss_pct",
                                               "max_open_positions", "max_long_positions", "max_gross_exposure_pct")},
                "plans": list(self.plans.values()), "orders": {i: order_state(o) for i, o in self.orders.items()},
                "closed_today": self.closed_trades}


__all__ = ["DeskSession", "SessionError", "identity"]
