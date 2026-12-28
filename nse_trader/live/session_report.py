"""After-close integrity report for a recorded or synthetic paper session (P5 2026-12-21; consolidated B4
2026-12-22). Read-only: nothing is forced to match and nothing is changed; any mismatch makes the report not ok.

report() sections (integrity):
1. journal      seq contiguous, starts with session_started, ends with session_ended (the chain itself is verified
                once, by the replay check in section 4);
2. decisions    every shadow decision journalled once; every signal ends in exactly one order or one rejection;
3. orders       requested = filled + remaining; fills sum to filled; charge increments sum to the parent-order
                charges recomputed from cumulative quantity and VWAP; terminal states consistent;
4. replay       journal-only replay equals the session state (orders, positions, average prices, stops, targets,
                charges, realised P&L, unresolved quantities, S11);
5. depth        no quote snapshot level consumed beyond max_displayed_participation x displayed quantity.
stop_model_differences() (separate, needs the recorded trades): per position, the live U5 stop path vs the historical
bar rule (reconcile.compare_stop_models); every difference is an EXPECTED category with its explanation or an
UNEXPLAINED mismatch.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from ..execution import costs as CO
from . import journal as J
from . import reconcile as RC

EPS = 1e-6


def report(session) -> dict:
    """session: a finished PaperSession (Mode A)."""
    path = Path(session.journal_path)
    mism, sec = [], {}

    def bad(section, what):
        mism.append({"section": section, "mismatch": what})

    # 1. journal
    recs = J.read(path)["records"]
    sec["journal"] = {"records": len(recs), "events": dict(Counter(r["event"] for r in recs))}
    if [r["seq"] for r in recs] != list(range(1, len(recs) + 1)):
        bad("journal", "seq not contiguous from 1")
    if recs and recs[0]["event"] != "session_started":
        bad("journal", f"first event is {recs[0]['event']}, not session_started")
    if not recs or recs[-1]["event"] != "session_ended":
        bad("journal", "the journal does not end with session_ended")

    # 2. decisions
    dec = [r for r in recs if r["event"] == "decision"]
    seen = Counter((r["data"]["decision_time"], r["data"]["key"]) for r in dec)
    dup = [k for k, n in seen.items() if n > 1]
    if dup:
        bad("decisions", f"decisions journalled more than once: {dup[:5]}")
    sigs = [r for r in dec if r["data"]["signal"]]
    outcome = defaultdict(list)
    for r in recs:
        if r["event"] in ("order_created", "signal_rejected") and r["data"].get("intent_id") and \
                str(r["data"].get("order_id", "entry|")).startswith("entry|"):
            outcome[r["data"]["intent_id"]].append(r["event"])
    from ..portfolio import risk as K
    for r in sigs:
        iid = K.intent_id(session.sid, r["data"]["key"], datetime.fromisoformat(r["data"]["decision_time"]))
        if len(outcome.get(iid, [])) != 1:
            bad("decisions", f"signal {iid}: outcomes {outcome.get(iid, [])} (need exactly one)")
    sec["decisions"] = {"decisions": len(dec), "signals": len(sigs)}

    # 3. orders
    for oid, o in sorted(session.orders.items()):
        if o.requested != o.filled + o.remaining:
            bad("orders", f"{oid}: requested != filled + remaining")
        if sum(f["qty"] for f in o.fills) != o.filled:
            bad("orders", f"{oid}: fills do not sum to the filled quantity")
        if o.filled:
            want = CO.order_charges(o.action, o.filled, o.turnover / o.filled, session.day, session.ex,
                                    session.ex_ref, session.ex_sha)["total"]
            if abs(sum(f["charges_increment"] for f in o.fills) - want) > EPS:
                bad("orders", f"{oid}: charge increments do not sum to the parent-order charges")
        if (o.state == "filled") != (o.remaining == 0 and o.filled > 0):
            bad("orders", f"{oid}: state {o.state} inconsistent with remaining {o.remaining}")
    sec["orders"] = {"orders": len(session.orders), "fills": sum(len(o.fills) for o in session.orders.values())}

    # 4. replay
    probs, rp = session._reconcile_with_journal()
    for p in probs:
        bad("replay", p)
    end = [r for r in recs if r["event"] == "session_ended"]
    if rp is not None and end:
        unres = end[-1]["data"]["carry"]["unresolved"]
        if unres != {k: p["qty"] for k, p in rp["positions"].items()}:
            bad("replay", f"unresolved quantities {unres} differ from the replay")
    sec["replay"] = None if rp is None else {
        "positions": {k: p["qty"] for k, p in rp["positions"].items()}, "realised_gross": rp["realised_gross"],
        "costs_paid": rp["costs_paid"], "realised_net": rp["realised_net"], "closed": len(rp["closed"])}

    # 5. depth
    frac = session.ex["depth_model"]["max_displayed_participation"]
    shown = {}
    for r in recs:
        if r["event"] in ("fill", "fill_partial"):
            for lv in r["data"]["levels"]:
                shown[(r["key"], r["data"]["snapshot_id"], lv["level"])] = lv["displayed_qty"]
    for (key, sid, side, lvl), used in session.depth.used.items():
        cap = math.floor(frac * shown.get((key, sid, lvl), 0))
        if used > cap:
            bad("depth", f"{key} {sid} {side} level {lvl}: consumed {used} > {cap}")
    sec["depth"] = {"snapshot_levels": len(session.depth.used)}

    return {"ok": not mism, "unexplained": mism, "sections": sec}


def stop_model_differences(session, trades_by_key: dict) -> dict:
    """Live U5 stop path vs the historical bar rule per position. trades_by_key: {key: [(trade time, price)]} as
    recorded. Read-only."""
    recs = J.read(Path(session.journal_path))["records"]
    mism, expected, prot = [], [], []
    finals = defaultdict(dict)
    for r in recs:
        if r["event"] == "candle_final":
            c = r["data"]["candle"]
            finals[r["key"]][c["start"]] = (c, datetime.fromisoformat(r["t_journal"]))
    from .session import cand_from
    for r in recs:
        if r["event"] != "position_opened":
            continue
        key, d = r["key"], r["data"]
        m0 = datetime.fromisoformat(r["t_journal"]).replace(second=0, microsecond=0)
        rows = sorted((datetime.fromisoformat(s), cand_from(c), t) for s, (c, t) in finals[key].items()
                      if datetime.fromisoformat(s) >= m0)
        if not rows:
            continue
        sig = session.signals.get(d["intent_id"], {}).get("decision")
        if sig is None:
            mism.append({"key": key, "mismatch": f"decision for {d['intent_id']} unavailable"})
            continue
        out = RC.compare_stop_models(key=key, entry_price=d["avg_entry"], stop=d["stop"], target=d["target"],
                                     decision=sig, spec=session.spec, policy=session.policy,
                                     bars=[c for _, c, _ in rows], t_final={s: t for s, _, t in rows},
                                     trades=[x for x in trades_by_key.get(key, []) if x[0] >= m0])
        for diff in out["differences"]:
            (mism.append({"key": key, "mismatch": diff["explanation"]}) if diff["kind"] == "unexplained" else
             expected.append({"key": key, "category": diff["kind"], "explanation": diff["explanation"]}))
        prot.append({"key": key, "counts": out["counts"], "historical_exit": out["historical"]["exit"],
                     "live_exit": out["live"]["exit"]})
    expected.append({"category": "fill_price_model",
                     "explanation": "historical fills at the stop / next open with scenario slippage; paper fills at "
                                    "the next S3-qualifying quote (execution@5, depth-aware): never compared as "
                                    "prices"})
    return {"ok": not mism, "unexplained": mism, "expected_differences": expected, "positions": prot,
            "categories": dict(Counter(e["category"] for e in expected))}
