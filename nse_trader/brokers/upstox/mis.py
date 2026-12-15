"""Upstox MIS instruments file and suspended-instruments file (Stage 1.5).

Official meaning (Upstox instruments documentation, read 2026-12-03):
  "This URL provides access to the list of instruments that are available for
  Margin Intraday Square-off (MIS) on Upstox."  Fields documented for the MIS
  sample: intraday_margin ("Percentage of LTP at which you can buy the stock for
  intraday trades") and intraday_leverage ("Factor by which your trading
  capacity is increased for intraday trades"). The instrument files "undergo
  daily refresh at around 6 AM"; the MIS file's own timing is not documented
  separately (observed Last-Modified 2026-12-03 08:30 IST).

Interpretation used here (conservative):
  - presence in a file published for today's session = MIS available on
    Upstox today (current day only, live only);
  - absence = unknown (not proof of ineligibility);
  - the margin / leverage fields are broker terms of the day, not a guarantee;
  - nothing about short-selling permission is inferred;
  - the file is never applied to past sessions (no point-in-time history).
Suspended instruments: matched by segment + exchange_token against the BOD
instrument file (instrument keys are not unique in the suspended file).
"""

from __future__ import annotations

import json
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

from ...clock import IST
from .instruments import MIS_URL, SUSPENDED_URL, fetch_public_raw, parse_public

MIS_FILE = "NSE_MIS.json.gz"
SUSPENDED_FILE = "suspended-instrument.json.gz"


def _meta_path(path: Path) -> Path:
    return path.with_name(path.name.split(".")[0] + ".meta.json")


def refresh(folder: Path, fetched_at: datetime, fetch=fetch_public_raw) -> dict:
    """Download both files (validated before replacing) with a fetch record each."""
    out = {}
    for name, url in ((MIS_FILE, MIS_URL), (SUSPENDED_FILE, SUSPENDED_URL)):
        body, info = fetch(url)
        rows = parse_public(body, url)
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / name
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.write_bytes(body)
        tmp.replace(dest)
        meta = dict(info, format=1, fetched_at=fetched_at.isoformat(timespec="seconds"), rows=len(rows))
        _meta_path(dest).write_text(json.dumps(meta, indent=1), encoding="utf-8")
        out[name] = meta
    return out


def last_modified_ist(meta: dict) -> datetime | None:
    try:
        return parsedate_to_datetime(meta["last_modified"]).astimezone(IST)
    except (KeyError, TypeError, ValueError):
        return None


def load(folder: Path, name: str) -> tuple[list[dict] | None, dict | None, str]:
    """(rows, fetch record, problem). The record counts only if its hash matches."""
    import hashlib
    path = folder / name
    if not path.exists():
        return None, None, f"no {name} (run 'mis refresh')"
    try:
        meta = json.loads(_meta_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None, f"no readable fetch record for {name}"
    body = path.read_bytes()
    if hashlib.sha256(body).hexdigest() != meta.get("sha256"):
        return None, meta, f"{name} does not match its fetch record"
    return parse_public(body, str(path)), meta, ""


def mis_facts(folder: Path, now: datetime) -> dict:
    """Normalised MIS facts with freshness for the session of `now`.
    fresh: fetched today (IST) and the file's Last-Modified is today (IST)."""
    rows, meta, problem = load(folder, MIS_FILE)
    out = {"source": "Upstox NSE_MIS.json.gz", "url": MIS_URL, "available": rows is not None,
           "problem": problem or None, "session_date": now.astimezone(IST).date().isoformat()}
    if rows is None:
        out.update(fresh=False, freshness="unavailable")
        return out
    fetched = datetime.fromisoformat(meta["fetched_at"]).astimezone(IST)
    lm = last_modified_ist(meta)
    today = now.astimezone(IST).date()
    if lm is None:
        fresh, why = False, "the file's Last-Modified time is unknown"
    elif lm.date() != today:
        fresh, why = False, f"published {lm.isoformat(timespec='minutes')}, not for the session of {today}"
    elif fetched.date() != today:
        fresh, why = False, f"fetched {fetched.isoformat(timespec='minutes')}, not today"
    else:
        fresh, why = True, f"published {lm.isoformat(timespec='minutes')} and fetched today"
    by_key = {}
    for r in rows:
        if isinstance(r, dict) and r.get("segment") == "NSE_EQ" and r.get("instrument_key"):
            by_key[r["instrument_key"]] = {"exchange_token": str(r.get("exchange_token")), "isin": r.get("isin"),
                                           "trading_symbol": r.get("trading_symbol"),
                                           "intraday_margin": r.get("intraday_margin"),
                                           "intraday_leverage": r.get("intraday_leverage")}
    out.update(fresh=fresh, freshness=why, fetched_at=fetched.isoformat(timespec="seconds"),
               last_modified_ist=lm.isoformat(timespec="seconds") if lm else None,
               sha256=meta.get("sha256"), rows=len(rows), nse_eq_rows=len(by_key), by_key=by_key)
    return out


def suspended_by_token(susp_rows: list[dict], bod_rows: list[dict], members: list[dict]) -> list[dict]:
    """Members whose BOD (segment, exchange_token) appears in the suspended file.
    Matching by instrument key alone is wrong: several suspended rows (other
    series) share an equity's key."""
    tokens = {(r.get("segment"), str(r.get("exchange_token"))) for r in susp_rows if isinstance(r, dict)}
    bod = {r["instrument_key"]: r for r in bod_rows
           if isinstance(r, dict) and r.get("segment") == "NSE_EQ" and r.get("instrument_key")}
    out = []
    for m in members:
        b = bod.get(m.get("instrument_key"))
        if b and (b.get("segment"), str(b.get("exchange_token"))) in tokens:
            out.append({"symbol": m["symbol"], "instrument_key": m["instrument_key"],
                        "exchange_token": str(b.get("exchange_token"))})
    return out
