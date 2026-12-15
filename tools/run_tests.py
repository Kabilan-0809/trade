"""Run the offline test suite and record the result for the UI's System Health page.

    python tools/run_tests.py

Same tests as `python -m unittest discover -s tests -t .`. Writes
runtime/test_status.json atomically: when it ran (IST), counts, outcome and
the first failing test names. Standard library only; no network.
"""

from __future__ import annotations

import io
import json
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nse_trader import __version__  # noqa: E402
from nse_trader.clock import now_ist  # noqa: E402


def main() -> int:
    started = now_ist()
    t0 = time.perf_counter()
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=1).run(suite)
    doc = {
        "ran_at": started.isoformat(timespec="seconds"),
        "duration_seconds": round(time.perf_counter() - t0, 1),
        "code_version": __version__,
        "python": sys.version.split()[0],
        "command": "python -m unittest discover -s tests -t .",
        "tests_run": result.testsRun,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "ok": result.wasSuccessful(),
        "failing": [str(t) for t, _ in (result.failures + result.errors)][:20],
    }
    out = ROOT / "runtime" / "test_status.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    tmp.replace(out)
    print(stream.getvalue()[-400:])
    print(json.dumps(doc, indent=1))
    return 0 if doc["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
