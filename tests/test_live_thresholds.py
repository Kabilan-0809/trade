"""P0: locked paper configuration (D8 thresholds, U1 subscription policy)."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from nse_trader.live import thresholds as T

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "config" / "paper"


class ApprovedValuesTests(unittest.TestCase):
    """The file must carry exactly the values approved in docs/PAPER_TRADING_DESIGN.md section 8 (D8)."""

    def setUp(self):
        self.doc = T.load(FOLDER, "paper_thresholds", 1)["doc"]
        self.s = self.doc["safety"]

    def test_safety_limits_equal_d8(self):
        s = self.s
        self.assertEqual(s["S1"]["candle_final_deadline_seconds"], 20)
        self.assertEqual((s["S2"]["client_ping_interval_seconds"], s["S2"]["pong_timeout_seconds"],
                          s["S2"]["server_ping_stale_multiple"], s["S2"]["recovery_healthy_seconds"]), (5, 10, 3, 60))
        self.assertIsNone(s["S2"]["server_ping_interval_seconds"])  # measured in P7 (Q13), never assumed
        self.assertFalse(s["S2"]["tick_frequency_is_health_signal"])
        self.assertEqual((s["S3"]["quote_max_age_seconds"], s["S3"]["max_wait_after_order_seconds"]), (1.0, 5.0))
        self.assertTrue(s["S3"]["quote_must_arrive_after_order"] and s["S3"]["require_valid_book"])
        self.assertEqual((s["S4"]["clock_offset_block_seconds"], s["S4"]["clock_offset_warn_seconds"]), (2.0, 0.5))
        self.assertEqual(s["S5"]["signal_validity_seconds"], 60)
        self.assertEqual(s["S6"]["minute_processing_max_seconds"], 60)
        self.assertEqual(len(s["S7"]["restart_conditions"]), 4)
        self.assertEqual(s["S8"]["systemic_unavailable_instruments"], 5)
        self.assertEqual((s["S9"]["engine_memory_max_gb"], s["S9"]["free_ram_min_gb"], s["S9"]["free_disk_min_gb"]),
                         (3.0, 1.0, 5.0))
        self.assertEqual((s["S10"]["token_valid_through"], s["S10"]["reverify_interval_minutes"]), ("15:45", 30))

    def test_objectives_equal_d8(self):
        o = self.doc["objectives"]
        self.assertEqual(o["O8"]["backoff_seconds"], [1, 2, 4, 8, 16, 30])
        self.assertEqual((o["O8"]["jitter_fraction"], o["O8"]["failed_cycles_before_feed_down"],
                          o["O8"]["max_open_connections"]), (0.2, 3, 1))
        self.assertEqual((o["O1"]["p50_seconds"], o["O1"]["p95_seconds"], o["O1"]["p99_seconds"]), (0.5, 1.0, 2.0))
        self.assertEqual(o["O6"]["max_rejected_entries_pct"], 1.0)
        self.assertEqual(o["O9"]["recovery_ready_max_seconds"], 120)
        self.assertTrue(o["O11"]["provisional"])

    def test_subscription_policy_is_u1(self):
        d = T.load(FOLDER, "paper_subscriptions", 1)["doc"]
        self.assertEqual(d["tiers"]["tradable"], {"mode": "full", "tradable": True})
        self.assertEqual(d["tiers"]["watch"], {"mode": "ltpc", "tradable": False})
        self.assertTrue(d["promoted_after_open_is_display_only"])
        self.assertLessEqual(d["max_full_keys"], d["documented_limits_unverified"]["full_keys_per_connection"])


class LockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for p in FOLDER.glob("*.json"):
            shutil.copy(p, self.tmp / p.name)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def _edit(self, name, fn):
        p = self.tmp / name
        d = json.loads(p.read_text(encoding="utf-8"))
        fn(d)
        p.write_text(json.dumps(d), encoding="utf-8")

    def test_edited_file_refused(self):
        self._edit("paper_thresholds.v1.json", lambda d: d["safety"]["S1"].update(candle_final_deadline_seconds=30))
        with self.assertRaisesRegex(T.PaperConfigError, "changed after locking"):
            T.load(self.tmp, "paper_thresholds", 1)

    def test_unlocked_file_refused(self):
        self._edit("paper.lock.json", lambda d: d["files"].pop("paper_subscriptions@1"))
        with self.assertRaisesRegex(T.PaperConfigError, "not locked"):
            T.load(self.tmp, "paper_subscriptions", 1)

    def test_missing_lock_refused(self):
        (self.tmp / "paper.lock.json").unlink()
        with self.assertRaises(T.PaperConfigError):
            T.load(self.tmp, "paper_thresholds", 1)

    def test_validators(self):
        base = json.loads((FOLDER / "paper_thresholds.v1.json").read_text(encoding="utf-8"))
        cases = [
            lambda d: d["safety"].pop("S9"),
            lambda d: d["safety"]["S2"].update(tick_frequency_is_health_signal=True),
            lambda d: d["safety"]["S3"].update(require_valid_book=False),
            lambda d: d["safety"]["S2"].update(pong_timeout_seconds=25),
            lambda d: d["safety"]["S4"].update(clock_offset_warn_seconds=3),
            lambda d: d["safety"]["S1"].update(candle_final_deadline_seconds=0),
            lambda d: d["safety"]["S5"].update(signal_validity_seconds=True),
            lambda d: d["objectives"]["O8"].update(max_open_connections=2),
            lambda d: d["objectives"]["O8"].update(backoff_seconds=[4, 2]),
        ]
        for fn in cases:
            d = json.loads(json.dumps(base))
            fn(d)
            with self.assertRaises(T.PaperConfigError):
                T.validate_thresholds(d)
        sub = json.loads((FOLDER / "paper_subscriptions.v1.json").read_text(encoding="utf-8"))
        for fn in (lambda d: d["tiers"]["watch"].update(tradable=True),
                   lambda d: d["tiers"]["tradable"].update(mode="ltpc"),
                   lambda d: d.update(max_full_keys=5000),
                   lambda d: d.update(priority=["tradable", "held", "shortlist", "watch"]),
                   lambda d: d.update(promoted_after_open_is_display_only=False),
                   lambda d: d.update(always_full_indices=["NSE_EQ|X"])):
            d = json.loads(json.dumps(sub))
            fn(d)
            with self.assertRaises(T.PaperConfigError):
                T.validate_subscriptions(d)

    def test_name_mismatch_refused(self):
        (self.tmp / "paper_thresholds.v1.json").rename(self.tmp / "paper_thresholds.v2.json")
        with self.assertRaisesRegex(T.PaperConfigError, "do not match"):
            T.load(self.tmp, "paper_thresholds", 2)


if __name__ == "__main__":
    unittest.main()
