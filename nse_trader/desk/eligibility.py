"""Objective instrument eligibility for paper longs (U2 fail closed, D14). Pure decisions over dated evidence files.

Every control must be VERIFIED for today's session. UNKNOWN or stale evidence refuses the entry; it is never assumed.
  series, security_type  Upstox instrument file fetched today at or after 06:30 (existing scanner rule)
  mis                    Upstox MIS file published and fetched today (intraday book)
  suspension             Upstox suspended-instruments file published and fetched today
  surveillance           the exchanges' consolidated indicator file (one file: long- and short-term ASM, GSM, ESM), used
                         only under a permission the user has recorded. A listed stock, a stock missing from the file, or
                         no file at all refuses the entry. No permitted automatic source exists yet (docs/AI_DESK.md 6).
  liquidity, min_price   common@3 values over the previous sessions' daily bars
  circuit                today's price limits, fixed-band stocks only: for a stock with derivatives the limit can be
                         flexed intraday and no verified source exists, so it stays refused (existing blocker B1)
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import date, datetime
from pathlib import Path

from ..scanner import restrictions as R

OK = R.VERIFIED


class EvidenceError(ValueError):
    pass


def folder(runtime: Path) -> Path:
    return Path(runtime) / "desk" / "eligibility"


def _write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


SURVEILLANCE_FILE = re.compile(r"REG1_IND(\d{2})(\d{2})(\d{2})\.csv", re.IGNORECASE)
DATASET = "nse-surveillance-indicators"
NOT_LISTED = 100                                         # the exchanges' code for "not applicable"
MEASURES = {"ASM-LT": range(1, 5), "ASM-ST": range(1, 3), "GSM": range(0, 7), "ESM": range(1, 3)}   # listed stages


def _head(x: str) -> str:
    return re.sub(r"[^a-z0-9]", "", x.lower())


def file_date(name: str) -> date:
    m = SURVEILLANCE_FILE.fullmatch(name)
    if not m:
        raise EvidenceError(f"{name}: expected the exchange's own name REG1_INDddmmyy.csv")
    try:
        return date(2000 + int(m[3]), int(m[2]), int(m[1]))
    except ValueError:
        raise EvidenceError(f"{name}: no valid date in the name") from None


def parse_surveillance(raw: bytes, columns: dict[str, list[str]]) -> dict[str, dict[str, int]]:
    """symbol -> {measure: stage or 100}. Anything not understood refuses the whole file."""
    try:
        rows = [r for r in csv.reader(io.StringIO(raw.decode("utf-8-sig"))) if any(c.strip() for c in r)]
    except (UnicodeDecodeError, csv.Error) as e:
        raise EvidenceError(f"unreadable file: {type(e).__name__}") from None
    head, at = [_head(c) for c in rows[0]] if rows else [], {}
    for name in ("SYMBOL", *MEASURES):
        hit = [i for i, h in enumerate(head) if h in {_head(x) for x in columns[name]}]
        if len(hit) != 1:
            raise EvidenceError(f"{len(hit)} columns match {name} (accepted headings: {', '.join(columns[name])})")
        at[name] = hit[0]
    if len(set(at.values())) != len(at):
        raise EvidenceError("one column matches two measures")
    out = {}
    for n, r in enumerate(rows[1:], 2):
        if len(r) != len(head):
            raise EvidenceError(f"line {n}: {len(r)} values for {len(head)} columns")
        sym, stages = r[at["SYMBOL"]].strip().upper(), {}
        if not sym:
            continue                                     # a security of the other exchange only
        for m, listed in MEASURES.items():
            v = r[at[m]].strip()
            if not v.isdigit() or (int(v) != NOT_LISTED and int(v) not in listed):
                raise EvidenceError(f"line {n} {sym}: unknown {m} value {v!r}")
            stages[m] = int(v)
        if out.setdefault(sym, stages) != stages:
            raise EvidenceError(f"{sym} appears twice with different stages")
    return out


def import_surveillance(runtime: Path, file: Path, *, permission_id: str | None, registry, columns: dict,
                        universe: set[str], min_coverage_pct: float, previous_session: date, now: datetime,
                        automated: bool) -> dict:
    """One official consolidated indicator file -> today's surveillance evidence. All or nothing.

    Needs a recorded permission for storage and paper trading, and for automated retrieval when no person is involved.
    The file must be today's or the previous session's, cover the universe, and list at least one stock per measure."""
    day = file_date(Path(file).name)
    if day not in (previous_session, now.date()):
        raise EvidenceError(f"the file is dated {day}; needed: {previous_session} (previous session) or {now.date()}")
    for use in ("local_storage", "paper_trading") + (("automated_retrieval",) if automated else ()):
        ok, why = registry.permits(permission_id, use, DATASET, now, data_date=day)
        if not ok:
            raise EvidenceError(f"not permitted ({use}): {why}")
    raw = Path(file).read_bytes()
    rows = parse_surveillance(raw, columns)
    have = universe & set(rows)
    if not universe or len(have) / len(universe) * 100.0 < min_coverage_pct:
        raise EvidenceError(f"only {len(have)} of {len(universe)} universe stocks are in the file "
                            f"(needed: {min_coverage_pct} %): incomplete file")
    counts = {m: sum(r[m] != NOT_LISTED for r in rows.values()) for m in MEASURES}
    empty = [m for m, n in counts.items() if not n]
    if empty:
        raise EvidenceError(f"no stock at all under {', '.join(empty)}: the file is not credible")
    old = json.loads(p.read_text(encoding="utf-8")) if (p := folder(runtime) / f"surveillance-{now.date()}.json"
                                                       ).exists() else {}
    if old.get("format") == 2 and old["file_date"] > day.isoformat():
        raise EvidenceError(f"a newer file ({old['file_date']}) is already imported")
    doc = {"format": 2, "day": now.date().isoformat(), "file_date": day.isoformat(), "file": Path(file).name,
           "sha256": hashlib.sha256(raw).hexdigest(), "imported_at": now.isoformat(timespec="seconds"),
           "permission_id": permission_id, "automated": automated, "listed": counts, "rows_in_file": len(rows),
           "universe_missing": sorted(universe - have), "stages": {s: rows[s] for s in sorted(have)}}
    _write(p, doc)
    return doc


def pick_up(runtime: Path, **kw) -> dict:
    """Automatic step of `desk prepare`: import the newest acceptable file that a permitted delivery (for example a
    licensed SFTP client the user set up) left in runtime/desk/surveillance-inbox/. Nothing is downloaded here."""
    box = Path(runtime) / "desk" / "surveillance-inbox"
    found = []
    for f in box.glob("*") if box.is_dir() else ():
        try:
            found.append((file_date(f.name), f))
        except EvidenceError:
            continue
    if not found:
        raise EvidenceError(f"no REG1_INDddmmyy.csv in {box}")
    return import_surveillance(runtime, max(found)[1], automated=True, **kw)


class Evidence:
    """Today's evidence files, re-read when they change. Missing or foreign-day files simply leave controls UNKNOWN."""

    def __init__(self, runtime: Path):
        self.dir, self._memo = folder(runtime), {}

    def _read(self, name: str, day: date) -> dict | None:
        p = self.dir / f"{name}-{day}.json"
        try:
            stamp = p.stat().st_mtime_ns
            if self._memo.get(p, (None,))[0] != stamp:
                self._memo[p] = (stamp, json.loads(p.read_text(encoding="utf-8")))
            d = self._memo[p][1]
            return d if d.get("day") == day.isoformat() else None
        except (OSError, ValueError):
            return None

    def assess(self, symbol: str, *, book: str, price: float | None, daily: dict | None, rules: dict, policy: dict,
               now: datetime) -> dict:
        day = now.date()
        base = self._read("instruments", day)
        surv = self._read("surveillance", day)
        row = ((base or {}).get("rows") or {}).get(symbol)
        c = []

        def add(name, state, detail):
            c.append({"check": name, "state": state, "detail": detail})

        none = "no instrument evidence for today: run `desk prepare` after 09:00"
        for name in ("series", "security_type", "suspension") + (("mis",) if book == "intraday" else ()):
            add(name, *(row[name] if row else (R.UNKNOWN, none)))
        st = ((surv or {}).get("stages") or {}).get(symbol)
        if surv is None or surv.get("format") != 2:
            add("surveillance", R.UNKNOWN, "no permitted ASM / GSM / ESM evidence for today (docs/AI_DESK.md section 6)")
        elif st is None:
            add("surveillance", R.UNKNOWN, f"the stock is not in {surv['file']}")
        else:
            on = [f"{m} stage {st.get(m)}" for m in MEASURES if st.get(m) != NOT_LISTED]
            add("surveillance", R.BLOCKED if on else OK, "listed: " + ", ".join(on) if on else
                f"on none of the four measures in {surv['file']}")
        if price is None:
            add("min_price", R.UNKNOWN, "no live price")
        else:
            add("min_price", OK if price >= rules["min_price"] else R.BLOCKED, f"{price} vs {rules['min_price']}")
        v = (daily or {}).get("avg_traded_value_20d")
        if v is None or not (daily or {}).get("current"):
            add("liquidity", R.UNKNOWN, "no current daily history")
        else:
            add("liquidity", OK if v >= rules["min_avg_daily_traded_value"] else R.BLOCKED,
                f"20-session mean traded value {v:.0f} vs {rules['min_avg_daily_traded_value']:.0f}")
        lim = (row or {}).get("circuit") or {}
        up, lo = lim.get("upper"), lim.get("lower")
        if not row:
            add("circuit", R.UNKNOWN, none)
        elif lim.get("derivatives") is not False:
            add("circuit", R.UNVERIFIED, "has derivatives: the limit can change intraday and no verified live source "
                                         "exists (blocker B1)")
        elif not (up and lo and price):
            add("circuit", R.UNKNOWN, "today's price limits or the live price are unknown")
        else:
            room = min(up - price, price - lo) / price * 100.0
            add("circuit", OK if room >= policy["circuit_room_pct"] else R.BLOCKED,
                f"{room:.2f} % room inside {lo}-{up}; needs {policy['circuit_room_pct']} %")
        bad = [x for x in c if x["state"] != OK]
        return {"eligible": not bad, "failures": [f"{x['check']} {x['state']}: {x['detail']}" for x in bad],
                "checks": c}


def build_instruments(members: list[dict], *, master: dict, bod: list[dict], mis_facts: dict, suspended: list[dict],
                      susp_meta: dict | None, susp_published: datetime | None, quotes: dict, rules: dict,
                      now: datetime) -> dict:
    """Today's per-stock evidence from the already verified Upstox files and one quote snapshot (price limits only)."""
    from ..brokers.upstox.mis import suspended_by_token
    by_key = {r.get("instrument_key"): r for r in bod if r.get("segment") == "NSE_EQ"}
    fno = {r.get("underlying_key") for r in bod if r.get("segment") == "NSE_FO"} - {None}
    day = now.date()
    susp_ok = bool(suspended and susp_meta and susp_published and susp_published.date() == day and
                   datetime.fromisoformat(susp_meta["fetched_at"]).date() == day)
    hit = {x["symbol"] for x in suspended_by_token(suspended, bod, members)} if suspended else set()
    rows = {}
    for m in members:
        key, b = m.get("instrument_key"), by_key.get(m.get("instrument_key"))
        ser = R.verify_current_series(master, m, now, {}, rules["allowed_series"])
        mi = R.mis_from_file(m, b, mis_facts, True)
        st = (b or {}).get("security_type")
        q = quotes.get(key)
        rows[m["symbol"]] = {
            "series": [ser["state"], ser["detail"]], "mis": [mi["state"], mi["detail"]],
            "security_type": [OK, "NORMAL"] if st == "NORMAL" else
                             [R.BLOCKED if st else R.UNKNOWN, f"security type {st}"],
            "suspension": [R.BLOCKED, "in Upstox's suspended file"] if m["symbol"] in hit else
                          [OK, "not in today's suspended file"] if susp_ok and b else
                          [R.UNVERIFIED, "the suspended file is not from today or the stock is unmapped"],
            "circuit": {"lower": getattr(q, "lower_circuit", None), "upper": getattr(q, "upper_circuit", None),
                        "derivatives": (key in fno) if fno else None}}
    return {"day": day.isoformat(), "built_at": now.isoformat(timespec="seconds"), "rows": rows}
