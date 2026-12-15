"""The CLI contract Claude Code relies on: JSON envelope + exit codes."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(*args, root=None):
    env = dict(os.environ)
    if root:
        env["NSE_TRADER_ROOT"] = str(root)
    proc = subprocess.run(
        [sys.executable, "-m", "nse_trader", *args],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    return proc.returncode, json.loads(proc.stdout)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "config", self.root / "config")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_clock_envelope(self):
        (self.root / "config" / "nse_holidays.json").write_text(
            '{"years": {"2026": {"verified": false, "holidays": {}}}}')
        code, out = run("clock", "--now", "2026-12-02 10:00", root=self.root)
        self.assertEqual(code, 0)
        self.assertTrue(out["ok"])
        self.assertEqual(set(out), {"ok", "command", "as_of", "data", "warnings", "errors"})
        self.assertEqual(out["data"]["phase"], "open")
        self.assertEqual(out["as_of"], "2026-12-02T10:00:00+05:30")
        self.assertTrue(any("unverified" in w for w in out["warnings"]))

    def test_status_paper_and_kill_switch(self):
        code, out = run("status", "--now", "2026-12-02 10:00", root=self.root)
        self.assertEqual(code, 0)
        self.assertEqual(out["data"]["mode"], "paper")
        self.assertFalse(out["data"]["kill_switch"])

        (self.root / "runtime").mkdir()
        (self.root / "runtime" / "KILL").write_text("")
        code, out = run("status", "--now", "2026-12-02 10:00", root=self.root)
        self.assertTrue(out["data"]["kill_switch"])

    def test_live_mode_refused(self):
        (self.root / "config" / "settings.json").write_text('{"mode": "live"}')
        code, out = run("status", root=self.root)
        self.assertEqual(code, 2)
        self.assertFalse(out["ok"])
        self.assertIn("not allowed", out["errors"][0])

    def test_bad_now_is_error_envelope(self):
        code, out = run("clock", "--now", "garbage", root=self.root)
        self.assertEqual(code, 2)
        self.assertFalse(out["ok"])


if __name__ == "__main__":
    unittest.main()
