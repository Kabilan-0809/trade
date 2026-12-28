"""Fault review, acknowledgement and the CRITICAL_FAULT marker (D17 / D18; paper_safety@3, B3, 2026-12-22).

One user action, `paper acknowledge` (the CLI refuses it without an interactive terminal or while a session runs):
1. verify every fault record, every journal given, every earlier acknowledgement and the marker; any problem ->
   refuse: nothing is written and the marker is kept;
2. build the recovery report (faults, journal and checkpoint verification, carried positions and what was and was
   not protected; optional acceptance of UNCERTAIN / EXIT_OUTSTANDING carries at their journal values) and show it;
3. the user's typed confirmation;
4. write the report and then the acknowledgement (atomic, fsync, SHA-256, read back); the acknowledgement names the
   report, the operator (OS user where available) and the time;
5. re-verify that every fault is covered and nothing changed; only then delete the marker.
If any write, check or the deletion fails, the marker stays (or the status check fails) and entries stay blocked.
`ack_status` (next-session preparation and every session start) fails closed unless every fault is covered by a
verified acknowledgement whose report verifies and lists it, and the marker is consistent.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path

from . import carry as CY
from . import checkpoint as CK
from . import journal as J

RECORDS, REPORTS, ACKS = Path("paper/faults"), Path("paper/recovery"), Path("paper/acks")
REPORT_KIND, ACK_KIND = "paper_recovery_report", "paper_fault_acknowledgement"
MARKER_LINE = re.compile(r"^(\S+) (F[1-5]) (\S+\.json)$")


class AckError(ValueError):
    pass


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def fault_records(runtime: Path) -> list[dict]:
    """Every fault record file, identified by name and file SHA-256, with its own verification result."""
    out = []
    folder = Path(runtime) / RECORDS
    for p in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        raw = p.read_bytes()
        rec = {"name": p.name, "file_sha256": hashlib.sha256(raw).hexdigest(), "verified": False, "problem": None,
               "class": None, "condition": None, "detected_at": None}
        try:
            doc = json.loads(raw.decode("utf-8"))
            f = doc["fault"]
            if hashlib.sha256(_canonical(f).encode("utf-8")).hexdigest() != doc["sha256"]:
                raise ValueError("record SHA-256 mismatch")
            rec.update(verified=True, **{"class": f.get("class"), "condition": f.get("condition"),
                                         "detected_at": f.get("detected_at")})
        except (UnicodeDecodeError, ValueError, KeyError, TypeError) as e:
            rec["problem"] = f"fails verification: {type(e).__name__}: {e}"
        out.append(rec)
    return out


def marker_status(runtime: Path, marker: str) -> dict:
    m = Path(runtime) / marker
    st = {"path": str(m), "present": m.exists(), "readable": None, "text": None, "record": None, "problem": None}
    if not st["present"]:
        return st
    try:
        text = m.read_bytes().decode("utf-8").strip()
        mm = MARKER_LINE.match(text)
        if mm is None:
            raise ValueError("unexpected marker content")
        st.update(readable=True, text=text, record=mm.group(3))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        st.update(readable=False, problem=f"marker unreadable or corrupted: {e}")
    return st


def journal_faults(journals) -> list[dict]:
    """Faults journalled without a durable record (fault_record_failed; restart F1 not written), and journals whose
    chain does not verify (their faults cannot be enumerated). Identified as '<run_id>:<seq>'."""
    out = []
    for jp in journals or []:
        jp = Path(jp)
        v = J.verify(jp)
        if not v["ok"]:
            out.append({"id": f"{jp.name}:chain", "event": "journal_chain_broken", "class": None,
                        "problem": f"journal chain broken ({v['problem']}): its faults cannot be enumerated"})
            continue
        for r in J.read(jp)["records"]:
            d = r["data"]
            if r["event"] == "fault_record_failed" or (r["event"] == "fault" and d.get("record_written") is False):
                out.append({"id": f"{r['run_id']}:{r['seq']}", "event": r["event"], "class": d.get("class"),
                            "problem": d.get("problem")})
    return out


def _signed_write(path: Path, kind: str, body: dict) -> str:
    try:
        return CK.write(path, body, kind=kind)
    except CK.CheckpointError as e:
        raise AckError(f"{kind} not durably written: {e}") from None


def read_report(path: Path) -> dict:
    try:
        r = CK.read(Path(path), kind=REPORT_KIND)
    except CK.CheckpointError as e:
        raise AckError(f"review report {Path(path).name} fails verification: {e}") from None
    return {"path": str(path), "sha256": r["sha256"], "report": r["body"]}


def _report_body(runtime: Path, *, marker: str, now: datetime, journal: Path | None, checkpoint: Path | None,
                 accept) -> dict:
    """The recovery report. accept: carried keys the user accepts (UNCERTAIN / EXIT_OUTSTANDING only)."""
    carry = CY.classify(Path(checkpoint), Path(journal)) if journal and checkpoint else None
    accepted = {}
    for key in accept or ():
        if carry is None:
            raise AckError("acceptance needs the previous session's checkpoint and journal")
        st = carry["states"].get(key)
        if st is None:
            raise AckError(f"{key}: not a carried position")
        if st["state"] not in CY.ACCEPTABLE:
            raise AckError(f"{key}: state {st['state']} can never be accepted")
        if not carry["checks"]["journal_verified"]["ok"] or carry["replay"] is None or \
                key not in carry["replay"]["positions"]:
            raise AckError(f"{key}: journal chain or journal-only replay not verified; cannot accept")
        accepted[key] = {f: st[f] for f in ("qty", "avg_entry", "stop", "target", "entry_costs_open",
                                            "replaces_order_id")} | {"was": st["state"], "reasons": st["reasons"]}
    states = {} if carry is None else {k: {f: v[f] for f in ("state", "reasons", "qty", "avg_entry", "stop", "target",
                                                             "entry_costs_open", "replaces_order_id", "from_day")}
                                       for k, v in carry["states"].items()}
    protection = {k: ("managed under carry-over (CARRY_OVER_EXIT at the first qualifying quote)"
                      if v["state"] == CY.RECONCILED else
                      "UNPROTECTED: no automatic exit; " + "; ".join(v["reasons"])) for k, v in states.items()}
    return {"generated_at": now.isoformat(), "fault_records": fault_records(runtime),
            "journal_faults": journal_faults([journal] if journal else []),
            "marker": marker_status(runtime, marker),
            "journal": None if journal is None else {
                "path": str(journal), "verify": J.verify(Path(journal)),
                "last_sha": None if carry is None else carry["journal_last_sha"]},
            "checkpoint": None if checkpoint is None else {"path": str(checkpoint),
                                                          "sha256": None if carry is None else carry["sha256"]},
            "carry": None if carry is None else {"states": states, "checks": carry["checks"],
                                                 "problems": carry["problems"], "emergency": carry["emergency"],
                                                 "ended": carry["ended"], "day": carry["day"]},
            "protection": protection, "accepted": accepted,
            "note": "paper only; nothing here is a fill, and nothing was flattened or discarded"}


def acceptance(report_path: Path, *, checkpoint_sha: str | None, journal_last_sha: str | None) -> dict:
    """{key: values} accepted in a verified report bound to exactly this checkpoint and journal; else AckError."""
    r = read_report(report_path)
    rep = r["report"]
    if (rep.get("checkpoint") or {}).get("sha256") != checkpoint_sha or \
            (rep.get("journal") or {}).get("last_sha") != journal_last_sha:
        raise AckError("the review report is not bound to this checkpoint and journal")
    return {k: dict(v, _report=f"{Path(report_path).name} ({r['sha256'][:12]})") for k, v in rep["accepted"].items()}


def _verified_acks(runtime: Path) -> tuple[set, set, list, list]:
    """(fault records covered, journal faults covered, acknowledgement names, problems)."""
    covered, covered_j, acks, problems = set(), set(), [], []
    folder = Path(runtime) / ACKS
    for p in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            a = CK.read(p, kind=ACK_KIND)["body"]
            r = read_report(Path(a["report"]["path"]))
            if r["sha256"] != a["report"]["sha256"]:
                raise AckError("its report changed after acknowledgement")
            in_rep = {(x["name"], x["file_sha256"]) for x in r["report"]["fault_records"]}
            mine = {(x["name"], x["file_sha256"]) for x in a["fault_records"]}
            if not mine <= in_rep or not set(a["journal_faults"]) <= {x["id"] for x in r["report"]["journal_faults"]}:
                raise AckError("it covers faults its report does not list")
        except (CK.CheckpointError, AckError, KeyError, TypeError, OSError) as e:
            problems.append(f"acknowledgement {p.name} fails verification: {e}")
            continue
        covered |= mine
        covered_j |= set(a["journal_faults"])
        acks.append(p.name)
    return covered, covered_j, acks, problems


def _marker_problems(mk: dict, recs: list) -> list[str]:
    """Problems with a PRESENT marker that no acknowledgement can fix."""
    if not mk["present"]:
        return []
    if not mk["readable"]:
        return [mk["problem"]]
    if not recs:
        return ["marker present without any fault record (inconsistent)"]
    if mk["record"] not in {x["name"] for x in recs}:
        return [f"marker names {mk['record']}, which is not a fault record (inconsistent)"]
    return []


def review_and_acknowledge(runtime: Path, *, marker: str, now: datetime, operator_initiated: bool,
                           session_running: bool, confirm, journal: Path | None = None,
                           checkpoint: Path | None = None, accept=(), operator: str | None = None) -> dict:
    """The single `paper acknowledge` user action (see the module docstring). confirm(report) -> bool shows the
    report and returns the user's typed confirmation. Raises AckError on any refusal; the marker is then kept."""
    if operator_initiated is not True:
        raise AckError("acknowledgement is a user action (interactive terminal)")
    if session_running:
        raise AckError("acknowledgement is refused while a session is running")
    runtime = Path(runtime)
    recs = fault_records(runtime)
    jf = journal_faults([journal] if journal else [])
    mk = marker_status(runtime, marker)
    covered, covered_j, _acks, problems = _verified_acks(runtime)
    problems += [f"fault record {x['name']} {x['problem']}: investigate it; it is never acknowledged blindly"
                 for x in recs if not x["verified"]]
    problems += [f"{x['id']}: {x['problem']}" for x in jf if x["event"] == "journal_chain_broken"]
    problems += _marker_problems(mk, recs)
    if problems:
        raise AckError("refused, marker kept: " + "; ".join(problems))
    report = _report_body(runtime, marker=marker, now=now, journal=journal, checkpoint=checkpoint, accept=accept)
    unack = sorted((x["name"], x["file_sha256"]) for x in recs if (x["name"], x["file_sha256"]) not in covered)
    unack_j = sorted(x["id"] for x in jf if x["id"] not in covered_j)
    if not unack and not unack_j and not mk["present"] and not report["accepted"]:
        raise AckError("nothing to acknowledge: no unacknowledged fault, no marker and no carried position accepted")
    report["to_acknowledge"] = {"fault_records": [n for n, _ in unack], "journal_faults": unack_j}
    if not confirm(report):
        raise AckError("not confirmed; nothing written, marker kept")
    report["operator_confirmed"] = True
    rpath = runtime / REPORTS / f"{now:%Y%m%dT%H%M%S%f}-review.json"
    rsha = _signed_write(rpath, REPORT_KIND, report)
    out = {"report": str(rpath), "report_sha256": rsha, "accepted": report["accepted"], "acknowledgement": None,
           "ack_sha256": None, "operator": operator, "marker_deleted": False}
    if unack or unack_j:
        ack = {"acknowledged_at": now.isoformat(), "operator": operator or "unavailable",
               "report": {"path": str(rpath), "sha256": rsha},
               "fault_records": [{"name": n, "file_sha256": s} for n, s in unack], "journal_faults": unack_j,
               "marker_before": mk["text"]}
        apath = runtime / ACKS / f"{now:%Y%m%dT%H%M%S%f}-ack.json"
        out.update(acknowledgement=str(apath), ack_sha256=_signed_write(apath, ACK_KIND, ack))
    st = ack_status(runtime, marker=marker, journals=[journal] if journal else [])
    left = [x for x in st["problems"] if not x.startswith("every fault is acknowledged, but the marker")]
    if left:
        raise AckError("written, but verification failed; marker kept, entries stay blocked: " + "; ".join(left))
    if mk["present"]:
        try:
            os.remove(runtime / marker)
        except OSError as e:
            raise AckError(f"marker could not be deleted ({e}); entries stay blocked") from None
        out["marker_deleted"] = True
    st = ack_status(runtime, marker=marker, journals=[journal] if journal else [])
    if not st["ok"]:
        raise AckError("after deletion the status check fails; entries stay blocked: " + "; ".join(st["problems"]))
    out["status"] = {"ok": True, "acknowledgements": st["acknowledgements"]}
    return out


def ack_status(runtime: Path, *, marker: str, journals=()) -> dict:
    """Fail-closed acknowledgement check used by next-session preparation and every session start."""
    runtime = Path(runtime)
    recs = fault_records(runtime)
    jf = journal_faults(journals)
    mk = marker_status(runtime, marker)
    covered, covered_j, acks, problems = _verified_acks(runtime)
    unack = [x for x in recs if (x["name"], x["file_sha256"]) not in covered]
    unack_j = [x for x in jf if x["id"] not in covered_j]
    for x in unack:
        problems.append(f"fault record {x['name']} not acknowledged" +
                        ("" if x["verified"] else f" ({x['problem']})"))
    for x in unack_j:
        problems.append(f"journal fault {x['id']} ({x['event']}) not acknowledged: no durable record")
    mp = _marker_problems(mk, recs)
    problems += mp
    if mk["present"] and not mp and not unack and not unack_j:
        problems.append("every fault is acknowledged, but the marker is still present (its deletion failed or was "
                        "interrupted): run paper acknowledge again")
    elif not mk["present"] and unack:
        problems.append("marker missing while faults are unacknowledged (removed without acknowledgement)")
    return {"ok": not problems, "problems": problems, "records": recs, "journal_faults": jf, "marker": mk,
            "acknowledgements": acks, "unacknowledged": [x["name"] for x in unack] + [x["id"] for x in unack_j]}
