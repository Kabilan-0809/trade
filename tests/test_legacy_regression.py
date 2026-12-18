"""Legacy behaviour regression for the LSRR extension (correction D).

Re-runs the existing synthetic momentum / reversal / simulator / backtest test modules with the recorder of
tests/legacy_golden.py and requires every complete output (simulator sessions with events, orders, fills,
book and positions; backtest runs with sessions, trades and metrics; every momentum / reversal decision,
exit plan and bar exit) to be byte-identical to the golden digest captured on the code before any LSRR
change. Configuration-hash equality alone is not relied on. The golden file is never rewritten by a test.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from nse_trader.backtest import engine as BE
from nse_trader.strategy import spec as S
from tests import legacy_golden as G

ROOT = Path(__file__).resolve().parent.parent
REAL = ROOT / "config" / "strategies"
LEGACY_REFS = {"common": "common@3", "momentum_continuation": "momentum_continuation@2",
               "vwap_reversal": "vwap_reversal@2", "portfolio": "portfolio@2", "execution": "execution@2",
               "simulator": "simulator@2"}
LEGACY_SHA = {"execution@2": "6777ef08bb8c963dfb209fbb55e62a7732a7048bee9a8037326c8af2ebc39adf",
              "momentum_continuation@2": "b6a41ac7465c31c63003bf4e6d2f0526da3a2cd51c07576095241c947f8c174e",
              "vwap_reversal@2": "f4198581f62fc8abfaa0dbe0e1e3f2898a33ce3d10f5f54233ef3950d5a1634e",
              "common@3": "54419438f902fecbdaef52a088ea956f2ef7e0358ee1968411c7f2923b51313d",
              "portfolio@2": "dfe6f7d468c79d188176da4140547a12e4b06a7e507ca5668d3028d758694387",
              "simulator@2": "1aa4ef15e510ce7495c0d51adecd83d4e2f878f1222e45b92d2d65c0db0ce5ac"}


class LegacyResolutionTests(unittest.TestCase):
    def test_legacy_specs_and_refs_unchanged(self):
        base = S.load_baselines(REAL)
        for ref, sha in LEGACY_SHA.items():
            self.assertEqual(base[ref]["sha256"], sha, ref)
        self.assertEqual(S.current_refs(REAL, base), LEGACY_REFS)
        for strategies in (["momentum_continuation", "vwap_reversal"], ["momentum_continuation"], ["vwap_reversal"]):
            self.assertEqual(S.run_refs(REAL, base, strategies), LEGACY_REFS)
            res = BE.resolve(BE.BacktestConfig(run_id="legacy-check", strategies=strategies), REAL)
            self.assertEqual(res["refs"], LEGACY_REFS)


class LegacyOutputRegressionTests(unittest.TestCase):
    def test_complete_outputs_identical_to_golden(self):
        # a fresh interpreter (offline, no network): the legacy modules memoise fixtures at module level, so an
        # in-process capture after other tests would skip memoised calls; the golden was captured fresh too
        meta = G.load_golden()
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "digest.json"
            r = subprocess.run([sys.executable, "-m", "tests.legacy_golden", "--digest-out", str(out)], cwd=ROOT,
                               capture_output=True, text=True, timeout=3600)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            run = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual((run["errors"], run["failures"]), ([], []))
        self.assertEqual(run["tests_run"], meta["tests_run"])
        now = run["digest"]
        gold = meta["digest"]
        self.assertEqual(sorted(now), sorted(gold), "record ids differ")
        diff = [k for k in gold if now[k] != gold[k]]
        self.assertEqual(diff, [], f"{len(diff)} record ids with changed outputs, e.g. {diff[:5]}")
        self.assertEqual(sum(len(v) for v in now.values()), meta["records"])


if __name__ == "__main__":
    unittest.main()
