"""desk prepare with a fake provider and fake downloads: evidence written, gaps reported, only missing bars refetched."""
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from nse_trader.clock import IST
from nse_trader.desk import eligibility as EL
from nse_trader.desk import ipc
from nse_trader.desk import prepare as P
from nse_trader.marketdata.models import DailyBar
from nse_trader.marketdata.provider import ProviderError

LAST = date(2026, 12, 28)
MEMBERS = [{"symbol": s, "instrument_key": f"NSE_EQ|{s}"} for s in ("AAA", "BBB", "CCC")]


class Provider:
    def __init__(self, late=(), fail=()):
        self.late, self.fail, self.asked = set(late), set(fail), []

    def quotes(self, keys, now):
        return {k: SimpleNamespace(lower_circuit=90.0, upper_circuit=110.0) for k in keys}

    def daily_candles(self, key, a, b, now):
        s = key.split("|")[1]
        self.asked.append(s)
        if s in self.fail:
            raise ProviderError("down")
        end = LAST - timedelta(days=1) if s in self.late else LAST
        return [DailyBar(end - timedelta(days=i), 100, 101, 99, 100, 10, 0.0, True) for i in range(30, -1, -1)]


class PrepareTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.rt = Path(t.name)

    def go(self, prov, hhmm=(9, 5), download=lambda *a, **k: 1):
        now = datetime(2026, 12, 29, *hhmm, tzinfo=IST)
        got = {}

        def build(members, **kw):
            got.update(kw)
            return {"day": "2026-12-29", "rows": {m["symbol"]: {} for m in members}}
        cal = SimpleNamespace(regular_sessions_before=lambda d, n: ([LAST], None))
        with mock.patch.object(P.EL, "build_instruments", build), mock.patch.object(P.M, "load", lambda *a: ([], None, None)), \
                mock.patch.object(P.M, "mis_facts", lambda *a: {}), mock.patch.object(P.I, "load", lambda *a: []), \
                mock.patch.object(P.R, "load_master", lambda *a: {}):
            r = P.run(runtime=self.rt, instruments_file=self.rt / "nse.json", members=MEMBERS, provider=prov, calendar=cal,
                      rules={}, clock=lambda: now, download=download, refresh=lambda *a: None)
        return r, got

    def test_complete(self):
        r, got = self.go(Provider())
        self.assertEqual((r["problems"], r["daily_current"], len(got["quotes"])), ([], 3, 3))
        self.assertTrue((EL.folder(self.rt) / "instruments-2026-12-29.json").exists())

    def test_late_bars_are_a_problem_and_only_they_are_fetched_again(self):
        r, _ = self.go(Provider(late=["BBB"], fail=["CCC"]))
        self.assertIn("2 of 3 stocks have no daily bar", r["problems"][0])
        self.assertFalse(ipc.read_json(self.rt / "desk" / "daily-2026-12-29.json")["stocks"]["BBB"]["current"])
        p = Provider()
        r, _ = self.go(p)
        self.assertEqual((p.asked, r["problems"]), (["BBB", "CCC"], []))

    def test_no_price_limits_before_nine_and_failed_download_reported(self):
        def bad(*a, **k):
            raise OSError("no network")
        r, got = self.go(Provider(), hhmm=(8, 0), download=bad)
        self.assertEqual(got["quotes"], {})
        self.assertEqual(len(r["problems"]), 2)


if __name__ == "__main__":
    unittest.main()
