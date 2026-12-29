"""tools/connectivity_check.py: a partial diagnostic that can never look like a validated day."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import connectivity_check as C                                   # noqa: E402
from nse_trader.clock import IST                                 # noqa: E402
from nse_trader.config import project_paths                      # noqa: E402

SECRET = "made-up-token-for-tests-0123456789"
NOON = datetime(2026, 12, 30, 12, 32, tzinfo=IST)


def tests(**kw):
    t = {k: {"result": "OK", "problems": [], "disconnects": []} for k in ("feed_continuity", "reconnects")}
    for k, v in kw.items():
        t[k] = {"result": "PROBLEM", "problems": [v], "disconnects": []}
    return {"usable": True, "problems": [], "checks": t, "health": {"session_minutes_logged": 21}, "received": 5,
            "instruments": 5}


class PartialTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)

    def refusals(self, now, minutes=22, task=False, running=False):
        with mock.patch.object(C.W, "task_exists", return_value=task), \
                mock.patch.object(C.E, "read_status", return_value={"running": running}):
            return C.refusals(project_paths(), now, now + timedelta(minutes=minutes))

    def test_when_it_may_run(self):
        self.assertEqual(self.refusals(NOON), [])
        self.assertTrue(self.refusals(NOON.replace(hour=8)))
        self.assertTrue(self.refusals(NOON, minutes=3))
        self.assertTrue(self.refusals(NOON.replace(day=26)))                 # Saturday
        self.assertTrue(self.refusals(NOON, running=True))
        if C.W.is_windows():
            self.assertTrue(self.refusals(NOON, task=True))

    def diagnose(self, got, whole=True, end=NOON):
        clock = iter([NOON] + [end] * 20)
        with mock.patch.object(C.O, "now_ist", lambda: next(clock)), mock.patch.object(C, "run_engine", return_value=whole), \
                mock.patch.object(C, "assess", **got), redirect_stdout(io.StringIO()):
            code = C.diagnose(self.root, NOON + timedelta(minutes=22), ["x"])
        return code, json.loads((self.root / "partial_report.json").read_text()), \
            (self.root / "PARTIAL_REPORT.md").read_text()

    def test_every_outcome_is_labelled_partial(self):
        done = NOON + timedelta(minutes=22)
        for got, whole, end, code in (({"return_value": tests()}, True, done, 0),
                                      ({"return_value": tests(feed_continuity="gap")}, True, done, 1),
                                      ({"return_value": tests()}, False, NOON, 1),
                                      ({"side_effect": RuntimeError(f"boom {SECRET}")}, True, done, 1)):
            with mock.patch.dict(os.environ, {C.D.TOKEN: SECRET}):
                c, rep, text = self.diagnose(got, whole, end)
            self.assertEqual(c, code)
            self.assertIs(rep["full_day_validated"], False)
            self.assertTrue(rep["result"].startswith("PARTIAL"))
            self.assertTrue(text.startswith("# PARTIAL CONNECTIVITY DIAGNOSTIC - NOT A FULL-DAY VALIDATION"))
            self.assertNotIn("PASS", text)
            self.assertNotIn(SECRET, text + json.dumps(rep))

    def test_engine_is_always_observe_only_and_isolated(self):
        with mock.patch.object(C.subprocess, "Popen", return_value=SimpleNamespace(poll=lambda: 0)) as go, \
                mock.patch.object(C.O, "now_ist", return_value=NOON):
            C.run_engine(self.root, NOON + timedelta(minutes=22), NOON + timedelta(minutes=11), ["x"])
        self.assertEqual(go.call_args[0][0], ["x", "desk", "start", "--observe", "--minutes", "22.00", "--drop-at", "12:43"])
        self.assertEqual(go.call_args[1]["env"]["NSE_TRADER_ROOT"], str(self.root))

    def test_rejected_token_starts_nothing_and_is_forgotten(self):
        said = io.StringIO()
        with mock.patch.dict(os.environ), mock.patch.object(C, "refusals", return_value=[]), mock.patch.object(
                C, "diagnose") as go, mock.patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: True)), \
                mock.patch.object(C.getpass, "getpass", return_value=SECRET), \
                mock.patch.object(C.O, "health", return_value=(["token: rejected"], {})), redirect_stdout(said):
            self.assertEqual(C.main([]), 2)
            self.assertNotIn(C.D.TOKEN, os.environ)
        go.assert_not_called()
        self.assertNotIn(SECRET, said.getvalue())


if __name__ == "__main__":
    unittest.main()
