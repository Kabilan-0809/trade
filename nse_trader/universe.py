"""Nifty 500 universe: the official NSE constituent list, validated and mapped.

Automated download is PAUSED (2026-12-03): each source's terms require
written permission for automated collection, so `fetch` contacts a source
only if config/data_permissions.json holds a valid permission for that
source's own dataset id. `universe import --file` is unchanged.

Source: NSE's `ind_nifty500list.csv` (columns: Company Name, Industry, Symbol,
Series, ISIN Code). Verified live 2026-12-03: 501 rows (series EQ, plus 3 BE
and 3 RR), identical at both official URLs below. The file carries no effective date, so we record the
fetch time and a SHA-256 of the exact bytes.

Fail closed: a file with any invalid row, duplicate, missing column or an
implausible row count is rejected and the previously saved universe is kept.
Mapping to broker instrument keys is by ISIN and takes a broker-neutral
{isin: (instrument_key, trading_symbol)} map; building that map is broker code.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import USER_AGENT

# Each source has its own operator and terms; each needs its own recorded
# permission (config/data_permissions.json, dataset id below) for automated
# retrieval. Terms reviewed 2026-12-03 (summaries, not legal advice):
SOURCES = (
    {"id": "nse_archives",
     "url": "https://archives.nseindia.com/content/indices/ind_nifty500list.csv",
     "operator": "National Stock Exchange of India Ltd (nseindia.com)",
     "dataset": "nifty500_constituents@archives.nseindia.com",
     "terms": "NSE website terms of use: systematic or automated data collection is prohibited, "
              "and content may not be stored without prior written permission of NSE"},
    {"id": "niftyindices",
     "url": "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
     "operator": "NSE Indices Ltd (niftyindices.com)",
     "dataset": "nifty500_constituents@niftyindices.com",
     "terms": "niftyindices.com terms of use: no systematic or automated data collection without "
              "express written consent; site for personal, non-commercial use; no storage in a "
              "retrieval system without prior written permission"},
)
PAUSED = ("automated download paused: no recorded permission for automated retrieval "
          "from this source")
COLUMNS = {"company name": "name", "industry": "industry", "symbol": "symbol",
           "series": "series", "isin code": "isin"}
ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
SNAPSHOT_FILE = "nifty500.json"
RAW_FILE = "nifty500.csv"


class UniverseError(ValueError):
    pass


def isin_valid(isin: str) -> bool:
    """ISO 6166 format and check digit (letters -> 10..35, then Luhn)."""
    if not ISIN_RE.match(isin or ""):
        return False
    digits = "".join(str(int(ch, 36)) for ch in isin)
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def parse_csv(raw: bytes) -> tuple[list[dict], list[str]]:
    """Return (members, warnings). Raises UniverseError on any invalid content."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise UniverseError(f"constituent file is not UTF-8: {e}") from None
    reader = csv.DictReader(io.StringIO(text))
    header = {(h or "").strip().lower(): h for h in (reader.fieldnames or [])}
    missing = [c for c in COLUMNS if c not in header]
    if missing:
        raise UniverseError(f"constituent file lacks columns: {', '.join(missing)}")
    members, problems, warnings = [], [], []
    seen_symbols, seen_isins = set(), set()
    for line_no, row in enumerate(reader, start=2):
        rec = {field: (row.get(header[col]) or "").strip() for col, field in COLUMNS.items()}
        if not any(rec.values()):
            continue                                   # blank line
        rec["symbol"] = rec["symbol"].upper()
        rec["isin"] = rec["isin"].upper()
        if not rec["symbol"]:
            problems.append(f"line {line_no}: empty symbol")
        if not isin_valid(rec["isin"]):
            problems.append(f"line {line_no}: invalid ISIN {rec['isin']!r}")
        if rec["symbol"] in seen_symbols:
            problems.append(f"line {line_no}: duplicate symbol {rec['symbol']}")
        if rec["isin"] in seen_isins:
            problems.append(f"line {line_no}: duplicate ISIN {rec['isin']}")
        seen_symbols.add(rec["symbol"])
        seen_isins.add(rec["isin"])
        if rec["series"] != "EQ":
            warnings.append(f"{rec['symbol']}: series {rec['series']!r} (not EQ)")
        members.append(rec)
    if problems:
        shown = "; ".join(problems[:5])
        more = f" (+{len(problems) - 5} more)" if len(problems) > 5 else ""
        raise UniverseError(f"constituent file rejected: {shown}{more}")
    return members, warnings


def check_count(n: int, cfg: dict) -> list[str]:
    if not cfg["min_count"] <= n <= cfg["max_count"]:
        raise UniverseError(
            f"{n} constituents is outside the plausible range "
            f"{cfg['min_count']}-{cfg['max_count']}; file rejected")
    if n != cfg["expected_count"]:
        return [f"{n} constituents (expected {cfg['expected_count']})"]
    return []


def map_keys(members: list[dict], isin_map: dict[str, tuple[str, str]],
             max_unmapped: int) -> tuple[list[dict], list[str], list[str]]:
    """Attach instrument_key by ISIN. Returns (members, unmapped_symbols, warnings)."""
    out, unmapped, warnings = [], [], []
    for m in members:
        hit = isin_map.get(m["isin"])
        rec = dict(m, instrument_key=hit[0] if hit else None)
        if hit is None:
            unmapped.append(m["symbol"])
        elif hit[1].upper() != m["symbol"]:
            warnings.append(f"{m['symbol']}: broker lists ISIN {m['isin']} as {hit[1]!r}")
        out.append(rec)
    if len(unmapped) > max_unmapped:
        raise UniverseError(
            f"{len(unmapped)} constituents have no instrument key (max {max_unmapped}): "
            f"{', '.join(unmapped[:10])}. Refresh the instrument master first.")
    if unmapped:
        warnings.append(f"no instrument key for: {', '.join(unmapped)}")
    return out, unmapped, warnings


def build_snapshot(raw: bytes, source: str, fetched_at: datetime,
                   isin_map: dict[str, tuple[str, str]], cfg: dict) -> dict:
    members, warnings = parse_csv(raw)
    warnings += check_count(len(members), cfg)
    members, unmapped, w = map_keys(members, isin_map, cfg["max_unmapped"])
    warnings += w
    return {
        "index": cfg["index"],
        "source": source,
        "fetched_at": fetched_at.isoformat(timespec="seconds"),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "count": len(members),
        "mapped": len(members) - len(unmapped),
        "unmapped": unmapped,
        "warnings": warnings,
        "members": members,
    }


def save(snapshot: dict, raw: bytes, directory: Path) -> Path:
    """Write the raw file and the snapshot atomically (tmp file, then replace)."""
    directory.mkdir(parents=True, exist_ok=True)
    targets = [(directory / RAW_FILE, raw),
               (directory / SNAPSHOT_FILE, json.dumps(snapshot, indent=1).encode("utf-8"))]
    for path, data in targets:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
    return directory / SNAPSHOT_FILE


def load(directory: Path) -> dict:
    path = directory / SNAPSHOT_FILE
    if not path.exists():
        raise UniverseError(f"no universe at {path}; run: python -m nse_trader universe refresh")
    try:
        snap = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise UniverseError(f"{path.name} is not valid JSON: {e}") from None
    for key in ("index", "fetched_at", "sha256", "count", "members"):
        if key not in snap:
            raise UniverseError(f"{path.name} lacks {key!r}; refresh the universe")
    if len(snap["members"]) != snap["count"]:
        raise UniverseError(f"{path.name}: member count does not match; refresh the universe")
    return snap


def age(snapshot: dict, now: datetime, max_age_days: int) -> dict:
    fetched = datetime.fromisoformat(snapshot["fetched_at"])
    days = (now - fetched).total_seconds() / 86400
    if days < 0:
        return {"age_days": round(days, 2), "status": "from_future"}
    return {"age_days": round(days, 2), "status": "fresh" if days <= max_age_days else "stale"}


def http_get(url: str, timeout: float = 30.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/csv,*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def source_status(registry, now: datetime, sources=SOURCES) -> list[dict]:
    """Per source: may we retrieve it automatically now? Decided only by a
    recorded permission (reference/permissions.py) covering that source's own
    dataset id for `automated_retrieval`. No record: paused."""
    out = []
    for src in sources:
        ok, why = False, PAUSED
        for pid in sorted(registry.records):
            allowed, reason = registry.permits(pid, "automated_retrieval", src["dataset"], now,
                                               data_date=now.date())
            if allowed:
                ok, why = True, reason
                break
            if src["dataset"] in registry.records[pid]["datasets"]:
                why = f"{PAUSED}: {reason}"
        out.append({"id": src["id"], "url": src["url"], "operator": src["operator"],
                    "dataset": src["dataset"], "terms": src["terms"],
                    "automated_retrieval": "permitted" if ok else "paused", "detail": why})
    return out


def fetch(status: list[dict], get: Callable[[str], bytes] = http_get) -> tuple[bytes, str]:
    """Try each source whose automated retrieval is permitted (source_status),
    in order. Returns (bytes, url). Paused sources are never contacted."""
    errors = []
    allowed = [s for s in status if s["automated_retrieval"] == "permitted"]
    if not allowed:
        raise UniverseError(
            "automated download is paused for every source until permission is recorded ("
            + "; ".join(f"{s['id']}: {s['detail']}" for s in status)
            + "). Use: universe import --file <path> with a file you obtained yourself")
    for s in allowed:
        try:
            return get(s["url"]), s["url"]
        except Exception as e:                      # network, HTTP, timeout
            errors.append(f"{s['url']}: {type(e).__name__}: {e}")
    raise UniverseError("all permitted sources failed: " + " | ".join(errors)
                        + ". Download the file manually and use: universe import --file <path>")
