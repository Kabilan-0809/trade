"""One durable swing book across days: an append-only, hash-chained SQLite ledger. State is always rebuilt from the events,
so a restart, a crash or a missed day cannot lose or invent a position. Each event is one transaction.

Money rules: `cash` changes only through funding, fills and dividends. A dividend is credited gross on the ex-date (real
payment is weeks later and may be taxed). A sale is credited at once (real settlement is T+1).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, datetime
from fractions import Fraction
from pathlib import Path

from . import corporate as CA
from .costs import delivery_charges


class LedgerError(ValueError):
    pass


def _dump(x) -> str:
    return json.dumps(x, sort_keys=True)


class Ledger:
    def __init__(self, path: Path, schedule: list[dict]):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.schedule = schedule
        self.db = sqlite3.connect(path, isolation_level=None, timeout=5.0)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, at TEXT, kind TEXT, data TEXT, sha TEXT)")
        for op in ("UPDATE", "DELETE"):
            self.db.execute(f"CREATE TRIGGER IF NOT EXISTS no_{op} BEFORE {op} ON events BEGIN "
                            "SELECT RAISE(ABORT, 'the swing ledger is append-only'); END")
        self.state = self._rebuild()

    def close(self) -> None:
        self.db.close()

    @staticmethod
    def _sha(prev: str, seq: int, at: str, kind: str, data: str) -> str:
        return hashlib.sha256("|".join((prev, str(seq), at, kind, data)).encode("utf-8")).hexdigest()

    def _rebuild(self) -> dict:
        s = {"cash": 0.0, "funded": 0.0, "positions": {}, "closed": [], "costs": 0.0, "dividends": 0.0, "day": None,
             "closed_day": None, "sold": {}, "ids": set()}
        prev, n = "", 0
        for seq, at, kind, data, sha in self.db.execute("SELECT * FROM events ORDER BY seq"):
            n += 1
            if seq != n or sha != self._sha(prev, seq, at, kind, data):
                raise LedgerError(f"the swing ledger is damaged at event {n}: nothing may trade on it")
            self._apply(s, kind, json.loads(data))
            prev = sha
        self._last, self._n = prev, n
        return s

    def _add(self, at: datetime, kind: str, data: dict) -> None:
        d = _dump(data)
        trial = json.loads(_dump({k: v for k, v in self.state.items() if k != "ids"}))
        trial["ids"] = set(self.state["ids"])
        self._apply(trial, kind, json.loads(d))             # refuse before writing, never after
        sha = self._sha(self._last, self._n + 1, at.isoformat(), kind, d)
        self.db.execute("INSERT INTO events VALUES (?,?,?,?,?)", (self._n + 1, at.isoformat(), kind, d, sha))
        self._last, self._n, self.state = sha, self._n + 1, trial

    @staticmethod
    def _apply(s: dict, kind: str, d: dict) -> None:
        P = s["positions"]
        if kind == "funded":
            if s["funded"]:
                raise LedgerError("the swing book already has its capital")
            s["cash"] = s["funded"] = d["amount"]
        elif kind == "session_opened":
            if s["day"] is not None and d["day"] <= s["day"]:
                raise LedgerError(f"{d['day']} is not after {s['day']}")
            s["day"], s["sold"] = d["day"], {}
            for sym, c in d["checks"].items():
                p = P[sym]
                if p["frozen"]:
                    continue
                if c["state"] == CA.FREEZE:
                    p["frozen"] = c["why"]
                elif c["state"] == CA.ADJUST:
                    f = Fraction(c["factor"])
                    s["cash"] += p["qty"] * c["dividend_per_share"]
                    s["dividends"] += p["qty"] * c["dividend_per_share"]
                    p["dividends"] += p["qty"] * c["dividend_per_share"]
                    if f != 1:
                        whole = p["qty"] * f
                        rest, q = float(whole - int(whole)), int(whole)
                        for k in ("entry", "initial_stop", "stop", "target", "close"):
                            p[k] = None if p[k] is None else p[k] / float(f)
                        s["cash"] += rest * p["close"]       # a fraction of a share is paid in cash
                        p["qty"], p["fraction_cash"] = q, p["fraction_cash"] + rest * p["close"]
        elif kind == "bought":
            if d["symbol"] in P or d["id"] in s["ids"]:
                raise LedgerError(f"{d['symbol']}: already held, or this decision was already executed")
            if d["day"] != s["day"]:
                raise LedgerError("open the session first")
            cost = d["qty"] * d["price"] + d["charges"]
            if d["qty"] <= 0 or not 0 < d["stop"] < d["price"] or cost > s["cash"] + 1e-6:
                raise LedgerError("quantity, stop or cash is not valid")
            s["cash"] -= cost
            s["costs"] += d["charges"]
            s["ids"].add(d["id"])
            P[d["symbol"]] = {"id": d["id"], "qty": d["qty"], "entry": d["price"], "stop": d["stop"],
                              "initial_stop": d["stop"], "target": d["target"], "opened": d["day"], "close": d["price"],
                              "costs": d["charges"], "dividends": 0.0, "fraction_cash": 0.0, "frozen": None}
        elif kind == "sold":
            p = P.get(d["symbol"])
            if p is None or p["frozen"] or d["day"] != s["day"] or not 0 < d["qty"] <= p["qty"]:
                raise LedgerError(f"{d['symbol']}: nothing that can be sold now")
            share = d["qty"] / p["qty"]
            part = {k: p[k] * share for k in ("costs", "dividends", "fraction_cash")}
            gross = d["qty"] * (d["price"] - p["entry"])
            net = gross - part["costs"] - d["charges"] + part["dividends"] + part["fraction_cash"]
            risk = d["qty"] * (p["entry"] - p["initial_stop"])
            s["cash"] += d["qty"] * d["price"] - d["charges"]
            s["costs"] += d["charges"]
            s["sold"][d["symbol"]] = True
            s["closed"].append({"id": p["id"], "book": "swing", "symbol": d["symbol"], "qty": d["qty"], "opened": p["opened"],
                                "closed": d["day"], "entry": p["entry"], "exit": d["price"], "reason": d["reason"],
                                "gross": gross, "costs": part["costs"] + d["charges"], "dividends": part["dividends"],
                                "net": net, "r_multiple": net / risk if risk > 0 else None})
            p["qty"] -= d["qty"]
            for k, v in part.items():
                p[k] -= v
            if not p["qty"]:
                del P[d["symbol"]]
        elif kind == "stop_raised":
            p = P[d["symbol"]]
            if p["frozen"] or d["stop"] <= p["stop"]:
                raise LedgerError("a stop only moves up, and never on a frozen position")
            p["stop"] = d["stop"]
        elif kind == "session_closed":
            if d["day"] != s["day"] or set(d["closes"]) != set(P) or not all(c > 0 for c in d["closes"].values()):
                raise LedgerError("a close for every held stock on the open day is needed")
            for sym, c in d["closes"].items():
                if not P[sym]["frozen"]:
                    P[sym]["close"] = c
            s["closed_day"] = d["day"]
        elif kind == "resolved":
            p = P[d["symbol"]]
            if not p["frozen"]:
                raise LedgerError("the position is not frozen")
            if d["qty"] <= 0 or not 0 < d["stop"] or not d["entry"] > 0 or not d["close"] > 0:
                raise LedgerError("a resolution needs quantity, entry, stop and close")
            scale = d["entry"] / p["entry"]
            p.update(qty=d["qty"], entry=d["entry"], stop=d["stop"], initial_stop=p["initial_stop"] * scale,
                     close=d["close"], target=d["target"], frozen=None)
        else:
            raise LedgerError(f"unknown event {kind}")

    # ------------------------------------------------------------------ operations

    def fund(self, amount: float, at: datetime) -> None:
        if not amount > 0:
            raise LedgerError("the capital must be positive")
        self._add(at, "funded", {"amount": float(amount)})

    def open_session(self, day: date, *, previous_session: date, prev_closes: dict, actions: dict, tolerance_pct: float,
                     at: datetime) -> dict:
        """Every morning before any order. A position whose last session was not closed properly is frozen."""
        checks = {}
        for sym, p in self.state["positions"].items():
            if self.state["closed_day"] != previous_session.isoformat():
                r = {"state": CA.FREEZE, "why": f"the last stored close is from {self.state['closed_day']}, not from "
                                                f"{previous_session}: sessions were missed"}
            else:
                r = CA.assess(stored_close=p["close"], provider_prev_close=prev_closes.get(sym), actions=actions.get(sym),
                              day=day, tolerance_pct=tolerance_pct)
            checks[sym] = dict(r, factor=str(r.get("factor", 1)))
        self._add(at, "session_opened", {"day": day.isoformat(), "checks": checks})
        return checks

    def buy(self, decision_id: str, symbol: str, qty: int, price: float, *, stop: float, target: float | None,
            at: datetime) -> dict:
        c = delivery_charges("buy", qty, price, at.date(), self.schedule)
        self._add(at, "bought", {"id": decision_id, "symbol": symbol, "qty": qty, "price": price, "stop": stop,
                                 "target": target, "day": at.date().isoformat(), "charges": c["total"], "parts": c["parts"]})
        return c

    def sell(self, symbol: str, qty: int, price: float, reason: str, at: datetime) -> dict:
        c = delivery_charges("sell", qty, price, at.date(), self.schedule,
                             first_sale_today=symbol not in self.state["sold"])
        self._add(at, "sold", {"symbol": symbol, "qty": qty, "price": price, "reason": reason,
                               "day": at.date().isoformat(), "charges": c["total"], "parts": c["parts"]})
        return self.state["closed"][-1]

    def raise_stop(self, symbol: str, stop: float, at: datetime) -> None:
        if symbol not in self.state["positions"]:
            raise LedgerError(f"{symbol} is not held")
        self._add(at, "stop_raised", {"symbol": symbol, "stop": stop})

    def close_session(self, closes: dict[str, float], at: datetime) -> None:
        self._add(at, "session_closed", {"day": at.date().isoformat(), "closes": closes})

    def resolve(self, symbol: str, *, qty: int, entry: float, stop: float, target: float | None, close: float, note: str,
                at: datetime) -> None:
        """The user's answer for a frozen position, in terms of the new share count."""
        if symbol not in self.state["positions"] or not note.strip():
            raise LedgerError("a held stock and a note are needed")
        self._add(at, "resolved", {"symbol": symbol, "qty": qty, "entry": entry, "stop": stop, "target": target,
                                   "close": close, "note": note, "by": "user"})

    def valued(self) -> dict:
        """State with equity at the last stored closes."""
        return dict(self.state, equity=self.state["cash"] + sum(p["qty"] * p["close"] for p in
                                                                self.state["positions"].values()))
