"""Backtest report metrics (Phase 6). Pure functions over a run state; every number is computed here.

Conventions (stated in every report):
- A "trade" is one position (one entry intent) that was fully closed by simulated fills. Partial exits of
  a position are summed into it. A position that is UNRESOLVED at a session end is not a closed trade:
  its realised partial exits count in P&L, its open remainder never does (its last-price valuation is
  reported separately as unrealised and is never added to realised P&L, return or win rate). The
  charges actually paid to open it are real costs: they are in realised P&L and are shown as
  costs_paid_outside_closed_trades (so realised net = closed-trade net - those costs).
- Final equity is on a realised basis: initial capital + realised net P&L. Capital locked in UNRESOLVED
  positions is reported at entry cost, with a separate last-price valuation; its P&L is unknown.
- The equity path (drawdown, exposure) is mark-to-market at 1-minute bar closes; capital locked in
  UNRESOLVED positions of earlier sessions is carried at entry cost (labelled).
- Daily returns: realised net P&L of each session / that session's starting capital. Sharpe and Sortino
  are annualised with sqrt(252), risk-free rate 0, and are reported only with >= 2 sessions.
- Fewer than MIN_TRADES closed trades: the metrics are labelled INSUFFICIENT SAMPLE (not meaningful).
"""

from __future__ import annotations

import math
from collections import OrderedDict
from datetime import datetime

MIN_TRADES = 30
MIN_SESSIONS_RISK_RATIOS = 20
MAX_CURVE_POINTS = 2000


def _positions(trades: list[dict]) -> list[dict]:
    """Group exit records by (chain, intent) into positions, in entry order."""
    g: "OrderedDict[tuple, dict]" = OrderedDict()
    for t in sorted(trades, key=lambda x: (x["entry_time"], x["exit_time"], x["key"])):
        k = (t["chain"], t["intent_id"])
        p = g.get(k)
        if p is None:
            p = g[k] = {k2: t[k2] for k2 in ("day", "chain", "intent_id", "strategy", "symbol", "key", "side",
                                              "entry_time", "entry_price", "decision_time", "window",
                                              "tradability", "circuit_assumed")}
            p.update(qty=0, gross_pnl=0.0, costs=0.0, net_pnl=0.0, exits=0, closed=False, exit_time=None,
                     exit_reasons=[], liquidity_fallback=False, mae=None, mfe=None)
        p["qty"] += t["qty"]
        p["gross_pnl"] += t["gross_pnl"]
        p["costs"] += t["costs"]
        p["net_pnl"] += t["net_pnl"]
        p["exits"] += 1
        p["exit_time"] = t["exit_time"]
        p["exit_reasons"].append(t["exit_reason"])
        p["closed"] = not t["partial"]
        p["liquidity_fallback"] |= t.get("liquidity_basis") == "fallback_reduced_lookback"
        if t.get("mae") is not None:
            p["mae"] = t["mae"] if p["mae"] is None else p["mae"] + t["mae"]
            p["mfe"] = t["mfe"] if p["mfe"] is None else p["mfe"] + t["mfe"]
    return list(g.values())


def trade_stats(pos: list[dict]) -> dict:
    n = len(pos)
    wins = [p["net_pnl"] for p in pos if p["net_pnl"] > 0]
    losses = [p["net_pnl"] for p in pos if p["net_pnl"] <= 0]
    streak = best = 0
    for p in pos:
        streak = streak + 1 if p["net_pnl"] <= 0 else 0
        best = max(best, streak)
    mae = [p["mae"] for p in pos if p["mae"] is not None]
    mfe = [p["mfe"] for p in pos if p["mfe"] is not None]
    return {"trades": n, "gross_pnl": sum(p["gross_pnl"] for p in pos), "costs": sum(p["costs"] for p in pos),
            "net_pnl": sum(p["net_pnl"] for p in pos),
            "win_rate_pct": 100.0 * len(wins) / n if n else None,
            "profit_factor": (sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else None,
            "expectancy": sum(p["net_pnl"] for p in pos) / n if n else None,
            "avg_win": sum(wins) / len(wins) if wins else None,
            "avg_loss": sum(losses) / len(losses) if losses else None,
            "max_consecutive_losses": best,
            "avg_mae": sum(mae) / len(mae) if mae else None, "avg_mfe": sum(mfe) / len(mfe) if mfe else None,
            "insufficient_sample": n < MIN_TRADES}


def _breakdown(pos: list[dict], field: str) -> dict:
    keys = sorted({p[field] for p in pos if p[field] is not None})
    return {k: trade_stats([p for p in pos if p[field] == k]) for k in keys}


def _chain_path(ch: dict) -> list[tuple[str, float, float]]:
    """(time, equity incl. locked capital at cost, notional) per marked minute."""
    out, locked = [], 0.0
    for s in ch["sessions"]:
        for t, eq, nt, _n in s["equity_marks"]:
            if eq is not None and nt is not None:
                out.append((t, eq + locked, nt))
        locked += sum(u["remaining_qty"] * u["entry_price"] for u in s["unresolved"])
    return out


def _combined_path(chains: list[dict]) -> list[tuple[str, float, float]]:
    paths = [_chain_path(c) for c in chains]
    if len(paths) == 1:
        return paths[0]
    times = sorted({t for p in paths for t, _, _ in p})
    idx, last, out = [0] * len(paths), [None] * len(paths), []
    starts = [c["sessions"][0]["start_capital"] if c["sessions"] else 0.0 for c in chains]
    for t in times:
        for i, p in enumerate(paths):
            while idx[i] < len(p) and p[idx[i]][0] <= t:
                last[i] = p[idx[i]]
                idx[i] += 1
        out.append((t, sum(l[1] if l else starts[i] for i, l in enumerate(last)),
                    sum(l[2] if l else 0.0 for l in last)))
    return out


def drawdown(path: list[tuple[str, float, float]]) -> tuple[float, float, list]:
    peak, mdd, mdd_pct, curve = None, 0.0, 0.0, []
    for t, eq, _ in path:
        peak = eq if peak is None else max(peak, eq)
        dd = eq - peak
        pct = 100.0 * dd / peak if peak else 0.0
        mdd, mdd_pct = min(mdd, dd), min(mdd_pct, pct)
        curve.append((t, dd, pct))
    return mdd, mdd_pct, curve


def _thin(points: list) -> list:
    if len(points) <= MAX_CURVE_POINTS:
        return points
    step = math.ceil(len(points) / MAX_CURVE_POINTS)
    out = points[::step]
    return out if out[-1] == points[-1] else out + [points[-1]]


def _ratios(rets: list[float]) -> dict:
    n = len(rets)
    if n < 2:
        return {"sharpe": None, "sortino": None, "sessions": n, "note": "needs >= 2 sessions"}
    mean = sum(rets) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in rets) / (n - 1))
    down = math.sqrt(sum(min(r, 0.0) ** 2 for r in rets) / n)
    return {"sharpe": mean / sd * math.sqrt(252) if sd > 0 else None,
            "sortino": mean / down * math.sqrt(252) if down > 0 else None, "sessions": n,
            "note": ("annualised sqrt(252), risk-free 0, daily realised returns"
                     + ("; fewer than 20 sessions: not meaningful" if n < MIN_SESSIONS_RISK_RATIOS else ""))}


def report(st: dict) -> dict:
    chains = st["chains"]
    trades = [t for c in chains for s in c["sessions"] for t in s["trades"]]
    pos = _positions(trades)
    closed = [p for p in pos if p["closed"]]
    initial = sum(c["sessions"][0]["start_capital"] if c["sessions"] else st["metadata"]["capital"]["initial"]
                  for c in chains) if any(c["sessions"] for c in chains) else st["metadata"]["capital"]["initial"]
    realised_net = sum(s["realised_net"] for c in chains for s in c["sessions"])
    gross = sum(s["realised_gross"] for c in chains for s in c["sessions"])
    costs = sum(s["costs"] for c in chains for s in c["sessions"])
    sessions_run = sorted({s["day"] for c in chains for s in c["sessions"]})
    # daily returns (all chains combined per day)
    by_day: dict[str, list[float]] = {}
    for c in chains:
        for s in c["sessions"]:
            v = by_day.setdefault(s["day"], [0.0, 0.0])
            v[0] += s["realised_net"]
            v[1] += s["start_capital"]
    rets = [by_day[d][0] / by_day[d][1] for d in sorted(by_day) if by_day[d][1] > 0]
    months: dict[str, dict] = {}
    for d in sorted(by_day):
        m = months.setdefault(d[:7], {"month": d[:7], "net_pnl": 0.0, "start_capital": by_day[d][1], "sessions": 0})
        m["net_pnl"] += by_day[d][0]
        m["sessions"] += 1
    for m in months.values():
        m["return_pct"] = 100.0 * m["net_pnl"] / m["start_capital"] if m["start_capital"] else None
    path = _combined_path(chains)
    mdd, mdd_pct, ddc = drawdown(path)
    exp = [nt / eq for _, eq, nt in path if eq]
    ledger = [u for c in chains for u in c["unresolved_ledger"]]
    unres_val = [u["valuation"] for u in ledger if u.get("valuation")]
    rej: dict[str, int] = {}
    for c in chains:
        for s in c["sessions"]:
            for r in s["rejected"]:
                rej[r["type"]] = rej.get(r["type"], 0) + 1
    strat_rej: dict[str, int] = {}
    for c in chains:
        for s in c["sessions"]:
            for k, v in s["strategy_rejections"].items():
                strat_rej[k] = strat_rej.get(k, 0) + v
    liq = {"exit_qty_total": 0, "exit_qty_participation_cap": 0, "exit_qty_fallback_assumed": 0, "fallback_fills": 0,
           "exit_bars_held_for_volume_evidence": 0}
    circ = {"verified_circuit": 0, "excluded_unverified_circuit": 0, "assumption_dependent_circuit": 0,
            "insufficient_circuit_room": 0}
    sig_side = {"long": 0, "short": 0}
    inel_side = {"long": 0, "short": 0}
    breaches = halts = 0
    for c in chains:
        for s in c["sessions"]:
            for k in liq:
                liq[k] += s["liquidity"][k]
            for k in circ:
                circ[k] += s["decisions"]["circuit"][k]
            for k in sig_side:
                sig_side[k] += s["decisions"]["signals_by_side"][k]
                inel_side[k] += s["decisions"]["rules_passed_but_ineligible_by_side"][k]
            breaches += len(s["risk_breaches"])
            halts += len(s["halts"])
    liq["fallback_pct_of_exit_qty"] = 100.0 * liq["exit_qty_fallback_assumed"] / liq["exit_qty_total"] \
        if liq["exit_qty_total"] else 0.0
    stats = trade_stats(closed)
    sample_note = (f"INSUFFICIENT SAMPLE: {len(closed)} closed trade(s) < {MIN_TRADES}; these metrics are not "
                   "meaningful and are no evidence about any strategy" if len(closed) < MIN_TRADES else None)
    labels = list(st["metadata"]["labels"])
    if sample_note:
        labels.insert(0, sample_note)
    if ledger:
        labels.insert(0, f"UNRESOLVED EXPOSURE: {len(ledger)} position(s) left open at a session end; their P&L is "
                         "not realised and not included")
    return {
        "run_id": st["run_id"], "mode": st["mode"], "data_label": st["metadata"]["data_label"],
        "status": st["status"], "labels": labels, "sample_note": sample_note,
        "summary": {
            "initial_equity": initial, "final_equity_realised_basis": initial + realised_net,
            "available_capital_end": sum(c["capital"] for c in chains),
            "locked_capital_unresolved_at_cost": sum(c["locked_capital"] for c in chains),
            "gross_pnl": gross, "net_pnl": realised_net, "transaction_costs": costs,
            "costs_paid_outside_closed_trades": costs - sum(t["costs"] for t in trades),
            "return_pct": 100.0 * realised_net / initial if initial else None,
            **{k: stats[k] for k in ("trades", "win_rate_pct", "profit_factor", "expectancy", "avg_win", "avg_loss",
                                     "max_consecutive_losses", "avg_mae", "avg_mfe")},
            "positions_opened": len(pos), "unresolved_positions": len(ledger),
            "trades_per_day": len(closed) / len(sessions_run) if sessions_run else None,
            "sessions": len(sessions_run),
            "max_drawdown": mdd, "max_drawdown_pct": mdd_pct, **_ratios(rets),
            "exposure_avg_pct": 100.0 * sum(exp) / len(exp) if exp else None,
            "exposure_max_pct": 100.0 * max(exp) if exp else None,
            "time_in_market_pct": 100.0 * sum(1 for _, _, nt in path if nt > 0) / len(path) if path else None},
        "by_side": _breakdown(closed, "side"), "by_strategy": _breakdown(closed, "strategy"),
        "by_symbol": _breakdown(closed, "symbol"), "by_window": _breakdown(closed, "window"),
        "by_chain": {c["id"]: {**trade_stats([p for p in closed if p["chain"] == c["id"]]),
                               "capital_end": c["capital"], "stopped": c["stopped"],
                               "not_run": c.get("not_run", [])} for c in chains},
        "signals": {"by_side": sig_side, "rules_passed_but_ineligible_by_side": inel_side},
        "circuit": {**circ, "trades_dependent_on_circuit_assumption": sum(1 for p in pos if p["circuit_assumed"])},
        "tradability_assumed_trades": sum(1 for p in pos if p["tradability"] == "ASSUMED"),
        "liquidity": liq, "liquidity_fallback_trades": sum(1 for p in pos if p["liquidity_fallback"]),
        "rejections": {"orders_and_gates": rej, "strategy_rules": dict(sorted(strat_rej.items()))},
        "risk": {"post_fill_breaches": breaches, "halts": halts},
        "unresolved": {"positions": ledger, "count": len(ledger),
                       "locked_capital_at_cost": sum(u["locked_capital_at_entry_cost"] for u in ledger),
                       "last_valuation_notional": sum(v["notional"] for v in unres_val),
                       "last_valuation_unrealised": sum(v["unrealised_gross"] for v in unres_val),
                       "label": "valuation at the last known price only: NOT realised, NOT in P&L or return"},
        "monthly": list(months.values()),
        "equity_curve": _thin([[t, eq] for t, eq, _ in path]),
        "drawdown_curve": _thin([[t, dd, pct] for t, dd, pct in ddc]),
        "trade_list": trades, "positions": pos,
        "rejected_list": [dict(r, day=s["day"]) for c in chains for s in c["sessions"] for r in s["rejected"]][:1000],
        "data_quality": [{"day": s["day"], **f} for c in chains for s in c["sessions"] for f in s["data_faults"]]
                        + [{"day": s["day"], "key": k, "reason": v} for c in chains for s in c["sessions"]
                           for k, v in s["input_notes"].items()],
        "metadata": st["metadata"],
        "conventions": __doc__.split("Conventions (stated in every report):")[1].strip(),
    }
