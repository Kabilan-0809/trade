"""Full-session offline replay: one scan at every decision point of a session.

Decision points: 09:15, 09:20, ... 15:30 IST (every `interval` minutes, open
through close inclusive). Each point runs scan.run_scan exactly as a single
`scan` would and is written atomically to its own file in the run folder, so
a run interrupted at any moment (process killed, machine restarted) resumes
where it stopped and produces the same results:

  <run>/session.json   identity: dataset, date, members, config hash, code version
  <run>/HHMM.json      one point: compact result + SHA-256 digest of the full report
  <run>/summary.json   all points, per-symbol timeline, session digest

A point file is reused on resume only if it parses, belongs to the same
identity and its stored digest of the compact result checks out; otherwise the
point is run again. A run folder with a different identity is refused, never
mixed. Timings are recorded but are not part of any digest (they vary).
Replay datasets only: live data is refused by run_scan itself.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from . import __version__
from .clock import CLOSE, IST, OPEN, Calendar
from .marketdata.replay import ReplayProvider
from .scanner import scan as SC

FORMAT = 1


class SessionReplayError(ValueError):
    pass


class SimulatedInterruption(RuntimeError):
    """Raised by run_session(stop_after=n) to simulate a crash in tests."""


def decision_points(d: date, interval: int = 5) -> list[datetime]:
    t, end = datetime.combine(d, OPEN, IST), datetime.combine(d, CLOSE, IST)
    out = []
    while t <= end:
        out.append(t)
        t += timedelta(minutes=interval)
    return out


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def sha(obj) -> str:
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


def _atomic_write(path: Path, obj) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, sort_keys=True, default=str), encoding="utf-8")
    tmp.replace(path)


def compact_point(rep: dict) -> dict:
    """What a person needs per decision point (the digest covers the full report)."""
    def syms(lst):
        return [r["symbol"] for r in lst]

    def cand(r):
        ind = r.get("indicators", {})
        return {"symbol": r["symbol"], "change_pct": r["price"].get("change_pct_display"),
                "reasons": r["reasons"],
                "values": {k: v["value"] for k, v in ind.items()}}

    return {"as_of": rep["as_of"], "status": rep["status"], "entries_allowed": rep["entries_allowed"],
            "problems": rep["problems"], "phase": rep["phase"], "data_label": rep["data_label"],
            "summary": rep["summary"],
            "top_gainers": [[g["symbol"], g["change_pct"]] for g in rep["top_gainers"]],
            "top_losers": [[g["symbol"], g["change_pct"]] for g in rep["top_losers"]],
            "trending_up": syms(rep["trending_up"]), "trending_down": syms(rep["trending_down"]),
            "sideways": syms(rep["sideways"]),
            "long_candidates": [cand(r) for r in rep["long_candidates"]],
            "short_candidates": [cand(r) for r in rep["short_candidates"]],
            "excluded": {e["symbol"]: e["stages"] for e in rep["excluded"]}}


def identity(rp: ReplayProvider, members: list[dict], d: date, cfg: dict, interval: int) -> dict:
    """Run identity. A reference dataset (--reference) is part of it; without
    one the identity is unchanged from earlier versions (old runs resume)."""
    man = rp.manifest or {}
    ident = {"format": FORMAT, "date": d.isoformat(), "interval_minutes": interval,
            "dataset": {"root": str(rp.cache.root), "kind": rp.cache.kind, "name": man.get("name"),
                        "seed": man.get("seed"), "generator_version": man.get("generator_version"),
                        "end_date": man.get("end_date")},
            "members_sha256": sha(members), "members": len(members),
            "config_version": cfg["version"], "config_sha256": SC.config_hash(cfg),
            "code_version": __version__}
    ref = getattr(rp, "reference", None)
    if ref is not None:
        ident["reference"] = ref.identity()
    return ident


def _load_point(path: Path, ident_sha: str) -> dict | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("identity_sha256") != ident_sha:
        return None
    if doc.get("compact_sha256") != sha(doc.get("compact")) or not doc.get("report_sha256"):
        return None
    return doc


def run_session(members: list[dict], rp: ReplayProvider, d: date, cal: Calendar, cfg: dict,
                run_dir: Path, interval: int = 5, fresh: bool = False,
                stop_after: int | None = None, keep: dict | None = None) -> dict:
    """Run (or resume) every decision point. `keep`, if given, receives the full
    report of each point computed in this call (not of resumed points)."""
    ident = identity(rp, members, d, cfg, interval)
    ident_sha = sha(ident)
    run_dir.mkdir(parents=True, exist_ok=True)
    marker = run_dir / "session.json"
    if marker.exists():
        try:
            old = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = None
        if old != ident and not fresh:
            raise SessionReplayError(f"{run_dir} holds a different replay run; use a new folder or fresh=True")
    if fresh:
        for f in run_dir.glob("*.json*"):
            f.unlink()
    _atomic_write(marker, ident)
    for leftover in run_dir.glob("*.tmp"):           # a write interrupted before replace()
        leftover.unlink()

    points, done_now = [], 0
    started = time.perf_counter()
    for t in decision_points(d, interval):
        path = run_dir / f"{t:%H%M}.json"
        was_present = path.exists()
        existing = None if fresh else _load_point(path, ident_sha)
        if existing is not None:
            points.append(dict(existing, how="resumed"))
            continue
        if stop_after is not None and done_now >= stop_after:
            raise SimulatedInterruption(f"stopped after {done_now} new point(s)")
        timings: dict = {}
        try:
            rep = SC.run_scan(members, rp.cache, rp, t, cal, cfg, timings)
            compact = compact_point(rep)
            report_sha = sha(rep)
            if keep is not None:
                keep[t] = rep
        except SC.ScanError as e:
            compact = {"as_of": t.isoformat(timespec="seconds"), "status": "invalid",
                       "entries_allowed": False, "problems": [str(e)],
                       "long_candidates": [], "short_candidates": []}
            report_sha = sha(compact)
        doc = {"identity_sha256": ident_sha, "time": f"{t:%H:%M}", "compact": compact,
               "compact_sha256": sha(compact), "report_sha256": report_sha, "timings": timings}
        _atomic_write(path, doc)
        points.append(dict(doc, how="recomputed_invalid_file" if was_present else "computed"))
        done_now += 1
    return _summary(ident, ident_sha, points, run_dir, time.perf_counter() - started)


def _summary(ident, ident_sha, points, run_dir, wall) -> dict:
    timeline: dict[str, list] = {}
    for p in points:
        c = p["compact"]
        for side in ("long_candidates", "short_candidates"):
            for x in c.get(side, []):
                timeline.setdefault(x["symbol"], []).append([p["time"], side.split("_")[0]])
    statuses: dict[str, int] = {}
    for p in points:
        statuses[p["compact"]["status"]] = statuses.get(p["compact"]["status"], 0) + 1
    totals = [p["timings"].get("total") for p in points if p.get("timings", {}).get("total") is not None]
    summary = {
        "identity": ident, "identity_sha256": ident_sha,
        "data_label": next((p["compact"].get("data_label") for p in points
                            if p["compact"].get("data_label")), None),
        "points": len(points), "statuses": statuses,
        "entries_allowed_points": sum(1 for p in points if p["compact"]["entries_allowed"]),
        "resumed_points": sum(1 for p in points if p.get("how") == "resumed"),
        "recomputed_invalid_files": [p["time"] for p in points if p.get("how") == "recomputed_invalid_file"],
        "session_sha256": sha([[p["time"], p["report_sha256"]] for p in points]),
        "candidate_timeline": dict(sorted(timeline.items())),
        "per_point": [{"time": p["time"], "status": p["compact"]["status"],
                       "entries_allowed": p["compact"]["entries_allowed"],
                       "long": [x["symbol"] for x in p["compact"].get("long_candidates", [])],
                       "short": [x["symbol"] for x in p["compact"].get("short_candidates", [])],
                       "report_sha256": p["report_sha256"]} for p in points],
        "timing_seconds": {"computed_points": len(totals),
                           "scan_mean": sum(totals) / len(totals) if totals else None,
                           "scan_max": max(totals) if totals else None,
                           "wall_this_run": wall},
    }
    _atomic_write(run_dir / "summary.json", summary)
    return summary
