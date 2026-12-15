"""Stage 1.5 small live end-to-end and resume test of the acquisition pipeline.

Writes a separate scratch dataset under runtime/acquisition/e2e/ (never the
canonical data/history/versions/), downloads three stocks and the indices for
2026-09-01..(yesterday), stops after a request budget (simulated interruption),
resumes, re-verifies every file checksum and writes a JSON report.
Live, read-only Upstox requests (about 30). Run: python tools/acquisition_e2e.py
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nse_trader import acquisition as A, universe  # noqa: E402
from nse_trader.clock import Calendar, now_ist  # noqa: E402
from nse_trader.config import load_settings, market_data_settings, project_paths  # noqa: E402
from nse_trader.marketdata import factory  # noqa: E402
from nse_trader.marketdata.datasets import Dataset, file_sha256  # noqa: E402

SYMBOLS = ["RELIANCE", "HEGRAPHITE", "GLAXO"]


def main() -> int:
    paths = project_paths()
    settings, _ = load_settings(paths)
    now = now_ist()
    snap = universe.load(paths.universe_dir)
    members = [m for m in snap["members"] if m["symbol"] in SYMBOLS]
    raw = (paths.config_dir / "data_anomalies.json").read_bytes()
    an = json.loads(raw)
    vb = sorted((paths.runtime / "acquisition").glob("volume-basis-*.json"))[-1]
    vdoc = json.loads(vb.read_text(encoding="utf-8"))
    body = A.manifest_body(members, snap, date(2026, 9, 1), now.date() - timedelta(days=1), now,
                           dict(vdoc["classification"], evidence_file=vb.name), an,
                           hashlib.sha256(raw).hexdigest())
    body["purpose"] = "end-to-end and resume test only; not the canonical dataset"
    ds = Dataset.create(paths.runtime / "acquisition" / "e2e", "e2e", body)
    provider = factory.build_provider(market_data_settings(settings), limits=A.ACQ_LIMITS, backoff=A.ACQ_BACKOFF)
    cal = Calendar.load(paths.holidays)
    first = A.run(ds, provider, cal, now_ist, max_requests=14)
    units_after_first = {k: r["status"] for k, r in ds.unit_state().items()}
    second = A.run(ds, provider, cal, now_ist)
    third = A.run(ds, provider, cal, now_ist)           # nothing left: must make no request
    bad = []
    for (key, month), r in ds.unit_state().items():
        for f in r.get("files", {}).values():
            if file_sha256(ds.root / f["file"]) != f["sha256"]:
                bad.append(f["file"])
    st = A.status(ds, an)
    report = {"at": now.isoformat(timespec="seconds"), "dataset": ds.version, "root": ds.root.relative_to(ROOT).as_posix(),
              "first_run": first, "units_after_first_run": {f"{k}|{m}": s for (k, m), s in units_after_first.items()},
              "second_run": second, "third_run": third, "checksum_mismatches": bad,
              "status": {k: st[k] for k in ("totals", "requests", "failed_request_count", "exception_count",
                                             "storage_bytes")},
              "instruments": [{k: i[k] for k in ("symbol", "state", "first_daily_bar", "first_session", "last_session",
                                                 "sessions", "candles_received", "candles_expected", "missing_minutes",
                                                 "closing_window_sessions", "eligibility", "completed_ranges",
                                                 "pending_ranges")} for i in st["instruments"]],
              "passed": bool(first["stopped"]) and second["stopped"] is None and third["requests"] == 0 and not bad}
    out = paths.runtime / "acquisition" / f"e2e-report-{now:%Y%m%d-%H%M}.json"
    out.write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(json.dumps({"passed": report["passed"], "report": out.relative_to(ROOT).as_posix(),
                      "first": {k: first[k] for k in ("requests", "units", "stopped")},
                      "second": {k: second[k] for k in ("requests", "units", "stopped", "seconds")},
                      "third_requests": third["requests"], "mismatches": len(bad),
                      "instruments": report["instruments"]}, indent=1))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
