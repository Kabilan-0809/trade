"""Upstox instrument master (public file, no credentials).

The NSE file is refreshed by Upstox around 06:00 IST daily. We download it to
data/instruments/NSE.json.gz and look symbols up locally.

tick_size is kept exactly as published (`tick_size_raw`): the docs do not
state its unit (values like 5.0 suggest paise). Not converted until verified.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import urllib.request
from datetime import datetime
from pathlib import Path

from ...marketdata.provider import ProviderError

NSE_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
# Documented on the Upstox "Instruments" page (read 2026-12-03); refreshed "daily
# at around 6 AM" like the BOD file. Read for qualification only: not stored and
# not used by any eligibility rule.
MIS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE_MIS.json.gz"
SUSPENDED_URL = "https://assets.upstox.com/market-quote/instruments/exchange/suspended-instrument.json.gz"
FIELDS = ("instrument_key", "trading_symbol", "name", "segment", "instrument_type",
          "isin", "exchange_token", "lot_size", "freeze_quantity", "security_type")


class InstrumentError(ProviderError):
    pass


def download(dest: Path, url: str = NSE_URL, timeout: float = 60.0, fetched_at: datetime | None = None) -> int:
    """Download, validate, replace, then record when it was fetched (`<name>.meta.json`).
    The fetch record is what makes the file's freshness checkable; a file without one
    has unknown freshness (fail closed)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    with urllib.request.urlopen(url, timeout=timeout) as resp, open(tmp, "wb") as fh:
        fh.write(resp.read())
    load(tmp)                       # validate before replacing the old file
    tmp.replace(dest)
    if fetched_at is not None:
        write_meta(dest, fetched_at, url)
    return dest.stat().st_size


def meta_path(master: Path) -> Path:
    return master.with_name(master.name.split(".")[0] + ".meta.json")


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_meta(master: Path, fetched_at: datetime, url: str = NSE_URL) -> Path:
    """Fetch record: IST time of the download, the file's SHA-256 and size."""
    doc = {"format": 1, "fetched_at": fetched_at.isoformat(timespec="seconds"), "url": url,
           "sha256": file_sha256(master), "bytes": master.stat().st_size}
    path = meta_path(master)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    tmp.replace(path)
    return path


def read_meta(master: Path) -> tuple[dict | None, str]:
    """(fetch record, problem). The record only counts when its hash matches the file."""
    path = meta_path(master)
    if not master.exists():
        return None, f"no instrument file at {master.name}"
    if not path.exists():
        return None, f"no fetch record ({path.name}): when {master.name} was downloaded is unknown"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        fetched = datetime.fromisoformat(doc["fetched_at"])
        if fetched.tzinfo is None:
            raise ValueError("fetched_at has no time zone")
    except (OSError, ValueError, KeyError, TypeError) as e:
        return None, f"fetch record unreadable: {type(e).__name__}"
    if doc.get("sha256") != file_sha256(master):
        return None, "fetch record does not match the file (the file changed after it was recorded)"
    return dict(doc, fetched_at=fetched), ""


def series_index(rows: list[dict]) -> dict[str, dict]:
    """Normalised NSE_EQ rows by instrument key: isin, trading symbol and series
    (Upstox `instrument_type`; observed to equal the NSE series, not documented)."""
    out = {}
    for r in rows:
        if isinstance(r, dict) and r.get("segment") == "NSE_EQ" and r.get("instrument_key"):
            out[r["instrument_key"]] = {"isin": str(r.get("isin") or "").upper() or None,
                                        "symbol": str(r.get("trading_symbol") or "").upper() or None,
                                        "series": str(r.get("instrument_type") or "").upper() or None}
    return out


def load(path: Path) -> list[dict]:
    if not path.exists():
        raise InstrumentError(f"no instrument file at {path}; run: python -m nse_trader instruments refresh")
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            rows = json.load(fh)
    except (OSError, json.JSONDecodeError) as e:
        raise InstrumentError(f"{path.name} is not a valid gzipped JSON file: {e}") from e
    if not isinstance(rows, list):
        raise InstrumentError(f"{path.name}: expected a JSON list of instruments")
    return rows


def find(rows: list[dict], symbol: str, segments=("NSE_EQ", "NSE_INDEX")) -> list[dict]:
    """Exact (case-insensitive) trading_symbol match in the given segments."""
    want = symbol.strip().upper()
    out = []
    for r in rows:
        if r.get("segment") in segments and str(r.get("trading_symbol", "")).upper() == want:
            rec = {k: r.get(k) for k in FIELDS}
            rec["tick_size_raw"] = r.get("tick_size")
            out.append(rec)
    return out


def keys_by_isin(rows: list[dict]) -> dict[str, tuple[str, str]]:
    """ISIN -> (instrument_key, trading_symbol) for NSE_EQ; EQ series wins ties."""
    out: dict[str, tuple[str, str]] = {}
    for r in rows:
        isin = str(r.get("isin") or "").upper()
        if r.get("segment") != "NSE_EQ" or not isin or not r.get("instrument_key"):
            continue
        if isin in out and r.get("instrument_type") != "EQ":
            continue
        out[isin] = (r["instrument_key"], str(r.get("trading_symbol") or ""))
    return out


def resolve_keys(rows: list[dict], symbols: list[str]) -> tuple[dict[str, str], list[str]]:
    """Symbol -> instrument_key for NSE_EQ (EQ series preferred). Returns (map, unresolved)."""
    mapping, missing = {}, []
    for s in symbols:
        hits = [h for h in find(rows, s, ("NSE_EQ",))]
        hits.sort(key=lambda h: h.get("instrument_type") != "EQ")
        if hits:
            mapping[s.upper()] = hits[0]["instrument_key"]
        else:
            missing.append(s.upper())
    return mapping, missing


def fetch_public_raw(url: str, timeout: float = 60.0) -> tuple[bytes, dict]:
    """The file's bytes and (url, bytes, sha256, last_modified header, etag)."""
    from ... import USER_AGENT
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
        info = {"url": url, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest(),
                "last_modified": resp.headers.get("Last-Modified"), "etag": resp.headers.get("ETag")}
    return body, info


def parse_public(body: bytes, url: str) -> list[dict]:
    try:
        rows = json.loads(gzip.decompress(body).decode("utf-8"))
    except (OSError, ValueError) as e:
        raise InstrumentError(f"{url}: not a gzip JSON file ({e})") from None
    if not isinstance(rows, list):
        raise InstrumentError(f"{url}: expected a JSON list")
    return rows


def fetch_public(url: str, timeout: float = 60.0) -> tuple[list[dict], dict]:
    """Download a public Upstox instrument file into memory (never written to disk).
    Returns (rows, info: url, bytes, sha256, last_modified header, etag)."""
    body, info = fetch_public_raw(url, timeout)
    return parse_public(body, url), info


def head_info(url: str, timeout: float = 30.0) -> dict:
    """Last-Modified / size of a public file without downloading it."""
    from ... import USER_AGENT
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return {"url": url, "last_modified": resp.headers.get("Last-Modified"),
                "content_length": resp.headers.get("Content-Length"), "etag": resp.headers.get("ETag")}
