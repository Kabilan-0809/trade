"""Stage 1.4: Upstox V3 historical-data qualification. Offline: fixtures and a
fake provider only; no network, no credentials."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from nse_trader import qualification as Q
from nse_trader.clock import IST
from nse_trader.marketdata.models import Quote
from nse_trader.marketdata.provider import ProviderError


def ts(d: str, hm: str = "09:15", off: str = "+05:30") -> str:
    return f"{d}T{hm}:00{off}"


def row(d, hm, o, h, l, c, v, off="+05:30"):
    return [ts(d, hm, off), o, h, l, c, v, 0]


class AnalyseTests(unittest.TestCase):
    def test_counts_every_structural_problem_without_repairing(self):
        rows = [row("2024-10-01", "09:20", 100, 101, 99, 100.5, 10),
                row("2024-10-01", "09:15", 100, 101, 99, 100, 10),
                row("2024-10-01", "09:15", 100, 101, 99, 100, 10),       # identical duplicate
                row("2024-10-01", "09:20", 100, 102, 99, 100.5, 10),     # conflicting duplicate
                row("2024-10-01", "09:25", 100, 99, 98, 100, 5),         # high < open
                row("2024-10-01", "09:30", 100, 100, 100, 100, 0),       # flat zero volume
                row("2024-10-01", "09:32", 100, 100, 100, 100, 1),       # off the 5-minute grid
                row("2024-10-01", "15:30", 100, 100, 100, 100, 1),       # after the session
                row("2024-10-01", "09:35", 100, 100, 100, 100, 1, "+00:00"),   # wrong offset
                ["garbage"]]
        st, bars = Q.analyse(rows, "minutes", 5)
        self.assertEqual(st["unparseable"], 1)
        self.assertEqual(st["duplicates"], 2)
        self.assertEqual(st["duplicates_conflicting"], 1)
        self.assertEqual(st["invalid_ohlc"], 1)
        self.assertEqual(st["zero_volume"], 1)
        self.assertEqual(st["zero_volume_flat"], 1)
        self.assertEqual(st["off_grid"], 1)            # 09:32; the +00:00 09:35 row is 15:05 IST, on the grid
        self.assertEqual(st["outside_session"], 1)
        self.assertEqual(st["tz_bad"], 1)
        self.assertEqual(st["order"], "unsorted")
        self.assertEqual(list(bars), sorted(bars))     # sorted output, first occurrence kept
        first_920 = bars[datetime(2024, 10, 1, 9, 20, tzinfo=IST)]
        self.assertEqual(first_920[1], 101)

    def test_daily_rows_must_be_midnight_ist(self):
        st, _ = Q.analyse([row("2024-10-01", "00:00", 1, 1, 1, 1, 1), row("2024-10-02", "09:15", 1, 1, 1, 1, 1)],
                          "days", 1)
        self.assertEqual(st["off_grid"], 1)

    def test_descending_order_is_reported(self):
        st, _ = Q.analyse([row("2024-10-01", "09:20", 1, 1, 1, 1, 1), row("2024-10-01", "09:15", 1, 1, 1, 1, 1)],
                          "minutes", 5)
        self.assertEqual(st["order"], "descending")


def bars_for(day: str, slots: list[str], price=100.0):
    return {datetime.fromisoformat(ts(day, s)): (price, price + 1, price - 1, price, 10.0) for s in slots}


class CompletenessTests(unittest.TestCase):
    def test_short_session_uses_the_index_slots(self):
        full = [f"{9 + (15 + 15 * i) // 60:02d}:{(15 + 15 * i) % 60:02d}" for i in range(25)]
        idx = {**bars_for("2026-11-06", full), **bars_for("2026-11-08", ["18:00"] if False else full[:4])}
        slots = Q.session_slots(idx, 15)
        self.assertEqual(len(slots[date(2026, 11, 6)]), 25)
        self.assertEqual(len(slots[date(2026, 11, 8)]), 4)
        stock = {**bars_for("2026-11-06", full[:-2]), **bars_for("2026-11-08", full[:4])}
        c = Q.completeness(stock, slots, None)
        self.assertEqual((c["expected"], c["received"], c["missing"]), (29, 27, 2))
        self.assertEqual(c["short_sessions"], ["2026-11-08"])
        self.assertEqual(c["missing_by_session"], {"2026-11-06": 2})

    def test_sessions_before_listing_are_not_missing(self):
        slots = {date(2024, 10, 1): Q.full_grid(15), date(2024, 10, 3): Q.full_grid(15)}
        c = Q.completeness({}, slots, date(2024, 10, 2))
        self.assertEqual(c["sessions_expected"], 1)
        self.assertEqual(c["sessions_without_data"], ["2024-10-03"])
        self.assertEqual(c["completeness_pct"], 0.0)

    def test_daily_completeness_against_reference_days(self):
        bars = bars_for("2024-10-01", ["00:00"]) | bars_for("2024-10-04", ["00:00"])
        ref = [date(2024, 10, 1), date(2024, 10, 3), date(2024, 10, 4)]
        c = Q.daily_completeness(bars, ref, date(2024, 10, 1), None)
        self.assertEqual((c["sessions_expected"], c["missing"], c["missing_dates"]), (3, 1, ["2024-10-03"]))


class GapAndAdjustmentTests(unittest.TestCase):
    def daily(self, closes: dict[str, tuple[float, float]]):
        return {datetime.fromisoformat(ts(d, "00:00")): (o, max(o, c), min(o, c), c, 100.0)
                for d, (o, c) in closes.items()}

    def test_gaps_listed_with_kind(self):
        b = self.daily({"2024-10-25": (2650, 2655.7), "2024-10-28": (1330, 1334.35)})
        g = Q.price_gaps(b, "days")
        self.assertEqual(len(g), 1)
        self.assertEqual(g[0]["kind"], "session_open")
        self.assertAlmostEqual(g[0]["pct"], -49.92, places=2)

    def test_unadjusted_bonus_is_recognised(self):
        b = self.daily({"2024-10-25": (2650, 2655.7), "2024-10-28": (1330, 1334.35)})
        ev = {"symbol": "X", "type": "bonus", "ex_date": "2024-10-28", "price_factor": 0.5}
        e = Q.adjustment_evidence(ev, b, {})
        self.assertEqual(e["verdict"], "unadjusted")

    def test_adjusted_history_is_recognised(self):
        b = self.daily({"2024-10-25": (1325, 1327.85), "2024-10-28": (1330, 1334.35)})
        e = Q.adjustment_evidence({"symbol": "X", "type": "bonus", "ex_date": "2024-10-28", "price_factor": 0.5},
                                  b, {})
        self.assertEqual(e["verdict"], "adjusted")

    def test_events_without_factor_are_never_classified_by_gap(self):
        b = self.daily({"2023-07-19": (2840, 2841), "2023-07-20": (2580, 2600)})
        e = Q.adjustment_evidence({"symbol": "X", "type": "demerger", "ex_date": "2023-07-20",
                                   "price_factor": None}, b, {})
        self.assertEqual(e["verdict"], "not classifiable by gap (no price factor)")
        self.assertAlmostEqual(e["observations"]["daily"]["gap_pct"], -9.19, places=2)

    def test_daily_and_intraday_disagreement_is_flagged(self):
        daily = self.daily({"2024-10-25": (1325, 1327.85), "2024-10-28": (1330, 1334.35)})   # adjusted
        one = {**bars_for("2024-10-25", ["15:29"], 2655.7), **bars_for("2024-10-28", ["09:15"], 1330)}  # raw
        e = Q.adjustment_evidence({"symbol": "X", "type": "bonus", "ex_date": "2024-10-28", "price_factor": 0.5},
                                  daily, {1: one})
        self.assertTrue(e["verdict"].startswith("differs between intervals"))
        self.assertAlmostEqual(e["pre_ex_daily_vs_1m_last_close"], 0.5, places=2)

    def test_missing_data_is_no_data(self):
        e = Q.adjustment_evidence({"symbol": "X", "type": "split", "ex_date": "2024-10-28", "price_factor": 0.2},
                                  {}, {})
        self.assertEqual(e["verdict"], "no data")

    def test_raw_value_checks_are_exact(self):
        b = {"RELIANCE": self.daily({"2024-10-25": (2650, 2655.7)})}
        r = Q.raw_value_checks([{"symbol": "RELIANCE", "date": "2024-10-25", "field": "close", "value": 2655.70},
                                {"symbol": "RELIANCE", "date": "2024-10-25", "field": "open", "value": 2651.0},
                                {"symbol": "RELIANCE", "date": "2024-10-24", "field": "close", "value": 1.0}], b)
        self.assertEqual([x["equal"] for x in r], [True, False, None])


class ConsistencyTests(unittest.TestCase):
    def test_coarse_bars_compared_with_one_minute_aggregate(self):
        fine = {datetime(2024, 10, 1, 9, 15 + i, tzinfo=IST): (100 + i, 101 + i, 99 + i, 100.5 + i, 10.0)
                for i in range(10)}
        coarse = {datetime(2024, 10, 1, 9, 15, tzinfo=IST): (100, 105, 99, 104.5, 50.0),
                  datetime(2024, 10, 1, 9, 20, tzinfo=IST): (105, 110, 104, 109.0, 50.0)}   # close differs
        r = Q.aggregate_check(fine, coarse, 5)
        self.assertEqual((r["compared"], r["identical"], r["different"]), (2, 1, 1))

    def test_daily_vs_one_minute(self):
        fine = {datetime(2024, 10, 1, 9, 15 + i, tzinfo=IST): (100.0, 101.0, 99.0, 100.0 + i, 10.0) for i in range(3)}
        daily = {datetime(2024, 10, 1, tzinfo=IST): (100.0, 101.0, 99.0, 101.5, 30.0)}
        r = Q.daily_vs_intraday(daily, fine)
        self.assertEqual((r["sessions"], r["open_equal"], r["close_equal_last_1m_close"]), (1, 1, 0))
        self.assertEqual(r["volume_1m_sum_over_daily_median"], 1.0)


class ReferenceFileTests(unittest.TestCase):
    def test_schema_coverage_and_disagreements(self):
        members = [{"symbol": "AAA", "isin": "IN1", "series": "EQ", "instrument_key": "NSE_EQ|IN1"},
                   {"symbol": "BBB", "isin": "IN2", "series": "EQ", "instrument_key": "NSE_EQ|IN2"}]
        rows = [{"segment": "NSE_EQ", "instrument_key": "NSE_EQ|IN1", "isin": "IN1", "trading_symbol": "AAA",
                 "instrument_type": "BE", "intraday_margin": 20, "intraday_leverage": 5}]
        bod = {"NSE_EQ|IN1": {"isin": "IN1", "symbol": "AAA", "series": "EQ"}}
        s = Q.reference_file_summary(rows, members, bod)
        self.assertEqual(s["nifty500_members_in_file"], 1)
        self.assertEqual(s["nifty500_members_not_in_file"], ["BBB"])
        self.assertEqual(s["nifty500_disagreements"], [{"symbol": "AAA", "fields": ["series"]}])
        self.assertEqual(s["fields"]["intraday_margin"]["types"], ["int"])
        self.assertEqual(s["nifty500_intraday_leverage"]["max"], 5)


class FakeProvider:
    """Deterministic V3-like answers: weekdays, newest first, IST offsets."""
    name = "upstox"

    def __init__(self, listed: dict[str, date] | None = None, max_days: int = 31):
        self.calls = []
        self.listed = listed or {}
        self.max_days = max_days

    def candle_rows(self, key, unit, interval, to_date, from_date):
        self.calls.append((key, unit, interval, from_date, to_date))
        if key.startswith("NSE_EQ|OLD"):
            raise ProviderError("Upstox: Invalid Instrument key", code="UDAPI100011", status=400)
        if unit == "minutes" and (to_date - from_date).days > self.max_days:
            raise ProviderError("Upstox: Invalid date range", code="UDAPI1148", status=400)
        start = max(from_date, self.listed.get(key, date(2000, 1, 3)))
        if unit == "minutes":
            start = max(start, date(2022, 1, 1))
        rows, d = [], start
        while d <= to_date:
            if d.weekday() < 5:
                if unit == "days":
                    rows.append([f"{d}T00:00:00+05:30", 100, 101, 99, 100, 1000, 0])
                else:
                    for m in Q.full_grid(interval):
                        rows.append([f"{d}T{m // 60:02d}:{m % 60:02d}:00+05:30", 100, 101, 99, 100, 10 * interval, 0])
            d += timedelta(days=1)
        return list(reversed(rows))

    def quotes(self, keys, now):
        return {k: Quote(k, None, 100.0, now, 1000 * (i + 1), {}, 0.0, None, None, now) for i, k in enumerate(keys)}


PLAN = {"name": "t", "periods": [{"name": "p1", "from": "2024-10-01", "to": "2024-10-08"}],
        "event_periods": [], "intervals_minutes": [1, 5],
        "boundary_probe": {"symbols": ["AAA"], "interval": 5, "from": "2021-12-27", "to": "2021-12-31"},
        "limit_probes": [{"symbol": "AAA", "unit": "minutes", "interval": 1, "from": "2024-08-01", "to": "2024-10-31"}],
        "indices": [{"key": "NSE_INDEX|Nifty 50", "label": "NIFTY 50", "role": "ref"}],
        "stocks": [{"symbol": "AAA", "category": "liquid"}, {"symbol": "NEW", "category": "listed late"}],
        "selected_by_rule": [{"rule": "lowest_traded_value", "count": 1, "series": "EQ", "derivatives": False,
                              "category": "low"}],
        "known_raw_values": [{"symbol": "AAA", "date": "2024-10-07", "field": "close", "value": 100.0, "source": "t"}],
        "events": [{"symbol": "AAA", "type": "split", "ex_date": "2024-10-07", "price_factor": 0.2, "source": "t"}],
        "old_instrument_keys": [{"symbol": "AAA", "key": "NSE_EQ|OLD1", "valid_until": "2024-10-04", "source": "t"}]}
MEMBERS = [{"symbol": s, "series": "EQ", "isin": f"I{s}", "instrument_key": f"NSE_EQ|I{s}"}
           for s in ("AAA", "NEW", "LOW1", "LOW2")]


class PilotTests(unittest.TestCase):
    def run_pilot(self):
        fp = FakeProvider(listed={"NSE_EQ|INEW": date(2024, 10, 3)})
        stocks = Q.select_stocks(PLAN, MEMBERS, {"NSE_EQ|IAAA"}, {"NSE_EQ|IAAA": 9e9, "NSE_EQ|INEW": 5e9,
                                                                    "NSE_EQ|ILOW1": 2e6, "NSE_EQ|ILOW2": 1e6})
        req = Q.Requests(fp, lambda: datetime(2026, 12, 3, 20, 0, tzinfo=IST))
        windows = [(date(2024, 9, 1), date(2024, 10, 8))]
        body = Q.run_pilot(fp, PLAN, stocks, datetime(2026, 12, 3, 20, 0, tzinfo=IST), req, windows)
        return fp, stocks, req, body

    def test_selection_by_rule_is_recorded(self):
        _, stocks, _, _ = self.run_pilot()
        self.assertEqual([s["symbol"] for s in stocks], ["AAA", "NEW", "LOW2"])
        self.assertTrue(stocks[0]["has_derivatives"])
        self.assertEqual(stocks[2]["selected_by"], "lowest_traded_value")
        self.assertEqual(stocks[2]["pool_size"], 2)

    def test_pilot_results_are_complete_and_honest(self):
        fp, _, req, body = self.run_pilot()
        aaa, new = body["stocks"][0], body["stocks"][1]
        self.assertEqual(aaa["intraday"]["1"]["completeness"]["completeness_pct"], 100.0)
        self.assertEqual(aaa["intraday"]["1"]["totals"]["orders"], ["descending"])
        self.assertEqual(new["first_daily_bar"], "2024-10-03")
        self.assertEqual(new["daily"]["completeness"]["missing"], 0)   # nothing before listing counts
        self.assertEqual(aaa["intraday"]["5"]["vs_1m_aggregate"]["different"], 0)
        # a split with no price change in the data is reported as adjusted, never assumed
        self.assertEqual(aaa["corporate_actions"][0]["verdict"], "adjusted")
        self.assertEqual(body["raw_value_checks"][0]["equal"], True)
        self.assertEqual(aaa["validation_failures"], [])

    def test_probes_record_api_answers(self):
        _, _, req, body = self.run_pilot()
        kinds = {p["probe"]: p for p in body["probes"]}
        self.assertEqual(kinds["request range limit"]["result"]["code"], "UDAPI1148")
        self.assertEqual(kinds["before documented minute-data start"]["rows"], 0)
        old = [p for p in body["probes"] if p["probe"] == "instrument key before an ISIN change"]
        self.assertEqual(old[0]["old_key_result"], "UDAPI100011")
        self.assertTrue(all("Bearer" not in json.dumps(r) for r in req.log))

    def test_too_long_range_is_split_and_logged(self):
        fp = FakeProvider(max_days=5)
        req = Q.Requests(fp, lambda: datetime(2026, 12, 3, tzinfo=IST))
        rows = req.rows("NSE_EQ|IAAA", "minutes", 15, date(2024, 10, 1), date(2024, 10, 14))
        self.assertEqual(req.log[0]["code"], "UDAPI1148")
        self.assertGreater(len(req.log), 2)
        st, _ = Q.analyse(rows, "minutes", 15)
        self.assertEqual(st["sessions"], 10)

    def test_summary_view_has_ui_fields(self):
        _, _, req, body = self.run_pilot()
        v = Q.summary_view(dict(body))
        row0 = v["stocks"][0]
        for k in ("symbol", "has_derivatives", "daily", "intraday", "corporate_actions", "validation_failures",
                  "last_successful_request"):
            self.assertIn(k, row0)

    def test_estimate_counts_requests(self):
        est = Q.plan_requests(PLAN, 3, 1)
        self.assertEqual(est["per_stock"], 1 * 2 + 1)
        self.assertEqual(est["probes"], 1 + 1 + 4)


class CliTests(unittest.TestCase):
    def test_plan_needs_no_network(self):
        from nse_trader.__main__ import main
        buf = io.StringIO()
        with mock.patch("nse_trader.marketdata.factory.build_provider", side_effect=AssertionError("network")), \
                redirect_stdout(buf):
            code = main(["qualify", "plan"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(buf.getvalue())["data"]["stocks"], 20)

    def test_show_without_report_is_a_valid_no(self):
        from nse_trader import __main__ as M
        with tempfile.TemporaryDirectory() as tmp:
            paths = M.project_paths()
            fake = mock.Mock(wraps=paths)
            fake.runtime = Path(tmp)
            buf = io.StringIO()
            with mock.patch.object(M, "_context", return_value=(fake, {}, {}, [])), redirect_stdout(buf):
                code = M.main(["qualify", "show"])
            self.assertEqual(code, 1)
            self.assertIsNone(json.loads(buf.getvalue())["data"]["report"])

    def test_report_written_atomically_and_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Q.write_report({"a": 1}, Path(tmp), datetime(2026, 12, 3, 20, 5, tzinfo=IST), "pilot")
            self.assertEqual(p.name, "pilot-20261203-2005.json")
            self.assertEqual(Q.latest_report(Path(tmp))[0], {"a": 1})
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()


class CliRunTests(unittest.TestCase):
    def test_run_offline_with_fake_provider_writes_only_the_report(self):
        from nse_trader import __main__ as M
        from nse_trader.config import Paths
        real = M.project_paths()
        plan = dict(PLAN, stocks=[{"symbol": "RELIANCE", "category": "liquid"}, {"symbol": "INFY", "category": "liquid"}],
                    selected_by_rule=[], boundary_probe={}, limit_probes=[], old_instrument_keys=[],
                    known_raw_values=[], events=[])
        with tempfile.TemporaryDirectory() as tmp:
            planf = Path(tmp) / "plan.json"
            planf.write_text(json.dumps(plan), encoding="utf-8")
            paths = mock.Mock(wraps=real)
            for attr in ("universe_dir", "instruments_nse", "history_dir", "holidays", "root"):
                setattr(paths, attr, getattr(real, attr))
            paths.runtime = Path(tmp) / "runtime"
            mis = [{"segment": "NSE_EQ", "instrument_key": "NSE_EQ|INE002A01018", "isin": "INE002A01018",
                    "trading_symbol": "RELIANCE", "instrument_type": "EQ", "intraday_margin": 20, "intraday_leverage": 5}]
            buf = io.StringIO()
            with mock.patch.object(M, "_context", return_value=(paths, {"market_data": {"provider": "upstox"}}, {}, [])), \
                    mock.patch.object(M, "market_data_settings", return_value={"provider": "upstox"}), \
                    mock.patch("nse_trader.marketdata.factory.build_provider", return_value=FakeProvider()), \
                    mock.patch("nse_trader.brokers.upstox.instruments.fetch_public",
                               return_value=(mis, {"url": "u", "bytes": 1, "sha256": "x", "last_modified": "d", "etag": None})), \
                    mock.patch("nse_trader.brokers.upstox.instruments.head_info", return_value={"url": "u"}), \
                    redirect_stdout(buf):
                code = M.main(["--now", "2024-10-09 20:00", "qualify", "run", "--plan", str(planf)])
            out = json.loads(buf.getvalue())
            self.assertEqual(code, 0, out["errors"])
            self.assertEqual([s["symbol"] for s in out["data"]["stocks"]], ["RELIANCE", "INFY"])
            files = list((Path(tmp) / "runtime" / "qualification").glob("*.json"))
            self.assertEqual(len(files), 1)
            rep = json.loads(files[0].read_text(encoding="utf-8"))
            self.assertEqual(rep["label"], "PILOT - not Nifty 500 readiness")
            self.assertEqual(rep["reference_files"]["mis"]["summary"]["nifty500_members_in_file"], 1)
            self.assertIn("request_log", rep)


class EstimateTests(unittest.TestCase):
    def test_full_download_estimate_from_pilot_measurements(self):
        rep = {"stocks": [
            {"first_daily_bar": "2000-01-03",
             "intraday": {"1": {"completeness": {"sessions_expected": 100}, "periods": [{}] * 5}}},
            {"first_daily_bar": "2024-09-16",      # listed later: not used for sessions per month
             "intraday": {"1": {"completeness": {"sessions_expected": 5}, "periods": [{}] * 5}}}]}
        e = Q.download_estimate(rep, 501, 50.0, datetime(2026, 12, 3, tzinfo=IST))
        self.assertEqual(e["minute_months"], 60)
        self.assertEqual(e["sessions_per_month_measured"], 20.0)
        self.assertEqual(e["sessions_estimate"], 1200)
        self.assertEqual(e["binding_limit"], "2,000 requests per 30 minutes")
        one = e["options"]["1m only"]
        self.assertEqual(one["requests"], 501 * 63)
        self.assertAlmostEqual(one["minutes_at_documented_limits"], 501 * 63 / (2000 / 30), places=1)
        self.assertEqual(one["intraday_bars"], 501 * 375 * 1200)
        self.assertEqual(one["cache_gb_uncompressed"], round(501 * 375 * 1200 * 50 / 1e9, 2))
        self.assertEqual(e["options"]["1m + 5m + 15m"]["requests"], 501 * (180 + 3))
