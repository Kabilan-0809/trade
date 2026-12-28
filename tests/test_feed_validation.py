"""tools/feed_validation.py (P3 session validation): refusal of the wrong or a failed status.json, universe age,
minute classes (15:29 by design vs genuinely missing vs feed down) and duplicate REST rows. Offline: synthetic
files and a fake REST fetch; no network."""
import importlib.util
import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("feed_validation", ROOT / "tools" / "feed_validation.py")
V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(V)

DAY = date(2026, 12, 23)
A, B = "NSE_EQ|A", "NSE_EQ|B"


def m(hhmm: str) -> str:
    return f"2026-12-23T{hhmm}:00.000+05:30"


def status(**over) -> dict:
    s = {"day": "2026-12-23", "outcome": "completed", "ever_up": True, "frames": 100, "status": "STOPPED",
         "started_at": "2026-12-23T09:10:00.000+05:30", "rows": [{"key": A}, {"key": B}],
         "universe": {"fetched_at": "2026-12-03T00:33:37+05:30", "count": 501, "unmapped": []}}
    s.update(over)
    return s


def final(key, hhmm, c=100.0, v=50, decided="+05:30"):
    return {"key": key, "kind": "final", "minute": m(hhmm), "decided_at": f"2026-12-23T{hhmm}:00.000{decided}",
            "open": c, "high": c, "low": c, "close": c, "volume": v, "validation": "VALIDATED", "source": "feed_I1"}


def unavailable(key, hhmm, detail):
    return {"key": key, "kind": "unavailable", "minute": m(hhmm), "decided_at": m(hhmm), "detail": detail}


RECEIVED = "provider candle received but not final by the deadline; ticks incomplete or absent (S1): unavailable"
NONE = "no provider candle by the deadline; ticks incomplete or absent (S1): unavailable for live decisions"
DOWN = "no provider candle by the deadline; reconstruction not attempted while a safety limit is active (S1)"


class StatusRefusalTests(unittest.TestCase):
    def test_problems(self):
        self.assertEqual(V.status_problems(status(), DAY), [])
        cases = {"another day": status(day="2026-12-22"), "failed": status(outcome="failed"),
                 "running": status(outcome=None), "never up": status(ever_up=False), "no frames": status(frames=0)}
        for name, s in cases.items():
            with self.subTest(name):
                self.assertTrue(V.status_problems(s, DAY))
        self.assertTrue(V.status_problems(None, DAY))

    def test_main_refuses_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            feed = Path(tmp)
            (feed / "status.json").write_text(json.dumps(status(day="2026-12-22")))
            with mock.patch.object(V, "FEED", feed), redirect_stdout(io.StringIO()) as out:
                rc = V.main(["--day", "2026-12-23"])
            self.assertEqual(rc, 2)
            self.assertIn("2026-12-22", out.getvalue())
            self.assertFalse((feed / "validation-2026-12-23").exists())

    def test_universe_age_reported(self):
        u = V.universe(status())
        self.assertEqual((u["fetched_at"][:10], u["count"], u["age_days_at_feed_start"]), ("2026-12-03", 501, 20.36))


class CandleClassTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        rows = [final(A, "09:15"), unavailable(A, "09:16", NONE), unavailable(A, "09:17", DOWN), final(A, "09:18"),
                unavailable(A, "15:29", RECEIVED), unavailable(B, "15:29", NONE), final(B, "09:15"),
                final(B, "09:15", c=999.0)]                                      # decided twice: counted
        (self.tmp / "candles-2026-12-23.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        self.p = mock.patch.object(V, "FEED", self.tmp)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_minute_classes(self):
        out, by, cls = V.candles(DAY, {A, B})
        self.assertEqual(cls[A][m("15:29")], V.BY_DESIGN)                        # expected, explained
        self.assertEqual(cls[B][m("15:29")], "unavailable_missing")              # no 15:29 I1 at all: missing
        self.assertEqual((cls[A][m("09:16")], cls[A][m("09:17")]), ("unavailable_missing", "unavailable_feed_down"))
        c = out["minute_classes"]
        self.assertEqual((c["final"], c[V.BY_DESIGN], c["unavailable_missing"], c["unavailable_feed_down"],
                          c["not_observed"]), (3, 1, 2, 1, 2 * 375 - 7))
        self.assertEqual(out["genuinely_missing_by_minute"], {"09:16": 1, "15:29": 1})
        self.assertEqual(out["live_minutes_decided_twice_count"], 1)
        self.assertEqual(by[B][m("09:15")]["close"], 100.0)                       # first kept, never replaced
        self.assertIn("15:30 is outside the session grid", out["notes"][V.BY_DESIGN])

    def test_rest_duplicates_and_missing_split(self):
        out, by, cls = V.candles(DAY, {A, B})
        rest = {
            A: [[m("09:15"), 100, 100, 100, 100, 50, 0], [m("09:15"), 100, 100, 100, 100, 50, 0],   # identical dup
                [m("09:16"), 1, 1, 1, 1, 1, 0],                                  # live missing
                [m("09:17"), 1, 1, 1, 1, 1, 0],                                  # live down
                [m("09:18"), 100, 101, 100, 100, 50, 0], [m("09:18"), 100, 100, 100, 100, 50, 0],   # conflicting
                [m("15:29"), 1, 1, 1, 1, 1, 0]],                                 # by design
            B: [[m("09:15"), 100, 100, 100, 100, 49, 0]],                        # volume differs
        }
        with tempfile.TemporaryDirectory() as d:
            r = V.compare(DAY, by, cls, [A, B], Path(d), fetch=lambda k: rest[k])
            self.assertTrue((Path(d) / "historical_intraday_1m_raw.json").exists())
        c = r["counts"]
        self.assertEqual((c["rest_duplicate_identical"], c["rest_duplicate_conflicting"]), (1, 1))
        self.assertEqual(c["compared"], 2)                                       # A 09:15 once, B 09:15; not A 09:18
        self.assertEqual((c["identical"], c["volume_differs"]), (1, 1))
        self.assertEqual((c["rest_only_live_unavailable_missing"], c["rest_only_live_unavailable_feed_down"],
                          c[f"rest_only_live_{V.BY_DESIGN}"]), (1, 1, 1))
        self.assertEqual(c["not_compared_rest_conflict"], 1)                    # A 09:18: not "live only"
        self.assertNotIn("live_only", c)
        conflict = [e for e in r["examples"]["rest_duplicates"] if e[3] != "identical"]
        self.assertEqual([e[:3] for e in conflict], [[A, "09:18", 2]])

    def test_fetch_errors_are_recorded(self):
        out, by, cls = V.candles(DAY, {A})

        def boom(k):
            raise OSError("network down")
        with tempfile.TemporaryDirectory() as d:
            r = V.compare(DAY, by, cls, [A], Path(d), fetch=boom)
        self.assertEqual(r["fetch_errors"], {A: "OSError: network down"})


if __name__ == "__main__":
    unittest.main()
