"""Benchmark the offline scanner on a SYNTHETIC universe (default 501 instruments).

Usage (from the project root):
  python tools/benchmark_scan.py [--size 501] [--points 09:20,10:30,12:00,15:25]
                                 [--session] [--out docs/benchmarks/scan-501.json]

Measures: dataset generation, one cold scan (empty caches, first file reads),
warm scans at the given decision points with per-stage timings, and optionally a
full 76-point session replay. SYNTHETIC DATA - timings only, no market meaning.
Records Python version, OS and CPU count; no host name or user data.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from nse_trader import __version__, session_replay as SR, synthetic as S  # noqa: E402
from nse_trader.clock import Calendar, parse_ist  # noqa: E402
from nse_trader.config import Paths, load_scanner_settings  # noqa: E402
from nse_trader.marketdata.replay import ReplayProvider  # noqa: E402
from nse_trader.scanner import scan as SC  # noqa: E402

END = date(2026, 11, 27)


def r4(d):
    return {k: round(v, 4) for k, v in d.items()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", type=int, default=501)
    ap.add_argument("--points", default="09:20,10:30,12:00,15:25")
    ap.add_argument("--session", action="store_true", help="also replay all 76 decision points")
    ap.add_argument("--out")
    args = ap.parse_args()
    cfg, _ = load_scanner_settings(Paths(ROOT))
    cal = Calendar.load(ROOT / "config" / "nse_holidays.json")
    tmp = Path(tempfile.mkdtemp(prefix="nse-bench-"))
    try:
        t = time.perf_counter()
        S.generate(tmp / "u", "bench", 7, END, cal, size=args.size)
        gen = time.perf_counter() - t
        size_mb = sum(f.stat().st_size for f in (tmp / "u").rglob("*") if f.is_file()) / 1e6
        rp = ReplayProvider.open(tmp / "u")
        members = [{"symbol": i["symbol"], "series": i["series"], "instrument_key": i["instrument_key"]}
                   for i in rp.manifest["instruments"]]

        cold_t: dict = {}
        SC.run_scan(members, rp.cache, rp, parse_ist(f"{END} 12:00"), cal, cfg, cold_t)
        scans = []
        for hhmm in args.points.split(","):
            runs = []
            for _ in range(3):
                tm: dict = {}
                rep = SC.run_scan(members, rp.cache, rp, parse_ist(f"{END} {hhmm}"), cal, cfg, tm)
                runs.append(tm)
            med = {k: statistics.median(x[k] for x in runs) for k in runs[0]}
            scans.append({"time": hhmm, "median_of_3": r4(med), "status": rep["status"],
                          "summary": rep["summary"]})
        result = {
            "what": "offline scanner benchmark on SYNTHETIC data (not NSE data)",
            "code_version": __version__, "config_version": cfg["version"],
            "python": platform.python_version(), "os": f"{platform.system()} {platform.release()}",
            "cpu_count": os.cpu_count(), "universe_size": len(members),
            "dataset": {"generation_seconds": round(gen, 3), "size_mb": round(size_mb, 1),
                        "intraday_sessions": 12, "daily_sessions": 40},
            "cold_scan_12_00": r4(cold_t),
            "warm_scans": scans,
        }
        if args.session:
            t = time.perf_counter()
            summ = SR.run_session(members, rp, END, cal, cfg, tmp / "run")
            wall = time.perf_counter() - t
            totals = [json.loads(f.read_text())["timings"]["total"] for f in (tmp / "run").glob("[0-9]*.json")]
            result["full_session"] = {
                "points": summ["points"], "wall_seconds": round(wall, 2),
                "scan_mean_seconds": round(statistics.mean(totals), 4),
                "scan_p50_seconds": round(statistics.median(totals), 4),
                "scan_max_seconds": round(max(totals), 4),
                "statuses": summ["statuses"], "session_sha256": summ["session_sha256"]}
        text = json.dumps(result, indent=1)
        print(text)
        if args.out:
            out = ROOT / args.out
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text + "\n", encoding="utf-8")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
