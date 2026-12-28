"""Reconstruct paper order and position state from the journal alone (P4). Pure apart from reading the journal.

Only verified records are used (a broken chain stops the replay at the break). Nothing is read from the book:
quantities, average entry prices, stops, targets, charges and realised P&L are recomputed from the fill, stop and
order records with the same accounting rules as portfolio.book (quantity-weighted average entry; entry charges
allocated pro rata to exited shares; charges reduce realised P&L when the order executes).
"""
from __future__ import annotations

from pathlib import Path

from . import journal as J


class ReplayError(ValueError):
    pass


def reconstruct(path: Path) -> dict:
    v = J.verify(Path(path))
    if not v["ok"]:
        raise ReplayError(f"journal chain broken at line {v['bad_line']}: {v['problem']}")
    recs = J.read(Path(path))["records"]
    orders, pos, closed = {}, {}, []
    gross_total, costs_total = 0.0, 0.0
    s11 = False
    problems, intents = [], {}                         # uniqueness of orders, entry intents and fills
    carried_states = {}
    for r in recs:
        ev, d = r["event"], r["data"]
        if ev == "order_created":
            if d["order_id"] in orders:
                problems.append(f"order {d['order_id']} created twice (seq {r['seq']})")
                continue
            if d["kind"] == "entry" and d.get("intent_id") is not None:
                if d["intent_id"] in intents:
                    problems.append(f"intent {d['intent_id']} has two entry orders: {intents[d['intent_id']]} and "
                                    f"{d['order_id']}")
                intents[d["intent_id"]] = d["order_id"]
            orders[d["order_id"]] = {"kind": d["kind"], "key": r.get("key") or d.get("key"),
                                     "requested": d["requested_qty"], "filled": 0, "state": "working", "fills": 0,
                                     "charges": 0.0, "consecutive_expired": 0, "unknown": False}
        elif ev in ("fill", "fill_partial"):
            o = orders.get(d["order_id"])
            if o is None:
                problems.append(f"fill for unknown order {d['order_id']} (seq {r['seq']})")
                continue
            if d.get("fill_no") is not None and d["fill_no"] != o["fills"] + 1:
                problems.append(f"order {d['order_id']}: fill_no {d['fill_no']} out of sequence or duplicated "
                                f"(seq {r['seq']})")
            if o["filled"] + d["qty"] > o["requested"] or d["qty"] <= 0:
                problems.append(f"order {d['order_id']}: fill quantity {d['qty']} exceeds the order (seq {r['seq']})")
            q, px, inc = d["qty"], d["price"], d["charges_increment"]
            o["filled"] += q
            o["fills"] += 1
            o["charges"] += inc
            o["state"] = "filled" if o["filled"] == o["requested"] else "partial"
            o["consecutive_expired"] = 0
            key = o["key"]
            costs_total += inc
            if o["kind"] == "entry":
                p = pos.get(key)
                if p is None:
                    p = pos[key] = {"qty": 0, "avg_entry": 0.0, "entry_costs_open": 0.0, "stop": None,
                                    "target": None, "intent_id": d["intent_id"]}
                p["avg_entry"] = (p["avg_entry"] * p["qty"] + px * q) / (p["qty"] + q)
                p["qty"] += q
                p["entry_costs_open"] += inc
            else:
                p = pos[key]
                gross = (px - p["avg_entry"]) * q
                entry_part = p["entry_costs_open"] * q / p["qty"]
                closed.append({"key": key, "qty": q, "exit_price": px, "avg_entry": p["avg_entry"], "gross_pnl": gross,
                               "costs": entry_part + inc, "net_pnl": gross - entry_part - inc,
                               "remaining_qty": p["qty"] - q})
                gross_total += gross
                p["entry_costs_open"] -= entry_part
                p["qty"] -= q
                if p["qty"] == 0:
                    pos.pop(key)
        elif ev == "position_opened":
            pos[r["key"]].update(stop=d["stop"], target=d["target"])
        elif ev == "stop_updated" and r.get("key") in pos:
            pos[r["key"]]["stop"] = d["stop_to"]
            if "target_to" in d:
                pos[r["key"]]["target"] = d["target_to"]
        elif ev == "target_set" and r.get("key") in pos:
            pos[r["key"]]["target"] = d["target_to"]
        elif ev == "order_cancelled" and d.get("order_id") in orders:
            orders[d["order_id"]]["state"] = "cancelled"
        elif ev == "order_expired" and orders.get(d.get("order_id"), {}).get("kind") == "exit":
            orders[d["order_id"]]["consecutive_expired"] = d["consecutive_expired"]
        elif ev == "exit_status_unknown" and d.get("order_id") in orders:
            orders[d["order_id"]]["unknown"] = True
        elif ev == "carry_loaded":
            carried_states.update(d.get("states") or {})
            if not d.get("ok"):
                continue
            gross_total, costs_total = d.get("book_realised_gross", 0.0), d.get("book_costs_paid", 0.0)
            for k, p in (d.get("positions") or {}).items():
                pos[k] = {"qty": p["qty"], "avg_entry": p["avg_entry"], "entry_costs_open": p["entry_costs_open"],
                          "stop": p["stop"], "target": p["target"], "intent_id": None, "carried": True}
        elif ev == "recovery" and d.get("recovered"):
            for oid in d.get("in_flight_exits_settled") or {}:      # settled by the user's D17 recovery
                if oid in orders:
                    orders[oid]["unknown"] = False
        elif ev == "unresolved" and d.get("order_id") in orders:
            orders[d["order_id"]]["state"] = "unresolved"
        elif ev in ("entry_block_raised",) and d.get("rule") == "S11":
            s11 = True
    for o in orders.values():
        o["remaining"] = o["requested"] - o["filled"]
    return {"orders": orders, "positions": pos, "closed": closed, "realised_gross": gross_total,
            "costs_paid": costs_total, "realised_net": gross_total - costs_total, "s11": s11, "records": len(recs),
            "uniqueness": problems, "carried_states": carried_states, "intents": intents,
            "last_seq": recs[-1]["seq"] if recs else 0, "last_sha": recs[-1]["sha"] if recs else None}
