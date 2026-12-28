"""UI API tests. Offline: the CLI runner is replaced by a fake (label MOCK),
except a few tests that run the real `status` command (no network)."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from trader_api import app as A
from trader_api import bridge as B
from trader_api.app import create_app

IST = timezone(timedelta(hours=5, minutes=30))
CHECKED = "2026-12-03T10:00:00+05:30"
VERIFICATION = {"provider": "upstox", "result": "passed", "kind": "historical",
                "completed_at": "2026-12-03T11:46:00+05:30", "evidence": "SYSTEM_CAPABILITIES 9.2"}


def envelope(command, data=None, warnings=None, errors=None, as_of=CHECKED):
    return json.dumps({"ok": not errors, "command": command, "as_of": as_of,
                       "data": data or {}, "warnings": warnings or [], "errors": errors or []})


def status_env(verification=VERIFICATION):
    return envelope("status", {"mode": "paper", "broker": None,
                               "market_data": {"provider": "upstox", "token_present": True,
                                               "live_verification": verification}})


class FakeRunner:
    def __init__(self, outputs=None):
        self.calls = []
        self.outputs = outputs or {}

    def __call__(self, args, timeout):
        self.calls.append(list(args))
        out = self.outputs.get(args[0], (0, envelope(args[0])))
        if isinstance(out, BaseException):
            raise out
        code, text = out
        return code, text, "stderr text with token-should-never-appear"


def local_client(app):
    """A client that looks like a browser on this machine (loopback peer, localhost Host)."""
    return TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))


# ---------------------------------------------------------------- bridge
class AllowlistTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "data" / "history").mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def bad(self, args):
        with self.assertRaises(B.BridgeError, msg=args):
            B.validate(args, self.root)

    def test_only_read_only_commands_and_actions(self):
        for args in (["universe", "refresh"], ["history", "prepare"], ["synthetic", "generate"],
                     ["scan", "--replay", "x"], ["instruments", "refresh"], ["replay-session"],
                     ["calendar", "refresh"], ["reference", "check"], ["daily"], ["quality"],
                     [], ["order"], ["place-order"], ["STATUS"], "status", [1]):
            self.bad(args)
        for args in (["status"], ["md-health"], ["clock", "--now", "2026-12-03 10:00"],
                     ["calendar", "show", "--days", "3"], ["reference", "sources"],
                     ["candles", "--symbols", "RELIANCE", "--interval", "5", "--last", "0"],
                     ["quote", "--keys", ",".join(B.INDEX_KEYS)]):
            B.validate(args, self.root)

    def test_flags_are_per_command_and_values_strict(self):
        for args in (["status", "--symbols", "X"],                       # flag not for this command
                     ["quote", "--evil", "1"], ["quote", "--keys"],         # unknown / missing value
                     ["quote", "--symbols", "-x"], ["quote", "--symbols", "--now"],  # option injection
                     ["quote", "--symbols", "RELIANCE", "--symbols", "INFY"],   # duplicate flag
                     ["candles", "--symbols", "RELIANCE", "--interval", "5;rm"],
                     ["candles", "--symbols", "RELIANCE", "--interval", "301"],
                     ["calendar", "show", "--days", "400"],
                     ["quote", "--symbols", "RELIANCE\n--replay"], ["quote", "--symbols", "A\x00"],
                     ["quote", "--symbols", "reliance"], ["quote", "--symbols", "A B"],
                     ["quote", "--keys", "NSE_FO|X"], ["quote", "--now", "2026-12-03"],
                     ["quote", "--symbols", ",".join(["A"] * 11)]):
            self.bad(args)

    def test_replay_path_confined_to_data_folder(self):
        B.validate(["candles", "--symbols", "RELIANCE", "--replay", str(self.root / "data" / "history")], self.root)
        for path in ("C:/Windows", str(self.root / "config"), str(self.root / "data" / ".." / "config"),
                     "../../etc", str(self.root)):
            self.bad(["candles", "--symbols", "RELIANCE", "--replay", path])

    def test_symbol_validation(self):
        self.assertEqual(B.check_symbol(" m&m "), "M&M")
        self.assertEqual(B.check_symbol("BAJAJ-AUTO"), "BAJAJ-AUTO")
        for bad in ("", "RELIANCE;rm", "../x", "A" * 30, "-X", "--NOW", "A,B", "A B", "A|B"):
            with self.assertRaises(B.BridgeError, msg=bad):
                B.check_symbol(bad)


class BridgeTests(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(B.label_for({"data": {"provider": "upstox"}}, False), B.LIVE)
        self.assertEqual(B.label_for({"data": {"provider": "replay:real"}}, True), B.REPLAY)
        self.assertEqual(B.label_for({"data": {}, "warnings": ["SYNTHETIC DATA: not NSE market data"]}, True),
                         B.SYNTHETIC)
        self.assertEqual(B.Bridge(FakeRunner()).run(["status"]).label, B.SYSTEM)
        self.assertEqual(B.Bridge(FakeRunner(), mock=True).run(["md-health"], market_data=True).label, B.MOCK)

    def test_unreadable_output_is_an_error_and_never_cached(self):
        fake = FakeRunner({"status": (0, "not json")})
        br = B.Bridge(fake)
        r = br.run(["status"], ttl=60)
        self.assertEqual((r.exit_code, r.envelope["ok"]), (2, False))
        br.run(["status"], ttl=60)
        self.assertEqual(len(fake.calls), 2)
        fake = FakeRunner()
        br = B.Bridge(fake)
        br.run(["clock"], ttl=60)
        self.assertTrue(br.run(["clock"], ttl=60).cached)
        self.assertEqual(len(fake.calls), 1)

    def test_timeout_and_oversized_output_become_safe_errors(self):
        r = B.Bridge(FakeRunner({"status": subprocess.TimeoutExpired("x", 1)})).run(["status"], timeout=1)
        self.assertEqual((r.exit_code, r.envelope["errors"]), (2, ["timed out after 1 s"]))
        r = B.Bridge(FakeRunner({"status": B.OutputTooLarge()})).run(["status"])
        self.assertEqual((r.exit_code, r.envelope["errors"]), (2, ["CLI output too large"]))
        r = B.Bridge(FakeRunner({"status": OSError("C:/secret/path")})).run(["status"])
        self.assertEqual(r.envelope["errors"], ["CLI output unreadable: OSError"])

    def test_timeout_is_clamped(self):
        seen = []
        B.Bridge(lambda a, t: (seen.append(t), (0, envelope("status"), ""))[1]).run(["status"], timeout=10_000)
        self.assertEqual(seen, [B.MAX_TIMEOUT])

    def test_stderr_dropped_and_token_redacted(self):
        token = "tok-ABCDEFGH-123456"
        fake = FakeRunner({"md-health": (2, envelope("md-health", {"note": f"x {token} y"},
                                                     errors=[f"401 for token {token}"]))})
        with mock.patch.dict(os.environ, {"UPSTOX_ACCESS_TOKEN": token}):
            out = json.dumps(B.Bridge(fake).run(["md-health"], market_data=True).to_dict())
        self.assertNotIn(token, out)
        self.assertIn("[redacted]", out)
        self.assertNotIn("stderr", out)

    def test_concurrency_is_bounded(self):
        gate = threading.Event()
        started = threading.Event()

        def slow(args, timeout):
            started.set()
            gate.wait(10)
            return 0, envelope(args[0]), ""

        br = B.Bridge(slow, max_concurrent=1)
        t = threading.Thread(target=br.run, args=(["status"],))
        t.start()
        started.wait(5)
        r = br.run(["clock"], timeout=1)
        gate.set()
        t.join(10)
        self.assertEqual(r.exit_code, 2)
        self.assertIn("busy", r.envelope["errors"][0])


class RealRunnerTests(unittest.TestCase):
    """The real subprocess runner (offline `status`, no network)."""

    def test_status_through_real_cli(self):
        r = B.Bridge().run(["status"])
        self.assertEqual(r.exit_code, 0)
        self.assertEqual(r.envelope["data"]["mode"], "paper")
        self.assertIsNone(r.envelope["data"]["broker"])
        self.assertEqual(r.label, B.SYSTEM)

    def test_output_is_bounded(self):
        with mock.patch.object(B, "MAX_OUTPUT_BYTES", 64):
            with self.assertRaises(B.OutputTooLarge):
                B.default_runner(["status"], 30)

    def test_timeout_kills_the_process(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            B.default_runner(["status"], 0.001)


# ---------------------------------------------------------------- app
EXPECTED_ROUTES = {
    "/api/health", "/api/system/status", "/api/system/clock", "/api/system/md-health",
    "/api/system/market-data", "/api/system/calendar", "/api/system/universe", "/api/system/permissions",
    "/api/system/sources", "/api/system/readiness", "/api/system/historical-coverage", "/api/system/acquisition", "/api/system/mis", "/api/system/history-cache", "/api/system/tests", "/api/settings",
    "/api/market/indices", "/api/stock/candles", "/api/stock/indicators", "/api/stock/indicator-series",
    "/api/scanner/scans",
    "/api/scanner/scans/{date}/{file}",
    "/api/portfolio/books", "/api/live/feed", "/api/risk/limits", "/api/simulator/runs",
    "/api/backtest/runs", "/api/backtest/runs/{run_id}", "/api/backtest/experiments",
}


class AppCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.fake = FakeRunner({"quote": (0, envelope("quote", {"phase": "open", "quotes": []})),
                                "status": (0, status_env())})
        self.app = create_app(B.Bridge(self.fake, mock=True, root=self.root), self.root)
        self.client = local_client(self.app)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)


class SecurityTests(AppCase):
    def test_route_inventory_is_exact_and_get_only(self):
        paths = set()
        for r in self.app.routes:
            if hasattr(r, "methods"):
                self.assertTrue(set(r.methods) <= {"GET", "HEAD"}, r.path)
                paths.add(r.path)
        self.assertEqual(paths, EXPECTED_ROUTES)
        for p in paths:
            self.assertIsNone(re.search(r"order|cancel|modify|broker|trade|position|kill|mode", p), p)

    def test_write_methods_refused_everywhere(self):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for path in ("/api/system/status", "/api/orders", "/api/scanner/scans", "/"):
                r = self.client.request(method, path)
                self.assertEqual(r.status_code, 405, (method, path))
        self.assertEqual(self.fake.calls, [])

    def test_remote_clients_and_foreign_hosts_refused(self):
        remote = TestClient(self.app, base_url="http://127.0.0.1:8765", client=("192.168.1.20", 5000))
        self.assertEqual(remote.get("/api/health").status_code, 403)
        rebind = TestClient(self.app, base_url="http://evil.example:8765", client=("127.0.0.1", 5000))
        self.assertEqual(rebind.get("/api/health").status_code, 403)
        self.assertEqual(self.client.get("/api/health", headers={"Host": "localhost:5173"}).status_code, 200)
        self.assertEqual(self.client.get("/api/health").status_code, 200)

    def test_docs_disabled_and_headers_set(self):
        for path in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(self.client.get(path).status_code, 404, path)
        r = self.client.get("/api/health")
        self.assertEqual(r.headers["x-content-type-options"], "nosniff")
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertNotIn("root", r.json())
        self.assertTrue(r.json()["read_only"])

    def test_query_input_cannot_reach_cli_arguments(self):
        for params in ({"symbol": "-X"}, {"symbol": "RELIANCE --replay C:/"}, {"symbol": "A,B"},
                       {"symbol": "RELIANCE", "interval": "0"}, {"symbol": "RELIANCE", "source": "file"},
                       {"symbol": "RELIANCE", "source": "replay", "date": "../../x"},
                       {"symbol": "RELIANCE", "source": "replay"}):
            r = self.client.get("/api/stock/candles", params=params)
            self.assertIn(r.status_code, (400, 422), params)
        self.assertEqual(self.fake.calls, [])
        (self.root / "data" / "history").mkdir(parents=True)
        self.client.get("/api/stock/candles", params={"symbol": "RELIANCE", "source": "replay",
                                                      "date": "2026-12-02"})
        self.assertEqual(self.fake.calls[-1][-2:], ["--now", "2026-12-02 15:30"])

    def test_engine_code_is_never_imported(self):
        for f in (Path(A.__file__).parent).glob("*.py"):
            src = f.read_text(encoding="utf-8")
            self.assertNotRegex(src, r"(?m)^\s*(from|import)\s+nse_trader", f.name)


class DataTests(AppCase):
    def test_market_data_passthrough_is_labelled(self):
        body = self.client.get("/api/market/indices").json()
        self.assertEqual(body["label"], B.MOCK)
        self.assertEqual(self.fake.calls[-1][:2], ["quote", "--keys"])
        self.client.get("/api/stock/candles", params={"symbol": "RELIANCE"})
        self.assertEqual(self.fake.calls[-1][:3], ["candles", "--symbols", "RELIANCE"])

    def test_unavailable_states_without_files(self):
        self.assertIn("unavailable", self.client.get("/api/system/tests").json())
        self.assertIn("unavailable", self.client.get("/api/system/history-cache").json())
        self.assertEqual(self.client.get("/api/scanner/scans").json()["scans"], [])

    def write_scan(self, name="1200-x.json", doc=None):
        day = self.root / "runtime" / "scans" / "2026-11-27"
        day.mkdir(parents=True, exist_ok=True)
        doc = doc or {"as_of": "2026-11-27T12:00:00+05:30", "source": "replay:synthetic", "status": "degraded",
                      "data_label": "SYNTHETIC DATA - not NSE market data", "summary": {"stocks": 1},
                      "dataset": {"kind": "synthetic", "name": "demo"}, "long_candidates": [],
                      "short_candidates": [],
                      "excluded": [{"symbol": "SYN-X", "stages": ["classification"], "reasons": ["r"]}]}
        (day / name).write_text(json.dumps(doc))

    def test_saved_scan_listing_and_path_safety(self):
        self.write_scan()
        lst = self.client.get("/api/scanner/scans").json()["scans"]
        self.assertEqual((lst[0]["file"], lst[0]["label"]), ("1200-x.json", B.SYNTHETIC))
        det = self.client.get("/api/scanner/scans/2026-11-27/1200-x.json").json()
        self.assertEqual(det["excluded"][0]["reasons"], ["r"])
        self.assertIn(self.client.get("/api/scanner/scans/2026-11-27/..%2F..%2Fx.json").status_code, (400, 404))
        self.assertEqual(self.client.get("/api/scanner/scans/bad/1200-x.json").status_code, 400)
        self.assertEqual(self.client.get("/api/scanner/scans/2026-11-27/x.txt").status_code, 400)

    def test_scan_detail_passes_side_eligibility_through(self):
        fail = {"check": "short_selling", "state": "UNKNOWN", "status": "unknown", "reason": "r",
                "source": "s", "as_of": "t"}
        cand = {"symbol": "SYN-A", "candidate": "long", "price": {}, "corporate_actions":
                {"status": "no_event", "detail": "d", "price_basis": "unadjusted", "source": "s", "factors": {}},
                "side_eligibility": {"long": {"status": "eligible", "failed": [], "controls": []},
                                     "short": {"status": "ineligible", "failed": [fail], "controls": []}}}
        self.write_scan("1200-s.json", {"as_of": "2026-11-27T12:00:00+05:30", "source": "replay:synthetic",
                                        "summary": {}, "dataset": {"kind": "synthetic"},
                                        "long_candidates": [cand], "short_candidates": [], "excluded": []})
        c = self.client.get("/api/scanner/scans/2026-11-27/1200-s.json").json()["long_candidates"][0]
        self.assertEqual(c["long_eligibility"], {"status": "eligible", "failed": []})
        self.assertEqual(c["short_eligibility"]["failed"], [fail])
        self.assertNotIn("factors", c["corporate_actions"])
        old = dict(cand)
        old.pop("side_eligibility")
        old.pop("corporate_actions")
        self.write_scan("1300-o.json", {"as_of": "2026-11-27T13:00:00+05:30", "source": "replay:synthetic",
                                        "summary": {}, "dataset": {"kind": "synthetic"},
                                        "long_candidates": [old], "short_candidates": []})
        c = self.client.get("/api/scanner/scans/2026-11-27/1300-o.json").json()["long_candidates"][0]
        self.assertEqual((c["long_eligibility"], c["corporate_actions"]), (None, None))   # older audit: not recorded

    def test_oversized_or_broken_scan_files_are_not_read(self):
        self.write_scan()
        (self.root / "runtime" / "scans" / "2026-11-27" / "1300-broken.json").write_text("{not json")
        with mock.patch.object(A, "MAX_FILE_BYTES", 10):
            self.assertEqual(self.client.get("/api/scanner/scans/2026-11-27/1200-x.json").status_code, 404)
        lst = self.client.get("/api/scanner/scans").json()["scans"]
        broken = next(s for s in lst if s["file"] == "1300-broken.json")
        self.assertEqual(broken["unreadable"], "JSONDecodeError")


class ReadinessTests(AppCase):
    def test_readiness_runs_the_cli_and_keeps_not_ready(self):
        data = {"overall": {"status": "NOT READY"}, "controls": []}
        self.fake.outputs["readiness"] = (1, envelope("readiness", data))
        body = self.client.get("/api/system/readiness").json()
        self.assertEqual(self.fake.calls[-1], ["readiness"])
        self.assertEqual((body["exit_code"], body["data"]["overall"]["status"]), (1, "NOT READY"))
        self.assertTrue(body["ok"])

    def test_readiness_accepts_no_arguments(self):
        self.client.get("/api/system/readiness", params={"now": "x", "replay": "/etc"})
        self.assertEqual(self.fake.calls[-1], ["readiness"])
        for bad in (["readiness", "--replay", "data"], ["readiness", "extra"], ["readiness", "--series"]):
            with self.assertRaises(B.BridgeError):
                B.validate(bad, self.root)
        B.validate(["readiness", "--now", "2026-12-03 16:00"], self.root)

    def test_historical_coverage_only_shows_the_saved_pilot(self):
        data = {"label": "PILOT - not Nifty 500 readiness", "stocks": []}
        self.fake.outputs["qualify"] = (0, envelope("qualify", data))
        body = self.client.get("/api/system/historical-coverage", params={"action": "run"}).json()
        self.assertEqual(self.fake.calls[-1], ["qualify", "show"])
        self.assertEqual(body["data"]["label"], "PILOT - not Nifty 500 readiness")
        for bad in (["qualify", "run"], ["qualify", "plan"], ["qualify"], ["qualify", "show", "--plan", "x"]):
            with self.assertRaises(B.BridgeError):
                B.validate(bad, self.root)


    def test_acquisition_and_mis_are_read_only(self):
        self.fake.outputs["acquire"] = (0, envelope("acquire", {"dataset_version": "upstox-v3-1m-v001"}))
        self.fake.outputs["mis"] = (1, envelope("mis", {"mis_file": {"fresh": False}}))
        body = self.client.get("/api/system/acquisition", params={"action": "run"}).json()
        self.assertEqual(self.fake.calls[-1], ["acquire", "status"])
        self.assertEqual(body["data"]["dataset_version"], "upstox-v3-1m-v001")
        body = self.client.get("/api/system/mis").json()
        self.assertEqual(self.fake.calls[-1], ["mis", "show"])
        self.assertEqual(body["exit_code"], 1)
        for bad in (["acquire", "run"], ["acquire", "init"], ["acquire", "plan"], ["acquire", "verify"],
                    ["acquire", "volume-basis"], ["acquire", "status", "--version", "x"], ["mis", "refresh"],
                    ["mis"], ["mis", "show", "--symbols", "X"]):
            with self.assertRaises(B.BridgeError):
                B.validate(bad, self.root)

    def test_live_feed_status_is_read_only(self):
        self.fake.outputs["feed"] = (1, envelope("feed", {"running": False, "provider": "upstox_v3_websocket"}))
        body = self.client.get("/api/live/feed", params={"action": "run"}).json()
        self.assertEqual(self.fake.calls[-1], ["feed", "status"])
        self.assertEqual(body["exit_code"], 1)
        for bad in (["feed", "run"], ["feed"], ["feed", "status", "--minutes", "1"], ["feed", "run", "--limit", "5"]):
            with self.assertRaises(B.BridgeError):
                B.validate(bad, self.root)

    def test_portfolio_and_risk_are_read_only(self):
        self.fake.outputs["portfolio"] = (1, envelope("portfolio", {"books": []}))
        self.fake.outputs["risk"] = (0, envelope("risk", {"overridable": False}))
        body = self.client.get("/api/portfolio/books", params={"action": "open"}).json()
        self.assertEqual(self.fake.calls[-1], ["portfolio", "show"])
        self.assertEqual(body["exit_code"], 1)
        body = self.client.get("/api/risk/limits").json()
        self.assertEqual(self.fake.calls[-1], ["risk", "show"])
        self.assertFalse(body["data"]["overridable"])
        for bad in (["portfolio"], ["portfolio", "open"], ["portfolio", "show", "--book", "x"], ["risk"],
                    ["risk", "override"], ["risk", "show", "--now", "x", "--force"], ["risk", "clear"]):
            with self.assertRaises(B.BridgeError):
                B.validate(bad, self.root)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for path in ("/api/portfolio/books", "/api/risk/limits"):
                self.assertEqual(self.client.request(method, path).status_code, 405)

    def test_simulator_runs_are_read_only(self):
        self.fake.outputs["simulator"] = (1, envelope("simulator", {"runs": []}))
        body = self.client.get("/api/simulator/runs", params={"action": "run"}).json()
        self.assertEqual(self.fake.calls[-1], ["simulator", "show"])
        self.assertEqual(body["exit_code"], 1)
        for bad in (["simulator"], ["simulator", "run"], ["simulator", "resume"], ["simulator", "show", "--run", "x"]):
            with self.assertRaises(B.BridgeError):
                B.validate(bad, self.root)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertEqual(self.client.request(method, "/api/simulator/runs").status_code, 405)

    def test_backtest_routes_are_read_only(self):
        self.fake.outputs["backtest"] = (1, envelope("backtest", {"runs": [], "studies": []}))
        body = self.client.get("/api/backtest/runs", params={"action": "run"}).json()
        self.assertEqual(self.fake.calls[-1], ["backtest", "show"])
        self.assertEqual(body["exit_code"], 1)
        self.client.get("/api/backtest/runs/demo-both")
        self.assertEqual(self.fake.calls[-1], ["backtest", "show", "--run", "demo-both"])
        self.client.get("/api/backtest/experiments")
        self.assertEqual(self.fake.calls[-1], ["backtest", "experiments"])
        self.assertEqual(self.client.get("/api/backtest/runs/BAD..ID").status_code, 400)
        for bad in (["backtest"], ["backtest", "run"], ["backtest", "study"], ["backtest", "readiness"],
                    ["backtest", "show", "--run", "../x"], ["backtest", "show", "--preset", "demo"],
                    ["backtest", "show", "--mode", "live"], ["backtest", "show", "--run-id", "x"]):
            with self.assertRaises(B.BridgeError):
                B.validate(bad, self.root)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for path in ("/api/backtest/runs", "/api/backtest/experiments", "/api/backtest/runs/x"):
                self.assertEqual(self.client.request(method, path).status_code, 405)


class MarketDataStatusTests(unittest.TestCase):
    """Historical verification is kept apart from the current health check."""

    def status(self, md_health, verification=VERIFICATION, now=None):
        fake = FakeRunner({"status": (0, status_env(verification)), "md-health": md_health})
        now = now or datetime(2026, 12, 3, 10, 0, 30, tzinfo=IST)
        app = create_app(B.Bridge(fake, mock=True), Path(tempfile.gettempdir()), now_fn=lambda: now)
        return local_client(app).get("/api/system/market-data").json()

    def healthy(self, as_of=CHECKED):
        return 0, envelope("md-health", {"provider": "upstox", "healthy": True, "checks": []}, as_of=as_of)

    def test_healthy_now(self):
        body = self.status(self.healthy())
        self.assertEqual((body["state"], body["current_check"]["status"]), ("healthy", "healthy"))
        self.assertEqual(body["current_check"]["age_seconds"], 30)
        self.assertEqual(body["historical_verification"]["kind"], "historical")
        self.assertEqual(body["last_successful_check_at"], CHECKED)

    def test_old_check_is_stale_not_healthy(self):
        body = self.status(self.healthy(), now=datetime(2026, 12, 3, 10, 5, 0, tzinfo=IST))
        self.assertEqual((body["state"], body["current_check"]["status"]), ("stale", "stale"))

    def test_unhealthy_or_failed_check_is_degraded_despite_verification(self):
        body = self.status((1, envelope("md-health", {"provider": "upstox", "healthy": False, "checks": []})))
        self.assertEqual((body["state"], body["current_check"]["status"]), ("degraded", "unhealthy"))
        body = self.status((2, envelope("md-health", errors=["UPSTOX_ACCESS_TOKEN is not set"])))
        self.assertEqual((body["state"], body["current_check"]["status"]), ("degraded", "check_failed"))
        self.assertIsNone(body["last_successful_check_at"])
        body = self.status(subprocess.TimeoutExpired("x", 1))
        self.assertEqual(body["state"], "degraded")

    def test_token_type_and_expiry_passed_through(self):
        data = {"provider": "upstox", "healthy": True, "checks": [], "token_expires_at": None,
                "token_type": "ANALYTICS", "token_expiry": "UNKNOWN"}
        c = self.status((0, envelope("md-health", data, as_of=CHECKED)))["current_check"]
        self.assertEqual((c["token_type"], c["token_expiry"], c["token_expires_at"]), ("ANALYTICS", "UNKNOWN", None))

    def test_no_recorded_verification_is_unverified_even_when_healthy(self):
        body = self.status(self.healthy(), verification=None)
        self.assertEqual((body["state"], body["current_check"]["status"]), ("unverified", "healthy"))


# ---------------------------------------------------------------- indicator series
SERIES = {"as_of": "2026-12-03T10:00+05:30", "session": "2026-12-03", "interval_minutes": 5,
          "indicator_names": ["ema_9", "ema_21", "vwap"], "warmup_bars_before_session": 750,
          "excluded_incomplete_or_future": 1, "points_total": 3, "points_missing_bar": 1,
          "valid_points": {"ema_9": 1, "ema_21": 0, "vwap": 1},
          "points": [
              {"time": "2026-12-03T09:15+05:30", "bar": "present",
               "ema_9": {"status": "valid", "value": 1346.5521},
               "ema_21": {"status": "unsettled", "value": None, "detail": "seed weight"},
               "vwap": {"status": "valid", "value": 1355.7667}},
              {"time": "2026-12-03T09:20+05:30", "bar": "missing",
               "ema_9": {"status": "missing_bar", "value": None, "detail": "no bar for this interval"},
               "ema_21": {"status": "missing_bar", "value": None, "detail": "no bar for this interval"},
               "vwap": {"status": "missing_bar", "value": None, "detail": "no bar for this interval"}},
              {"time": "2026-12-03T09:25+05:30", "bar": "present",
               "ema_9": {"status": "gaps_in_window", "value": None, "detail": "1 missing"},
               "ema_21": {"status": "gaps_in_window", "value": None, "detail": "1 missing"},
               "vwap": {"status": "gaps_in_window", "value": None, "detail": "1 missing"}}]}


def series_env(provider, series=SERIES, warnings=None):
    return envelope("indicators", {"provider": provider, "results": [
        {"label": "RELIANCE", "instrument_key": "NSE_EQ|INE002A01018", "window": {"status": "complete"},
         "indicators": {}, "series": series}]}, warnings=warnings)


class IndicatorSeriesTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "data" / "history").mkdir(parents=True)
        (self.root / "data" / "synthetic" / "demo").mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def client(self, provider="upstox", warnings=None, outputs=None, mock_label=False):
        self.fake = FakeRunner(outputs or {"indicators": (0, series_env(provider, warnings=warnings))})
        app = create_app(B.Bridge(self.fake, mock=mock_label, root=self.root), self.root)
        return local_client(app)

    def test_series_flag_allowlist(self):
        B.validate(["indicators", "--symbols", "RELIANCE", "--series"], self.root)
        for bad in (["candles", "--symbols", "RELIANCE", "--series"],          # only for indicators
                    ["indicators", "--symbols", "RELIANCE", "--series", "--series"],
                    ["indicators", "--series", "RELIANCE"],                    # a value is not a flag
                    ["quote", "--series"]):
            with self.assertRaises(B.BridgeError, msg=bad):
                B.validate(bad, self.root)

    def test_live_series_is_passed_through_unchanged_and_labelled_live(self):
        body = self.client().get("/api/stock/indicator-series", params={"symbol": "reliance"}).json()
        self.assertEqual(self.fake.calls[-1], ["indicators", "--symbols", "RELIANCE", "--series"])
        self.assertEqual(body["label"], B.LIVE)
        self.assertEqual(body["data"]["results"][0]["series"], SERIES)     # values untouched

    def test_replay_and_synthetic_labels_and_paths_built_by_the_api(self):
        body = self.client("replay:real").get("/api/stock/indicator-series", params={
            "symbol": "RELIANCE", "source": "replay", "date": "2026-12-02"}).json()
        self.assertEqual(body["label"], B.REPLAY)
        self.assertEqual(self.fake.calls[-1][-4:], ["--replay", str(self.root / "data" / "history"),
                                                    "--now", "2026-12-02 15:30"])
        body = self.client("replay:synthetic", warnings=["SYNTHETIC DATA: not NSE market data"]).get(
            "/api/stock/indicator-series",
            params={"symbol": "SYN-TREND-UP", "source": "synthetic", "date": "2026-11-27", "dataset": "demo"}).json()
        self.assertEqual(body["label"], B.SYNTHETIC)
        self.assertEqual(self.fake.calls[-1][-4], "--replay")
        self.assertEqual(self.fake.calls[-1][-3], str(self.root / "data" / "synthetic" / "demo"))

    def test_source_parameters_validated(self):
        c = self.client()
        cases = [({"symbol": "RELIANCE", "source": "synthetic", "date": "2026-11-27"}, 400),      # no dataset
                 ({"symbol": "RELIANCE", "source": "synthetic", "date": "2026-11-27", "dataset": "nope"}, 404),
                 ({"symbol": "RELIANCE", "source": "synthetic", "date": "2026-11-27", "dataset": "../x"}, 422),
                 ({"symbol": "RELIANCE", "source": "replay"}, 400),                               # no date
                 ({"symbol": "RELIANCE", "date": "2026-11-27"}, 400),                             # live + date
                 ({"symbol": "RELIANCE", "source": "file"}, 422),
                 ({"symbol": "-X"}, 400)]
        for params, code in cases:
            self.assertEqual(c.get("/api/stock/indicator-series", params=params).status_code, code, params)
        self.assertEqual(self.fake.calls, [])

    def test_empty_partial_and_failed_series(self):
        empty = dict(SERIES, points=[], points_total=0, points_missing_bar=0)
        body = self.client(outputs={"indicators": (1, series_env("upstox", empty))}).get(
            "/api/stock/indicator-series", params={"symbol": "RELIANCE"}).json()
        self.assertEqual((body["exit_code"], body["data"]["results"][0]["series"]["points"]), (1, []))
        body = self.client(outputs={"indicators": (2, envelope("indicators", errors=["IndicatorInputError: x"]))}).get(
            "/api/stock/indicator-series", params={"symbol": "RELIANCE"}).json()
        self.assertEqual((body["ok"], body["exit_code"], body["errors"]), (False, 2, ["IndicatorInputError: x"]))
        body = self.client(outputs={"indicators": subprocess.TimeoutExpired("x", 1)}).get(
            "/api/stock/indicator-series", params={"symbol": "RELIANCE"}).json()
        self.assertEqual(body["exit_code"], 2)
        self.assertIn("timed out", body["errors"][0])


if __name__ == "__main__":
    unittest.main()
