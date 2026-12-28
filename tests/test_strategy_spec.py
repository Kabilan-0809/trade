"""Phase 1: versioned research specifications (offline, no market data)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from nse_trader.strategy import spec as S

ROOT = Path(__file__).resolve().parent.parent
REAL = ROOT / "config" / "strategies"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.folder = self.tmp / "config" / "strategies"
        shutil.copytree(REAL, self.folder)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def read(self, name):
        return json.loads((self.folder / name).read_text(encoding="utf-8"))

    def write(self, name, doc):
        (self.folder / name).write_text(json.dumps(doc, indent=2), encoding="utf-8")

    def relock(self):
        lock = self.read(S.LOCK_FILE)
        lock["baselines"] = S.lock_entries(self.folder)
        self.write(S.LOCK_FILE, lock)

    def edit_baseline(self, name, fn):
        """Change a baseline AND re-lock it, to test the validators (not the lock)."""
        doc = self.read(name)
        fn(doc)
        self.write(name, doc)
        self.relock()

    def assertSpecError(self, text):
        return self.assertRaisesRegex(S.SpecError, text)


class RealConfigTests(Base):
    def test_project_specs_are_valid_and_locked(self):
        base = S.load_baselines(REAL)
        self.assertEqual(set(base), {f"{i}@{v}" for i in ("common", "momentum_continuation", "vwap_reversal",
                                                          "portfolio", "execution") for v in (1, 2)} | {"common@3", "simulator@1", "simulator@2"}
                         | {"execution@3", "lsrr@1", "lsrr@2"}    # LSRR (additive); legacy current refs unchanged
                         | {"execution@4", "lsrr@3"}              # paper quote execution (U3, U6 2026-12-20)
                         | {"execution@5", "lsrr@4"})             # depth-aware paper execution (Q7, U5 2026-12-20)
        self.assertEqual(set(S.current_refs(REAL, base).values()),
                         {"common@3", "momentum_continuation@2", "vwap_reversal@2", "portfolio@2", "execution@2",
                          "simulator@2"})
        exps = S.load_experiments(REAL, base)
        self.assertGreaterEqual(len(exps), 20)
        for r in exps.values():
            self.assertIn(r["base"], base)
            self.assertNotEqual(r["change"]["from"], r["change"]["to"])

    def test_baseline_values_match_the_agreed_research_defaults(self):
        base = S.load_baselines(REAL)
        m = base["momentum_continuation@1"]["doc"]
        self.assertEqual((m["entry"]["min_ema_separation_atr"], m["entry"]["min_relative_volume"],
                          m["entry"]["min_efficiency_ratio"], m["entry"]["max_vwap_crossings"]), (0.3, 1.5, 0.3, 2))
        self.assertEqual((m["exits"]["stop_atr"], m["exits"]["target_r"], m["exits"]["time_exit_bars"]), (1.2, 2.0, 12))
        r = base["vwap_reversal@1"]["doc"]
        self.assertEqual((r["entry"]["min_vwap_extension_atr"], r["entry"]["min_relative_volume"],
                          r["exits"]["stop_buffer_atr"], r["exits"]["time_exit_bars"]), (1.5, 1.2, 0.1, 6))
        self.assertIsNone(r["exits"]["target_r"])
        c = base["common@1"]["doc"]
        self.assertEqual((c["entry_cutoff"], c["square_off"]), ("14:30", "15:10"))
        self.assertEqual(c["historical_eligibility_policy"], "fail_closed")
        p = base["portfolio@1"]["doc"]["limits"]
        self.assertEqual((p["max_open_positions"], p["max_long_positions"], p["max_short_positions"],
                          p["risk_per_trade_pct"], p["max_open_risk_pct"], p["max_daily_loss_pct"]),
                         (5, 3, 3, 0.25, 1.0, 1.0))
        e = base["execution@1"]["doc"]
        self.assertFalse(e["costs"]["verified"])
        self.assertEqual(e["same_bar_policy"], "stop_first")

    def test_hash_ignores_key_order(self):
        self.assertEqual(S.spec_hash({"a": 1, "b": [1, 2]}), S.spec_hash({"b": [1, 2], "a": 1}))
        self.assertNotEqual(S.spec_hash({"a": 1}), S.spec_hash({"a": 1.5}))


class LockTests(Base):
    def test_edited_baseline_is_refused(self):
        doc = self.read("momentum_continuation.v1.json")
        doc["entry"]["min_relative_volume"] = 1.0
        self.write("momentum_continuation.v1.json", doc)
        with self.assertSpecError("immutable"):
            S.load_baselines(self.folder)

    def test_unlocked_new_version_is_refused(self):
        doc = self.read("momentum_continuation.v1.json")
        doc["version"] = 3
        self.write("momentum_continuation.v3.json", doc)
        with self.assertSpecError("not in baselines.lock.json"):
            S.load_baselines(self.folder)

    def test_new_version_with_lock_entry_is_accepted(self):
        doc = self.read("momentum_continuation.v2.json")
        doc["version"] = 3
        doc["entry"]["min_relative_volume"] = 1.8
        self.write("momentum_continuation.v3.json", doc)
        lock = self.read(S.LOCK_FILE)
        lock["baselines"]["momentum_continuation@3"] = S.spec_hash(doc)
        self.write(S.LOCK_FILE, lock)
        base = S.load_baselines(self.folder)
        self.assertEqual(base["momentum_continuation@1"]["doc"]["entry"]["min_relative_volume"], 1.5)
        self.assertEqual(base["momentum_continuation@3"]["doc"]["entry"]["min_relative_volume"], 1.8)
        self.assertEqual(S.current_refs(self.folder, base)["momentum_continuation"], "momentum_continuation@2")

    def test_missing_locked_file_is_refused(self):
        (self.folder / "vwap_reversal.v1.json").unlink()
        with self.assertSpecError("file is missing"):
            S.load_baselines(self.folder)

    def test_version_in_file_must_match_name(self):
        self.edit_baseline("portfolio.v1.json", lambda d: d.update(version=3))
        with self.assertSpecError("do not match the file name"):
            S.load_baselines(self.folder)


class ValidatorTests(Base):
    def check(self, name, fn, text):
        self.edit_baseline(name, fn)
        with self.assertSpecError(text):
            S.load_baselines(self.folder)

    def test_unknown_and_missing_keys(self):
        self.check("common.v1.json", lambda d: d.update(surprise=1), "unknown")

    def test_missing_key(self):
        self.check("common.v1.json", lambda d: d.pop("square_off"), "missing")

    def test_overlapping_windows(self):
        self.check("common.v1.json", lambda d: d["windows"]["opening"].update(end="10:35"), "overlap")

    def test_window_after_entry_cutoff(self):
        self.check("common.v1.json", lambda d: d["windows"]["late"].update(end="14:45"), "entry_cutoff")

    def test_window_off_grid(self):
        self.check("common.v1.json", lambda d: d["windows"]["opening"].update(start="09:22"), "5-minute grid")

    def test_square_off_must_precede_closing_window(self):
        self.check("common.v1.json", lambda d: d.update(square_off="15:20"), "square_off")

    def test_safety_flags_cannot_be_disabled(self):
        self.check("common.v1.json",
                   lambda d: d["eligibility"].update(reject_unknown_short_eligibility=False), "safety")

    def test_unknown_historical_policy(self):
        self.check("common.v1.json", lambda d: d.update(historical_eligibility_policy="assume"),
                   "historical_eligibility_policy")

    def test_strategy_unknown_window(self):
        self.check("momentum_continuation.v1.json", lambda d: d.update(windows=["opening", "night"]), "unknown")

    def test_strategy_bad_ranking(self):
        self.check("vwap_reversal.v1.json", lambda d: d.update(ranking=["abs_change_pct"]), "ranking")

    def test_strategy_duplicate_side(self):
        self.check("momentum_continuation.v1.json", lambda d: d.update(sides=["long", "long"]), "sides")

    def test_strategy_negative_threshold(self):
        self.check("momentum_continuation.v1.json", lambda d: d["exits"].update(stop_atr=0), "stop_atr")

    def test_ema_order(self):
        self.check("momentum_continuation.v1.json", lambda d: d["indicators"].update(ema_slow=9), "ema_slow")

    def test_boolean_is_not_a_number(self):
        self.check("momentum_continuation.v1.json", lambda d: d["entry"].update(min_relative_volume=True),
                   "expected a number")

    def test_pyramiding_refused(self):
        self.check("portfolio.v1.json", lambda d: d["limits"].update(pyramiding=True), "pyramiding")

    def test_open_risk_below_trade_risk(self):
        self.check("portfolio.v1.json", lambda d: d["limits"].update(max_open_risk_pct=0.1), "max_open_risk_pct")

    def test_side_limit_above_total(self):
        self.check("portfolio.v1.json", lambda d: d["limits"].update(max_long_positions=6), "max_long_positions")

    def test_slippage_order(self):
        self.check("execution.v1.json",
                   lambda d: d["slippage_scenarios"]["severe"].update(bps_per_side=1.0), "base <= conservative")

    def test_unimplemented_fill_rule(self):
        self.check("execution.v1.json", lambda d: d.update(same_bar_policy="target_first"), "same_bar_policy")


class ExperimentTests(Base):
    def exp(self, eid="x_test", base="momentum_continuation@2", path="entry.min_relative_volume", value=2.5,
            purpose="sensitivity"):
        doc = {"format": 1, "kind": "experiment", "id": eid, "base": base, "purpose": purpose,
               "change": {"path": path, "value": value}, "description": "test"}
        self.write(f"experiments/{eid}.json", doc)

    def load(self):
        return S.load_experiments(self.folder, S.load_baselines(self.folder))

    def test_resolves_one_change(self):
        self.exp()
        r = self.load()["x_test"]
        self.assertEqual(r["change"], {"path": "entry.min_relative_volume", "from": 1.5, "to": 2.5})
        self.assertEqual(r["spec"]["entry"]["min_relative_volume"], 2.5)
        self.assertNotEqual(r["sha256"], S.load_baselines(self.folder)["momentum_continuation@2"]["sha256"])

    def test_baseline_untouched_by_experiment(self):
        self.exp()
        base = S.load_baselines(self.folder)
        S.load_experiments(self.folder, base)
        self.assertEqual(base["momentum_continuation@2"]["doc"]["entry"]["min_relative_volume"], 1.5)

    def test_unknown_path(self):
        self.exp(path="entry.min_rvol")
        with self.assertSpecError("does not exist"):
            self.load()

    def test_no_op(self):
        self.exp(value=1.5)
        with self.assertSpecError("no change"):
            self.load()

    def test_int_equal_to_float_is_no_op(self):
        self.exp(path="exits.target_r", value=2)
        with self.assertSpecError("no change"):
            self.load()

    def test_frozen(self):
        self.exp(path="version", value=9)
        with self.assertSpecError("cannot be changed"):
            self.load()

    def test_type_mismatch(self):
        self.exp(path="exits.opposite_ema_cross", value=1)
        with self.assertSpecError("type"):
            self.load()

    def test_result_revalidated(self):
        self.exp(path="entry.min_relative_volume", value=-1)
        with self.assertSpecError("result invalid"):
            self.load()

    def test_unknown_base(self):
        self.exp(base="momentum_continuation@7")
        with self.assertSpecError("unknown base"):
            self.load()

    def test_duplicate_resolved_spec(self):
        self.exp(eid="x_dup", path="entry.min_relative_volume", value=2.0)
        with self.assertSpecError("same spec"):
            self.load()

    def test_two_changes_not_expressible(self):
        doc = {"format": 1, "kind": "experiment", "id": "x_two", "base": "momentum_continuation@2",
               "purpose": "sensitivity", "change": {"path": "entry.min_relative_volume", "value": 2.5},
               "changes": [{"path": "exits.stop_atr", "value": 1.0}], "description": "two"}
        self.write("experiments/x_two.json", doc)
        with self.assertSpecError("unknown"):
            self.load()

    def test_file_name_must_equal_id(self):
        self.exp(eid="x_test")
        os.rename(self.folder / "experiments" / "x_test.json", self.folder / "experiments" / "other.json")
        with self.assertSpecError("file name"):
            self.load()


class CliTests(Base):
    def run_cli(self, *argv):
        from nse_trader.__main__ import main
        old = os.environ.get("NSE_TRADER_ROOT")
        os.environ["NSE_TRADER_ROOT"] = str(self.tmp)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = main(["--now", "2026-12-04 10:00", "strategy", *argv])
        finally:
            if old is None:
                os.environ.pop("NSE_TRADER_ROOT", None)
            else:
                os.environ["NSE_TRADER_ROOT"] = old
        return code, json.loads(out.getvalue())

    def test_validate_ok_with_warnings(self):
        code, env = self.run_cli("validate")
        self.assertEqual(code, 0)
        self.assertTrue(env["data"]["valid"])
        self.assertTrue(any("UNVERIFIED" in w for w in env["warnings"]))
        self.assertTrue(any("UNVERIFIED HISTORICAL TRADABILITY ASSUMPTION" in w for w in env["warnings"]))
        self.assertEqual(env["data"]["current"]["common"], "common@3")

    def test_show_unknown_is_a_valid_no(self):
        code, env = self.run_cli("show", "--ref", "nothing")
        self.assertEqual(code, 1)
        self.assertFalse(env["data"]["found"])

    def test_tampered_baseline_is_an_error(self):
        doc = self.read("vwap_reversal.v1.json")
        doc["entry"]["min_relative_volume"] = 0.5
        self.write("vwap_reversal.v1.json", doc)
        code, env = self.run_cli("validate")
        self.assertEqual(code, 2)
        self.assertIn("immutable", env["errors"][0])


if __name__ == "__main__":
    unittest.main()
