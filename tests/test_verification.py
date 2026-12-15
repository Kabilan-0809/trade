"""Recorded live verification is reported as past evidence, never as current health."""

import shutil
import tempfile
import unittest
from pathlib import Path

from nse_trader import verification as V
from tests.test_cli import ROOT, run


class VerificationRecordTest(unittest.TestCase):
    def test_upstox_record_is_historical_and_dated(self):
        rec = V.live_verification("upstox")
        self.assertEqual(rec["result"], "passed")
        self.assertEqual(rec["kind"], "historical")
        self.assertEqual(rec["completed_at"], "2026-12-03T11:46:00+05:30")
        self.assertIn("live scanning", rec["not_covered"])

    def test_record_is_a_copy(self):
        V.live_verification("upstox")["not_covered"].append("x")
        self.assertNotIn("x", V.live_verification("upstox")["not_covered"])

    def test_note_says_past_result_not_health(self):
        note = V.live_data_note("upstox")
        self.assertIn("last verified 2026-12-03 11:38-11:46 IST", note)
        self.assertIn("not a current health check", note)
        self.assertNotIn("not yet verified", note)

    def test_unknown_provider_is_unverified(self):
        self.assertIsNone(V.live_verification("other"))
        self.assertIn("not verified", V.live_data_note("other"))


class StatusVerificationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "config", self.root / "config")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_status_carries_record_without_health_claim(self):
        code, out = run("status", "--now", "2026-12-02 10:00", root=self.root)
        self.assertEqual(code, 0)
        rec = out["data"]["market_data"]["live_verification"]
        self.assertEqual((rec["provider"], rec["kind"]), ("upstox", "historical"))
        self.assertNotIn("healthy", out["data"]["market_data"])

    def test_live_scan_still_blocked(self):
        code, out = run("scan", "--now", "2026-12-02 10:00", root=self.root)
        self.assertEqual(code, 2)
        self.assertIn("live scanning is blocked", out["errors"][0])


if __name__ == "__main__":
    unittest.main()
