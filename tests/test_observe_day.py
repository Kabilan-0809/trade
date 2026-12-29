"""Unattended observe-only day: token handling, task definition, restart rules, failure reporting. Offline."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, time as T, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import observe_day as D                                        # noqa: E402
import observe_session as O                                    # noqa: E402
import win_support as W                                        # noqa: E402
from nse_trader.clock import IST                               # noqa: E402

SECRET = "fake." + "A1b2-_" * 10
WIN = sys.platform == "win32"


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        p = mock.patch.dict(os.environ, {"NSE_TRADER_ROOT": t.name, D.TOKEN: SECRET})
        p.start()
        self.addCleanup(p.stop)


@unittest.skipUnless(WIN, "Windows only")
class TokenTests(Base):
    def test_stored_only_encrypted_and_restored(self):
        p = D.store_token(self.tmp, {D.TOKEN: SECRET, D.TYPE: "STANDARD", "OTHER": "x"})
        self.assertNotIn(SECRET.encode(), p.read_bytes())
        with mock.patch.dict(os.environ):
            del os.environ[D.TOKEN]
            D.load_token(self.tmp)
            self.assertEqual((os.environ[D.TOKEN], os.environ[D.TYPE]), (SECRET, "STANDARD"))

    def test_damaged_file_is_refused(self):
        p = D.store_token(self.tmp, {D.TOKEN: SECRET})
        p.write_bytes(p.read_bytes()[:-8] + b"AAAAAAA=")
        with self.assertRaises((OSError, ValueError)):
            D.load_token(self.tmp)

    def test_shape_and_messages_without_the_value(self):
        self.assertEqual(D.clean_token(f' "{SECRET}"\n'), SECRET)
        for bad in ("", "\x16", "short", SECRET + " " + SECRET, SECRET + "\x16"):
            with self.assertRaises(ValueError) as e:
                D.clean_token(bad)
            self.assertNotIn("A1b2", str(e.exception))

    def test_scrub(self):
        (self.tmp / "a.log").write_text(f"x {SECRET} y")
        (self.tmp / "b.log").write_text("fine")
        self.assertEqual(D.scrub(self.tmp), ["a.log"])
        self.assertEqual((self.tmp / "a.log").read_text(), "x <token removed> y")

    def test_failed_start_leaves_no_token_and_no_task(self):
        paths = SimpleNamespace(runtime=self.tmp)
        with mock.patch.object(W, "create_task", side_effect=OSError("refused")), \
                mock.patch.object(W, "delete_task") as gone, mock.patch.object(W, "end_task"), self.assertRaises(OSError):
            D.launch(O, paths, task="test")
        gone.assert_called_once_with("test")
        self.assertEqual(list(self.tmp.rglob("token.dpapi")), [])

    def test_start_needs_a_terminal_and_never_a_token_argument(self):
        with mock.patch.object(D, "preflight", return_value=[]), mock.patch.object(sys, "stdin", SimpleNamespace(
                isatty=lambda: False)), mock.patch.object(D, "launch") as go, mock.patch("builtins.print"):
            self.assertEqual(D.cmd_start(None), 2)
        go.assert_not_called()
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            D.main(["start", SECRET])

    def test_children_end_with_the_workflow(self):
        code = ("import sys,subprocess,time; sys.path.insert(0, r'%s'); import win_support as W; W.own_children(); "
                "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); print(p.pid, flush=True); "
                "time.sleep(60)" % (ROOT / "tools"))
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        child = p.stdout.readline().strip()
        p.kill()
        p.wait()
        p.stdout.close()
        for _ in range(50):
            alive = child in subprocess.run(["tasklist", "/fi", f"PID eq {child}"], capture_output=True, text=True).stdout
            if not alive:
                break
            time.sleep(0.1)
        self.assertFalse(alive)


class TaskTests(unittest.TestCase):
    def test_definition(self):
        now = datetime(2026, 12, 29, 8, 31)
        x = W.task_xml(command="C:/py & co/pythonw.exe", arguments='"a.py" run --day 2026-12-29', folder="C:/x", start=now,
                       end=now + timedelta(hours=9), every_minutes=5, user="PC\\me")
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        r = ET.fromstring(x.split("?>", 1)[1])
        g = lambda p: r.find(p, ns).text                        # noqa: E731
        self.assertEqual(g(".//t:RunLevel"), "LeastPrivilege")
        self.assertEqual(g(".//t:LogonType"), "InteractiveToken")
        self.assertEqual(g(".//t:MultipleInstancesPolicy"), "IgnoreNew")
        self.assertEqual(g(".//t:EndBoundary"), "2026-12-29T17:31:00")
        self.assertEqual(g(".//t:Command"), "C:/py & co/pythonw.exe")


class HealthTests(Base):
    def health(self, doc, code=0):
        with mock.patch.object(O.subprocess, "run", return_value=SimpleNamespace(returncode=code, stdout=json.dumps(doc),
                                                                                stderr="")), \
                mock.patch.object(O, "now_ist", lambda: datetime(2026, 12, 29, 8, 31, tzinfo=IST)):
            return O.health(O.Plan())[0]

    def test_only_a_healthy_token_that_lasts_is_accepted(self):
        ok = {"errors": [], "data": {"healthy": True, "token_expiry": "2026-12-30T03:30:00+05:30"}}
        self.assertEqual(self.health(ok), [])
        self.assertIn("expires", self.health({**ok, "data": {**ok["data"], "token_expiry": "2026-12-29T09:30:00+05:30"}})[0])
        self.assertIn("rejected", self.health({"errors": [], "data": {"healthy": False, "checks": [
            {"check": "token", "ok": False, "detail": "rejected"}]}}, 1)[0])
        self.assertTrue(self.health({}))


class Proc:
    """A fake engine: runs until killed, or exits by itself after `life` status checks."""
    n = 100

    def __init__(self, life=10 ** 9):
        Proc.n += 1
        self.pid, self.life, self.returncode = Proc.n, life, None

    def poll(self):
        self.life -= 1
        if self.returncode is None and self.life <= 0:
            self.returncode = 2
        return self.returncode

    def kill(self):
        self.returncode = 1

    def wait(self, timeout=None):
        self.returncode = 0 if self.returncode is None else self.returncode


class ObserveTests(Base):
    """The day at high speed: sleeping moves the clock."""

    def run_day(self, start, lives=(), age=lambda now, pid: 1.0, interrupted=False):
        t = [datetime(2026, 12, 29, *start, tzinfo=IST)]
        z, cmds, lives = t[0], [], list(lives)

        def sleep(s):
            t[0] += timedelta(seconds=s)

        def spawn(cmd, out):
            if "prepare" in cmd:
                p = Proc()
                p.returncode = 1
                return p
            cmds.append((f"{t[0]:%H:%M:%S}", cmd))
            return Proc(lives.pop(0) if lives else 10 ** 9)
        clock = SimpleNamespace(sleep=sleep, time=lambda: (t[0] - z).total_seconds(), monotonic=lambda: (t[0] - z).total_seconds())
        with mock.patch.object(O, "time", clock), mock.patch.object(O, "now_ist", lambda: t[0]), \
                mock.patch.object(O, "spawn", spawn), mock.patch.object(O, "_engine_age", age), \
                mock.patch.object(O, "interrupted", lambda d: interrupted or len(cmds) > 0), mock.patch.object(O, "say") as say:
            n = O.observe(O.Plan(), self.tmp)
        for _, c in cmds:
            self.assertEqual(c[3:6], ["desk", "start", "--observe"])      # never a trading start
        return n, cmds, [c.args[0] for c in say.call_args_list]

    def test_normal_day(self):
        n, cmds, _ = self.run_day((8, 31))
        self.assertEqual((n, [c[0][:5] for c in cmds]), (0, ["09:00", "11:45"]))
        self.assertIn("--recover", cmds[1][1])
        self.assertEqual([x for x in cmds[0][1] if x[2:3] == ":"], ["10:30", "13:30"])
        self.assertEqual([x for x in cmds[1][1] if x[2:3] == ":"], ["13:30"])

    def test_engine_that_keeps_stopping_is_retried_with_growing_pauses(self):
        n, cmds, said = self.run_day((8, 59), lives=[5, 5, 5, 5, 5, 5, 5, 5])
        self.assertGreaterEqual(n, 7)
        self.assertTrue(any("next try in 300 s" in x for x in said))

    def test_hanging_engine_is_replaced(self):
        n, cmds, said = self.run_day((14, 0), age=lambda now, pid: 500.0 if now.hour == 14 and now.minute < 5 else 1.0)
        self.assertTrue(any("stopped responding" in x for x in said))
        self.assertGreaterEqual(len(cmds), 2)

    def test_late_restart_of_the_workflow_continues(self):
        n, cmds, _ = self.run_day((13, 0), interrupted=True)
        self.assertEqual((n, len(cmds)), (0, 1))                          # 11:45 has passed: no second planned kill
        self.assertIn("--recover", cmds[0][1])

    def test_interrupted_reads_the_checkpoints(self):
        d = self.tmp / "runtime" / "desk" / "sessions" / "2026-12-29-observe-090000"
        self.assertFalse(O.interrupted("2026-12-29"))
        d.mkdir(parents=True)
        (d / "checkpoint.json").write_text("{}")
        with mock.patch.object(O.DC, "_ended", lambda p: False):
            self.assertTrue(O.interrupted("2026-12-29"))
        with mock.patch.object(O.DC, "_ended", lambda p: True):
            self.assertFalse(O.interrupted("2026-12-29"))


class ReportTests(Base):
    def go(self, results, day="2026-12-29"):
        path = self.tmp / "runtime" / "desk" / "validation" / day / "report.json"
        path.parent.mkdir(parents=True)
        path.write_text('{"old": true}')
        seq, slept = list(results), []

        def spawn(cmd, out):
            code, rep = seq.pop(0)
            if rep is not None:
                path.write_text(json.dumps(rep))
            return SimpleNamespace(wait=lambda: code)
        with mock.patch.object(O, "spawn", spawn), mock.patch.object(O, "say"), \
                mock.patch.object(O, "time", SimpleNamespace(sleep=slept.append)):
            return O.report(O.Plan(), self.tmp, day), slept

    def test_incomplete_comparison_is_repeated(self):
        bad, good = {"comparison": {"fetch_errors": {"k": "x"}}}, {"comparison": {"fetch_errors": {}}}
        (r, slept) = self.go([(1, bad), (1, bad), (0, good)])
        self.assertEqual((r, slept), ((0, good), [300.0, 600.0]))

    def test_refused_day_has_no_report_and_no_old_one(self):
        self.assertEqual(self.go([(2, None)]), ((2, None), []))

    def test_crash_is_retried(self):
        self.assertEqual(self.go([(1, None)] * 4)[0], (1, None))

    def test_summary_names_every_failure(self):
        rep = {"validated": False, "tests": {"reconnects": {"result": "PASS", "problems": []},
                                             "data_freshness": {"result": "FAIL", "problems": ["slow"]}}}
        r, text = D.summary("2026-12-29", 1, rep, 2, ["restarted"], False)
        self.assertEqual(r, "NOT VALIDATED: data_freshness")
        for x in ("slow", "Unplanned engine stops: 2", "restarted"):
            self.assertIn(x, text)
        r, _ = D.summary("2026-12-29", None, None, 0, ["the workflow failed: x"], False)
        self.assertEqual(r, "NO REPORT: the workflow failed: x")

    def run_once(self, observe):
        """cmd_run with everything around it replaced; a separate process keeps job, log and output apart."""
        d = self.tmp / "runtime" / "observe-day" / "2026-12-29"
        d.mkdir(parents=True, exist_ok=True)
        if not (d / "state.json").exists():
            D.write_state(d, phase="starting", pid=None)
            D.store_token(d.parent, {D.TOKEN: SECRET})
        out, err = sys.stdout, sys.stderr
        try:
            with mock.patch.object(W, "own_children"), mock.patch.object(W, "keep_awake"), \
                    mock.patch.object(W, "delete_task") as gone, mock.patch.object(D.faulthandler, "enable"), \
                    mock.patch.object(O, "now_ist", lambda: datetime(2026, 12, 29, 10, 0, tzinfo=IST)), \
                    mock.patch.object(O, "health", return_value=([], {})), mock.patch.object(O, "observe", observe), \
                    mock.patch.object(O, "report", return_value=(0, {"validated": True, "tests": {}})):
                code = D.cmd_run(SimpleNamespace(day="2026-12-29", sim=None))
                sys.stdout.close()
        finally:
            sys.stdout, sys.stderr = out, err
        return code, D.read_state(d), gone.called, (d.parent / "token.dpapi").exists(), d

    @unittest.skipUnless(WIN, "Windows only")
    def test_an_unexpected_error_does_not_end_the_day(self):
        def broken(*a):
            raise RuntimeError(f"boom {SECRET}")
        code, s, gone, token, d = self.run_once(broken)
        self.assertEqual((code, s["phase"], gone, token), (3, "starting again", False, True))
        code, s, gone, token, d = self.run_once(lambda *a: 0)               # the next start by Task Scheduler
        self.assertEqual((code, s["phase"], gone, token), (0, "finished", True, False))
        text = (d / "SUMMARY.md").read_text(encoding="utf-8")
        self.assertIn("boom", text)
        self.assertIn("started again", text)
        self.assertEqual([p.name for p in d.iterdir() if SECRET.encode() in p.read_bytes()], [])

    @unittest.skipUnless(WIN, "Windows only")
    def test_it_gives_up_after_repeated_errors_and_without_a_token(self):
        def broken(*a):
            raise RuntimeError("boom")
        codes = [self.run_once(broken) for _ in range(4)]
        self.assertEqual(codes[-1][0], 2)
        self.assertEqual((codes[-1][1]["phase"], codes[-1][3]), ("failed", False))
        self.assertIn("NO REPORT", codes[-1][1]["result"])

    @unittest.skipUnless(WIN, "Windows only")
    def test_start_with_a_hidden_token(self):
        paths = SimpleNamespace(runtime=self.tmp / "runtime")
        said = []
        with mock.patch.object(D, "modules", return_value=(O, paths)), mock.patch.object(D, "preflight", return_value=[]), \
                mock.patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: True)), \
                mock.patch.object(D.getpass, "getpass", return_value=SECRET + "\n"), \
                mock.patch.object(D, "launch", return_value={"phase": "starting"}) as go, \
                mock.patch("builtins.print", lambda *a, **k: said.append(" ".join(map(str, a)))), \
                mock.patch.object(O, "health", return_value=(["token: rejected"], {})) as health:
            self.assertEqual(D.cmd_start(None), 2)
            go.assert_not_called()                                          # a rejected token starts nothing
            health.return_value = ([], {})
            self.assertEqual(D.cmd_start(None), 0)
        self.assertNotIn(SECRET, "\n".join(said) + repr(go.call_args))
        self.assertIn("STARTED", said[-1])

    def test_a_finished_day_is_not_started_again(self):
        d = self.tmp / "runtime" / "observe-day" / "2026-12-29"
        d.mkdir(parents=True)
        for p in D.DONE:
            D.write_state(d, phase=p)
            with mock.patch.object(O, "observe") as go:
                self.assertEqual(D.cmd_run(SimpleNamespace(day="2026-12-29", sim=None)), 0)
            go.assert_not_called()


if __name__ == "__main__":
    unittest.main()
