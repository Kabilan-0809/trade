"""Observe-only validation verdicts and the session runner's plan. Offline, synthetic records."""
import sys
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import desk_validation as V                                    # noqa: E402
import observe_session as O                                    # noqa: E402
from nse_trader.clock import IST                               # noqa: E402

D = "2026-12-29"


def r(event, t, **kw):
    return {"event": event, "at": f"{D}T{t}+05:30", "pid": 1, **kw}


def minute(t, **kw):
    return r("minute", t, **{**dict(feed="UP", messages=100, delay_min=0.1, delay_p50=0.2, delay_p99=0.9, stocks_quoted=500,
                                    quotes_within_1s=300, cycle_p99_ms=5.0, stall_max_ms=250.0, emergency=None,
                                    memory_gb=0.2, problems=0, blocks=[]), **kw})


def start(t, recovered=False, **kw):
    return r("start", t, **{**dict(observe=True, recovered=recovered, emergency=None,
                                   blocks=["OBSERVE_ONLY"] + (["RESTART"] if recovered else [])), **kw})


def st(t, status):
    return r("state", t, status=status, reason=None)


def good():
    return [start("09:05:00"), st("09:05:01", "CONNECTING"), st("09:05:05", "UP"), minute("10:00:00"),
            r("planned_drop", "10:30:00"), st("10:30:00", "DOWN"), st("10:30:05", "CONNECTING"), st("10:30:12", "UP"),
            minute("11:44:00"), start("11:45:16", True), st("11:45:17", "CONNECTING"), st("11:45:25", "UP"),
            minute("11:47:00"), st("15:31:00", "STOPPED")]


HEALTH = {"session_minutes_not_up": ["10:30", "11:45"], "session_minutes_logged": 374, "decode_errors_last": 0,
          "never_received_max": 0}
CAND = {"minute_classes": {"final": 187000, "unavailable_missing": 10}, "conflicts_revised_after_final": []}
COMP = {"counts": {"compared": 186000, "ohlc_equal": 186000, "volume_equal": 185900}}


def judge(rows=None, health=(), cand=(), comp=COMP, journals=()):
    return V.judge(rows or good(), {**HEALTH, **dict(health)}, {**CAND, **dict(cand)}, comp, list(journals))


class ValidationTests(unittest.TestCase):
    def results(self, **kw):
        return {k: v["result"] for k, v in judge(**kw).items()}

    def test_a_good_day(self):
        x = judge()
        self.assertEqual({v["result"] for k, v in x.items() if k != "no_entries"}, {"PASS"}, x)
        self.assertEqual(x["no_entries"]["result"], "NOT TESTED")          # no journal given: never assumed
        self.assertEqual(x["reconnects"]["disconnects"][0]["seconds"], 12.0)
        self.assertEqual(x["engine_recovery"]["restarts"][0]["seconds"], 85.0)

    def test_what_was_not_done_is_not_a_pass(self):
        quiet = [start("09:05:00"), st("09:05:05", "UP"), minute("10:00:00")]
        x = self.results(rows=quiet, comp=None)
        self.assertEqual((x["reconnects"], x["engine_recovery"], x["candle_accuracy"]), ("NOT TESTED",) * 3)

    def test_a_rehearsal_outside_market_hours_proves_nothing(self):
        early = [dict(x, at=x["at"].replace("T1", "T0")) for x in good()[1:] if x["event"] != "minute"]
        x = self.results(rows=[start("00:01:00"), *early, start("09:05:00"), st("09:05:05", "UP"), minute("10:00:00")])
        self.assertEqual((x["reconnects"], x["engine_recovery"]), ("NOT TESTED",) * 2)

    def test_an_unplanned_restart_fails_the_day(self):
        x = self.results(rows=good()[:-1] + [minute("13:00:00"), start("13:00:16", True), st("13:00:17", "CONNECTING"), st("13:00:25", "UP"),
                                             minute("13:05:00"), st("15:31:00", "STOPPED")])
        self.assertEqual((x["engine_stability"], x["engine_recovery"]), ("FAIL", "PASS"))
        rows = good()
        rows.insert(9, start("11:45:10", True))                             # died again before it was connected
        self.assertEqual(self.results(rows=rows)["engine_stability"], "FAIL")

    def test_minutes_lost_to_a_restart_are_not_called_missing_data(self):
        row = {"kind": "unavailable", "minute": "2026-12-29T11:45:00.000+05:30"}
        c = lambda detail: V.FV.classify({**row, "detail": detail}, "x")       # noqa: E731
        self.assertEqual(c("restart: minute before or covering recovery"), "unavailable_restart")
        self.assertEqual(c("no provider candle by the deadline; ticks incomplete or absent (S1)"), "unavailable_missing")

    def test_failures(self):
        for name, kw in {
            "feed_continuity": dict(health={"session_minutes_not_up": ["12:20"]}),
            "candle_accuracy": dict(comp={"counts": {"compared": 186000, "ohlc_equal": 185000, "volume_equal": 186000}}),
            "data_freshness": dict(rows=good() + [minute("12:00:00", delay_p99=8.0)]),
            "engine_stability": dict(rows=good() + [minute("12:00:00", emergency={"class": "F2"})]),
            "reconnects": dict(rows=good()[:6] + [st("10:33:00", "UP")]),
            "engine_recovery": dict(rows=[x if x["event"] != "start" or not x["recovered"] else start(
                "11:45:16", True, blocks=["OBSERVE_ONLY"]) for x in good()]),
        }.items():
            self.assertEqual(self.results(**kw)[name], "FAIL", name)
        self.assertEqual(self.results(health={"session_minutes_logged": 200})["feed_continuity"], "FAIL")
        self.assertEqual(self.results(cand={"minute_classes": {"final": 100, "unavailable_missing": 10}})["candle_accuracy"],
                         "FAIL")

    def test_runner_never_starts_trading(self):
        now = datetime(2026, 12, 29, 11, 45, tzinfo=IST)
        c = O.start_command(now, True)
        self.assertIn("--observe", c)
        self.assertEqual(c[-2:], ["--drop-at", "13:30"])
        self.assertNotIn("10:30", c)


if __name__ == "__main__":
    unittest.main()
