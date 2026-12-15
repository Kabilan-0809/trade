"""Per-session disk checkpoints and safe resume of backtests (SYNTHETIC fixtures only).

These tests interrupt runs in-process (an exception at a chosen point) and resume from the committed file.
They prove the checkpoint/resume logic; they do NOT prove recovery from a real Windows restart, power loss
or a killed process (that needs an operational test on the real machine).
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nse_trader.backtest import data as D
from nse_trader.backtest import engine as BE
from nse_trader.backtest import metrics as M
from nse_trader.portfolio.book import BookError
from tests.sim_fixtures import flat, mom_signal, t
from tests.test_backtest import FOLDER, K1, K2, START, days, scripted_cfg, scripted_world

PLAN = {   # 6 planned sessions per key: momentum and reversal patterns spread over the run
    "SYN|AAA": ["rise", "flat", "rev_long", "flat", "fall", "flat"],
    "SYN|BBB": ["flat", "fall", "flat", "rise", "flat", "rev_long"],
    "SYN|CCC": ["rev_long", "flat", "rise", "flat", "flat", "rise"],
}
W = D.build_world("t-ckpt", start=START, warmup=20, plan=PLAN, active_vol_factor=3)
FIRST = W.sessions()[20].isoformat()


class Interrupted(Exception):
    """Stands in for a crash / kill at a chosen point."""


def cfg(run_id="ckpt", **kw) -> BE.BacktestConfig:
    kw.setdefault("circuit", "exploratory")
    kw.setdefault("start", FIRST)
    return BE.BacktestConfig(run_id=run_id, mode="synthetic", **kw)


def canon(st: dict) -> str:
    return json.dumps(st, sort_keys=True, default=str)


def trades(st: dict) -> list[dict]:
    return [tr for c in st["chains"] for s in c["sessions"] for tr in s["trades"]]


def file_sha(p: Path) -> str:
    return json.loads(p.read_text(encoding="utf-8"))["sha256"]


_WHOLE: dict = {}


def whole(c=None) -> dict:
    """Uninterrupted reference run (checkpointing on, in its own folder)."""
    c = c or cfg()
    key = canon(c.to_dict())
    if key not in _WHOLE:
        with tempfile.TemporaryDirectory() as td:
            st, p = BE.run_checkpointed(BE.open_run(Path(td), c, W, folder=FOLDER, resume=False), Path(td))
            _WHOLE[key] = {"state": st, "sha": file_sha(p), "file": json.loads(p.read_text(encoding="utf-8"))}
    return _WHOLE[key]


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def interrupt_after(self, n: int, c=None, before_commit=False, src=W, scripted=None) -> Path:
        """Run until the n-th completed session, then 'crash' (after or before committing it)."""
        c = c or cfg()
        bt = BE.open_run(self.root, c, src, folder=FOLDER, resume=False, scripted=scripted)
        calls = {"n": 0}

        def commit(st):
            calls["n"] += 1
            if before_commit and calls["n"] == n:
                raise Interrupted
            BE.save(st, self.root)
            if calls["n"] == n:
                raise Interrupted

        with self.assertRaises(Interrupted):
            bt.run(checkpoint=commit)
        return BE.run_path(self.root, c.mode, c.run_id)

    def resume(self, c=None, src=W, scripted=None) -> tuple[dict, int]:
        """Resume from disk; returns (final state, number of sessions processed after the resume)."""
        c = c or cfg()
        bt = BE.open_run(self.root, c, src, folder=FOLDER, resume=True, scripted=scripted)
        n = {"k": 0}

        def commit(st):
            n["k"] += 1
            BE.save(st, self.root)

        st = bt.run(checkpoint=commit)
        BE.save(st, self.root)
        return st, n["k"]

    # 1
    def test_01_checkpoint_after_every_completed_session(self):
        c = cfg()
        bt = BE.open_run(self.root, c, W, folder=FOLDER, resume=False)
        p = BE.run_path(self.root, c.mode, c.run_id)
        seen = []
        real_save = BE.save

        def spy(st, root):
            out = real_save(st, root)
            disk = BE.load(p)                                          # what is on disk right after the commit
            seen.append([x["sessions_completed"] for x in disk["progress"]["chains"]])
            return out

        with mock.patch.object(BE, "save", spy):
            st, _ = BE.run_checkpointed(bt, self.root)
        n = len(W.sessions()) - 20
        self.assertEqual(len(st["chains"]), 2)                          # separate books: one chain per strategy
        commits = seen[:-1]                                             # the last one is the final commit
        self.assertEqual(len(commits), 2 * n)
        expected = [[i, 0] for i in range(1, n + 1)] + [[n, i] for i in range(1, n + 1)]
        self.assertEqual(commits, expected)
        prog = st["progress"]
        self.assertEqual(prog["checkpoint_format"], BE.CHECKPOINT_FORMAT)
        self.assertEqual((prog["sessions_completed"], prog["sessions_total"]), (2 * n, 2 * n))
        self.assertEqual(prog["chains"][0]["last_completed_session"], W.sessions()[-1].isoformat())
        self.assertIsNone(prog["chains"][0]["next_session"])
        doc = json.loads(p.read_text(encoding="utf-8"))
        self.assertEqual(doc["checkpoint_format"], BE.CHECKPOINT_FORMAT)
        self.assertEqual(doc["run"]["data_fingerprint"], W.fingerprint())
        for k in ("config_hash", "code_fingerprint", "metadata"):
            self.assertIn(k, doc["run"])
        md = doc["run"]["metadata"]
        for k in ("run_id", "date_range", "slippage_scenario", "circuit_scenario", "liquidity_scenario", "specs",
                  "capital", "session_policy", "eligibility_assumptions", "data_fingerprint"):
            self.assertIn(k, md)

    # 2, 3, 4: the key comparison
    def test_02_03_04_interrupted_resume_equals_uninterrupted(self):
        ref = whole()
        n = len(W.sessions()) - 20
        self.assertGreater(len(trades(ref["state"])), 0, "the fixture must produce trades")
        for stop in (1, n - 1, n, n + 2, 2 * n - 1):                    # inside chain 1, at its end, inside chain 2
            with self.subTest(stop=stop):
                shutil.rmtree(self.root, ignore_errors=True)
                self.root.mkdir()
                p = self.interrupt_after(stop)
                disk = BE.load(p)
                self.assertEqual(disk["progress"]["sessions_completed"], stop)
                self.assertEqual(disk["status"], "running")
                st, processed = self.resume()
                self.assertEqual(processed, 2 * n - stop)               # completed sessions are never re-run
                self.assertEqual(canon(st), canon(ref["state"]))        # final state, trades, sessions identical
                self.assertEqual(file_sha(p), ref["sha"])               # final checkpoint checksum identical
                self.assertEqual(canon(M.report(st)), canon(M.report(ref["state"])))   # metrics identical
                tr = trades(st)
                ids = [(x["chain"], x["intent_id"]) for x in tr]
                self.assertEqual(len(ids), len(set(ids)))               # no duplicated trades
                self.assertEqual(ids, [(x["chain"], x["intent_id"]) for x in trades(ref["state"])])

    def test_02b_crash_before_commit_reruns_that_session_only(self):
        ref = whole()
        p = self.interrupt_after(3, before_commit=True)                # session 3 finished in memory, never committed
        self.assertEqual(BE.load(p)["progress"]["sessions_completed"], 2)
        st, processed = self.resume()
        self.assertEqual(processed, 2 * (len(W.sessions()) - 20) - 2)
        self.assertEqual(canon(st), canon(ref["state"]))

    # 5
    def test_05_corrupted_or_incomplete_checkpoint_rejected(self):
        p = self.interrupt_after(2)
        good = p.read_bytes()
        cases = {
            "truncated": good[: len(good) // 2],
            "empty": b"",
            "not json": b"\x00\x01garbage",
        }
        doc = json.loads(good)
        doc["run"]["chains"][0]["sessions"][0]["trades"] = []           # tampered: checksum no longer matches
        cases["tampered"] = json.dumps(doc).encode()
        for name, body in cases.items():
            with self.subTest(name=name):
                p.write_bytes(body)
                with self.assertRaises(BE.BacktestError) as cm:
                    BE.open_run(self.root, cfg(), W, folder=FOLDER, resume=True)
                self.assertIn("NOT restarted", str(cm.exception))
        # structurally incomplete but correctly checksummed (e.g. a session result missing): refused
        doc = json.loads(good)
        st = doc["run"]
        st["chains"][0]["sessions"] = st["chains"][0]["sessions"][:1]
        p.write_bytes(good)
        BE.save(st, self.root)
        with self.assertRaises(BE.BacktestError) as cm:
            BE.open_run(self.root, cfg(), W, folder=FOLDER, resume=True)
        self.assertIn("incomplete or inconsistent", str(cm.exception))
        # unsupported checkpoint format
        p.write_bytes(good)
        d2 = json.loads(good)
        d2["checkpoint_format"] = 99
        p.write_text(json.dumps(d2))
        with self.assertRaises(BE.BacktestError):
            BE.open_run(self.root, cfg(), W, folder=FOLDER, resume=True)

    def test_05b_never_silently_restarts(self):
        with self.assertRaises(BE.BacktestError) as cm:                # --resume without a checkpoint
            BE.open_run(self.root, cfg(), W, folder=FOLDER, resume=True)
        self.assertIn("refusing to start from the beginning", str(cm.exception))
        self.interrupt_after(1)
        with self.assertRaises(BE.BacktestError):                       # existing run without --resume
            BE.open_run(self.root, cfg(), W, folder=FOLDER, resume=False)

    # 6
    def test_06_configuration_mismatch_rejected(self):
        self.interrupt_after(2)
        for change in ({"slippage": "severe"}, {"liquidity": "exploratory"}, {"circuit": "strict"},
                       {"session_policy": "REJECT_UNRESOLVED"}, {"strategies": ["momentum_continuation"]},
                       {"capital": 500_000.0}, {"end": W.sessions()[-2].isoformat()},
                       {"experiments": ["mom_rvol_2_0"]}):
            with self.subTest(change=change):
                with self.assertRaises(BE.BacktestError):
                    BE.open_run(self.root, cfg(**change), W, folder=FOLDER, resume=True)
        # the same file under another run id is refused too (run id is checked, not only the hash)
        src = BE.run_path(self.root, "synthetic", "ckpt")
        other = BE.run_path(self.root, "synthetic", "ckpt-other")
        shutil.copy(src, other)
        with self.assertRaises(BE.BacktestError):
            BE.open_run(self.root, cfg("ckpt-other"), W, folder=FOLDER, resume=True)
        # code fingerprint mismatch
        with mock.patch.object(BE, "code_fingerprint", lambda: "0" * 64):
            with self.assertRaises(BE.BacktestError):
                BE.open_run(self.root, cfg(), W, folder=FOLDER, resume=True)

    # 7
    def test_07_dataset_or_gate_fingerprint_mismatch_rejected(self):
        self.interrupt_after(2)

        class OtherFingerprint:
            """The same world reporting another data fingerprint (for historical runs the data fingerprint IS
            the readiness-gate fingerprint: HistoricalSource.fingerprint() returns readiness['fingerprint'])."""
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def fingerprint(self):
                return "f" * 64

        with self.assertRaises(BE.BacktestError) as cm:
            BE.open_run(self.root, cfg(), OtherFingerprint(W), folder=FOLDER, resume=True)
        self.assertIn("differs", str(cm.exception))
        changed = D.build_world("t-ckpt", start=START, warmup=20, plan=PLAN, active_vol_factor=4)
        with self.assertRaises(BE.BacktestError):                       # different data, same fixture id
            BE.open_run(self.root, cfg(), changed, folder=FOLDER, resume=True)

    def test_07b_historical_data_fingerprint_is_the_gate_fingerprint(self):
        src = D.HistoricalSource.__new__(D.HistoricalSource)
        src.readiness = {"fingerprint": "e" * 64}
        self.assertEqual(src.fingerprint(), "e" * 64)

    # 8
    def test_08_interrupted_atomic_write_keeps_previous_checkpoint(self):
        p = self.interrupt_after(2)
        before = p.read_bytes()
        st = BE.load(p)
        st2 = json.loads(json.dumps(st))
        st2["chains"][0]["capital"] += 1

        def boom(src, dst):
            Path(src).write_text('{"partial', encoding="utf-8")          # a torn temp file
            raise OSError("simulated crash during replace")

        with mock.patch.object(BE.os, "replace", boom):
            with self.assertRaises(OSError):
                BE.save(st2, self.root)
        self.assertEqual(p.read_bytes(), before)                        # the committed checkpoint is untouched
        self.assertEqual(canon(BE.load(p)), canon(st))
        self.assertTrue(p.with_name(p.name + ".tmp").exists())          # the stray temp file is never read
        self.assertEqual([x.name for _, x in BE.list_runs(self.root)], [p.name])
        st_final, _ = self.resume()
        self.assertEqual(canon(st_final), canon(whole()["state"]))

    def test_08b_transient_windows_lock_is_retried(self):
        p = self.interrupt_after(1)
        st = BE.load(p)
        real, n = BE.os.replace, {"k": 0}

        def flaky(src, dst):
            n["k"] += 1
            if n["k"] < 3:
                raise PermissionError("[WinError 5] Access is denied")
            return real(src, dst)

        with mock.patch.object(BE.os, "replace", flaky), mock.patch.object(BE, "REPLACE_WAIT_S", 0):
            BE.save(st, self.root)
        self.assertEqual(n["k"], 3)
        self.assertEqual(canon(BE.load(p)), canon(st))

    # 9
    def test_09_unresolved_positions_and_capital_survive_restart(self):
        ds = days(3)
        k1 = [b for b in flat(day=ds[0]) if b.start < t("14:20", ds[0])]    # no exit possible on day 1
        w = scripted_world("t-ckpt-unres", {K1: [k1, flat(day=ds[1]), flat(day=ds[2])],
                                            K2: [flat(day=d) for d in ds]}, ds)
        sigs = [mom_signal(K1, t("14:00", ds[0])), mom_signal(K2, t("10:30", ds[1])),
                mom_signal(K2, t("10:30", ds[2]))]
        c = scripted_cfg("ckpt-unres", ds)
        ref = BE.Backtest(c, w, folder=FOLDER, scripted=sigs).run()
        p = self.interrupt_after(1, c=c, src=w, scripted=sigs)
        disk = BE.load(p)
        ch = disk["chains"][0]
        self.assertEqual([u["key"] for u in ch["unresolved_ledger"]], [K1])
        self.assertGreater(ch["locked_capital"], 0)
        self.assertAlmostEqual(ch["capital"], ch["sessions"][0]["end_equity_realised"] - ch["locked_capital"])
        self.assertIsNotNone(ch["sessions"][0]["unresolved"])
        st, processed = self.resume(c=c, src=w, scripted=sigs)
        self.assertEqual(processed, 2)
        self.assertEqual(canon(st), canon(ref))
        c2 = st["chains"][0]
        self.assertEqual(c2["locked_capital"], ch["locked_capital"])
        self.assertEqual(c2["unresolved_ledger"], ch["unresolved_ledger"])
        self.assertAlmostEqual(c2["sessions"][1]["start_capital"], ch["capital"])

    # 10
    def test_10_resume_after_final_session_processes_nothing(self):
        ref = whole()
        n = 2 * (len(W.sessions()) - 20)
        p = self.interrupt_after(n)                                      # crash after the last commit, before "completed"
        self.assertEqual(BE.load(p)["status"], "running")
        st, processed = self.resume()
        self.assertEqual(processed, 0)
        self.assertEqual(st["status"], "completed")
        self.assertEqual(canon(st), canon(ref["state"]))
        before = p.read_bytes()
        st2, processed2 = self.resume()                                  # resuming a completed run: no-op
        self.assertEqual(processed2, 0)
        self.assertEqual(canon(st2), canon(st))
        self.assertEqual(p.read_bytes(), before)

    def test_11_until_checkpoint_inside_a_session_still_resumes_identically(self):
        ref = whole()
        c = cfg()
        bt = BE.open_run(self.root, c, W, folder=FOLDER, resume=False)
        day = W.sessions()[22]
        st, p = BE.run_checkpointed(bt, self.root, until=t("11:03", day))
        disk = BE.load(p)
        self.assertEqual(disk["chains"][0]["current"]["day"], day.isoformat())
        self.assertEqual(disk["progress"]["chains"][0]["in_session"], day.isoformat())
        final, _ = self.resume()
        self.assertEqual(canon(final), canon(ref["state"]))

    def test_12_progress_messages_and_run_checkpointed(self):
        msgs = []
        bt = BE.open_run(self.root, cfg(), W, folder=FOLDER, resume=False)
        st, p = BE.run_checkpointed(bt, self.root, progress=msgs.append)
        n = 2 * (len(W.sessions()) - 20)
        self.assertEqual(len(msgs), n + 1)
        self.assertTrue(all(m.startswith("checkpoint committed ckpt.json") for m in msgs[:-1]))
        self.assertIn("1/6 sessions", msgs[0])
        self.assertTrue(msgs[-1].startswith("run completed"))
        self.assertEqual(canon(st), canon(whole()["state"]))


class CliCheckpointTests(unittest.TestCase):
    """`backtest run` through the CLI on the SYNTHETIC demo preset, runtime redirected to a temp folder."""

    def setUp(self):
        from nse_trader import __main__ as CLI
        self.CLI = CLI
        self.tmp = Path(tempfile.mkdtemp())
        real = CLI.project_paths()
        self.paths = mock.Mock(wraps=real)
        self.paths.root = real.root
        self.paths.runtime = self.tmp
        self.end = D.preset_world("demo").sessions()[22].isoformat()        # 3 sessions per chain

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *extra):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        out, err = io.StringIO(), io.StringIO()
        argv = ["backtest", "run", "--mode", "synthetic", "--preset", "demo", "--run-id", "cli-ckpt",
                "--end", self.end, *extra]
        with mock.patch.object(self.CLI, "project_paths", return_value=self.paths), \
                redirect_stdout(out), redirect_stderr(err):
            code = self.CLI.main(argv)
        return code, json.loads(out.getvalue()), err.getvalue()

    def test_cli_crash_reports_last_checkpoint_and_resume_completes(self):
        real = BE.Backtest._session
        n = {"k": 0}

        def crash_on_third(self_, ch, day, until):
            n["k"] += 1
            if n["k"] == 3:
                raise RuntimeError("simulated crash")
            return real(self_, ch, day, until)

        with mock.patch.object(BE.Backtest, "_session", crash_on_third):
            code, env, err = self.cli()
        self.assertEqual(code, 2)                                         # every failure is exit 2, never 1
        self.assertFalse(env["ok"])
        self.assertIn("RuntimeError: simulated crash", env["errors"][0])
        self.assertIn("2/3 sessions, last completed", env["data"]["last_committed_checkpoint"])
        self.assertEqual(err.count("checkpoint committed cli-ckpt.json"), 2)
        code, env, err = self.cli()                                       # no silent restart over it
        self.assertEqual(code, 2)
        self.assertIn("--resume", env["errors"][0])
        code, env, err = self.cli("--resume")
        self.assertEqual(code, 0, env["errors"])
        self.assertEqual(env["data"]["status"], "completed")
        self.assertIn("resuming cli-ckpt.json from the committed checkpoint", err)
        self.assertEqual(env["data"]["progress"]["sessions_completed"], 6)
        resumed = BE.load(self.tmp / "backtest" / "synthetic" / "cli-ckpt.json")
        shutil.rmtree(self.tmp / "backtest")
        code, env, _ = self.cli()                                         # uninterrupted reference run
        self.assertEqual(code, 0)
        self.assertEqual(canon(BE.load(self.tmp / "backtest" / "synthetic" / "cli-ckpt.json")), canon(resumed))

    def test_cli_resume_without_checkpoint_is_refused(self):
        code, env, _ = self.cli("--resume")
        self.assertEqual(code, 2)
        self.assertIn("refusing to start from the beginning", env["errors"][0])
        self.assertFalse((self.tmp / "backtest" / "synthetic" / "cli-ckpt.json").exists())


if __name__ == "__main__":
    unittest.main()
