"""`desk prepare`: once each trading morning, between 09:00 and the open (it can be repeated). Downloads the public
Upstox instrument, MIS and suspended files, today's price limits, and completed daily bars; writes today's evidence and
daily facts. Reference data only: nothing here creates live prices or fills gaps in the live feed."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from pathlib import Path

from ..brokers.upstox import instruments as I
from ..brokers.upstox import mis as M
from ..marketdata.provider import ProviderError
from ..scanner import restrictions as R
from . import eligibility as EL
from . import facts as X
from . import ipc

HISTORY_DAYS = 400
LIMITS_FROM = time(9, 0)


def run(*, runtime: Path, instruments_file: Path, members: list[dict], provider, calendar, rules: dict, clock,
        download=I.download, refresh=M.refresh, only_daily: bool = False) -> dict:
    now, out = clock(), {"problems": []}
    folder = instruments_file.parent
    if not only_daily:
        for name, fn in (("instrument file", lambda: download(instruments_file, fetched_at=now)),
                         ("MIS and suspended files", lambda: refresh(folder, now))):
            try:
                fn()
            except (ProviderError, OSError, ValueError) as e:
                out["problems"].append(f"{name}: {type(e).__name__}: {e}")
        quotes = {}
        if clock().time() >= LIMITS_FROM:
            try:
                quotes = provider.quotes([m["instrument_key"] for m in members if m.get("instrument_key")], clock())
            except ProviderError as e:
                out["problems"].append(f"price limits: {e}")
        else:
            out["problems"].append(f"price limits not read before {LIMITS_FROM:%H:%M}: run prepare again after it")
        susp, meta, _ = M.load(folder, M.SUSPENDED_FILE)
        doc = EL.build_instruments(members, master=R.load_master(instruments_file), bod=I.load(instruments_file),
                                   mis_facts=M.mis_facts(folder, clock()), suspended=susp or [], susp_meta=meta,
                                   susp_published=M.last_modified_ist(meta) if meta else None, quotes=quotes, rules=rules,
                                   now=clock())
        EL._write(EL.folder(runtime) / f"instruments-{now.date()}.json", doc)
        out["eligibility_rows"] = len(doc["rows"])
    prev, _ = calendar.regular_sessions_before(now.date(), 1)
    path = Path(runtime) / "desk" / f"daily-{now.date()}.json"
    have = (ipc.read_json(path) or {}).get("stocks", {})
    todo = [m for m in members if m.get("instrument_key") and not have.get(m["symbol"], {}).get("current")]
    failed = {}
    for m in todo:
        try:
            bars = provider.daily_candles(m["instrument_key"], now.date() - timedelta(days=HISTORY_DAYS),
                                          now.date() - timedelta(days=1), clock())
            have[m["symbol"]] = X.daily_facts([b for b in bars if b.complete], prev[0])
        except ProviderError as e:
            failed[m["symbol"]] = str(e)
            if getattr(e, "status", None) == 401:
                break
    ipc.write_json(path, {"day": now.date().isoformat(), "built_at": clock().isoformat(timespec="seconds"),
                          "expected_last_session": prev[0].isoformat(), "stocks": have})
    late = sum(not have.get(m["symbol"], {}).get("current") for m in members)
    if late:
        out["problems"].append(f"{late} of {len(members)} stocks have no daily bar for {prev[0]} yet (not published by the "
                               "provider, failed or unmapped): they cannot be entered; run prepare again later")
    out.update(daily_current=sum(bool(d.get("current")) for d in have.values()), stocks=len(members),
               daily_failed=dict(list(failed.items())[:5]), daily_failed_count=len(failed))
    return out
