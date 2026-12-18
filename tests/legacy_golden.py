"""Legacy behaviour capture for the LSRR extension (2026-12-18).

Runs the existing synthetic test modules for momentum_continuation, vwap_reversal, the simulator and the
backtester, and records the COMPLETE output of every call made while they run:
  - every Simulator.run()                -> the full session state (events, orders, fills, book, positions, ...)
  - every Backtest.run()                 -> the full run state (sessions, trades, metrics, ...)
  - every momentum / reversal evaluate(), plan_exits(), bar_exit() call -> its return value
Outputs are canonical JSON (sorted keys). Two values that legitimately differ between code versions are
normalised and nothing else: the code fingerprint (a hash of the source files, which changes with any
edit) and temporary directory paths.

The golden digest was captured BEFORE any LSRR change and is an immutable record: for every record id
(test id + kind) the ordered list of SHA-256 hashes of the complete canonical outputs. The regression
test re-runs the same capture and requires the identical record ids, counts and hashes, i.e. a
byte-identical canonical output for every record. (The full outputs, about 190 MB, are not kept in the
repository; `--dump PATH` writes them gzipped for diagnosis.)

usage (capture, maintainers only):  python -m tests.legacy_golden --write [--dump PATH]
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

GOLDEN_DIR = Path(__file__).resolve().parent / "fixtures" / "legacy_golden"
MODULES = ("tests.test_strategy_phase3", "tests.test_simulator", "tests.test_simulator_corrections",
           "tests.test_backtest", "tests.test_backtest_checkpoint")
_TMP = re.compile(re.escape(str(Path(tempfile.gettempdir()))).replace(r"\\", r"[\\/]+") + r"[^\"']*", re.I)
_NORMALISE_KEYS = {"code_fingerprint"}


def _norm(obj):
    if isinstance(obj, dict):
        return {k: ("<normalised>" if k in _NORMALISE_KEYS else _norm(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_norm(v) for v in obj]
    if isinstance(obj, str):
        return _TMP.sub("<tmp>", obj)
    return obj


def canonical(obj) -> str:
    return json.dumps(_norm(json.loads(json.dumps(obj, default=str))), sort_keys=True, separators=(",", ":"))


class _Recorder:
    def __init__(self):
        self.current = "<none>"
        self.records: dict[str, list[str]] = {}

    def add(self, kind: str, value) -> None:
        self.records.setdefault(f"{self.current}::{kind}", []).append(canonical(value))


class _Result(unittest.TestResult):
    def __init__(self, rec: _Recorder):
        super().__init__()
        self.rec = rec

    def startTest(self, test):
        self.rec.current = test.id()
        super().startTest(test)


def capture() -> tuple[dict[str, list[str]], unittest.TestResult]:
    """Run the legacy modules with recording wrappers; return ({record_id: [canonical outputs]}, result)."""
    from nse_trader.backtest import engine as BE
    from nse_trader.simulator import engine as E
    from nse_trader.strategy import momentum as MOM
    from nse_trader.strategy import reversal as REV

    rec = _Recorder()
    saved = []

    def wrap(owner, name, kind):
        orig = getattr(owner, name)
        saved.append((owner, name, orig))

        def w(*a, **k):
            out = orig(*a, **k)
            rec.add(kind, out)
            return out
        setattr(owner, name, w)

    wrap(E.Simulator, "run", "simulator_run")
    wrap(BE.Backtest, "run", "backtest_run")
    for mod, tag in ((MOM, "momentum"), (REV, "reversal")):
        for fn in ("evaluate", "plan_exits", "bar_exit"):
            wrap(mod, fn, f"{tag}.{fn}")
    try:
        suite = unittest.defaultTestLoader.loadTestsFromNames(MODULES)
        result = _Result(rec)
        suite.run(result)
    finally:
        for owner, name, orig in reversed(saved):
            setattr(owner, name, orig)
    return rec.records, result


def digest(records: dict[str, list[str]]) -> dict:
    return {k: [hashlib.sha256(v.encode()).hexdigest() for v in vs] for k, vs in sorted(records.items())}


def dump(records: dict[str, list[str]], path: Path) -> None:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as g:
        g.write(json.dumps(dict(sorted(records.items())), sort_keys=True).encode("utf-8"))
    Path(path).write_bytes(buf.getvalue())


def write(dump_path: Path | None = None) -> None:
    if (GOLDEN_DIR / "digest.json").exists():
        raise SystemExit("the golden digest is an immutable record; it is never overwritten")
    records, result = capture()
    if result.errors or result.failures:
        raise SystemExit(f"legacy tests did not pass ({len(result.errors)} errors, {len(result.failures)} failures); "
                         "nothing written")
    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    d = digest(records)
    (GOLDEN_DIR / "digest.json").write_text(json.dumps({"format": 1, "modules": list(MODULES),
                                                         "tests_run": result.testsRun,
                                                         "records": sum(len(v) for v in d.values()),
                                                         "digest": d}, indent=1, sort_keys=True) + "\n",
                                             encoding="utf-8")
    if dump_path:
        dump(records, dump_path)
    print(f"tests {result.testsRun}; record ids {len(d)}; records {sum(len(v) for v in d.values())}")


def load_golden() -> dict:
    return json.loads((GOLDEN_DIR / "digest.json").read_text(encoding="utf-8"))


def digest_to(path: Path) -> None:
    """Capture in THIS (fresh) process and write {tests_run, errors, failures, digest} to path. The legacy test
    modules memoise fixtures at module level (e.g. tests/test_backtest.py `cached`), so a capture is only
    comparable when it runs in a fresh interpreter, as the golden was captured."""
    records, result = capture()
    Path(path).write_text(json.dumps({"tests_run": result.testsRun,
                                      "errors": [str(x[0]) for x in result.errors],
                                      "failures": [str(x[0]) for x in result.failures],
                                      "digest": digest(records)}, sort_keys=True), encoding="utf-8")


if __name__ == "__main__":
    if "--digest-out" in sys.argv:
        digest_to(Path(sys.argv[sys.argv.index("--digest-out") + 1]))
    elif "--write" in sys.argv:
        write(Path(sys.argv[sys.argv.index("--dump") + 1]) if "--dump" in sys.argv else None)
    else:
        raise SystemExit("usage: python -m tests.legacy_golden --write [--dump PATH] | --digest-out PATH")
