"""Carry-over classification between paper sessions (paper_safety@2; P5 review decisions, 2026-12-22).

Each position open at the end of the previous session gets exactly one state, by precedence:
- INCONSISTENT     checkpoint unreadable, foreign or not on the journal's last record; journal chain broken; replay
                   failed; duplicate order, entry intent or fill; or the checkpoint differs from journal-only replay;
- EXIT_OUTSTANDING an exit order for it is still open (working / partial) or was declared UNKNOWN and never settled;
- UNCERTAIN        the records agree, but its quantity and price were never verified at a clean session end (the
                   session ended in the emergency state, or has no session-end checkpoint);
- CARRIED_RECONCILED otherwise. An exit closed at session end as `unresolved` is a known terminal state: its remainder
                   is carried and the new exit names it (`replaces_order_id`).
Valuation status (D13) is NOT part of any state. A blocked state is inherited by the next session until the user
accepts the position in a verified review report (live/fault_ack.py); only UNCERTAIN and EXIT_OUTSTANDING can be
accepted, with quantities and prices from journal-only replay. Nothing here deletes, flattens or invents anything.
"""
from __future__ import annotations

from pathlib import Path

from . import checkpoint as CK
from . import journal as J
from . import replay as RP

RECONCILED, UNCERTAIN, INCONSISTENT, EXIT_OUTSTANDING = ("CARRIED_RECONCILED", "UNCERTAIN", "INCONSISTENT",
                                                         "EXIT_OUTSTANDING")
PRECEDENCE = (INCONSISTENT, EXIT_OUTSTANDING, UNCERTAIN, RECONCILED)
BLOCKED = (INCONSISTENT, EXIT_OUTSTANDING, UNCERTAIN)
ACCEPTABLE = (UNCERTAIN, EXIT_OUTSTANDING)
OPEN_ORDER_STATES = ("working", "partial")


def compare_positions(book_pos: dict, rp_pos: dict) -> list[str]:
    out = []
    if set(book_pos) != set(rp_pos):
        out.append(f"positions differ: checkpoint/state {sorted(book_pos)} vs journal {sorted(rp_pos)}")
    for k in sorted(set(book_pos) & set(rp_pos)):
        p, r = book_pos[k], rp_pos[k]
        if (p["qty"], p["stop"], p["target"]) != (r["qty"], r["stop"], r["target"]) or \
                abs(p["entry_price"] - r["avg_entry"]) > 1e-9 or \
                abs(p["entry_costs_open"] - r["entry_costs_open"]) > 1e-6:
            out.append(f"{k}: qty/avg/stop/target/costs differ from the journal replay")
    return out


def compare_state(*, positions: dict, orders: dict, realised_gross: float, costs_paid: float, s11: bool,
                  rp: dict) -> list[str]:
    """State vs journal-only replay. orders: {id: {kind, requested, filled, state, charges, consecutive_expired}}."""
    out = list(rp.get("uniqueness") or [])
    out += compare_positions(positions, rp["positions"])
    for oid, o in sorted(orders.items()):
        r = rp["orders"].get(oid)
        if r is None or (r["requested"], r["filled"], r["state"]) != (o["requested"], o["filled"], o["state"]) or \
                abs(r["charges"] - o["charges"]) > 1e-6 or \
                (o["kind"] == "exit" and r["consecutive_expired"] != o["consecutive_expired"]):
            out.append(f"order {oid}: state differs from the journal replay")
    extra = set(rp["orders"]) - set(orders)
    if extra:
        out.append(f"journal has orders unknown to the state: {sorted(extra)}")
    if abs(rp["realised_gross"] - realised_gross) > 1e-6 or abs(rp["costs_paid"] - costs_paid) > 1e-6:
        out.append("realised P&L or charges differ from the journal replay")
    if rp["s11"] != bool(s11):
        out.append("S11 state differs from the journal replay")
    return out


def _orders_from_body(body: dict) -> dict:
    return {i: {"kind": o["kind"], "requested": o["requested"], "filled": o["filled"], "state": o["state"],
                "charges": o["charges_booked"], "consecutive_expired": o["consecutive_expired"]}
            for i, o in body["orders"].items()}


def _first_record(path: Path) -> dict | None:
    try:
        recs = J.read(Path(path), limit=1)["records"]
    except (OSError, ValueError, KeyError):
        return None
    return recs[0] if recs else None


def classify(checkpoint_path: Path, journal_path: Path, *, accepted: dict | None = None) -> dict:
    """The previous session's final checkpoint and journal -> one state per carried position.
    accepted: {key: {...journal values...}} from a VERIFIED review report bound to these files (see
    fault_ack.acceptance); only UNCERTAIN / EXIT_OUTSTANDING positions whose values still equal the journal replay
    become CARRIED_RECONCILED (user_accepted)."""
    glob_bad, recon_bad, notes = [], [], []
    body, sha, rp = None, None, None
    ck_ok = j_ok = True
    try:
        ck = CK.read(Path(checkpoint_path))
        body, sha = ck["body"], ck["sha256"]
    except CK.CheckpointError as e:
        ck_ok = False
        glob_bad.append(f"checkpoint: {e}")
    try:
        rp = RP.reconstruct(Path(journal_path))
    except (RP.ReplayError, OSError, KeyError, ValueError, TypeError) as e:
        j_ok = False
        glob_bad.append(f"journal: {e}")
    if rp is not None and rp["uniqueness"]:
        j_ok = False
        glob_bad += [f"journal: {p}" for p in rp["uniqueness"]]
    first = _first_record(journal_path)
    if body is not None and first is not None and body.get("run_id") != first.get("run_id"):
        ck_ok = False
        glob_bad.append("checkpoint belongs to another run than the journal")
    if body is not None and rp is not None and ck_ok and j_ok:
        try:
            if (body["journal_seq"], body["journal_sha"]) != (rp["last_seq"], rp["last_sha"]):
                recon_bad.append(f"the checkpoint (journal seq {body['journal_seq']}) is not on the journal's last "
                                 f"record (seq {rp['last_seq']})")
            recon_bad += compare_state(positions=body["book"]["positions"], orders=_orders_from_body(body),
                                       realised_gross=body["book"]["realised_gross"],
                                       costs_paid=body["book"]["costs_paid"], s11=body["s11"], rp=rp)
        except (KeyError, TypeError, AttributeError) as e:
            recon_bad.append(f"checkpoint incomplete: {type(e).__name__}: {e}")
    per_key_bad = {}
    for p in recon_bad:
        k = p.split(":", 1)[0]
        if body is not None and k in body.get("book", {}).get("positions", {}):
            per_key_bad.setdefault(k, []).append(p)
    global_recon = [p for p in recon_bad if p.split(":", 1)[0] not in per_key_bad]
    emergency = bool(body.get("emergency")) if body is not None else None
    ended = bool(body.get("ended")) if body is not None else False
    inherited = {k: v for k, v in ((rp or {}).get("carried_states") or {}).items()
                 if v.get("state") in BLOCKED and not v.get("user_accepted")}
    book_pos = (body or {}).get("book", {}).get("positions", {}) if isinstance(body, dict) else {}
    rp_pos = (rp or {}).get("positions", {})
    keys = sorted(set(book_pos) | set(rp_pos) | set(inherited))
    states = {}
    for k in keys:
        reasons = {s: [] for s in PRECEDENCE}
        reasons[INCONSISTENT] += glob_bad + global_recon + per_key_bad.get(k, [])
        inh = inherited.get(k)
        if inh is not None:
            reasons[inh["state"]].append(f"inherited from {inh.get('from_day')}: {inh['state']} and never accepted "
                                         "in a verified review report")
        exits = sorted(i for i, o in (rp or {}).get("orders", {}).items() if o["kind"] == "exit" and o["key"] == k)
        for i in exits:
            o = rp["orders"][i]
            if o["state"] in OPEN_ORDER_STATES:
                reasons[EXIT_OUTSTANDING].append(f"exit order {i} still {o['state']} in the journal")
            elif o["unknown"] and o["state"] not in ("filled",):
                reasons[EXIT_OUTSTANDING].append(f"exit order {i} declared UNKNOWN and never settled")
        if body is not None and emergency:
            reasons[UNCERTAIN].append("the session ended in the emergency state: positions UNPROTECTED, never "
                                      "verified at a clean end (never accepted automatically)")
        if body is not None and not ended:
            reasons[UNCERTAIN].append("the previous session has no session-end checkpoint")
        state = next(s for s in PRECEDENCE if s == RECONCILED or reasons[s])
        src = rp_pos.get(k)
        vals = ({"qty": src["qty"], "avg_entry": src["avg_entry"], "stop": src["stop"], "target": src["target"],
                 "entry_costs_open": src["entry_costs_open"], "values_from": "journal_replay"} if src else
                {kk: book_pos[k].get(kk2) for kk, kk2 in (("qty", "qty"), ("avg_entry", "entry_price"),
                                                          ("stop", "stop"), ("target", "target"),
                                                          ("entry_costs_open", "entry_costs_open"))} |
                {"values_from": "checkpoint (journal unavailable)"} if k in book_pos else
                {kk: (inh or {}).get(kk) for kk in ("qty", "avg_entry", "stop", "target", "entry_costs_open")} |
                {"values_from": "inherited carry record"})
        states[k] = dict(vals, key=k, state=state, reasons=reasons[state] or ["final checkpoint and journal replay "
                                                                              "agree; no exit open or UNKNOWN"],
                         replaces_order_id=exits[-1] if exits else (inh or {}).get("replaces_order_id"),
                         from_day=(inh or {}).get("from_day") or (body or {}).get("day"),
                         user_accepted=False)
    acc_problems = []
    for k, a in (accepted or {}).items():
        st = states.get(k)
        why = None
        if st is None:
            why = "not a carried position"
        elif st["state"] not in ACCEPTABLE:
            why = f"state {st['state']} cannot be accepted"
        elif not j_ok or rp is None:
            why = "journal chain or replay not verified"
        elif any(a.get(f) != st.get(f) for f in ("qty", "avg_entry", "stop", "target", "entry_costs_open")):
            why = "accepted values differ from the journal replay"
        if why:
            acc_problems.append(f"{k}: acceptance refused: {why}")
            continue
        st.update(state=RECONCILED, user_accepted=True, accepted_from=a.get("_report"),
                  reasons=[f"accepted by the user in verified review report {a.get('_report')} (was "
                           f"{st['state']}: {'; '.join(st['reasons'])})"])
    bad_states = {k: v["state"] for k, v in states.items() if v["state"] != RECONCILED}
    checks = {
        "checkpoint_verified": (ck_ok and body is not None, "; ".join(p for p in glob_bad if p.startswith(
            ("checkpoint", "the checkpoint"))) or "final checkpoint reads and verifies"),
        "journal_verified": (j_ok, "; ".join(p for p in glob_bad if p.startswith("journal")) or
                             "journal chain verified; replay unique"),
        "journal_reconciled": (ck_ok and j_ok and not recon_bad,
                               "; ".join(recon_bad) or ("not reconcilable: " + "; ".join(glob_bad) if glob_bad else
                                                        "checkpoint equals journal-only replay")),
        "no_unresolved_positions": (not any(s in (INCONSISTENT, EXIT_OUTSTANDING) for s in bad_states.values()),
                                    "; ".join(f"{k}: {s}" for k, s in sorted(bad_states.items())
                                              if s != UNCERTAIN) or "none INCONSISTENT or EXIT_OUTSTANDING"),
        "no_uncertain_position_records": (UNCERTAIN not in bad_states.values(),
                                          "; ".join(f"{k}: UNCERTAIN" for k, s in sorted(bad_states.items())
                                                    if s == UNCERTAIN) or "none UNCERTAIN"),
    }
    day = (body or {}).get("day")
    if day is None and first is not None:
        day = (first.get("data") or {}).get("day")
    return {"ok": body is not None and INCONSISTENT not in bad_states.values() and not glob_bad and
            not global_recon,
            "problems": glob_bad + recon_bad, "acceptance_problems": acc_problems, "states": states,
            "checks": {k: {"ok": bool(v[0]), "reason": v[1]} for k, v in checks.items()},
            "body": body, "replay": rp, "sha256": sha, "day": day,
            "s11_active": (body.get("s11") if body is not None else True), "emergency": emergency, "ended": ended,
            "checkpoint": str(checkpoint_path), "journal": str(journal_path),
            "journal_last_sha": (rp or {}).get("last_sha")}
