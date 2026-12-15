"""Phase 6 backtester: the 30 required scenarios, on SYNTHETIC fixtures only.

Strategy-driven worlds (nse_trader.backtest.data.build_world) run the real strategy, indicator and
eligibility modules; scripted worlds (tests.sim_fixtures bars and decisions) pin execution mechanics.
No network, no real dataset: the readiness tests build a temporary dataset with the acquisition test
fakes. Nothing here is market data or evidence about any strategy.
"""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from nse_trader.backtest import data as D
from nse_trader.backtest import engine as BE
from nse_trader.backtest import experiments as X
from nse_trader.backtest import metrics as M
from nse_trader.backtest import readiness as R
from nse_trader.execution import costs as CO
from nse_trader.portfolio.book import BookError
from tests.sim_fixtures import BASE, REFS, drop, flat, mom_signal, rev_signal, setbar, shift, t
from tests.test_acquisition import ANOMALIES, NOW, FakeProvider, make_ds
from tests.test_acquisition import run as acquire

FOLDER = Path(__file__).resolve().parent.parent / "config" / "strategies"
START = date(2026, 1, 5)
EXEC = BASE[REFS["execution"]]["doc"]
LIM = BASE[REFS["portfolio"]]["doc"]["limits"]
K1, K2, K3, K4, K5, K6 = (f"SYN|K{i}" for i in range(1, 7))


# ------------------------------------------------------------------ helpers


def world(fid: str, plan: dict, evidence=None) -> D.SyntheticWorld:
    return D.build_world(fid, start=START, warmup=20, plan=plan, evidence=evidence, active_vol_factor=3)


def first(w: D.SyntheticWorld) -> str:
    return w.sessions()[20].isoformat()


def cfg(run_id: str, w=None, **kw) -> BE.BacktestConfig:
    kw.setdefault("circuit", "exploratory")
    if w is not None:
        kw.setdefault("start", first(w))
    return BE.BacktestConfig(run_id=run_id, mode="synthetic", **kw)


def run(c: BE.BacktestConfig, src, scripted=None, state=None) -> dict:
    return BE.Backtest(c, src, folder=FOLDER, scripted=scripted, state=state).run()


def report(c, src, scripted=None) -> dict:
    return M.report(run(c, src, scripted))


def days(n: int, start: date = date(2026, 3, 2)) -> list[date]:
    return D.weekdays(start, n)


def scripted_world(fid: str, bars: dict[str, list[list]], ds: list[date]) -> D.SyntheticWorld:
    """bars[key] = one 1-minute bar list per session in ds."""
    return D.SyntheticWorld(fid, ds, {k: k.split("|")[1] for k in bars},
                            {k: dict(zip(ds, per)) for k, per in bars.items()}, notes=["scripted test world"])


def scripted_cfg(run_id: str, ds: list[date], **kw) -> BE.BacktestConfig:
    kw.setdefault("circuit", "exploratory")
    kw.setdefault("strategies", ["momentum_continuation"])
    return BE.BacktestConfig(run_id=run_id, mode="synthetic", signals="scripted", start=ds[0].isoformat(), **kw)


def all_sessions(st: dict) -> list[dict]:
    return [s for c in st["chains"] for s in c["sessions"]]


def canon(st: dict) -> str:
    return json.dumps(st, sort_keys=True, default=str)


# shared strategy-driven fixtures (built once; each run is deterministic)
W_MOM = world("t-mom", {"SYN|AAA": ["rise"]})
W_REV = world("t-rev", {"SYN|AAA": ["rev_long"]})
W_MULTI = world("t-multi", {"SYN|AAA": ["rise", "flat"], "SYN|BBB": ["flat", "rise"], "SYN|CCC": ["rev_long", "flat"]})
LS_PLAN = {"SYN|AAA": ["rise"], "SYN|BBB": ["fall"]}
W_LS = world("t-ls", LS_PLAN)


def short_evidence(day: date, key="SYN|BBB", circuit=True) -> list[dict]:
    recs = [{"key": key, "session": day.isoformat(), "control": c, "state": "VERIFIED", "source": "synthetic test"}
            for c in ("series", "suspension", "mis", "surveillance_long", "surveillance_short", "short_selling")]
    if circuit:
        recs.append({"key": key, "session": day.isoformat(), "circuit": {"lower": 1.0, "upper": 10_000.0},
                     "source": "synthetic test"})
    return recs


_CACHE: dict[str, dict] = {}


def cached(name: str, fn):
    if name not in _CACHE:
        _CACHE[name] = fn()
    return _CACHE[name]


def multi_both() -> dict:
    return cached("multi_both", lambda: run(cfg("t-multi-both", W_MULTI), W_MULTI))


# ------------------------------------------------------------------ 1-10 replay


class ReplayTests(unittest.TestCase):
    def test_01_single_stock_replay(self):
        r = report(cfg("t1", W_MOM, strategies=["momentum_continuation"], universe=["SYN|AAA"]), W_MOM)
        self.assertGreater(r["summary"]["trades"], 0)
        self.assertEqual({p["symbol"] for p in r["positions"]}, {"AAA"})
        self.assertEqual(r["metadata"]["universe"], {"keys": ["SYN|AAA"], "size": 1})
        self.assertTrue(all(p["strategy"] == "momentum_continuation" and p["side"] == "long" for p in r["positions"]))

    def test_02_multi_stock_replay(self):
        r = M.report(multi_both())
        self.assertEqual({p["symbol"] for p in r["positions"]}, {"AAA", "BBB", "CCC"})
        by_day = {(p["day"], p["symbol"]) for p in r["positions"]}
        d1, d2 = W_MULTI.sessions()[20].isoformat(), W_MULTI.sessions()[21].isoformat()
        self.assertIn((d1, "AAA"), by_day)               # AAA rises on day 1
        self.assertIn((d2, "BBB"), by_day)               # BBB rises on day 2
        self.assertNotIn((d1, "BBB"), by_day)            # flat day: no signal
        self.assertEqual(set(r["by_symbol"]), {"AAA", "BBB", "CCC"})

    def test_03_multiple_simultaneous_signals(self):
        ds = days(1)
        w = scripted_world("t3", {k: [flat(day=ds[0])] for k in (K1, K2, K3)}, ds)
        T = t("10:30", ds[0])
        sigs = [mom_signal(k, T, rank=i + 1) for i, k in enumerate((K1, K2, K3))]
        st = run(scripted_cfg("t3", ds), w, sigs)
        pos = M.report(st)["positions"]
        self.assertEqual(sorted(p["key"] for p in pos), [K1, K2, K3])
        self.assertEqual({p["decision_time"] for p in pos}, {T.isoformat(timespec="minutes")})
        self.assertEqual(len({p["entry_time"] for p in pos}), 1)          # all filled at the next bar's open
        dec = all_sessions(st)[0]["decisions"]
        self.assertEqual(dec["signals_by_side"]["long"], 3)

    def test_04_concurrent_positions(self):
        ds = days(1)
        w = scripted_world("t4", {K1: [flat(day=ds[0])], K2: [flat(day=ds[0])],
                                  K3: [setbar(flat(day=ds[0]), "10:52", high=102.6)]}, ds)
        sigs = [mom_signal(K1, t("10:30", ds[0])), mom_signal(K2, t("10:35", ds[0])), mom_signal(K3, t("10:40", ds[0]))]
        st = run(scripted_cfg("t4", ds), w, sigs)
        marks = all_sessions(st)[0]["equity_marks"]
        self.assertEqual(max(m[3] for m in marks), 3)                       # three open at once
        self.assertLessEqual(max(m[3] for m in marks), LIM["max_open_positions"])
        pos = {p["key"]: p for p in M.report(st)["positions"]}
        self.assertLess(pos[K1]["entry_time"], pos[K3]["exit_time"])        # overlapping lifetimes
        self.assertLess(pos[K3]["entry_time"], pos[K1]["exit_time"])
        self.assertIn("target", pos[K3]["exit_reasons"])

    def test_05_long_only_replay(self):
        d = W_LS.sessions()[20]
        w_ev = world("t-ls-ev", LS_PLAN, D.EvidenceStore(short_evidence(d), source="synthetic test"))
        both = report(cfg("t5a", w_ev, strategies=["momentum_continuation"]), w_ev)
        self.assertGreater(both["by_side"]["short"]["trades"], 0)          # with dated evidence shorts trade
        lo = report(cfg("t5b", w_ev, strategies=["momentum_continuation"], experiments=["mom_long_only"]), w_ev)
        self.assertEqual(set(lo["by_side"]), {"long"})
        self.assertEqual(lo["signals"]["by_side"]["short"], 0)
        self.assertEqual(lo["metadata"]["strategy_versions"]["momentum_continuation"],
                         "momentum_continuation@2+mom_long_only")

    def test_06_short_rejected_without_dated_eligibility(self):
        d = W_LS.sessions()[20]
        r = report(cfg("t6", W_LS, strategies=["momentum_continuation"]), W_LS)
        self.assertNotIn("short", r["by_side"])
        self.assertGreater(r["signals"]["rules_passed_but_ineligible_by_side"]["short"], 0)
        self.assertGreater(r["by_side"]["long"]["trades"], 0)              # longs run under the labelled assumption
        self.assertTrue(all(p["tradability"] == "ASSUMED" for p in r["positions"]))
        self.assertTrue(any("UNVERIFIED HISTORICAL TRADABILITY ASSUMPTION" in lab for lab in r["labels"]))
        # evidence dated for another session is never applied (neither the day before nor today's file)
        other = D.EvidenceStore(short_evidence(d - timedelta(days=3)) + short_evidence(d + timedelta(days=1)))
        w2 = world("t-ls-other", LS_PLAN, other)
        r2 = report(cfg("t6b", w2, strategies=["momentum_continuation"]), w2)
        self.assertNotIn("short", r2["by_side"])
        restr, circ = other.for_session("SYN|BBB", d)
        self.assertEqual((restr, circ), ({}, None))

    def test_07_momentum_only_replay(self):
        r = report(cfg("t7", W_MULTI, strategies=["momentum_continuation"]), W_MULTI)
        self.assertGreater(r["summary"]["trades"], 0)
        self.assertEqual(set(r["by_strategy"]), {"momentum_continuation"})
        self.assertEqual([c for c in r["by_chain"]], ["momentum_continuation"])

    def test_08_reversal_only_replay(self):
        r = report(cfg("t8", W_REV, strategies=["vwap_reversal"]), W_REV)
        self.assertEqual(r["summary"]["trades"], 1)
        p = r["positions"][0]
        self.assertEqual((p["strategy"], p["symbol"], p["side"]), ("vwap_reversal", "AAA", "long"))
        self.assertIn("target", p["exit_reasons"])                         # frozen-VWAP target

    def test_09_combined_portfolio_replay(self):
        st = multi_both()
        r = M.report(st)
        self.assertEqual(set(r["by_strategy"]), {"momentum_continuation", "vwap_reversal"})
        self.assertEqual([c["id"] for c in st["chains"]], ["momentum_continuation", "vwap_reversal"])
        self.assertEqual(r["metadata"]["capital"]["books"], "separate")
        self.assertEqual(r["summary"]["initial_equity"], 2 * BASE[REFS["portfolio"]]["doc"]["initial_capital"])
        sh = run(cfg("t9-shared", W_MULTI, experiments=["portfolio_shared_capital"]), W_MULTI)
        self.assertEqual([c["id"] for c in sh["chains"]], ["momentum_continuation+vwap_reversal"])
        rs = M.report(sh)
        self.assertEqual(set(rs["by_strategy"]), {"momentum_continuation", "vwap_reversal"})
        self.assertEqual(rs["summary"]["initial_equity"], BASE[REFS["portfolio"]]["doc"]["initial_capital"])

    def test_10_capital_allocation_across_competing_signals(self):
        ds = days(1)
        keys = [K1, K2, K3, K4, K5, K6]
        w = scripted_world("t10", {k: [flat(day=ds[0])] for k in keys}, ds)
        T = t("10:30", ds[0])
        sigs = [mom_signal(k, T, rank=i + 1) for i, k in enumerate(keys)]
        st = run(scripted_cfg("t10", ds), w, sigs)
        r = M.report(st)
        filled = sorted(p["key"] for p in r["positions"])
        self.assertEqual(filled, keys[:LIM["max_long_positions"]])         # best ranks first, up to the limit
        rej = [x for x in r["rejected_list"] if x["key"] in keys[LIM["max_long_positions"]:]]
        self.assertEqual(sorted(x["key"] for x in rej), keys[LIM["max_long_positions"]:])
        cap = all_sessions(st)[0]["start_capital"]
        notional = sum(p["qty"] * p["entry_price"] for p in r["positions"])
        self.assertLessEqual(notional, cap * LIM["max_gross_exposure_pct"] / 100)


# ------------------------------------------------------------------ 11-17 execution mechanics


class ExecutionTests(unittest.TestCase):
    def test_11_daily_loss_halt(self):
        ds = days(2)
        w = scripted_world("t11", {K1: [shift(flat(day=ds[0]), "10:50", 95.0), flat(day=ds[1])],
                                   K2: [flat(day=ds[0]), flat(day=ds[1])]}, ds)
        sigs = [mom_signal(K1, t("10:30", ds[0])), mom_signal(K2, t("11:00", ds[0])),
                mom_signal(K2, t("10:30", ds[1]))]
        st = run(scripted_cfg("t11", ds), w, sigs)
        s1, s2 = all_sessions(st)
        self.assertTrue(any(h["reason"] == "daily_loss_limit" for h in s1["halts"]), s1["halts"])
        self.assertTrue(any(x["key"] == K2 and "daily_loss_limit" in (x["reason"] or "") for x in s1["rejected"]))
        self.assertEqual([tr["key"] for tr in s1["trades"]], [K1])
        self.assertEqual(s2["halts"], [])                                   # day-scoped: next session trades
        self.assertEqual([tr["key"] for tr in s2["trades"]], [K2])
        self.assertLess(s1["realised_net"], -LIM["max_daily_loss_pct"] / 100 * s1["start_capital"])

    def test_12_stop_and_target_execution(self):
        ds = days(1)
        w = scripted_world("t12", {K1: [setbar(flat(day=ds[0]), "10:52", high=102.6)],
                                   K2: [setbar(flat(day=ds[0]), "10:55", low=98.0)]}, ds)
        st = run(scripted_cfg("t12", ds), w, [mom_signal(K1, t("10:30", ds[0])), mom_signal(K2, t("10:30", ds[0]))])
        tr = {x["key"]: x for x in all_sessions(st)[0]["trades"]}
        self.assertEqual((tr[K1]["exit_reason"], tr[K2]["exit_reason"]), ("target", "stop"))
        self.assertGreater(tr[K1]["exit_price"], tr[K1]["entry_price"])
        self.assertLess(tr[K2]["exit_price"], tr[K2]["entry_price"])
        self.assertEqual(tr[K1]["exit_time"][11:16], "10:52")
        self.assertEqual(tr[K2]["exit_time"][11:16], "10:55")
        for x in tr.values():
            self.assertAlmostEqual(x["net_pnl"], x["gross_pnl"] - x["costs"], places=6)

    def test_13_partial_fills(self):
        ds = days(1)
        bars = setbar(flat(day=ds[0]), "10:55", low=98.0)
        bars = [b if b.start < t("10:40", ds[0]) else type(b)(b.start, b.open, b.high, b.low, b.close, 5_000, b.oi,
                                                               b.interval_minutes, b.complete) for b in bars]
        w = scripted_world("t13", {K1: [bars]}, ds)
        st = run(scripted_cfg("t13", ds), w, [mom_signal(K1, t("10:30", ds[0]))])
        trades = all_sessions(st)[0]["trades"]
        self.assertGreater(len(trades), 1)                                  # the stop exit fills in parts
        self.assertTrue(trades[0]["partial"])
        self.assertFalse(trades[-1]["partial"])
        self.assertTrue(all(x["qty"] <= 500 for x in trades))               # 10 % of the 5,000-share bars
        p = M.report(st)["positions"][0]
        self.assertEqual(p["qty"], sum(x["qty"] for x in trades))
        self.assertTrue(p["closed"])
        self.assertEqual(p["exits"], len(trades))

    def test_14_pending_exits(self):
        ds = days(1)
        bars = drop(setbar(flat(day=ds[0]), "10:55", low=98.0), "10:56", "10:57", "10:58", "10:59")
        bars = [b if b.start < t("10:56", ds[0]) else b.__class__(b.start, 98.5, 98.55, 98.45, 98.5, b.volume, b.oi,
                                                                    b.interval_minutes, b.complete) for b in bars]
        # 10:55 trades through the stop, but its volume evidence ends the bar early: make it tiny so the
        # exit cannot complete there, then four bars are missing; the remaining exit stays pending
        bars = [b if b.start != t("10:55", ds[0]) else b.__class__(b.start, b.open, b.high, b.low, b.close, 50_000,
                                                                     b.oi, 1, True) for b in bars]
        vol = [b if not (t("10:50", ds[0]) <= b.start < t("10:55", ds[0])) else
               b.__class__(b.start, b.open, b.high, b.low, b.close, 2_000, b.oi, 1, True) for b in bars]
        w = scripted_world("t14", {K1: [vol]}, ds)
        st = run(scripted_cfg("t14", ds), w, [mom_signal(K1, t("10:30", ds[0]))])
        trades = all_sessions(st)[0]["trades"]
        times = [x["exit_time"][11:16] for x in trades]
        self.assertEqual(times[0], "10:55")
        self.assertIn("11:00", times)                                      # resumed at the next existing bar
        self.assertFalse(any("10:56" <= x <= "10:59" for x in times))     # never inside the missing minutes
        self.assertTrue(all(x["exit_reason"] == "stop" for x in trades))
        self.assertTrue(M.report(st)["positions"][0]["closed"])

    def _unresolved_world(self):
        ds = days(2)
        k1 = [b for b in flat(day=ds[0]) if b.start < t("14:20", ds[0])]   # nothing after 14:19 on day 1
        return ds, scripted_world("t15", {K1: [k1, flat(day=ds[1])], K2: [flat(day=ds[0]), flat(day=ds[1])]}, ds)

    def test_15_unresolved_session_end_positions(self):
        ds, w = self._unresolved_world()
        sigs = [mom_signal(K1, t("14:00", ds[0])), mom_signal(K2, t("10:30", ds[1]))]
        st = run(scripted_cfg("t15", ds), w, sigs)
        s1, s2 = all_sessions(st)
        self.assertEqual(s1["trades"], [])                                 # no square-off fabricated
        self.assertEqual([u["key"] for u in s1["unresolved"]], [K1])
        ch = st["chains"][0]
        led = ch["unresolved_ledger"][0]
        self.assertEqual(led["key"], K1)
        self.assertAlmostEqual(ch["locked_capital"], led["remaining_qty"] * led["entry_price"])
        self.assertAlmostEqual(s2["start_capital"], s1["end_equity_realised"] - ch["locked_capital"])
        self.assertIn("UNRESOLVED", s2["capital_source"])
        self.assertEqual([x["key"] for x in s2["trades"]], [K2])           # K1 is never carried into day 2
        r = M.report(st)
        self.assertTrue(r["labels"][0].startswith("UNRESOLVED EXPOSURE"))
        self.assertEqual(r["unresolved"]["count"], 1)
        self.assertIn("NOT realised", r["unresolved"]["label"])
        # REJECT_UNRESOLVED: continuation is rejected
        st2 = run(scripted_cfg("t15b", ds, session_policy="REJECT_UNRESOLVED"), w, sigs)
        c2 = st2["chains"][0]
        self.assertIn("REJECT_UNRESOLVED", c2["stopped"]["reason"])
        self.assertEqual(c2["not_run"], [ds[1].isoformat()])
        self.assertEqual(len(c2["sessions"]), 1)
        with self.assertRaises(BE.BacktestError):
            run(scripted_cfg("t15c", ds, session_policy="CARRY_OVERNIGHT"), w, sigs)

    def test_16_missing_bars(self):
        ds = days(2)
        gap = drop(flat(day=ds[1]), *[f"10:{m:02d}" for m in range(20, 30)])
        w = scripted_world("t16", {K1: [drop(flat(day=ds[0]), "11:02"), gap]}, ds)
        # history: the prior session's 11:00 bucket is incomplete (one minute missing) and marked so
        ib = D.InputBuilder(w, BASE[REFS["common"]]["doc"], 1)
        h = ib.build(ds[1], [K1]).history_5m[K1]
        b1100 = [b for b in h if b.start == t("11:00", ds[0])][0]
        self.assertFalse(b1100.complete)
        self.assertTrue(all(b.complete for b in h if b.start != t("11:00", ds[0])))
        # trading day: a decision right after the gap is refused as stale; no fill inside the gap
        st = run(scripted_cfg("t16", ds), w, [mom_signal(K1, t("10:30", ds[1]))])
        s2 = all_sessions(st)[1]
        self.assertIn("stale", s2["rejected"][0]["reason"])
        self.assertEqual(s2["trades"], [])

    def test_17_duplicate_bars(self):
        ds = days(2)
        base = flat(day=ds[1])
        i = next(n for n, b in enumerate(base) if b.start == t("10:10", ds[1]))
        conflict = base[:i + 1] + [base[i].__class__(base[i].start, 100, 100.05, 99.95, 100.04, 50_000, 0.0, 1, True)] \
            + base[i + 1:]
        prior = flat(day=ds[0])
        j = next(n for n, b in enumerate(prior) if b.start == t("11:00", ds[0]))
        prior_dup = prior[:j + 1] + [prior[j]] + prior[j + 1:]
        w = scripted_world("t17", {K1: [prior_dup, conflict]}, ds)
        ib = D.InputBuilder(w, BASE[REFS["common"]]["doc"], 1)
        h = ib.build(ds[1], [K1]).history_5m[K1]
        self.assertEqual(len(h), 75)                                       # duplicates never double-count
        self.assertEqual(sum(b.volume for b in h), sum(b.volume for b in prior))
        st = run(scripted_cfg("t17", ds), w, [mom_signal(K1, t("10:30", ds[1]))])
        s2 = all_sessions(st)[1]
        self.assertTrue(any(f["reason"].startswith("duplicate_conflicting") for f in s2["data_faults"]))
        self.assertIn("data fault", s2["rejected"][0]["reason"])           # new entries fail closed
        self.assertEqual(s2["trades"], [])
        self.assertTrue(M.report(st)["data_quality"])


# ------------------------------------------------------------------ 18-21 ordering, determinism, restart


class ReplayIntegrityTests(unittest.TestCase):
    def test_18_lookahead_prevention(self):
        base = run(cfg("t18", W_MOM, strategies=["momentum_continuation"]), W_MOM)
        day = W_MOM.sessions()[20]
        cut = t("11:30", day)
        alt = copy.deepcopy(W_MOM.bars)
        alt["SYN|AAA"][day] = [b if b.start < cut else b.__class__(b.start, 50.0, 50.05, 49.95, 50.0, b.volume, b.oi, 1, True)
                               for b in alt["SYN|AAA"][day]]
        w2 = D.SyntheticWorld("t-mom", W_MOM.sessions(), W_MOM.symbols, alt)
        other = run(cfg("t18", W_MOM, strategies=["momentum_continuation"]), w2)
        before = lambda st: [(p["entry_time"], p["entry_price"], p["qty"]) for p in M.report(st)["positions"]  # noqa: E731
                             if p["entry_time"] < cut.isoformat()]
        self.assertTrue(before(base))
        self.assertEqual(before(base), before(other))                     # the future never changes the past
        # inputs for a session hold only data from before it
        inp = D.InputBuilder(W_MOM, BASE[REFS["common"]]["doc"], 10).build(day, ["SYN|AAA"])
        self.assertTrue(all(b.start.date() < day for b in inp.history_5m["SYN|AAA"]))
        self.assertEqual(inp.prev["SYN|AAA"]["date"] if "date" in inp.prev["SYN|AAA"] else W_MOM.sessions()[19],
                         W_MOM.sessions()[19])

    def test_19_chronological_event_ordering(self):
        st = multi_both()
        for ch in st["chains"]:
            ds = [s["day"] for s in ch["sessions"]]
            self.assertEqual(ds, sorted(ds))
            self.assertEqual(len(set(ds)), len(ds))
            marks = [m[0] for s in ch["sessions"] for m in s["equity_marks"]]
            self.assertEqual(marks, sorted(marks))
            self.assertEqual(len(set(marks)), len(marks))
            for s in ch["sessions"]:
                for tr in s["trades"]:
                    self.assertLessEqual(tr["decision_time"], tr["entry_time"])
                    self.assertLessEqual(tr["entry_time"], tr["exit_time"])
                    self.assertTrue(tr["entry_time"].startswith(s["day"]) and tr["exit_time"].startswith(s["day"]))
        pos = M.report(st)["positions"]
        self.assertEqual([p["entry_time"] for p in pos], sorted(p["entry_time"] for p in pos))
        with self.assertRaises(D.DataError):
            D.SyntheticWorld("x", [date(2026, 3, 3), date(2026, 3, 2)], {}, {})

    def test_20_deterministic_repeat_runs(self):
        a = multi_both()
        b = run(cfg("t-multi-both", W_MULTI), W_MULTI)
        self.assertEqual(canon(a), canon(b))
        c = BE.Backtest(cfg("another-id", W_MULTI), W_MULTI, folder=FOLDER)
        self.assertEqual(c.hash, a["config_hash"])                         # the id is not part of the hash
        d = BE.Backtest(cfg("x", W_MULTI, slippage="severe"), W_MULTI, folder=FOLDER)
        self.assertNotEqual(d.hash, a["config_hash"])

    def test_21_checkpoint_and_restart(self):
        ds = days(2)
        w = scripted_world("t21", {K1: [setbar(flat(day=d), "10:52", high=102.6) for d in ds],
                                   K2: [setbar(flat(day=d), "10:55", low=98.0) for d in ds]}, ds)
        sigs = [mom_signal(k, t("10:30", d)) for d in ds for k in (K1, K2)]
        c = scripted_cfg("t21", ds)
        whole = run(c, w, sigs)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            part = BE.Backtest(c, w, folder=FOLDER, scripted=sigs).run(until=t("10:53", ds[1]))
            self.assertEqual(part["status"], "running")
            self.assertEqual(part["chains"][0]["current"]["day"], ds[1].isoformat())
            p = BE.save(part, root)
            loaded = BE.load(p)
            resumed = BE.Backtest(c, w, folder=FOLDER, scripted=sigs, state=loaded).run()
            self.assertEqual(canon(resumed), canon(whole))
            with self.assertRaises(BE.BacktestError):                      # another configuration
                BE.Backtest(scripted_cfg("t21", ds, slippage="severe"), w, folder=FOLDER, scripted=sigs,
                            state=BE.load(p))
            doc = json.loads(p.read_text())
            doc["run"]["chains"][0]["capital"] += 1
            p.write_text(json.dumps(doc))
            with self.assertRaises(BookError):                             # tampered checkpoint refused
                BE.load(p)


# ------------------------------------------------------------------ 22 readiness


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_22_dataset_readiness_rejection(self):
        ds = make_ds(self.tmp)
        rep = R.evaluate(ds, ANOMALIES, None, NOW)                         # nothing acquired yet
        self.assertFalse(rep["passed"])
        self.assertEqual(rep["checks"][0]["status"], "failed")
        self.assertTrue(all(c["status"] == "not_run" for c in rep["checks"][1:]))
        with self.assertRaises(D.DataError):
            D.HistoricalSource(ds, rep, ANOMALIES)
        acquire(ds, FakeProvider())
        rep = R.evaluate(ds, ANOMALIES, None, NOW)                         # complete, but no human review
        self.assertEqual({c["check"]: c["status"] for c in rep["checks"]}["corporate_action_review"], "failed")
        self.assertFalse(rep["passed"])
        with self.assertRaises(D.DataError):
            D.HistoricalSource(ds, rep, ANOMALIES)
        review = {"dataset_version": ds.version, "reviewed_by": "test", "reviewed_at": "2022-03-02", "decisions": {}}
        rep = R.evaluate(ds, ANOMALIES, review, NOW)
        self.assertTrue(rep["passed"], [c for c in rep["checks"] if not c["passed"]])
        self.assertEqual([c["check"] for c in rep["checks"]], list(R.CHECKS))
        src = D.HistoricalSource(ds, rep, ANOMALIES)
        self.assertIn(D.SURVIVORSHIP_WARNING, src.provenance()["labels"])
        # the dataset changes after the report: the fingerprint no longer matches
        with (ds.root / "journal.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"event": "note"}) + "\n")
        with self.assertRaises(D.DataError):
            D.HistoricalSource(ds, rep, ANOMALIES)
        # a successful download journal alone is not enough: a corrupted shard fails the checksums
        rep2 = R.evaluate(ds, ANOMALIES, review, NOW)
        self.assertTrue(rep2["passed"])
        shard = ds.root / "months" / "2022-01" / "1m" / "NSE_EQ__INE000A01011.json"
        body = shard.read_bytes()
        shard.write_bytes(body.replace(b"100.0", b"101.0", 1) if b"100.0" in body else body[:-2] + b" }")
        rep3 = R.evaluate(ds, ANOMALIES, review, NOW)
        self.assertFalse(rep3["passed"])
        st3 = {c["check"]: c["status"] for c in rep3["checks"]}
        self.assertEqual((st3["checksums"], st3["files_readable"], st3["ohlc"]), ("failed", "failed", "failed"))
        # mode guards: historical mode needs the gated source; synthetic data never runs as historical
        with self.assertRaises(BE.BacktestError):
            BE.Backtest(BE.BacktestConfig(run_id="h", mode="historical", circuit="strict"), W_MOM, folder=FOLDER)
        with self.assertRaises(BE.BacktestError):
            BE.Backtest(BE.BacktestConfig(run_id="h", mode="live"), W_MOM, folder=FOLDER)

    def test_22b_readiness_memory_bounded(self):
        # the real dataset (~82k shards) is far larger than RAM: the audit must not
        # keep every shard memoised after it has been checked
        ds = make_ds(self.tmp)
        acquire(ds, FakeProvider())
        review = {"dataset_version": ds.version, "reviewed_by": "test", "reviewed_at": "2022-03-02", "decisions": {}}
        rep = R.evaluate(ds, ANOMALIES, review, NOW)
        self.assertTrue(rep["passed"], [c for c in rep["checks"] if not c["passed"]])
        self.assertTrue(ds._caches, "the audit should have opened month caches")
        self.assertEqual(sum(c.memo_size() for c in ds._caches.values()), 0)
        # forget() is per instrument and the next read reloads from disk
        cache = ds._caches["2022-01"]
        key = "NSE_EQ|INE000A01011"
        day = next(iter(sorted(cache.sessions(key, 1))))
        bars, _ = cache.bars(key, 1, date.fromisoformat(day))
        self.assertTrue(bars)
        self.assertGreater(cache.memo_size(), 0)
        cache.forget(key)
        self.assertEqual(cache.memo_size(), 0)
        self.assertEqual(cache.bars(key, 1, date.fromisoformat(day))[0], bars)


# ------------------------------------------------------------------ 22c-22g verified exclusions (gate version 2)

KEY_A, BAD_DAY = "NSE_EQ|INE000A01011", "2022-02-15"
OHLC_PROBLEM = "09:17: invalid OHLC/volume"


def _break_open(rows):
    """Make the 09:17 bar's open lower than its low (invalid OHLC). 09:17 is inside the 09:15 bucket, and
    a 5-minute bar takes its open from 09:15 and its high / low from the highs / lows, so the stored 5-minute
    bar still equals the re-derived one: only the OHLC check sees the defect."""
    rows = [list(r) for r in rows]
    i = next(j for j, r in enumerate(rows) if r[0] == "09:17")
    rows[i][1] = round(rows[i][3] - 0.5, 2)
    return rows


def rewrite_session(ds, key, d, *, bars=None, status=None, problems=None, journal=None, shard=True):
    """Test fixture only: rewrite one stored 1-minute session CONSISTENTLY (shard session and file checksums,
    and the journal unit record's file SHA-256 and session summary), as if the acquisition had stored it so.
    `journal` then overrides the journal session summary alone (tampering)."""
    from nse_trader.marketdata import history as H
    from nse_trader.marketdata.datasets import file_sha256
    month = d[:7]
    path = ds.root / "months" / month / "1m" / H.file_name(key)
    doc = json.loads(path.read_text(encoding="utf-8"))
    sess = doc["sessions"][d]
    if shard:
        if bars is not None:
            sess["bars"] = bars(sess["bars"])
            sess["bars_sha256"] = H._sha(sess["bars"])
        if status is not None:
            sess["status"] = sess["validation"]["status"] = status
        if problems is not None:
            sess["validation"]["problems"] = problems
        doc["checksum"] = H._sha(doc["sessions"])
        path.write_text(json.dumps(doc), encoding="utf-8")
    jp = ds.root / "journal.jsonl"
    lines = jp.read_text(encoding="utf-8").splitlines()
    idx = max(i for i, ln in enumerate(lines) if (r := json.loads(ln)).get("event") == "unit"
              and r["key"] == key and r["month"] == month)
    rec = json.loads(lines[idx])
    rec["files"]["1m"].update(bytes=path.stat().st_size, sha256=file_sha256(path))
    js = rec["sessions"][d]
    js["s"] = sess["status"]
    ps = sess["validation"]["problems"]
    if ps:
        js["p"] = ps[:3]
    else:
        js.pop("p", None)
    for k, v in (journal or {}).items():
        if v is None:
            js.pop(k, None)
        else:
            js[k] = v
    lines[idx] = json.dumps(rec)
    jp.write_text("\n".join(lines) + "\n", encoding="utf-8")


class VerifiedExclusionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.ds = make_ds(self.tmp)
        acquire(self.ds, FakeProvider())
        self.review = {"dataset_version": self.ds.version, "reviewed_by": "test", "reviewed_at": "2022-03-02",
                       "decisions": {}}

    def gate(self):
        rep = R.evaluate(self.ds, ANOMALIES, self.review, NOW)
        return rep, {c["check"]: c for c in rep["checks"]}

    def excluded_bad_session(self):
        rewrite_session(self.ds, KEY_A, BAD_DAY, bars=_break_open, status="invalid", problems=[OHLC_PROBLEM])

    def test_22c_invalid_ohlc_in_eligible_session_fails(self):
        rewrite_session(self.ds, KEY_A, BAD_DAY, bars=_break_open)          # stays "complete": eligible
        rep, ck = self.gate()
        self.assertFalse(rep["passed"])
        self.assertEqual(ck["ohlc"]["status"], "failed")
        self.assertEqual([(e["key"], e["date"]) for e in ck["ohlc"]["eligible_invalid"]], [(KEY_A, BAD_DAY)])
        self.assertEqual(ck["ohlc"]["excluded_invalid_verified"], [])
        # nothing else fails: the defect is caught by the OHLC check itself
        self.assertEqual([c for c, v in ck.items() if v["status"] != "passed"], ["ohlc"])
        self.assertNotIn((KEY_A, BAD_DAY), {(e["key"], e["date"]) for e in rep["excluded_sessions"]})

    def test_22d_invalid_ohlc_in_verified_excluded_session_passes_with_exclusion(self):
        self.excluded_bad_session()
        rep, ck = self.gate()
        self.assertTrue(rep["passed"], [c for c in rep["checks"] if not c["passed"]])
        self.assertEqual(list(R.CHECKS), [c["check"] for c in rep["checks"]])
        o = ck["ohlc"]
        self.assertEqual(o["status"], "passed")
        self.assertEqual(o["eligible_invalid"], [])
        self.assertEqual([(e["key"], e["date"], e["codes"]) for e in o["excluded_invalid_verified"]],
                         [(KEY_A, BAD_DAY, ["INVALID_OHLC"])])
        self.assertEqual(o["counts"], {"eligible_invalid": 0, "excluded_invalid_verified": 1,
                                       "excluded_invalid_unverified": 0})
        rec = next(e for e in rep["excluded_sessions"] if (e["key"], e["date"]) == (KEY_A, BAD_DAY))
        self.assertEqual((rec["status"], rec["session_status"], rec["codes"]), ("excluded", "invalid", ["INVALID_OHLC"]))
        a = rec["audit"]
        self.assertTrue(a["journal_line"] and a["unit_recorded_at"] and a["shard"].endswith(".json") and a["shard_sha256"])
        self.assertEqual(a["unit"], f"{KEY_A}|2022-02")
        # excluded records are reported apart from eligible ones
        sc = rep["session_counts"]
        self.assertEqual(sc["eligible"] + sc["excluded"] + sc["not_tradeable"], sc["total"])
        # gate v5: the only not-tradeable sessions have no usable previous close: each instrument's first session
        # and the session after the excluded one (its data is withheld, so neither a daily close nor bars exist)
        nt = sorted((e["key"], e["date"], e["codes"]) for e in rep["not_tradeable_sessions"])
        first = rep["date_coverage"]["reference_sessions"][0]
        after = rep["date_coverage"]["reference_sessions"][rep["date_coverage"]["reference_sessions"].index(BAD_DAY) + 1]
        self.assertEqual(nt, sorted([(KEY_A, first, ["PREVIOUS_CLOSE_UNVERIFIED"]),
                                     ("NSE_EQ|INE000B01011", first, ["PREVIOUS_CLOSE_UNVERIFIED"]),
                                     (KEY_A, after, ["PREVIOUS_CLOSE_UNVERIFIED"])]))
        self.assertEqual(sc["excluded_by_code"].get("INVALID_OHLC"), 1)
        self.assertEqual(rep["eligible_sessions"]["count"], sc["eligible"])
        self.assertEqual(ck["excluded_sessions"]["status"], "passed")
        # the original stored bars are untouched by the gate (it only reads)
        from nse_trader.marketdata.datasets import file_sha256
        self.assertEqual(file_sha256(self.ds.root / a["shard"]), a["shard_sha256"])

    def test_22e_missing_exclusion_reason_fails(self):
        rewrite_session(self.ds, KEY_A, BAD_DAY, status="invalid", problems=[])  # excluded, no recorded reason
        rep, ck = self.gate()
        self.assertFalse(rep["passed"])
        self.assertEqual(ck["excluded_sessions"]["status"], "failed")
        self.assertTrue(any("missing exclusion reason" in d for d in ck["excluded_sessions"]["defects"]),
                        ck["excluded_sessions"]["defects"])
        # an unclassifiable reason is just as unverifiable
        rewrite_session(self.ds, KEY_A, BAD_DAY, status="invalid", problems=["something odd"])
        rep, ck = self.gate()
        self.assertFalse(rep["passed"])
        self.assertTrue(any("unclassified" in d for d in ck["excluded_sessions"]["defects"]))
        # and an invalid-OHLC session excluded for another reason does not pass the OHLC check
        rewrite_session(self.ds, KEY_A, BAD_DAY, bars=_break_open, status="invalid",
                        problems=["special session (not a regular session)"])
        rep, ck = self.gate()
        self.assertFalse(rep["passed"])
        self.assertEqual(ck["ohlc"]["counts"]["excluded_invalid_unverified"], 1)

    def test_22f_excluded_session_rejected_by_source_and_replay(self):
        self.excluded_bad_session()
        rep, _ = self.gate()
        self.assertTrue(rep["passed"])
        src = D.HistoricalSource(self.ds, json.loads(json.dumps(rep)), ANOMALIES)   # as read from disk
        day = date.fromisoformat(BAD_DAY)
        self.assertTrue(src.is_excluded(KEY_A, day))
        self.assertEqual(src.bars_1m(day, [KEY_A])[KEY_A], [])                        # never served
        self.assertIn((KEY_A, BAD_DAY), src.withheld)
        self.assertTrue(src.bars_1m(day, ["NSE_EQ|INE000B01011"])["NSE_EQ|INE000B01011"])
        # exclusion metadata out of step with the data: refused, not served
        del src.excluded[(KEY_A, BAD_DAY)]
        with self.assertRaises(D.DataError):
            src.bars_1m(day, [KEY_A])
        # bars of an excluded session that reach the replay are refused (fail closed)
        src = D.HistoricalSource(self.ds, rep, ANOMALIES)

        def leak(real):
            def leaky(d, keys):
                out = real(d, keys)
                if d == day and KEY_A in keys:
                    out[KEY_A] = self.ds.cache("2022-02").bars(KEY_A, 1, day)[0]
                return out
            return leaky
        src.bars_1m, src.trading_bars = leak(src.bars_1m), leak(src.trading_bars)   # both views leak
        c = BE.BacktestConfig(run_id="hx", mode="historical", circuit="strict", start=BAD_DAY, end=BAD_DAY)
        with self.assertRaises(BE.BacktestError) as cm:
            BE.Backtest(c, src, folder=FOLDER).run()
        self.assertIn("excluded", str(cm.exception))
        # and through the input builder (as a prior session)
        ib = D.InputBuilder(src, BE.Backtest(c, D.HistoricalSource(self.ds, rep, ANOMALIES), folder=FOLDER).common, 5)
        with self.assertRaises(D.DataError):
            ib._valid(KEY_A, day)

    def test_22g_exclusion_metadata_tampering_fails(self):
        self.excluded_bad_session()
        rep, _ = self.gate()
        self.assertTrue(rep["passed"])
        # the report's exclusion list altered: the source re-derives it and refuses
        for alter in (lambda r: r["excluded_sessions"].pop(), lambda r: r["excluded_sessions"][0]["codes"].clear(),
                      lambda r: r["excluded_sessions"].append(dict(r["excluded_sessions"][0], date="2022-02-16"))):
            bad = json.loads(json.dumps(rep))
            alter(bad)
            with self.assertRaises(D.DataError):
                D.HistoricalSource(self.ds, bad, ANOMALIES)
        # an older gate version (no verified exclusions) is refused
        with self.assertRaises(D.DataError):
            D.HistoricalSource(self.ds, dict(rep, gate_version=1), ANOMALIES)
        # the anomaly register changed after the report: fingerprint mismatch
        with self.assertRaises(D.DataError):
            D.HistoricalSource(self.ds, rep, dict(ANOMALIES, quarantine=[{"symbol": "AAA", "intervals": ["1m"],
                                                                           "from": "2022-01-03", "to": "2022-01-03"}]))
        # the journal summary edited to make the session look eligible: shard and journal disagree
        rewrite_session(self.ds, KEY_A, BAD_DAY, shard=False, journal={"s": "complete", "p": None})
        rep2, ck = self.gate()
        self.assertFalse(rep2["passed"])
        self.assertEqual(ck["excluded_sessions"]["status"], "failed")
        self.assertTrue(ck["excluded_sessions"]["metadata_mismatch"])
        self.assertEqual(ck["ohlc"]["status"], "failed")                      # now an eligible invalid session
        with self.assertRaises(D.DataError):                                  # and the old report is stale
            D.HistoricalSource(self.ds, rep, ANOMALIES)
        # the journal reason edited (status kept): disagrees with the shard
        rewrite_session(self.ds, KEY_A, BAD_DAY, shard=False, journal={"s": "invalid", "p": ["09:20: duplicate"]})
        rep3, ck = self.gate()
        self.assertFalse(rep3["passed"])
        self.assertTrue(ck["excluded_sessions"]["metadata_mismatch"])
        self.assertEqual(ck["ohlc"]["counts"]["excluded_invalid_unverified"], 1)
        # the shard's validation record edited without its checksums: the file checks fail
        from nse_trader.marketdata import history as H
        path = self.ds.root / "months" / "2022-02" / "1m" / H.file_name(KEY_A)
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["sessions"][BAD_DAY]["validation"]["problems"] = []
        path.write_text(json.dumps(doc), encoding="utf-8")
        rep4, ck = self.gate()
        self.assertFalse(rep4["passed"])
        # the file size changed, so the unit is no longer complete and the gate stops before any shard read;
        # had the size been kept, the checksum / readability checks fail instead
        self.assertEqual(ck["acquisition_complete"]["status"], "failed")
        self.assertTrue(all(ck[c]["status"] == "not_run" for c in R.CHECKS[1:]))


# ------------------------------------------------------------------ 23-27 scenarios and costs


class ScenarioTests(unittest.TestCase):
    def test_23_strict_circuit_scenario(self):
        r = report(cfg("t23", W_MOM, strategies=["momentum_continuation"], circuit="strict"), W_MOM)
        self.assertEqual(r["summary"]["trades"], 0)
        self.assertGreater(r["circuit"]["excluded_unverified_circuit"], 0)
        self.assertEqual(r["circuit"]["assumption_dependent_circuit"], 0)
        d = W_MOM.sessions()[20]
        ev = D.EvidenceStore([{"key": "SYN|AAA", "session": d.isoformat(), "circuit": {"lower": 1.0, "upper": 1e4},
                               "source": "synthetic test"}])
        w = world("t-mom-circ", {"SYN|AAA": ["rise"]}, ev)
        r2 = report(cfg("t23b", w, strategies=["momentum_continuation"], circuit="strict"), w)
        self.assertGreater(r2["summary"]["trades"], 0)
        self.assertGreater(r2["circuit"]["verified_circuit"], 0)
        self.assertEqual(r2["circuit"]["trades_dependent_on_circuit_assumption"], 0)
        self.assertFalse(any(p["circuit_assumed"] for p in r2["positions"]))

    def test_24_exploratory_circuit_scenario(self):
        r = report(cfg("t24", W_MOM, strategies=["momentum_continuation"], circuit="exploratory"), W_MOM)
        self.assertGreater(r["summary"]["trades"], 0)
        self.assertTrue(all(p["circuit_assumed"] for p in r["positions"]))
        self.assertEqual(r["circuit"]["trades_dependent_on_circuit_assumption"], len(r["positions"]))
        self.assertEqual(r["circuit"]["excluded_unverified_circuit"], 0)
        self.assertTrue(any(lab.startswith("EXPLORATORY CIRCUIT SCENARIO") for lab in r["labels"]))
        self.assertEqual(r["metadata"]["circuit_scenario"], "exploratory")

    def _liquidity_world(self):
        """A stop exit in thin bars (5,000 shares a minute after 10:40): the exit fills at most 10 % of the
        mean prior volume per bar. Inside one session every exit has the full 5-bar evidence (entries need it,
        and positions are never carried), so the exploratory fallback is not reachable in a backtest."""
        ds = days(1)
        bars = setbar(flat(day=ds[0]), "10:55", low=98.0)
        bars = [b if b.start < t("10:40", ds[0]) else b.__class__(b.start, b.open, b.high, b.low, b.close, 5_000, b.oi,
                                                                   1, True) for b in bars]
        return ds, scripted_world("t25", {K1: [bars]}, ds)

    def test_25_strict_liquidity_scenario(self):
        ds, w = self._liquidity_world()
        st = run(scripted_cfg("t25", ds, liquidity="strict"), w, [mom_signal(K1, t("10:30", ds[0]))])
        r = M.report(st)
        s = all_sessions(st)[0]
        self.assertEqual(s["liquidity"]["scenario"], "strict")
        self.assertEqual(r["liquidity"]["exit_qty_fallback_assumed"], 0)
        self.assertEqual(r["liquidity"]["exit_qty_total"], r["liquidity"]["exit_qty_participation_cap"])
        self.assertTrue(all(x["liquidity_basis"] == "participation_cap" for x in s["trades"]))
        self.assertTrue(all(x["qty"] <= 500 for x in s["trades"]))           # 10 % of 5,000
        self.assertEqual(r["liquidity_fallback_trades"], 0)
        self.assertFalse(any("LIQUIDITY" in lab for lab in r["labels"]))
        self.assertEqual(r["metadata"]["liquidity_scenario"], "strict")

    def test_26_exploratory_liquidity_scenario(self):
        ds, w = self._liquidity_world()
        sig = [mom_signal(K1, t("10:30", ds[0]))]
        strict = run(scripted_cfg("t26", ds, liquidity="strict"), w, sig)
        ex = run(scripted_cfg("t26", ds, liquidity="exploratory"), w, sig)
        r = M.report(ex)
        self.assertEqual(all_sessions(ex)[0]["liquidity"]["scenario"], "exploratory")   # reaches the simulator
        self.assertTrue(any(lab.startswith("EXPLORATORY LIQUIDITY SCENARIO") for lab in r["labels"]))
        self.assertNotEqual(ex["config_hash"], strict["config_hash"])
        # full in-session evidence: the fallback is never used, so fills are identical and nothing is ASSUMED
        self.assertEqual(r["liquidity"]["exit_qty_fallback_assumed"], 0)
        self.assertEqual(r["liquidity_fallback_trades"], 0)
        strip = lambda st: [{k: v for k, v in x.items() if k != "chain"} for x in all_sessions(st)[0]["trades"]]  # noqa: E731
        self.assertEqual(strip(ex), strip(strict))
        with self.assertRaises(BE.BacktestError):
            BE.resolve(scripted_cfg("t26x", ds, liquidity="unlimited"), FOLDER)

    def test_27_cost_calculations(self):
        ds = days(1)
        w = scripted_world("t27", {K1: [setbar(flat(day=ds[0]), "10:52", high=102.6)],
                                   K2: [setbar(flat(200.0, day=ds[0]), "11:05", high=203.0)]}, ds)
        sigs = [mom_signal(K1, t("10:30", ds[0])),
                mom_signal(K2, t("10:30", ds[0]), side="short", close=200.0, atr=2.0, rank=2)]
        ref, sha = REFS["execution"], BASE[REFS["execution"]]["sha256"]
        st = run(scripted_cfg("t27", ds), w, sigs)
        s = all_sessions(st)[0]
        for tr in s["trades"]:
            buy, sell = (tr["entry_price"], tr["exit_price"]) if tr["side"] == "long" else (tr["exit_price"], tr["entry_price"])
            want = CO.order_charges("buy", tr["qty"], buy, ds[0], EXEC, ref, sha)["total"] + \
                CO.order_charges("sell", tr["qty"], sell, ds[0], EXEC, ref, sha)["total"]
            self.assertAlmostEqual(tr["costs"], want, places=6)
            sgn = 1 if tr["side"] == "long" else -1
            self.assertAlmostEqual(tr["gross_pnl"], sgn * (tr["exit_price"] - tr["entry_price"]) * tr["qty"], places=6)
        r = M.report(st)
        self.assertAlmostEqual(r["summary"]["transaction_costs"], sum(x["costs"] for x in s["trades"]), places=6)
        self.assertAlmostEqual(r["summary"]["net_pnl"], r["summary"]["gross_pnl"] - r["summary"]["transaction_costs"],
                               places=6)
        self.assertEqual(r["metadata"]["cost_model"]["ref"], REFS["execution"])
        # slippage scenarios are applied by the execution model: a worse scenario never improves the result
        severe = M.report(run(scripted_cfg("t27s", ds, slippage="severe"), w, sigs))
        self.assertLess(severe["summary"]["net_pnl"], r["summary"]["net_pnl"])
        self.assertEqual(severe["metadata"]["slippage_bps"], EXEC["slippage_scenarios"]["severe"])


# ------------------------------------------------------------------ 28-30 validation and integrity


W_VAL = world("t-val", {"SYN|AAA": ["rise", "flat", "rev_long", "flat", "flat", "rise", "flat", "rev_long"]})


class _Spy:
    """Wraps a source and records every session whose bars were read."""

    def __init__(self, src):
        self.src, self.read = src, set()
        self.kind, self.evidence = src.kind, src.evidence

    def __getattr__(self, name):
        return getattr(self.src, name)

    def bars_1m(self, day, keys):
        self.read.add(day)
        return self.src.bars_1m(day, keys)


class ValidationTests(unittest.TestCase):
    def test_28_out_of_sample_date_separation(self):
        sess = W_VAL.sessions()[20:]
        parts = X.chronological_split(sess, (0.5, 0.25, 0.25))
        self.assertEqual(parts["in_sample"] + parts["validation"] + parts["out_of_sample"], sess)
        self.assertLess(parts["in_sample"][-1], parts["validation"][0])
        self.assertLess(parts["validation"][-1], parts["out_of_sample"][0])
        with self.assertRaises(X.StudyError):
            X.chronological_split(list(reversed(sess)))                    # never shuffled or reordered
        # an in-sample run never reads out-of-sample data
        spy = _Spy(W_VAL)
        X.run_one(cfg("t28", W_VAL, strategies=["momentum_continuation"]), spy, FOLDER,
                  start=parts["in_sample"][0].isoformat(), end=parts["in_sample"][-1].isoformat())
        self.assertLessEqual(max(spy.read), parts["in_sample"][-1])
        base = cfg("t28v", W_VAL)
        cands = X.matrix(base, {"strategy": ["momentum_only", "reversal_only"]})
        with tempfile.TemporaryDirectory() as td:
            v = X.validate(base, cands, W_VAL, FOLDER, lock_root=Path(td), fractions=(0.5, 0.25, 0.25))
            oos0 = v["split"]["out_of_sample"][0]
            self.assertTrue(all(r["end"] < oos0 for r in v["in_sample"] + v["validation"]))
            self.assertEqual(v["selection"]["selected_on"], "validation only")
            self.assertEqual(v["out_of_sample"]["variant"], v["selection"]["selected"])
            self.assertFalse(v["split"]["shuffled"])
            # another configuration may not be evaluated on the same out-of-sample range
            other = [c for c in cands if c["variant"] != v["selection"]["selected"]]
            with self.assertRaises(X.StudyError):
                X.validate(base, other, W_VAL, FOLDER, lock_root=Path(td), fractions=(0.5, 0.25, 0.25))
            again = X.validate(base, cands, W_VAL, FOLDER, lock_root=Path(td), fractions=(0.5, 0.25, 0.25))
            self.assertEqual(again["out_of_sample"]["net_pnl"], v["out_of_sample"]["net_pnl"])

    def test_29_walk_forward_evaluation(self):
        base = cfg("t29", W_VAL)
        cands = X.matrix(base, {"strategy": ["momentum_only", "reversal_only"]})
        wf = X.walk_forward(base, cands, W_VAL, FOLDER, train=3, test=2)
        self.assertEqual(len(wf["folds"]), 2)
        prev_test_end = None
        for f in wf["folds"]:
            self.assertLess(f["train"][1], f["test"][0])                  # test strictly after train
            if prev_test_end:
                self.assertLess(prev_test_end, f["test"][0])               # test windows never overlap
            prev_test_end = f["test"][1]
            best = sorted(f["train_rows"], key=lambda r: (-(r["net_pnl"] if r["net_pnl"] is not None else -1e18),
                                                          r["variant"]))[0]
            self.assertEqual(f["selected"], best["variant"])               # chosen on the train window only
            self.assertEqual((f["test_result"]["start"], f["test_result"]["end"]), tuple(f["test"]))
        agg = wf["aggregate_test_only"]
        self.assertAlmostEqual(agg["test_net_pnl"], sum(f["test_result"]["net_pnl"] for f in wf["folds"]))
        self.assertEqual(agg["test_trades"], sum(f["test_result"]["trades"] for f in wf["folds"]))
        self.assertIsNotNone(agg["sample_note"])                           # far fewer than 30 trades
        with self.assertRaises(X.StudyError):
            X.walk_forward(base, cands, W_VAL, FOLDER, train=7, test=3)
        ten = days(10)
        anchored = X.folds(ten, 4, 2, anchored=True)
        self.assertTrue(all(f["train"][0] == ten[0].isoformat() for f in anchored))
        self.assertEqual([f["train_sessions"] for f in anchored], [4, 6, 8])

    def test_30_no_fabricated_fills_or_realised_pnl(self):
        ds, w = ExecutionTests()._unresolved_world()
        sigs = [mom_signal(K1, t("14:00", ds[0])), mom_signal(K2, t("10:30", ds[1]))]
        st = run(scripted_cfg("t30", ds), w, sigs)
        r = M.report(st)
        closed_net = sum(p["net_pnl"] for p in r["positions"] if p["closed"])
        paid = r["summary"]["costs_paid_outside_closed_trades"]               # charges paid to open K1 (real)
        self.assertGreater(paid, 0)
        self.assertAlmostEqual(r["summary"]["net_pnl"], closed_net - paid, places=6)
        self.assertAlmostEqual(r["summary"]["final_equity_realised_basis"],
                               r["summary"]["initial_equity"] + closed_net - paid, places=6)
        self.assertNotIn(K1, [p["key"] for p in r["positions"]])           # the unresolved position has no exit
        self.assertNotEqual(r["unresolved"]["last_valuation_unrealised"], None)
        # every fill time is a minute that exists in the data
        for s in all_sessions(st):
            d = date.fromisoformat(s["day"])
            for tr in s["trades"]:
                have = {b.start.isoformat(timespec="minutes") for b in w.bars_1m(d, [tr["key"]])[tr["key"]]}
                self.assertIn(tr["entry_time"][:16], {h[:16] for h in have})
                self.assertIn(tr["exit_time"][:16], {h[:16] for h in have})
        # no signal, no fill: a strict-circuit run without evidence realises nothing
        z = report(cfg("t30z", W_MOM, strategies=["momentum_continuation"], circuit="strict"), W_MOM)
        self.assertEqual((z["summary"]["trades"], z["summary"]["net_pnl"], z["summary"]["transaction_costs"]), (0, 0.0, 0.0))
        self.assertEqual(z["summary"]["final_equity_realised_basis"], z["summary"]["initial_equity"])
        self.assertIsNotNone(z["sample_note"])
        # scripted decisions are refused outside synthetic scenario tests
        with self.assertRaises(BE.BacktestError):
            BE.resolve(BE.BacktestConfig(run_id="x", mode="historical", signals="scripted", circuit="strict"), FOLDER)


if __name__ == "__main__":
    unittest.main()
