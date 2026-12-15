"""Classified events, price-basis boundaries, official-close gaps, the daily-close quarantine and the
bounded streaming source (user decisions of 2026-12-04). SYNTHETIC fixtures only: session summaries
built here, and a temporary dataset from the acquisition test fakes. No network, no real dataset."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from nse_trader.backtest import data as D
from nse_trader.clock import IST
from nse_trader.backtest import engine as BE
from nse_trader.backtest import readiness as R
from nse_trader.marketdata import session_rules as SR
from nse_trader.marketdata.datasets import derive
from nse_trader.marketdata.models import Candle
from nse_trader.strategy import common as C
from tests.test_acquisition import ANOMALIES, NOW, FakeProvider, make_ds
from tests.test_acquisition import run as acquire

FOLDER = Path(__file__).resolve().parent.parent / "config" / "strategies"
KEY_A, KEY_B = "NSE_EQ|INE000A01011", "NSE_EQ|INE000B01011"
INST = {"symbol": "AAA"}


# ------------------------------------------------------------------ helpers


def summaries(n: int, start=date(2024, 1, 1), price=100.0, jumps=None, status=None, special=()):
    """n weekday session summaries {date: {s, o, c}}; jumps[i] = new price level from session i on."""
    out, p, d, i = {}, price, start, 0
    while i < n:
        if d.weekday() < 5:
            p = (jumps or {}).get(i, p)
            s = {"s": (status or {}).get(i, "complete"), "o": p, "c": p}
            if i in special:
                s["p"] = ["special session (not a regular session)"]
            if s["s"] == "empty":
                s["o"] = s["c"] = None
            out[d.isoformat()] = s
            i += 1
        d += timedelta(days=1)
    return out


def nth(sess: dict, i: int) -> str:
    return sorted(sess)[i]


def reg(events=(), warmup=20, quarantine=()):
    a = copy.deepcopy(ANOMALIES)
    a["classified_events"] = [{"symbol": "AAA", "date": d, "class": c, "decided_by": "user", "decided_at": "test"}
                              for d, c in events]
    a["post_event_warmup"] = {"sessions": warmup}
    a["quarantine"] = list(quarantine)
    return a


class FakeOfficial:
    """official.raw / official.validated / special / opening_release over a dict of official closes;
    `bad` dates fail validation; `released` = dates whose opening-band print traded away before 09:20."""

    def __init__(self, closes: dict, bad=(), released=()):
        self.closes, self.bad, self.released = closes, set(bad), set(released)
        self.special_calls = []

    def special(self, d, end):
        self.special_calls.append((d, end))
        c = self.closes.get(d)
        if c is None or d in self.bad:
            return {"status": "unverified", "close": None, "detail": "not validated (test)"}
        return {"status": "validated", "close": c, "detail": "validated (test)"}

    def opening_release(self, d, previous_close):
        ok = d in self.released
        return {"released": ok, "detail": f"{'released' if ok else 'locked'} (test, vs {previous_close})"}

    def raw(self, d):
        return self.closes.get(d)

    def validated(self, d):
        c = self.closes.get(d)
        if c is None or d in self.bad:
            return None, "not validated (test)"
        return c, "validated"


def state(out: dict, d: str) -> str:
    r = out[d]
    return "excluded" if r["codes"] else ("not_tradeable" if r["not_tradeable"] else "eligible")


# ------------------------------------------------------------------ classification rules (pure)


class EventRuleTests(unittest.TestCase):
    def _warmup(self, cls):
        s = summaries(40, jumps={10: 50.0})
        ev = nth(s, 10)
        out = SR.classify_instrument(INST, s, reg([(ev, cls)]))
        self.assertEqual([state(out, nth(s, i)) for i in range(10)], ["eligible"] * 10)   # pre-event history kept
        self.assertIn(cls, out[ev]["codes"])                                               # event date excluded
        self.assertEqual(out[ev]["defects"], [])
        warm = [nth(s, i) for i in range(11, 31)]
        self.assertTrue(all(out[d]["not_tradeable"] == ["POST_EVENT_WARMUP"] and not out[d]["codes"] for d in warm))
        self.assertTrue(all(out[d]["warmup_from"] == ev for d in warm))
        self.assertEqual([state(out, nth(s, i)) for i in range(31, 40)], ["eligible"] * 9)  # after 20 complete
        self.assertNotIn("UNEXPLAINED_GAP", out[ev]["codes"])                              # gap explained
        self.assertTrue(any("explained by" in a for a in out[ev]["annotations"]))
        return s, out

    def test_demerger_excludes_event_and_warms_up_20_complete_sessions(self):
        self._warmup("DEMERGER_EX_DATE")

    def test_special_dividend_excludes_event_and_warms_up(self):
        self._warmup("SPECIAL_DIVIDEND_EX_DATE")

    def test_warmup_counts_only_complete_sessions(self):
        s = summaries(40, status={12: "incomplete", 13: "empty"})
        out = SR.classify_instrument(INST, s, reg([(nth(s, 10), "DEMERGER_EX_DATE")]))
        self.assertEqual(state(out, nth(s, 12)), "not_tradeable")          # incomplete: history, does not count
        self.assertIn("MISSING_SESSION", out[nth(s, 13)]["codes"])         # empty: excluded, does not count
        # 20 complete sessions are 11, 14..32: eligibility resumes at 33, not 31
        self.assertEqual(state(out, nth(s, 32)), "not_tradeable")
        self.assertEqual(state(out, nth(s, 33)), "eligible")

    def test_warmup_length_comes_from_the_register(self):
        s = summaries(30)
        out = SR.classify_instrument(INST, s, reg([(nth(s, 5), "DEMERGER_EX_DATE")], warmup=10))
        self.assertEqual(state(out, nth(s, 15)), "not_tradeable")
        self.assertEqual(state(out, nth(s, 16)), "eligible")

    def test_price_basis_break_quarantines_all_prior_history(self):
        s = summaries(40, price=16.0, jumps={10: 28.0})
        ev = nth(s, 10)
        out = SR.classify_instrument(INST, s, reg([(ev, "PRICE_BASIS_BREAK")]))
        for i in range(10):
            self.assertIn("PRICE_BASIS_QUARANTINE", out[nth(s, i)]["codes"])
        self.assertIn("PRICE_BASIS_BREAK", out[ev]["codes"])
        self.assertEqual(state(out, nth(s, 11)), "not_tradeable")
        self.assertEqual(state(out, nth(s, 30)), "not_tradeable")
        self.assertEqual(state(out, nth(s, 31)), "eligible")

    def test_data_resumption_keeps_missing_sessions_and_warms_up(self):
        st = {i: "empty" for i in range(5, 15)}
        s = summaries(45, status=st, jumps={15: 131.0})
        ev = nth(s, 15)
        out = SR.classify_instrument(INST, s, reg([(ev, "DATA_RESUMPTION")]))
        self.assertEqual(sum("MISSING_SESSION" in out[nth(s, i)]["codes"] for i in range(5, 15)), 10)
        self.assertIn("DATA_RESUMPTION", out[ev]["codes"])
        self.assertEqual(state(out, nth(s, 35)), "not_tradeable")
        self.assertEqual(state(out, nth(s, 36)), "eligible")
        # the +31 % open vs the last close before the hole is explained, not an unexplained gap
        self.assertNotIn("UNEXPLAINED_GAP", out[ev]["codes"])

    def test_price_band_move_is_kept_but_not_tradeable_that_session(self):
        s = summaries(10, jumps={5: 79.0})
        ev = nth(s, 5)
        out = SR.classify_instrument(INST, s, reg([(ev, "PRICE_BAND_MOVE")]))
        self.assertEqual(out[ev]["codes"], [])                     # genuine data: not excluded
        self.assertEqual(out[ev]["not_tradeable"], ["PRICE_BAND_SESSION"])
        self.assertEqual(state(out, nth(s, 6)), "eligible")        # no warm-up: no basis change
        self.assertEqual(out[ev]["gap"]["pct"], -21.0)
        self.assertNotIn("UNEXPLAINED_GAP", out[ev]["codes"])

    def test_ordinary_dividend_is_an_annotation_only(self):
        s = summaries(10, jumps={5: 97.0})
        ev = nth(s, 5)
        out = SR.classify_instrument(INST, s, reg([(ev, "ORDINARY_DIVIDEND")]))
        self.assertEqual(state(out, ev), "eligible")
        self.assertTrue(any("ORDINARY_DIVIDEND" in a for a in out[ev]["annotations"]))
        self.assertEqual(state(out, nth(s, 6)), "eligible")

    def test_opening_band_print_tradeable_only_with_minute_evidence_of_release(self):
        s = summaries(10, jumps={5: 79.0})
        ev, d4 = nth(s, 5), nth(s, 4)
        # released before the earliest entry: kept, tradeable, annotated with the evidence
        out = SR.classify_instrument(INST, s, reg([(ev, "OPENING_BAND_PRINT")]),
                                     official=FakeOfficial({d4: 100.0}, released={ev}))
        self.assertEqual(state(out, ev), "eligible")
        self.assertTrue(any(a.startswith("opening-band release: released") for a in out[ev]["annotations"]))
        self.assertNotIn("UNEXPLAINED_GAP", out[ev]["codes"])
        # still locked: data kept, no fill assumed
        out = SR.classify_instrument(INST, s, reg([(ev, "OPENING_BAND_PRINT")]), official=FakeOfficial({d4: 100.0}))
        self.assertEqual(out[ev]["codes"], [])
        self.assertEqual(out[ev]["not_tradeable"], ["PRICE_BAND_SESSION"])
        # no validated previous close or no minute evidence: insufficient, not tradeable
        for off in (None, FakeOfficial({d4: 100.0}, bad={d4}, released={ev})):
            out = SR.classify_instrument(INST, s, reg([(ev, "OPENING_BAND_PRINT")]), official=off)
            self.assertEqual(out[ev]["not_tradeable"], ["PRICE_BAND_SESSION"])
        self.assertEqual(state(out, nth(s, 6)), "eligible")                # one session only

    def test_unclassified_large_gap_is_excluded(self):
        s = summaries(10, jumps={5: 60.0})
        out = SR.classify_instrument(INST, s, reg())
        self.assertIn("UNEXPLAINED_GAP", out[nth(s, 5)]["codes"])
        self.assertEqual(state(out, nth(s, 6)), "eligible")

    def test_unknown_event_class_is_a_defect(self):
        s = summaries(5)
        out = SR.classify_instrument(INST, s, reg([(nth(s, 2), "SOMETHING")]))
        self.assertTrue(out[nth(s, 2)]["defects"])

    def test_basis_unverified_excludes_every_session(self):
        s = summaries(5)
        out = SR.classify_instrument(INST, s, reg(), basis_unverified=True)
        self.assertTrue(all("BASIS_UNVERIFIED" in out[d]["codes"] for d in s))

    def test_warmup_and_not_tradeable_codes_are_known(self):
        for r in SR.EVENT_RULES.values():
            if r["not_tradeable"]:
                self.assertIn(r["not_tradeable"], SR.NOT_TRADEABLE_CODES)
        self.assertIn("POST_EVENT_WARMUP", SR.NOT_TRADEABLE_CODES)
        for c in SR.EVENT_RULES:
            if SR.EVENT_RULES[c]["exclude_event"]:
                self.assertIn(c, SR.REASON_CODES)


class GapReferenceTests(unittest.TestCase):
    """The gap is measured against the validated official previous close; the last 1-minute close is only
    the fallback when the official close is missing, quarantined or fails its 1-minute cross-check."""

    def setUp(self):
        self.s = summaries(6)
        self.d4, self.d5 = nth(self.s, 4), nth(self.s, 5)
        self.s[self.d4]["c"] = 101.5         # last 1-minute close
        self.s[self.d5]["o"] = 80.0          # open exactly 20.0 % below the official close of 100.0

    def test_band_move_of_exactly_20pct_vs_official_close_is_not_flagged(self):
        out = SR.classify_instrument(INST, self.s, reg(), official=FakeOfficial({self.d4: 100.0}))
        g = out[self.d5]["gap"]
        self.assertEqual(g["reference"], "OFFICIAL_CLOSE_VALIDATED")
        self.assertEqual(g["pct"], -20.0)
        self.assertLess(g["last_1m_gap_pct"], -20.0)          # the old rule would have flagged it
        self.assertEqual(out[self.d5]["codes"], [])

    def test_unvalidated_official_close_falls_back_to_last_1m_close(self):
        out = SR.classify_instrument(INST, self.s, reg(), official=FakeOfficial({self.d4: 100.0}, bad={self.d4}))
        self.assertEqual(out[self.d5]["gap"]["reference"], "LAST_1M_CLOSE")
        self.assertIn("UNEXPLAINED_GAP", out[self.d5]["codes"])

    def test_missing_or_quarantined_official_close_falls_back(self):
        out = SR.classify_instrument(INST, self.s, reg(), official=FakeOfficial({}))
        self.assertEqual(out[self.d5]["gap"]["reference"], "LAST_1M_CLOSE")
        self.assertIn("UNEXPLAINED_GAP", out[self.d5]["codes"])

    def test_beyond_the_band_vs_official_close_is_flagged(self):
        self.s[self.d5]["o"] = 79.0
        out = SR.classify_instrument(INST, self.s, reg(), official=FakeOfficial({self.d4: 100.0}))
        self.assertIn("UNEXPLAINED_GAP", out[self.d5]["codes"])

    def test_special_session_is_never_the_previous_close(self):
        s = summaries(6, special=(4,))
        s[nth(s, 4)]["c"] = s[nth(s, 4)]["o"] = 10.0             # a muhurat-like print far from the level
        out = SR.classify_instrument(INST, s, reg())
        self.assertIn("SPECIAL_SESSION", out[nth(s, 4)]["codes"])
        self.assertIsNone(out[nth(s, 5)]["gap"])                   # compared with session 3, not the special one

    def test_official_closes_never_returns_a_quarantined_daily_bar(self):
        q = [{"symbol": "AAA", "intervals": ["1d"], "from": "2024-01-01", "to": "2024-12-31"}]

        class DS:
            def cache(self, month):
                raise AssertionError("a quarantined daily bar must not even be read")
        oc = SR.OfficialCloses(DS(), KEY_A, "AAA", reg(quarantine=q))
        self.assertIsNone(oc.raw("2024-03-01"))
        self.assertEqual(oc.validated("2024-03-01")[0], None)


def with_special(n=10, at=5, special_close=125.0, regular=100.0, nxt=130.0, problems=None, stored=True):
    """n weekday sessions at `regular`; a Saturday special session after session at-1, then sessions at
    `nxt`. Returns (sessions, special_date, next_date, special_days)."""
    s = summaries(n, jumps={at: nxt})
    before, after = nth(s, at - 1), nth(s, at)
    sat = date.fromisoformat(before) + timedelta(days=(5 - date.fromisoformat(before).weekday()) % 7)
    assert before < sat.isoformat() < after, "the special day must fall between two sessions"
    sd = sat.isoformat()
    if stored:
        s[sd] = {"s": "invalid", "b": 375, "n": 375, "o": special_close, "c": special_close,
                 "p": problems if problems is not None else ["bars on a weekend"]}
    return s, sd, after, {sd: "15:29"}


class SpecialSessionTests(unittest.TestCase):
    """A special session is a reference session (previous actual session for the next session's previous
    close and gap) but never an ordinary strategy session; missing or invalid special data fails closed."""

    def test_reference_kind_of_index_sessions(self):
        self.assertEqual(SR.reference_kind({"s": "complete", "b": 375, "n": 375}), "regular")
        self.assertEqual(SR.reference_kind({"s": "invalid", "b": 375, "n": 375,
                                            "p": ["09:07: off grid or outside session"]}), "regular")
        self.assertEqual(SR.reference_kind({"s": "invalid", "b": 375, "n": 375, "p": ["bars on a weekend"]}),
                         "special")
        self.assertEqual(SR.reference_kind({"s": "invalid", "b": 70, "n": 70,
                                            "p": ["special session (not a regular session)"]}), "special")
        # a Muhurat session on a weekday holiday: every bar outside 09:15-15:29
        self.assertEqual(SR.reference_kind({"s": "invalid", "b": 60, "n": 0,
                                            "p": ["19:14: off grid or outside session"]}), "special")
        self.assertIsNone(SR.reference_kind({"s": "empty", "b": 0}))

    def test_next_regular_session_uses_the_validated_special_close(self):
        s, sd, nxt, sp = with_special()
        off = FakeOfficial({sd: 125.0})
        out = SR.classify_instrument(INST, s, reg(), official=off, special_days=sp)
        self.assertEqual(off.special_calls, [(sd, "15:29")])
        self.assertEqual(out[sd]["reference"]["status"], "validated")
        self.assertEqual(out[nxt]["codes"], [])                           # +4 % vs 125, not +30 % vs 100
        self.assertIsNone(out[nxt]["gap"])
        # a large gap is measured against the special session, the previous ACTUAL session
        s, sd, nxt, sp = with_special(nxt=160.0)
        out = SR.classify_instrument(INST, s, reg(), official=FakeOfficial({sd: 125.0}), special_days=sp)
        self.assertEqual(out[nxt]["gap"]["previous_session"], sd)
        self.assertEqual(out[nxt]["gap"]["reference"], "SPECIAL_CLOSE_VALIDATED")
        self.assertEqual(out[nxt]["gap"]["pct"], 28.0)
        self.assertIn("UNEXPLAINED_GAP", out[nxt]["codes"])

    def test_index_uses_its_own_special_session_close(self):
        # an index has no official daily close: its special session's last 1-minute close is the reference
        s, sd, nxt, sp = with_special()
        out = SR.classify_instrument({"symbol": "NIFTY"}, s, reg(), official=None, special_days=sp)
        self.assertIsNone(out[sd]["reference"])
        self.assertEqual(out[nxt]["codes"], [])
        s, sd, nxt, sp = with_special(nxt=160.0)
        out = SR.classify_instrument({"symbol": "NIFTY"}, s, reg(), official=None, special_days=sp)
        self.assertEqual(out[nxt]["gap"]["previous_session"], sd)        # +28 % vs the special session

    def test_special_session_never_becomes_a_strategy_session(self):
        for problems in (["bars on a weekend"], [], ["special session (not a regular session)"]):
            s, sd, nxt, sp = with_special(problems=problems)
            s[sd]["s"] = "complete" if not problems else "invalid"
            out = SR.classify_instrument(INST, s, reg(), official=FakeOfficial({sd: 125.0}), special_days=sp)
            self.assertTrue(out[sd]["codes"], problems)                    # always excluded
            self.assertTrue(set(out[sd]["codes"]) & {"SPECIAL_SESSION", "NON_TRADING_DAY"})
            self.assertEqual(out[sd]["not_tradeable"], [])
        # and it is not counted towards a post-event warm-up
        s, sd, nxt, sp = with_special(n=40, at=15)                         # inside the warm-up
        out = SR.classify_instrument(INST, s, reg([(nth(s, 5), "DEMERGER_EX_DATE")]),
                                     official=FakeOfficial({sd: 125.0}), special_days=sp)
        warm = [d for d in sorted(s) if out[d]["not_tradeable"] == ["POST_EVENT_WARMUP"]]
        self.assertEqual(len(warm), 20)
        self.assertNotIn(sd, warm)

    def test_missing_or_invalid_special_data_fails_closed(self):
        cases = {
            "not stored": dict(stored=False),
            "invalid OHLC": dict(problems=["bars on a weekend", "10:01: invalid OHLC/volume"]),
        }
        for name, kw in cases.items():
            s, sd, nxt, sp = with_special(**kw)
            out = SR.classify_instrument(INST, s, reg(), official=FakeOfficial({sd: 125.0}), special_days=sp)
            self.assertIn("PREVIOUS_SESSION_UNVERIFIED", out[nxt]["codes"], name)
            self.assertEqual(out[nxt]["gap"]["previous_session"], sd, name)
            after = sorted(s)[sorted(s).index(nxt) + 1]
            self.assertEqual(state(out, after), "eligible", name)           # only the next session
        # official close missing, quarantined or outside the session's last 30 minutes
        s, sd, nxt, sp = with_special()
        for off in (FakeOfficial({}), FakeOfficial({sd: 125.0}, bad={sd})):
            out = SR.classify_instrument(INST, s, reg(), official=off, special_days=sp)
            self.assertEqual(out[sd]["reference"]["status"], "unverified")
            self.assertIn("PREVIOUS_SESSION_UNVERIFIED", out[nxt]["codes"])

    def test_official_closes_special_validation(self):
        rows = [[f"{h:02d}:{m:02d}", 10.0, 10.2, 9.8, 10.0, 5, 0] for h in (14, 15) for m in range(60)
                if f"{h:02d}:{m:02d}" <= "15:29"]

        class DS:
            def __init__(self, rows, close):
                self.rows, self.close = rows, close

            def cache(self, month):
                me = self

                class Cache:
                    def load(self, key, iv):
                        if iv is None:
                            return {"sessions": {"2024-01-20": {"bars": [[10, 11, 9, me.close, 1, 0]]}}}
                        return {"sessions": {"2024-01-20": {"bars": me.rows}}}

                    def forget(self, key):
                        pass
                return Cache()
        ok = SR.OfficialCloses(DS(rows, 10.1), KEY_A, "AAA", reg()).special("2024-01-20", "15:29")
        self.assertEqual((ok["status"], ok["close"], ok["window_from"]), ("validated", 10.1, "15:00"))
        short = SR.OfficialCloses(DS(rows, 10.1), KEY_A, "AAA", reg()).special("2024-01-20", "14:29")
        self.assertEqual(short["window_from"], "14:00")                    # the session's own last 30 minutes
        out = SR.OfficialCloses(DS(rows, 12.0), KEY_A, "AAA", reg()).special("2024-01-20", "15:29")
        self.assertEqual(out["status"], "unverified")
        bad = [list(r) for r in rows]
        bad[3][3] = 11.0                                                   # low above open
        self.assertEqual(SR.OfficialCloses(DS(bad, 10.1), KEY_A, "AAA", reg()).special("2024-01-20", "15:29")["status"],
                         "unverified")
        dup = rows + [rows[-1]]
        self.assertEqual(SR.OfficialCloses(DS(dup, 10.1), KEY_A, "AAA", reg()).special("2024-01-20", "15:29")["status"],
                         "unverified")
        self.assertEqual(SR.OfficialCloses(DS([], 10.1), KEY_A, "AAA", reg()).special("2024-01-20", "15:29")["status"],
                         "unverified")
        # decision 2026-12-09: a quarantined daily close is never used; the special session's validated final
        # 1-minute close is the reference instead (a disagreeing, unquarantined daily close stays unverified above)
        q = [{"symbol": "AAA", "intervals": ["1d"], "from": "2024-01-01", "to": "2024-12-31", "reason": "test"}]
        fb = SR.OfficialCloses(DS(rows, 12.0), KEY_A, "AAA", reg(quarantine=q)).special("2024-01-20", "15:29")
        self.assertEqual((fb["status"], fb["close"], fb["source"]), ("validated", rows[-1][4], "LAST_1M_CLOSE"))
        self.assertNotEqual(fb["close"], 12.0)
        self.assertEqual(SR.OfficialCloses(DS(bad, 12.0), KEY_A, "AAA", reg(quarantine=q))
                         .special("2024-01-20", "15:29")["status"], "unverified")      # invalid minute data: no fallback

    def test_opening_release_reads_minute_evidence(self):
        def oc(rows):
            class DS:
                def cache(self, month):
                    class Cache:
                        def load(self, key, iv):
                            return {"sessions": {"2025-04-07": {"bars": rows}}}

                        def forget(self, key):
                            pass
                    return Cache()
            return SR.OfficialCloses(DS(), KEY_A, "AAA", reg())
        locked = [[f"09:{m:02d}", 80.0, 80.0, 80.0, 80.0, 10, 0] for m in range(15, 30)]
        self.assertFalse(oc(locked).opening_release("2025-04-07", 100.0)["released"])
        late = [list(r) for r in locked]
        late[6][2] = 85.0                                                  # 09:21: after the earliest entry
        self.assertFalse(oc(late).opening_release("2025-04-07", 100.0)["released"])
        early = [list(r) for r in locked]
        early[2][2] = 85.0                                                 # 09:17: before it
        self.assertTrue(oc(early).opening_release("2025-04-07", 100.0)["released"])
        up = [[f"09:{m:02d}", 120.0, 120.0, 120.0 if m != 16 else 118.0, 120.0, 10, 0] for m in range(15, 30)]
        self.assertTrue(oc(up).opening_release("2025-04-07", 100.0)["released"])


class EntryTimingTests(unittest.TestCase):
    def test_earliest_entry_constant_matches_the_specs(self):
        starts = [min(v["start"] for v in json.loads(f.read_text(encoding="utf-8"))["windows"].values())
                  for f in sorted(FOLDER.glob("common.v*.json"))]
        self.assertEqual(SR.EARLIEST_ENTRY, min(starts))

    def test_opening_print_can_never_be_an_entry_fill(self):
        # entries fill at the 1-minute open at a decision time T = close of a completed 5-minute bar inside a
        # window; the earliest window start in every common spec is after the 09:15 opening print
        for f in sorted(FOLDER.glob("common.v*.json")):
            w = json.loads(f.read_text(encoding="utf-8"))["windows"]
            self.assertGreaterEqual(min(v["start"] for v in w.values()), "09:20", f.name)


# ------------------------------------------------------------------ dataset: gate, source, builder, memory


class _DatasetCase(unittest.TestCase):
    anomalies = ANOMALIES
    price = None

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.ds = make_ds(self.tmp, anomalies=self.anomalies)
        prov = FakeProvider()
        if self.price:
            prov.price[KEY_A] = self.price
        acquire(self.ds, prov)

    def gate(self, anomalies=None):
        an = anomalies or self.anomalies
        review = {"dataset_version": self.ds.version, "reviewed_by": "test", "reviewed_at": "2022-03-02",
                  "decisions": {}}
        rep = R.evaluate(self.ds, an, review, NOW)
        ck = {c["check"]: c for c in rep["checks"]}
        if ck["corporate_action_review"]["status"] == "failed":       # test review of every listed exception
            review["decisions"] = {i: "exclude" for i in ck["corporate_action_review"].get("unreviewed", [])}
            rep = R.evaluate(self.ds, an, review, NOW)
        self.assertTrue(rep["passed"], [c for c in rep["checks"] if not c["passed"]])
        return json.loads(json.dumps(rep))                           # as read from disk


EVENT_DAY = "2022-02-01"
DEMERGER = copy.deepcopy(ANOMALIES)
DEMERGER["classified_events"] = [{"symbol": "AAA", "date": EVENT_DAY, "class": "DEMERGER_EX_DATE",
                                  "decided_by": "user", "decided_at": "test"}]


class EventSourceTests(_DatasetCase):
    anomalies = DEMERGER
    price = staticmethod(lambda d: 100.0 if d.isoformat() < EVENT_DAY else 40.0)

    def test_event_excluded_warmup_served_as_history_but_not_traded(self):
        rep = self.gate()
        exc = {(e["key"], e["date"]): e["codes"] for e in rep["excluded_sessions"]}
        self.assertEqual(exc[(KEY_A, EVENT_DAY)], ["DEMERGER_EX_DATE"])
        allnt = [e for e in rep["not_tradeable_sessions"] if e["key"] == KEY_A]
        nt = [e for e in allnt if "POST_EVENT_WARMUP" in e["codes"]]
        self.assertTrue(nt and all(e["date"] > EVENT_DAY for e in nt))
        # gate v5: the first session after the excluded event day has no previous close either
        self.assertEqual(nt[0]["codes"], ["POST_EVENT_WARMUP", "PREVIOUS_CLOSE_UNVERIFIED"])
        self.assertTrue(all(e["codes"] == ["POST_EVENT_WARMUP"] for e in nt[1:]))
        # the only other not-tradeable sessions: each instrument's first session (no previous session at all)
        first = rep["date_coverage"]["reference_sessions"][0]
        self.assertEqual([(e["key"], e["date"], e["codes"]) for e in rep["not_tradeable_sessions"]
                          if "POST_EVENT_WARMUP" not in e["codes"]],
                         [(k, first, ["PREVIOUS_CLOSE_UNVERIFIED"]) for k in (KEY_A, KEY_B)])
        self.assertEqual(rep["session_counts"]["not_tradeable"], len(nt) + 2)
        src = D.HistoricalSource(self.ds, rep, self.anomalies)
        day = date.fromisoformat(nt[0]["date"])
        self.assertFalse(src.is_tradeable(KEY_A, day))
        self.assertTrue(src.bars_1m(day, [KEY_A])[KEY_A])                       # history view: served
        self.assertEqual(src.trading_bars(day, [KEY_A])[KEY_A], [])             # trading view: withheld
        self.assertIn((KEY_A, nt[0]["date"]), src.not_traded)
        self.assertTrue(src.trading_bars(day, [KEY_B])[KEY_B])                  # other instrument unaffected
        pre = date.fromisoformat("2022-01-31")
        self.assertTrue(src.is_tradeable(KEY_A, pre))                           # pre-event history kept
        self.assertEqual(src.bars_1m(date.fromisoformat(EVENT_DAY), [KEY_A])[KEY_A], [])
        # the input builder trades nothing it may not: today's bars come from the trading view
        common = BE.Backtest(BE.BacktestConfig(run_id="ev", mode="historical", circuit="strict",
                                               start=nt[0]["date"], end=nt[0]["date"]),
                             src, folder=FOLDER).common
        inp = D.InputBuilder(src, common, 10).build(day, [KEY_A, KEY_B])
        self.assertEqual(inp.bars_1m[KEY_A], [])
        self.assertTrue(inp.bars_1m[KEY_B])

    def test_not_tradeable_list_tampering_refuses_the_source(self):
        rep = self.gate()
        for alter in (lambda r: r["not_tradeable_sessions"].pop(),
                      lambda r: r["not_tradeable_sessions"][0]["codes"].clear()):
            bad = copy.deepcopy(rep)
            alter(bad)
            with self.assertRaises(D.DataError):
                D.HistoricalSource(self.ds, bad, self.anomalies)

    def test_not_tradeable_bars_reaching_the_replay_are_refused(self):
        rep = self.gate()
        src = D.HistoricalSource(self.ds, rep, self.anomalies)
        nt = next(e["date"] for e in rep["not_tradeable_sessions"] if e["key"] == KEY_A)
        src.trading_bars = src.bars_1m                                          # a leaking trading view
        c = BE.BacktestConfig(run_id="nt", mode="historical", circuit="strict", start=nt, end=nt)
        with self.assertRaises(BE.BacktestError) as cm:
            BE.Backtest(c, src, folder=FOLDER).run()
        self.assertIn("not-tradeable", str(cm.exception))

    def test_lookback_longer_than_the_warmup_is_refused(self):
        short = copy.deepcopy(self.anomalies)
        short["post_event_warmup"] = {"sessions": 5}
        rep = self.gate(short)
        src = D.HistoricalSource(self.ds, rep, short)
        c = BE.BacktestConfig(run_id="lb", mode="historical", circuit="strict", start="2022-02-25", end="2022-02-25")
        with self.assertRaises(BE.BacktestError) as cm:
            BE.Backtest(c, src, folder=FOLDER)
        self.assertIn("warm-up", str(cm.exception))

    def test_gate_version_is_required(self):
        rep = self.gate()
        rep["gate_version"] = R.GATE_VERSION - 1
        with self.assertRaises(D.DataError):
            D.HistoricalSource(self.ds, rep, self.anomalies)


MISMATCH_DAYS = [date(2022, 1, d) for d in (10, 11, 12)]          # daily close disagrees, NOT in the register
QUAR_DAYS = [date(2022, 2, d) for d in (7, 8, 9)]                  # daily close disagrees, quarantined (decision)
DUP_DAY = date(2022, 1, 20)                                        # excluded session (no 1-minute bars)
PC_AN = copy.deepcopy(ANOMALIES)
PC_AN["gap_rule"]["official_close_cross_check"] = {"from": "15:00", "tolerance_pct": 0.1}
PC_AN["quarantine"] = [{"symbol": "AAA", "intervals": ["1d"], "from": "2022-02-07", "to": "2022-02-09",
                        "reason": "test: verified daily/1-minute mismatch period"}]


class PreviousCloseConsistencyTests(_DatasetCase):
    """Decision 2026-12-09: the readiness gate, the historical source and the strategy engine use ONE
    previous-close reference (session_rules.previous_close_reference): a session is tradeable in the gate exactly
    when the input builder gives the strategy a usable previous close."""
    anomalies = PC_AN

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.ds = make_ds(self.tmp, anomalies=self.anomalies)
        prov = FakeProvider()
        for d in MISMATCH_DAYS + QUAR_DAYS:
            prov.daily_offset[(KEY_A, d)] = 5.0
        prov.skip[(KEY_A, DUP_DAY)] = {f"{9 + (15 + i) // 60:02d}:{(15 + i) % 60:02d}" for i in range(375)}
        acquire(self.ds, prov)
        self.common = json.loads((FOLDER / "common.v3.json").read_text(encoding="utf-8"))

    def _next(self, sessions, d):
        return sessions[sessions.index(d) + 1]

    def test_shared_rule_equals_the_strategy_rule_whenever_a_daily_close_exists(self):
        pc = self.common["previous_close"]
        day = date(2022, 1, 10)
        bars = [Candle(datetime(2022, 1, 10, 15, m, tzinfo=IST), 100.0, 100.5 + m / 100, 99.5, 100.0 + m / 100, 10,
                       0.0, 1, True) for m in range(30)]
        tail = [(b.start.strftime("%H:%M"), b.high, b.low, b.close) for b in bars]
        for dc in (100.0, 99.4, 99.45, 100.85, 101.0, 105.0, 90.0):
            for tb, tt in ((bars, tail), ([], [])):
                a = C.previous_close(dc, tb, day, self.common)
                b = SR.previous_close_reference(dc, tt, pc["tolerance_pct"], pc["cross_check_from"])
                self.assertEqual((a["status"], a["value"], a.get("range")), (b["status"], b["value"], b.get("range")),
                                 (dc, len(tb)))
        # only where the strategy had no daily close does the shared rule differ: the final 1-minute close
        self.assertEqual(C.previous_close(None, bars, day, self.common)["status"], "missing")
        fb = SR.previous_close_reference(None, tail, pc["tolerance_pct"], pc["cross_check_from"])
        self.assertEqual((fb["status"], fb["source"], fb["value"]), ("ok", "LAST_1M_CLOSE", bars[-1].close))

    def test_gate_tradeability_equals_builder_reference_for_every_session(self):
        rep = self.gate()
        src = D.HistoricalSource(self.ds, rep, self.anomalies)
        ib = D.InputBuilder(src, self.common, 10)
        nt = {(e["key"], e["date"]): e["codes"] for e in rep["not_tradeable_sessions"]}
        ex = {(e["key"], e["date"]) for e in rep["excluded_sessions"]}
        checked = 0
        for day in src.sessions():
            inp = ib.build(day, [KEY_A, KEY_B])
            for k in (KEY_A, KEY_B):
                if (k, day.isoformat()) in ex:
                    continue
                usable = SR.usable_reference(inp.prev[k])
                flagged = "PREVIOUS_CLOSE_UNVERIFIED" in nt.get((k, day.isoformat()), [])
                self.assertEqual(usable, not flagged, (k, day, inp.prev[k]))
                checked += 1
        self.assertGreater(checked, 70)

    def test_unregistered_disagreement_is_not_tradeable_and_rejected(self):
        rep = self.gate()
        src = D.HistoricalSource(self.ds, rep, self.anomalies)
        ib, ss = D.InputBuilder(src, self.common, 10), src.sessions()
        for d in MISMATCH_DAYS:
            nxt = self._next(ss, d)
            self.assertFalse(src.is_tradeable(KEY_A, nxt))
            self.assertEqual(src.trading_bars(nxt, [KEY_A])[KEY_A], [])          # never silently tradeable
            self.assertTrue(src.bars_1m(nxt, [KEY_A])[KEY_A])                    # data kept as history
            p = ib.build(nxt, [KEY_A, KEY_B]).prev[KEY_A]
            self.assertEqual((p["status"], p["value"], p["rejected_value"]), ("quarantined", None, 105.0))
            # the strategy rejects the observation (eligibility failure), whatever else is true
            el = C.Eligibility(avg_daily_traded_value=1e12, restrictions={}, circuit=None)
            res = C.eligibility("long", 100.0, p, el, self.common, "historical", circuit_scenario="exploratory")
            self.assertFalse(res["eligible"])
            self.assertTrue(any("QUARANTINED" in f for f in res["failures"]))
        self.assertTrue(src.is_tradeable(KEY_B, self._next(ss, MISMATCH_DAYS[0])))

    def test_quarantined_daily_close_uses_the_final_1m_close_and_stays_tradeable(self):
        rep = self.gate()
        src = D.HistoricalSource(self.ds, rep, self.anomalies)
        ib, ss = D.InputBuilder(src, self.common, 10), src.sessions()
        for d in QUAR_DAYS:
            nxt = self._next(ss, d)
            self.assertIsNone(src.daily_close(d, KEY_A))                          # never used
            self.assertTrue(src.is_tradeable(KEY_A, nxt))
            p = ib.build(nxt, [KEY_A, KEY_B]).prev[KEY_A]
            final = src.bars_1m(d, [KEY_A])[KEY_A][-1]
            self.assertEqual((p["status"], p["source"], p["value"], p["day"]), ("ok", "LAST_1M_CLOSE", final.close, d))
            self.assertNotEqual(p["value"], 105.0)
        self.assertEqual(rep["previous_close_references"].get("LAST_1M_CLOSE"), len(QUAR_DAYS))

    def test_excluded_or_missing_previous_session_fails_closed(self):
        rep = self.gate()
        src = D.HistoricalSource(self.ds, rep, self.anomalies)
        ib, ss = D.InputBuilder(src, self.common, 10), src.sessions()
        nxt = self._next(ss, DUP_DAY)
        self.assertIn((KEY_A, DUP_DAY.isoformat()), {(e["key"], e["date"]) for e in rep["excluded_sessions"]})
        self.assertFalse(src.is_tradeable(KEY_A, nxt))
        self.assertEqual(ib.build(nxt, [KEY_A]).prev[KEY_A]["status"], "missing")
        first = ss[0]                                                            # no previous session at all
        for k in (KEY_A, KEY_B):
            self.assertFalse(src.is_tradeable(k, first))
            self.assertEqual(ib.build(first, [k]).prev[k]["status"], "missing")

    def test_register_and_strategy_cross_check_must_match(self):
        rep = self.gate()
        src = D.HistoricalSource(self.ds, rep, self.anomalies)
        other = copy.deepcopy(self.common)
        other["previous_close"]["tolerance_pct"] = 0.2
        with self.assertRaises(D.DataError):
            D.InputBuilder(src, other, 10)
        # and the project's register equals common@3
        an = json.loads((Path(__file__).resolve().parents[1] / "config" / "data_anomalies.json").read_text(encoding="utf-8"))
        cc = an["gap_rule"]["official_close_cross_check"]
        self.assertEqual((cc["from"], cc["tolerance_pct"]),
                         (self.common["previous_close"]["cross_check_from"], self.common["previous_close"]["tolerance_pct"]))


QUAR_1D = copy.deepcopy(ANOMALIES)
QUAR_1D["quarantine"] = [{"symbol": "AAA", "intervals": ["1d"], "from": "2022-01-01", "to": "2022-02-28",
                         "reason": "test: daily bars disagree with 1-minute bars"}]


class DailyCloseQuarantineTests(_DatasetCase):
    anomalies = QUAR_1D

    def test_quarantined_daily_close_is_never_used_and_the_observation_is_rejected(self):
        rep = self.gate()
        src = D.HistoricalSource(self.ds, rep, self.anomalies)
        day = src.sessions()[25]
        self.assertIsNone(src.daily_close(day, KEY_A))                # quarantined: never returned
        self.assertEqual(src.daily_close(day, KEY_B), 100.0)          # unaffected instrument
        common = json.loads((FOLDER / "common.v3.json").read_text(encoding="utf-8"))
        # the quarantined daily close is never the "unchecked" value either
        self.assertEqual(C.previous_close(src.daily_close(day, KEY_A), None, day, common)["status"], "missing")
        # decision 2026-12-09: the previous session's validated final 1-minute close is the previous close
        nxt = src.sessions()[26]
        inp = D.InputBuilder(src, common, 10).build(nxt, [KEY_A, KEY_B])
        final = [b for b in src.bars_1m(day, [KEY_A])[KEY_A] if b.start.strftime("%H:%M") >= "15:00"][-1]
        self.assertEqual((inp.prev[KEY_A]["status"], inp.prev[KEY_A]["source"], inp.prev[KEY_A]["value"]),
                         ("ok", "LAST_1M_CLOSE", final.close))
        self.assertEqual(inp.prev[KEY_B]["source"], "OFFICIAL_CLOSE_VALIDATED")
        self.assertTrue(src.is_tradeable(KEY_A, nxt))                 # the gate agrees: a usable reference
        # without any valid 1-minute bar either, there is no previous close (rejected)
        self.assertEqual(SR.previous_close_reference(None, [], 0.1, "15:00")["status"], "missing")


def _ref_build(src, common, h, day, keys):
    """The unbounded pre-streaming InputBuilder algorithm (reference for equivalence)."""
    sessions = src.sessions()
    i = sessions.index(day)
    n = common["eligibility"]["avg_traded_value_sessions"]
    prior = sessions[max(0, i - max(h, n)):i]
    hist, prev_day = prior[-h:], (prior[-1] if prior else None)

    def valid(k, d):
        seen, out = set(), []
        for b in sorted(src.bars_1m(d, [k])[k], key=lambda x: x.start):
            if b.start in seen or not b.is_sane() or not b.complete or b.interval_minutes != 1 or b.start.date() != d:
                continue
            seen.add(b.start)
            out.append(b)
        return out
    h5, prev, adtv = {}, {}, {}
    for k in keys:
        h5[k] = []
        for d in hist:
            bars, rec = derive(valid(k, d), 5)
            h5[k] += [Candle(b.start, b.open, b.high, b.low, b.close, b.volume, b.oi, 5, False)
                      if b.start.strftime("%H:%M") in rec["partial_buckets"] else b for b in bars]
        dc = src.daily_close(prev_day, k) if prev_day else None
        tail = [(b.start.strftime("%H:%M"), b.high, b.low, b.close) for b in valid(k, prev_day)
                if b.start.strftime("%H:%M") >= common["previous_close"]["cross_check_from"]] if prev_day else []
        prev[k] = {"day": prev_day} | SR.previous_close_reference(dc, tail, common["previous_close"]["tolerance_pct"],
                                                                  common["previous_close"]["cross_check_from"])
        tv = [sum(b.close * b.volume for b in v) for d in prior[-n:] if (v := valid(k, d))]
        adtv[k] = sum(tv) / len(tv) if len(tv) == n else None
    return h5, prev, adtv


SPECIAL_DAY = date(2022, 2, 12)          # a Saturday special live session


class SpecialSessionSourceTests(unittest.TestCase):
    """End to end on a temporary dataset: the index and AAA trade a Saturday special session, BBB has no
    data for it. AAA: 100 before, 125 in the special session, 130 after (+30 % vs Friday, +4 % vs Saturday)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.ds = make_ds(cls.tmp)
        prov = FakeProvider()
        ref = cls.ds.manifest()["reference_instrument"]
        prov.extra = {(ref, SPECIAL_DAY), (KEY_A, SPECIAL_DAY)}
        prov.price[KEY_A] = lambda d: 100.0 if d < SPECIAL_DAY else (125.0 if d == SPECIAL_DAY else 130.0)
        acquire(cls.ds, prov)
        review = {"dataset_version": cls.ds.version, "reviewed_by": "test", "reviewed_at": "2022-03-02",
                  "decisions": {}}
        rep = R.evaluate(cls.ds, ANOMALIES, review, NOW)
        ck = {c["check"]: c for c in rep["checks"]}
        if ck["corporate_action_review"]["status"] == "failed":
            review["decisions"] = {i: "exclude" for i in ck["corporate_action_review"].get("unreviewed", [])}
            rep = R.evaluate(cls.ds, ANOMALIES, review, NOW)
        cls.rep = json.loads(json.dumps(rep))
        cls.common = json.loads((FOLDER / "common.v3.json").read_text(encoding="utf-8"))

    def test_gate_treats_the_special_session_as_reference_not_strategy_session(self):
        rep = self.rep
        self.assertTrue(rep["passed"], [c for c in rep["checks"] if not c["passed"]])
        self.assertEqual(rep["gate_version"], R.GATE_VERSION)
        self.assertNotIn(SPECIAL_DAY.isoformat(), rep["date_coverage"]["reference_sessions"])
        self.assertEqual(rep["date_coverage"]["special_sessions"], [SPECIAL_DAY.isoformat()])
        exc = {(e["key"], e["date"]): e["codes"] for e in rep["excluded_sessions"]}
        self.assertIn("NON_TRADING_DAY", exc[(KEY_A, SPECIAL_DAY.isoformat())])  # never a strategy session
        nxt = "2022-02-14"
        self.assertNotIn((KEY_A, nxt), exc)                                     # gap +4 % vs the special close
        self.assertEqual(exc[(KEY_B, nxt)], ["PREVIOUS_SESSION_UNVERIFIED"])   # BBB: no special data
        refs = {(e["key"], e["date"]): e for e in rep["special_reference_closes"]}
        self.assertEqual(refs[(KEY_A, SPECIAL_DAY.isoformat())]["status"], "validated")
        self.assertEqual(refs[(KEY_A, SPECIAL_DAY.isoformat())]["close"], 125.0)

    def test_source_uses_the_special_close_and_never_serves_the_special_session(self):
        src = D.HistoricalSource(self.ds, self.rep, ANOMALIES)
        self.assertNotIn(SPECIAL_DAY, src.sessions())
        self.assertTrue(src.is_special(SPECIAL_DAY))
        nxt = date(2022, 2, 14)
        self.assertEqual(src.previous_actual_session(nxt), SPECIAL_DAY)
        self.assertEqual(src.previous_actual_session(SPECIAL_DAY), date(2022, 2, 11))
        self.assertEqual(src.bars_1m(SPECIAL_DAY, [KEY_A])[KEY_A], [])          # excluded: withheld
        ib = D.InputBuilder(src, self.common, 10)
        inp = ib.build(nxt, [KEY_A, KEY_B])
        self.assertEqual((inp.prev[KEY_A]["status"], inp.prev[KEY_A]["value"], inp.prev[KEY_A]["day"]),
                         ("ok", 125.0, SPECIAL_DAY))
        self.assertEqual(inp.prev[KEY_B]["status"], "missing")                 # fail closed
        self.assertEqual(inp.bars_1m[KEY_B], [])                                # and not traded
        # no special-session bars in history windows
        self.assertTrue(all(b.start.date() != SPECIAL_DAY for b in inp.history_5m[KEY_A]))
        # the session after a regular session is unchanged
        later = ib.build(date(2022, 2, 15), [KEY_A])
        self.assertEqual((later.prev[KEY_A]["day"], later.prev[KEY_A]["value"]), (nxt, 130.0))
        # a replay cannot start on the special session
        c = BE.BacktestConfig(run_id="sp", mode="historical", circuit="strict", start=SPECIAL_DAY.isoformat(),
                              end=SPECIAL_DAY.isoformat())
        with self.assertRaises(BE.BacktestError):
            BE.Backtest(c, src, folder=FOLDER)

    def test_special_reference_list_tampering_refuses_the_source(self):
        for alter in (lambda r: r["special_reference_closes"].pop(),
                      lambda r: r["special_reference_closes"][0].update(close=999.0)):
            bad = copy.deepcopy(self.rep)
            alter(bad)
            with self.assertRaises(D.DataError):
                D.HistoricalSource(self.ds, bad, ANOMALIES)


class StreamingSourceTests(_DatasetCase):
    def setUp(self):
        super().setUp()
        self.rep = self.gate()
        self.common = json.loads((FOLDER / "common.v3.json").read_text(encoding="utf-8"))

    def test_shard_store_decodes_identical_bars(self):
        src = D.HistoricalSource(self.ds, self.rep, self.anomalies)
        for day in src.sessions()[::7]:
            for k in (KEY_A, KEY_B):
                self.assertEqual(src.store.session(k, day)[1], self.ds.cache(day.strftime("%Y-%m")).bars(k, 1, day)[0])

    def test_shard_store_respects_explicit_limits_and_releases(self):
        src = D.HistoricalSource(self.ds, self.rep, self.anomalies)
        src.store.max_entries = 1
        for day in src.sessions():
            src.bars_1m(day, [KEY_A, KEY_B])
            self.assertLessEqual(src.store.entries(), 1)
        self.assertGreater(src.store.stats["evictions"], 0)
        src = D.HistoricalSource(self.ds, self.rep, self.anomalies, cache_bytes=1)   # byte limit: keeps only the newest
        for day in src.sessions():
            src.bars_1m(day, [KEY_A, KEY_B])
            self.assertEqual(src.store.entries(), 1)
        src = D.HistoricalSource(self.ds, self.rep, self.anomalies)
        for day in src.sessions():
            src.bars_1m(day, [KEY_A, KEY_B])
        self.assertEqual(src.store.entries(), 4)                       # 2 instruments x 2 months
        src.release_before(date(2022, 2, 1))
        self.assertEqual(src.store.entries(), 2)
        self.assertEqual(src.store.bytes, sum(sz for _, sz in src.store._lru.values()))

    def test_changed_shard_file_is_refused(self):
        src = D.HistoricalSource(self.ds, self.rep, self.anomalies)
        f = self.ds.root / src.store.files[(KEY_A, "2022-02")][0]
        f.write_bytes(f.read_bytes() + b" ")
        with self.assertRaises(D.DataError):
            src.bars_1m(date(2022, 2, 15), [KEY_A])

    def test_builder_equals_unbounded_reference_and_stays_bounded(self):
        src = D.HistoricalSource(self.ds, self.rep, self.anomalies)
        ib, keys = D.InputBuilder(src, self.common, 10), [KEY_A, KEY_B]
        for day in src.sessions():
            inp = ib.build(day, keys)
            h5, prev, adtv = _ref_build(src, self.common, 10, day, keys)
            self.assertEqual(inp.history_5m, h5, day)
            self.assertEqual(inp.prev, prev, day)
            self.assertEqual({k: e.avg_daily_traded_value for k, e in inp.eligibility.items()}, adtv, day)
            self.assertLessEqual(len(ib._feat), len(keys) * ib.window)
        self.assertLessEqual(ib.peak_features, len(keys) * (ib.window + 1))

    def test_restart_from_any_session_is_equivalent(self):
        keys = [KEY_A, KEY_B]
        seq = D.InputBuilder(D.HistoricalSource(self.ds, self.rep, self.anomalies), self.common, 10)
        full = {d: seq.build(d, keys) for d in seq.src.sessions()}
        for d in seq.src.sessions()[::5]:
            fresh = D.InputBuilder(D.HistoricalSource(self.ds, self.rep, self.anomalies), self.common, 10)
            r = fresh.build(d, keys)
            self.assertEqual((r.history_5m, r.prev, r.bars_1m, r.notes),
                             (full[d].history_5m, full[d].prev, full[d].bars_1m, full[d].notes))


class SyntheticStreamingTests(unittest.TestCase):
    def _world(self, n):
        return D.build_world(f"t-stream-{n}", start=date(2026, 1, 5), warmup=n, plan={"SYN|AAA": ["rise"],
                             "SYN|BBB": ["flat"]}, active_vol_factor=3)

    def test_feature_cache_does_not_grow_with_the_number_of_sessions(self):
        common = json.loads((FOLDER / "common.v3.json").read_text(encoding="utf-8"))
        peaks = []
        for n in (30, 90):
            w = self._world(n)
            ib = D.InputBuilder(w, common, 10)
            keys = sorted(w.universe())
            for d in w.sessions():
                ib.build(d, keys)
            peaks.append(ib.peak_features)
            self.assertLessEqual(len(ib._feat), len(keys) * ib.window)
        self.assertEqual(peaks[0], peaks[1])

    def test_synthetic_world_builder_equals_reference(self):
        common = json.loads((FOLDER / "common.v3.json").read_text(encoding="utf-8"))
        w = self._world(25)
        ib, keys = D.InputBuilder(w, common, 10), sorted(w.universe())
        for d in w.sessions():
            inp = ib.build(d, keys)
            h5, prev, adtv = _ref_build(w, common, 10, d, keys)
            self.assertEqual((inp.history_5m, inp.prev), (h5, prev), d)
            self.assertEqual({k: e.avg_daily_traded_value for k, e in inp.eligibility.items()}, adtv)


if __name__ == "__main__":
    unittest.main()
