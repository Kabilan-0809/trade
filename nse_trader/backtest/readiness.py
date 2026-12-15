"""Dataset readiness gate for real historical backtests (Phase 6, gate version 2).

A successful download journal is NOT proof of integrity. Before any real historical run the gate must
pass every check, in this order (a failed acquisition-completion check stops the gate before any heavy
read of the dataset, so an incomplete or running acquisition is never scanned):

 1. acquisition_complete    every instrument complete (or no data in range), no pending / in-progress /
                            failed / validation-failed unit, the latest run ended, no torn journal line
 2. manifest                manifest readable, self-checksum valid, provenance fields present
 3. checksums               every shard file of every validated unit exists with its recorded size and
                            SHA-256; every raw response file exists and its content matches its SHA-256
 4. files_readable          every shard re-read with its per-session checksums (no corrupt file)
 5. instrument_coverage     per instrument: state, first / last session, sessions, eligible sessions
 6. date_coverage           reference-index sessions; per instrument, reference sessions with no data
 7. duplicate_timestamps    1-minute bars strictly increasing, one per minute, all 1-minute (ALL sessions)
 8. ohlc                    every 1-minute bar of every ELIGIBLE session sane (low <= open/close <= high,
                            low > 0, volume >= 0). A session that is already excluded passes this check only
                            if its exclusion is verified with reason INVALID_OHLC (see 9); any other invalid
                            OHLC fails
 9. excluded_sessions       every excluded session has instrument, date, status "excluded", machine-readable
                            reason code(s) and an audit reference (journal line, unit, shard file and
                            SHA-256); a missing or unclassifiable reason fails; the journal session summary
                            agrees with the checksummed shard validation record for EVERY session (eligible
                            and excluded), so tampering with exclusion metadata fails the gate
10. aggregation_1m_5m       stored 5-minute bars equal the 5-minute bars derived again from stored 1-minute
                            bars (prices and volume) (ALL sessions)
11. corporate_action_review every exception (unexplained gap, quarantine, identity change, unresolved
                            corporate action, validation failure, basis) acknowledged in a HUMAN review file
                            runtime/backtest/dataset_review/<version>.json; excluded sessions stay excluded
12. provenance              dataset version, provider, API, price and volume basis, creation time
13. survivorship_warning    the manifest declares the survivorship basis; the warning is attached

Exclusions are derived from the journal and the anomaly register only (`derive_exclusions`), so the
historical source re-derives them and refuses a report whose exclusion list differs. The report carries a
fingerprint (manifest checksum, journal file SHA-256, review SHA-256, anomaly register SHA-256); the
historical source refuses a report whose fingerprint no longer matches. The gate only reads; it never
repairs or rewrites a downloaded file.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from .. import acquisition as A
from ..marketdata.datasets import Dataset, DatasetError, derive, file_sha256
from ..marketdata import session_rules as SR
from ..marketdata.history import COMPLETE, EMPTY, INCOMPLETE, INVALID, CacheError
from .data import ELIGIBILITY_WARNING, SURVIVORSHIP_WARNING

GATE_VERSION = 5
CHECKS = ("acquisition_complete", "manifest", "checksums", "files_readable", "instrument_coverage",
          "date_coverage", "duplicate_timestamps", "ohlc", "excluded_sessions", "aggregation_1m_5m",
          "corporate_action_review", "provenance", "survivorship_warning")
REVIEW_DECISIONS = ("exclude", "accept_as_is")

# Machine-readable reason codes and the per-session rules live in marketdata.session_rules (shared with
# `acquire status` and the historical source).
REASON_CODES, NOT_TRADEABLE_CODES = SR.REASON_CODES, SR.NOT_TRADEABLE_CODES
ANOMALY_CODES = SR.ANOMALY_CODES
problem_code = SR.problem_code


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def fingerprint(ds: Dataset, review: dict | None, anomalies: dict) -> str:
    j = ds.root / "journal.jsonl"
    return _sha({"manifest": ds.manifest()["manifest_sha256"],
                 "journal": file_sha256(j) if j.exists() else None,
                 "review": _sha(review) if review else None,
                 "anomalies": _sha(anomalies)})


def exception_id(e: dict) -> str:
    return "|".join(str(e.get(k, "")) for k in ("type", "symbol", "date", "month"))


def derive_exclusions(ds: Dataset, anomalies: dict, records: list[dict] | None = None) -> dict:
    """Excluded and not-tradeable sessions of the validated units, from the journal, the anomaly register and
    the instruments' official daily closes (a few 1-minute shards are read only to cross-check official closes
    behind large gaps). Every instrument, index included. The historical source re-derives this and compares.
    {"records", "not_tradeable", "defects", "eligible", "sessions", "annotations", "regular_reference"}."""
    man = ds.manifest()
    if records is None:
        records, torn = ds.journal()
        if torn:
            raise DatasetError(f"{torn} unreadable journal line(s): exclusions cannot be derived")
    line_of, units = {}, {}
    for i, r in enumerate(records):
        if r.get("event") == "unit":
            line_of[(r["key"], r["month"])] = i + 1
            units[(r["key"], r["month"])] = r
    units = {k: r for k, r in units.items() if r.get("status") == "validated"}
    an_sha = _sha(anomalies)
    by_key: dict[str, dict] = {}
    basis: dict[str, set] = {}
    for (k, m), r in units.items():
        basis.setdefault(k, set()).add(r.get("basis_date"))
        for d, s in r["sessions"].items():
            by_key.setdefault(k, {})[d] = (s, (k, m))
    ref = man["reference_instrument"]
    ref_sum = {d: v[0] for d, v in by_key.get(ref, {}).items()}
    special_days = SR.special_reference_days(ds, ref, ref_sum)
    regular = sorted(d for d, s in ref_sum.items() if SR.reference_kind(s) == "regular")
    special = sorted(d for d, s in ref_sum.items() if SR.reference_kind(s) == "special")
    calendar = sorted(set(regular) | set(special_days))
    pc_sources: dict[str, int] = {}
    out, nt, defects, notes, eligible, total, specials = [], [], [], [], 0, 0, []
    for inst in man["instruments"]:
        k = inst["instrument_key"]
        sess = {d: v[0] for d, v in by_key.get(k, {}).items()}
        off = SR.OfficialCloses(ds, k, inst["symbol"], anomalies) if inst.get("kind") != "index" else None
        cls = SR.classify_instrument(inst, sess, anomalies, basis_unverified=len(basis.get(k, ())) > 1, official=off,
                                     special_days=special_days)
        if off is not None:          # gate v5: the strategy's previous-close reference decides tradeability too
            pcr = SR.apply_previous_close_rule(cls, sess, calendar, special_days, off)
            defects += pcr["defects"]
            for src_, n in pcr["sources"].items():
                pc_sources[src_] = pc_sources.get(src_, 0) + n
        for d in sorted(sess):
            s, uk = by_key[k][d]
            rec = cls[d]
            total += 1
            if rec.get("reference") is not None:
                specials.append({"key": k, "symbol": inst["symbol"], "date": d, **rec["reference"]})
            if s.get("s") not in (COMPLETE, INCOMPLETE, INVALID, EMPTY):
                defects.append(f"{k} {d}: unknown session status {s.get('s')!r}")
            if rec["annotations"]:
                notes.append({"key": k, "symbol": inst["symbol"], "date": d, "annotations": rec["annotations"],
                              "gap": rec["gap"]})
            if not rec["codes"] and not rec["not_tradeable"] and not rec["defects"]:
                eligible += 1
                continue
            unit = units[uk]
            f1 = (unit.get("files") or {}).get("1m") or {}
            audit = {"journal": "journal.jsonl", "journal_line": line_of.get(uk), "unit": f"{uk[0]}|{uk[1]}",
                     "unit_recorded_at": unit.get("at"), "shard": f1.get("file"), "shard_sha256": f1.get("sha256")}
            codes = rec["codes"]
            if any(c in ANOMALY_CODES for c in codes) or rec["not_tradeable"] or rec["event"]:
                audit["anomaly_register_sha256"] = an_sha
            if "UNEXPLAINED_GAP" in codes:
                audit["gap_rule_max_pct"] = SR.gap_limit(anomalies)
                audit["gap"] = rec["gap"]
            if rec["warmup_from"]:
                audit["warmup_event_date"] = rec["warmup_from"]
            bad = list(rec["defects"])
            if not codes and not rec["not_tradeable"]:
                bad.append("no machine-readable exclusion reason")
            missing_ref = [x for x in ("journal_line", "unit_recorded_at", "shard", "shard_sha256") if not audit[x]]
            if missing_ref:
                bad.append(f"audit reference incomplete ({', '.join(missing_ref)})")
            defects += [f"{k} {d}: {b}" for b in bad]
            base = {"key": k, "symbol": inst["symbol"], "kind": inst.get("kind", "equity"), "date": d,
                    "session_status": s.get("s"), "reasons": rec["reasons"], "audit": audit}
            if codes or not rec["not_tradeable"]:
                out.append(base | {"status": "excluded", "codes": codes})
            else:
                nt.append(base | {"status": "not_tradeable", "codes": rec["not_tradeable"]})
    return {"previous_close_sources": dict(sorted(pc_sources.items())), "records": out, "not_tradeable": nt, "defects": defects, "eligible": eligible, "sessions": total,
            "annotations": notes, "regular_reference": regular, "special_reference": special,
            "special_days": special_days, "special_closes": specials}


def _check(name, passed, detail, **kw) -> dict:
    return {"check": name, "passed": bool(passed), "status": "passed" if passed else "failed", "detail": detail, **kw}


def _not_run(name, why) -> dict:
    return {"check": name, "passed": False, "status": "not_run", "detail": why}


def evaluate(ds: Dataset, anomalies: dict, review: dict | None, now: datetime, *, max_listed: int = 200) -> dict:
    checks: list[dict] = []
    rep = {"gate_version": GATE_VERSION, "dataset_version": ds.version, "evaluated_at": now.isoformat(timespec="seconds"),
           "warnings": [SURVIVORSHIP_WARNING, ELIGIBILITY_WARNING], "checks": checks, "passed": False,
           "review": review}
    # 1. completion (journal and status only; no shard is opened)
    try:
        st = A.status(ds, anomalies, with_storage=False)
    except (DatasetError, KeyError, ValueError) as e:
        checks.append(_check("acquisition_complete", False, f"status unavailable: {e}"))
        checks += [_not_run(c, "acquisition completion not established") for c in CHECKS[1:]]
        return rep
    tot = st["totals"]
    rows = [r for r in st["instruments"] if r["kind"] != "index"]
    bad_state = [f"{r['symbol']}: {r['state']}" for r in st["instruments"]
                 if r["state"] not in ("complete", "no_data_in_range")]
    last_run = st["runs"][-1] if st["runs"] else None
    problems = []
    if bad_state:
        problems.append(f"{len(bad_state)} instrument(s) not complete (e.g. {', '.join(bad_state[:3])})")
    if tot.get("units_failed_latest") or tot.get("units_validation_failed"):
        problems.append(f"failed units {tot.get('units_failed_latest', 0)}, validation failures "
                        f"{tot.get('units_validation_failed', 0)}")
    if not last_run or last_run["state"] != "ended":
        problems.append("the latest acquisition run has not ended (running or interrupted)")
    if st["journal_unreadable_lines"]:
        problems.append(f"{st['journal_unreadable_lines']} unreadable journal line(s)")
    checks.append(_check("acquisition_complete", not problems, "; ".join(problems) or
                         f"{len(rows)} instruments complete; latest run ended {last_run['last_record_at']}",
                         totals=tot))
    if problems:
        checks += [_not_run(c, "acquisition not complete: heavy verification not started") for c in CHECKS[1:]]
        return rep
    # 2. manifest
    try:
        man = ds.manifest()
        need = ("dataset_version", "provider", "api", "price_basis", "volume_basis", "requested_range",
                "instruments", "universe", "created_at", "reference_instrument")
        miss = [k for k in need if k not in man]
        checks.append(_check("manifest", not miss, "manifest checksum valid" + (f"; missing {miss}" if miss else "")))
    except DatasetError as e:
        checks.append(_check("manifest", False, str(e)))
        checks += [_not_run(c, "manifest invalid") for c in CHECKS[2:]]
        return rep
    records, _ = ds.journal()
    units = {k: r for k, r in ds.unit_state(records).items() if r.get("status") == "validated"}
    # 3. checksums + 4. readable
    bad_sum, bad_read = [], []
    for (key, month), r in sorted(units.items()):
        for iv, f in sorted(r.get("files", {}).items()):
            p = ds.root / f["file"]
            if not p.exists():
                bad_sum.append(f"{f['file']}: missing")
            elif p.stat().st_size != f["bytes"] or file_sha256(p) != f.get("sha256"):
                bad_sum.append(f"{f['file']}: size or SHA-256 mismatch")
        raw = r.get("raw") or {}
        rp = ds.root / raw.get("file", "")
        if not raw.get("file") or not rp.exists():
            bad_sum.append(f"raw {raw.get('file')}: missing")
        else:
            try:
                if hashlib.sha256(gzip.decompress(rp.read_bytes())).hexdigest() != raw.get("sha256"):
                    bad_sum.append(f"raw {raw['file']}: content SHA-256 mismatch")
            except OSError as e:
                bad_sum.append(f"raw {raw['file']}: unreadable ({type(e).__name__})")
        cache = ds.cache(month)
        for n in (1, 5, 15):
            try:
                if cache.path(key, n).exists():
                    cache.load(key, n)
            except CacheError as e:
                bad_read.append(str(e))
    checks.append(_check("checksums", not bad_sum, f"{len(bad_sum)} problem(s)" if bad_sum else
                         f"{len(units)} units: shard and raw checksums verified", problems=bad_sum[:max_listed]))
    checks.append(_check("files_readable", not bad_read, f"{len(bad_read)} unreadable shard(s)" if bad_read else
                         "every shard re-read with its session checksums", problems=bad_read[:max_listed]))
    # 5. instrument coverage
    cov = [{k: r.get(k) for k in ("symbol", "instrument_key", "state", "first_session", "last_session", "sessions",
                                  "backtest_eligible_sessions", "missing_minutes", "missing_sessions")} for r in rows]
    no_data = [c["symbol"] for c in cov if not c["sessions"]]
    checks.append(_check("instrument_coverage", True, f"{len(cov)} instruments; {len(no_data)} without data in range",
                         instruments=cov))
    # exclusions and tradeability (journal + anomaly register + official closes), verified against the shards below
    exd = derive_exclusions(ds, anomalies, records)
    excluded = {(e["key"], e["date"]): e for e in exd["records"]}
    # 6. date coverage: REGULAR reference-index sessions (special sessions such as Muhurat or a budget Saturday are
    # not backtest sessions: they would otherwise sit inside every rolling lookback window as an empty session)
    ref_sessions = exd["regular_reference"]
    by_key: dict[str, dict] = {}
    for (k, m), r in units.items():
        by_key.setdefault(k, {}).update(r["sessions"])
    gaps = []
    for c in cov:
        have = {d for d, s in by_key.get(c["instrument_key"], {}).items() if s.get("b")}
        if c["first_session"]:
            span = [d for d in ref_sessions if c["first_session"] <= d <= c["last_session"]]
            missing = [d for d in span if d not in have]
            if missing:
                gaps.append({"symbol": c["symbol"], "missing_sessions": len(missing), "first": missing[0],
                             "last": missing[-1]})
    checks.append(_check("date_coverage", bool(ref_sessions), f"{len(ref_sessions)} regular reference sessions "
                         f"{ref_sessions[0] if ref_sessions else '-'}..{ref_sessions[-1] if ref_sessions else '-'} "
                         f"({len(exd['special_reference'])} special session(s) not counted); "
                         f"{len(gaps)} instrument(s) with regular sessions missing inside their own range (reported, "
                         "not filled)", reference_sessions=ref_sessions, special_sessions=exd["special_reference"],
                         instrument_gaps=gaps[:max_listed]))
    rep["date_coverage"] = {"reference_sessions": ref_sessions, "special_sessions": exd["special_reference"]}
    sym = {i["instrument_key"]: i["symbol"] for i in man["instruments"]}
    # 7-10. per-session bar audits (1-minute shards; 5-minute re-derivation)
    dup, agg, unaudited, mismatch = [], [], [], []
    ohlc_eligible, ohlc_excluded, ohlc_unverified = [], [], []
    for (key, month), r in sorted(units.items()):
        cache = ds.cache(month)
        for d in sorted(r["sessions"]):
            day = date.fromisoformat(d)
            js = r["sessions"][d]
            try:
                bars, sess = cache.bars(key, 1, day)
                stored5, _ = cache.bars(key, 5, day)
            except CacheError as e:          # corrupt or unreadable shard: the session cannot be audited
                unaudited.append(f"{key} {d}: {e}")
                continue
            # the journal summary must agree with the checksummed shard validation record (every session)
            if sess is None:
                mismatch.append(f"{key} {d}: in the journal but not in the 1-minute shard")
            else:
                sp = (sess.get("validation") or {}).get("problems") or []
                if sess.get("status") != js.get("s") or (js.get("p") or []) != sp[:3]:
                    mismatch.append(f"{key} {d}: journal summary (status {js.get('s')}, problems "
                                    f"{js.get('p') or []}) differs from the shard (status {sess.get('status')}, "
                                    f"problems {sp[:3]})")
            starts = [b.start for b in bars]
            if any(b2 <= b1 for b1, b2 in zip(starts, starts[1:])) or any(b.interval_minutes != 1 for b in bars):
                dup.append(f"{key} {d}")
            bad = [b for b in bars if not b.is_sane()]
            ex = excluded.get((key, d))
            if bad:
                item = {"key": key, "symbol": sym.get(key), "date": d, "invalid_bars": len(bad),
                        "first_invalid": bad[0].start.strftime("%H:%M")}
                if ex is None:
                    ohlc_eligible.append(item)
                else:
                    shard_has = sess is not None and sess.get("status") == INVALID and any(
                        problem_code(p) == "INVALID_OHLC" for p in (sess.get("validation") or {}).get("problems", []))
                    if "INVALID_OHLC" in ex["codes"] and shard_has:
                        ohlc_excluded.append(item | {"codes": ex["codes"], "audit": ex["audit"]})
                    else:
                        ohlc_unverified.append(item | {"codes": ex["codes"], "why": "excluded, but not verifiably "
                                                       "for INVALID_OHLC (journal reason or shard validation record)"})
            elif ex is not None and "INVALID_OHLC" in ex["codes"]:
                mismatch.append(f"{key} {d}: INVALID_OHLC recorded but every stored bar is valid")
            mine, note = derive(bars, 5)
            row = lambda b: (b.start, b.open, b.high, b.low, b.close, b.volume)     # noqa: E731
            if [row(b) for b in mine] != [row(b) for b in stored5] or not note["volume_conserved"]:
                agg.append(f"{key} {d}")
        cache.forget(key)        # bounded memory: a full dataset is far larger than RAM
    na = f"; {len(unaudited)} session(s) not audited (unreadable shard)" if unaudited else ""
    checks.append(_check("duplicate_timestamps", not dup and not unaudited, (f"{len(dup)} session(s) with duplicate "
                         "or unordered 1-minute timestamps" if dup else "no duplicate or unordered 1-minute timestamp")
                         + na, problems=dup[:max_listed], unaudited=unaudited[:max_listed]))
    ohlc_ok = not ohlc_eligible and not ohlc_unverified and not unaudited
    parts = [f"{len(ohlc_eligible)} eligible session(s) with invalid OHLC" if ohlc_eligible else
             f"{exd['eligible']} eligible session(s): every 1-minute bar has valid OHLC and volume"]
    if ohlc_excluded:
        parts.append(f"{len(ohlc_excluded)} excluded session(s) with invalid OHLC, each verified as excluded "
                     "with INVALID_OHLC (not used by any backtest)")
    if ohlc_unverified:
        parts.append(f"{len(ohlc_unverified)} excluded session(s) with invalid OHLC whose exclusion is not verified "
                     "as INVALID_OHLC")
    checks.append(_check("ohlc", ohlc_ok, "; ".join(parts) + na, eligible_invalid=ohlc_eligible[:max_listed],
                         excluded_invalid_verified=ohlc_excluded[:max_listed],
                         excluded_invalid_unverified=ohlc_unverified[:max_listed],
                         counts={"eligible_invalid": len(ohlc_eligible), "excluded_invalid_verified": len(ohlc_excluded),
                                 "excluded_invalid_unverified": len(ohlc_unverified)}))
    ex_ok = not exd["defects"] and not mismatch and not unaudited
    by_code = Counter(c for e in exd["records"] for c in e["codes"])
    nt_code = Counter(c for e in exd["not_tradeable"] for c in e["codes"])
    checks.append(_check("excluded_sessions", ex_ok, (
        f"{len(exd['records'])} excluded and {len(exd['not_tradeable'])} not-tradeable session(s), each with status, "
        f"reason code(s) and audit reference; "
        f"journal and shard validation records agree for all {exd['sessions']} sessions" if ex_ok else
        f"{len(exd['defects'])} exclusion defect(s) (missing or unverifiable reason / reference); "
        f"{len(mismatch)} journal-shard metadata mismatch(es)" + na),
        defects=exd["defects"][:max_listed], metadata_mismatch=mismatch[:max_listed],
        excluded_by_code=dict(sorted(by_code.items())), not_tradeable_by_code=dict(sorted(nt_code.items()))))
    rep["session_counts"] = {"total": exd["sessions"], "eligible": exd["eligible"], "excluded": len(exd["records"]),
                             "not_tradeable": len(exd["not_tradeable"]),
                             "excluded_by_code": dict(sorted(by_code.items())),
                             "not_tradeable_by_code": dict(sorted(nt_code.items()))}
    checks.append(_check("aggregation_1m_5m", not agg and not unaudited, (f"{len(agg)} session(s) where stored "
                         "5-minute bars differ from bars derived from stored 1-minute bars" if agg else
                         "stored 5-minute bars equal the re-derived bars; volume conserved") + na,
                         problems=agg[:max_listed]))
    # 11. corporate-action / anomaly review (human file)
    exc = st["exceptions"]
    for c in anomalies.get("unresolved_corporate_actions", []):
        exc = exc + [{"type": "unresolved_corporate_action", "symbol": c["symbol"], "date": c["ex_date"],
                      "detail": c.get("type")}]
    ids = sorted({exception_id(e) for e in exc})
    if review is None:
        checks.append(_check("corporate_action_review", False, f"no human review file for {len(ids)} exception(s) "
                             f"(runtime/backtest/dataset_review/{ds.version}.json)", exceptions=exc[:max_listed]))
    else:
        dec = review.get("decisions", {})
        missing = [i for i in ids if dec.get(i) not in REVIEW_DECISIONS]
        meta_ok = review.get("dataset_version") == ds.version and review.get("reviewed_by") and review.get("reviewed_at")
        checks.append(_check("corporate_action_review", meta_ok and not missing,
                             (f"{len(missing)} exception(s) without a review decision" if missing else
                              f"{len(ids)} exception(s) reviewed by {review.get('reviewed_by')}")
                             + ("" if meta_ok else "; review file lacks dataset_version / reviewed_by / reviewed_at"),
                             unreviewed=missing[:max_listed]))
    # excluded sessions are reported apart from eligible ones; they are always excluded (a review never
    # re-includes data) and the historical source re-derives this list and refuses any difference
    rep["excluded_sessions"] = exd["records"]
    rep["not_tradeable_sessions"] = exd["not_tradeable"]
    # special sessions: reference sessions (official close for the next session's previous close), never
    # strategy sessions; each instrument's special-session close is validated against its last 30 minutes
    rep["special_reference_closes"] = exd["special_closes"]
    # gate v5: previous-close reference of every otherwise usable equity session (the input builder's rule)
    rep["previous_close_references"] = exd["previous_close_sources"]
    rep["annotated_sessions"] = exd["annotations"]
    rep["eligible_sessions"] = {"count": exd["eligible"],
                                "note": "every stored session in neither excluded_sessions (data withheld) nor "
                                        "not_tradeable_sessions (history only); per instrument in instrument_coverage"}
    rep["post_event_warmup_sessions"] = int(anomalies.get("post_event_warmup", {}).get("sessions", 0))
    # 12. provenance, 13. survivorship
    prov = {k: man.get(k) for k in ("dataset_version", "provider", "api", "price_basis", "volume_basis", "created_at",
                                    "requested_range")}
    checks.append(_check("provenance", all(prov.values()), "recorded", provenance=prov))
    surv = (man.get("universe") or {}).get("survivorship")
    checks.append(_check("survivorship_warning", bool(surv), "attached to every report" if surv else
                         "manifest declares no survivorship basis", manifest_text=surv))
    rep["provenance"] = prov
    rep["passed"] = all(c["passed"] for c in checks)
    rep["fingerprint"] = fingerprint(ds, review, anomalies)
    return rep


def review_path(runtime: Path, version: str) -> Path:
    return runtime / "backtest" / "dataset_review" / f"{version}.json"


def report_path(runtime: Path, version: str) -> Path:
    return runtime / "backtest" / "readiness" / f"{version}.json"


def load_review(runtime: Path, version: str) -> dict | None:
    p = review_path(runtime, version)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))
