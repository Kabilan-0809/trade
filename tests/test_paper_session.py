"""P4 offline integration: paper session over a SYNTHETIC feed (fake clock, no network, Mode A only).
Shared depth ledger, partial entry / exit lifecycle, U5 timing, S11, journal replay, charges, reconciliation."""
import math
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path

from nse_trader.clock import IST
from nse_trader.execution import costs as CO
from nse_trader.execution import depth_fills as DF
from nse_trader.live import journal as J
from nse_trader.live import paper_orders as PO
from nse_trader.live import reconcile as RC
from nse_trader.live import replay as RP
from nse_trader.live import session as SS
from nse_trader.live import thresholds as T
from nse_trader.marketdata.models import Candle, DepthLevel, FeedTick
from nse_trader.simulator.signals import ScriptedSignals
from nse_trader.strategy import lsrr as L
from tests import paper_test_config as PT
from tests.sim_fixtures import BASE, REAL
from tests.test_lsrr_simulator import lsig

PAPER = REAL.parent.parent / "config" / "paper"
POLICY = T.load(PAPER, "paper_protection", 1)["doc"]
S3 = T.load(PAPER, "paper_thresholds", 1)["doc"]["safety"]["S3"]
E5 = BASE["execution@5"]
SPEC = BASE["lsrr@4"]["doc"]
D = date(2026, 12, 21)
K, K2 = "NSE_EQ|SYNTHAAA", "NSE_EQ|SYNTHBBB"


def at(hhmm: str, sec: float = 0.0) -> datetime:
    return datetime.combine(D, time(int(hhmm[:2]), int(hhmm[3:])), IST) + timedelta(seconds=sec)


def candle(m: datetime, o=1000.0, h=None, l=None, c=None, v=10_000):
    h = o + 0.5 if h is None else h
    l = o - 0.5 if l is None else l
    return Candle(m, o, h, l, o if c is None else c, v, 0.0, 1, True)


def quote(key, recv, bids=((1000.0, 400),), asks=((1000.05, 400),), ltt=None):
    n = max(len(bids), len(asks))
    bids, asks = list(bids) + [(None, 0)] * (n - len(bids)), list(asks) + [(None, 0)] * (n - len(asks))
    return FeedTick(key=key, mode="full", t_recv=recv, ltt=ltt or recv - timedelta(milliseconds=200),
                    depth=tuple(DepthLevel(b[0], b[1], a[0], a[1]) for b, a in zip(bids, asks)))


def trade(key, t, px):
    return FeedTick(key=key, mode="full", t_recv=t + timedelta(milliseconds=50), ltp=px, ltt=t, ltq=10)


class Driver:
    """Collects time-stamped feed records and plays them in time order into a PaperSession."""

    def __init__(self, signals, keys=(K, K2), tmp=None, entry_block=None, values=None, **kw):
        """values: TEST-ONLY paper_safety overrides (tests/paper_test_config.py); none by default."""
        self.tmp = tmp
        self.events = []
        self.alerts = []
        self.paper = PT.make_folder(Path(tmp), values)
        self.runtime = Path(tmp) / "runtime"
        self.runtime.mkdir(exist_ok=True)
        self.kw = dict(mode="A", day=D, symbols={k: k.split("|")[1] for k in keys}, strategy_ref="lsrr@4",
                       strategy_folder=REAL, paper_folder=self.paper, journal_path=Path(tmp) / "journal.jsonl",
                       run_id="p4-test", tick_size_by_key={k: 0.05 for k in keys}, runtime_dir=self.runtime,
                       alert_sinks=[self.alerts.append], **kw)
        self.signals = signals
        self.s = SS.PaperSession(source=ScriptedSignals(signals), start=at("09:00"), entry_block=entry_block,
                                 **self.kw)

    def candles(self, key, first, last, **kw):
        m = at(first)
        while m <= at(last):
            c = self.custom.get((key, m)) if hasattr(self, "custom") else None
            c = c or candle(m, **kw)
            self.events.append((m + timedelta(seconds=0.5), FeedTick(key=key, mode="full", t_recv=m + timedelta(
                seconds=0.5), i1=Candle(m, c.open, c.high, c.low, c.close, c.volume, 0.0, 1, False))))
            self.events.append((m + timedelta(seconds=59.5), FeedTick(key=key, mode="full", t_recv=m + timedelta(
                seconds=59.5), i1=Candle(m, c.open, c.high, c.low, c.close, c.volume, 0.0, 1, False))))
            m += timedelta(minutes=1)

    def add(self, t: FeedTick):
        self.events.append((t.t_recv, t))

    def play(self, until: datetime | None = None):
        ev = sorted(self.events, key=lambda x: x[0])
        rest = []
        for when, t in ev:
            if until is not None and when > until:
                rest.append((when, t))
                continue
            self.s.feed(t, when)
        self.events = rest
        if until is not None:
            self.s.advance(until)


def ev(s, name, key=None):
    return [r for r in s.records if r["event"] == name and (key is None or r.get("key") == key)]


# ====================================================================== 1. shared depth ledger

class SharedDepthLedgerTests(unittest.TestCase):
    def order(self, oid, qty=1000, t0=at("10:05")):
        return PO.ParentOrder(order_id=oid, kind=PO.EXIT, key=K, qty=qty, t_order=t0, execution=E5["doc"],
                              ex_ref="execution@5", ex_sha=E5["sha256"], s3=S3, tick_size=0.05, day=D, alert_after=3)

    def test_simultaneous_orders_share_snapshot_capacity(self):
        led, dep = PO.ParticipationLedger(), DF.DepthLedger()
        q = quote(K, at("10:05", 0.5), bids=((1000.0, 100), (999.95, 30)))
        a, b, c = self.order("a"), self.order("b"), self.order("c")
        fa = ev_of(a.on_quote(q, at("10:05", 0.5), cap=10_000, ledger=led, depth=dep), "fill_partial")[0]
        self.assertEqual([(x["level"], x["taken_qty"], x["previously_consumed"], x["available"]) for x in fa["levels"]],
                         [(1, 50, 0, 50), (2, 15, 0, 15)])
        rb = b.on_quote(q, at("10:05", 0.5), cap=10_000, ledger=led, depth=dep)
        rej = ev_of(rb, "fill_rejected")[0]
        self.assertIn("snapshot depth capacity already consumed by paper orders", rej["reasons"])
        self.assertEqual([(x["previously_consumed"], x["available"]) for x in rej["levels"]], [(50, 0), (15, 0)])
        # aggregate never above 50 % of the displayed quantity per level
        sid = DF.snapshot_id(q)
        self.assertEqual((dep.consumed(K, sid, "bid", 1), dep.consumed(K, sid, "bid", 2)), (50, 15))
        self.assertEqual(c.filled, 0)

    def test_partial_capacity_left_for_a_second_order(self):
        led, dep = PO.ParticipationLedger(), DF.DepthLedger()
        q = quote(K, at("10:05", 0.5), bids=((1000.0, 100),))
        a, b = self.order("a", qty=30), self.order("b", qty=100)
        a.on_quote(q, at("10:05", 0.5), cap=10_000, ledger=led, depth=dep)
        fb = ev_of(b.on_quote(q, at("10:05", 0.5), cap=10_000, ledger=led, depth=dep), "fill_partial")[0]
        lv = fb["levels"][0]
        self.assertEqual((lv["model_capacity"], lv["previously_consumed"], lv["available"], lv["newly_consumed"]),
                         (50, 30, 20, 20))
        self.assertEqual((a.filled, b.filled), (30, 20))

    def test_new_snapshot_is_a_distinct_observation(self):
        led, dep = PO.ParticipationLedger(), DF.DepthLedger()
        a, b = self.order("a"), self.order("b")
        a.on_quote(quote(K, at("10:05", 0.5), ltt=at("10:05", 0.3)), at("10:05", 0.5), cap=10_000, ledger=led,
                   depth=dep)
        f = ev_of(b.on_quote(quote(K, at("10:05", 0.9), ltt=at("10:05", 0.8)), at("10:05", 0.9), cap=10_000,
                             ledger=led, depth=dep), "fill_partial")[0]
        self.assertEqual((f["levels"][0]["previously_consumed"], f["qty"]), (0, 200))

    def test_participation_cap_still_cumulative_across_orders(self):
        led, dep = PO.ParticipationLedger(), DF.DepthLedger()
        a, b = self.order("a"), self.order("b")
        a.on_quote(quote(K, at("10:05", 0.5), ltt=at("10:05", 0.3)), at("10:05", 0.5), cap=250, ledger=led, depth=dep)
        f = ev_of(b.on_quote(quote(K, at("10:05", 0.9), ltt=at("10:05", 0.8)), at("10:05", 0.9), cap=250,
                             ledger=led, depth=dep), "fill_partial")[0]
        self.assertEqual((a.filled, b.filled, f["binding"]), (200, 50, "participation"))


def ev_of(recs, name):
    return [r for r in recs if r["event"] == name]


# ====================================================================== 2-4. session lifecycle

def scenario(tmp, *, extra_signals=(), entry_block=None, exit_quotes=True, values=None, **kw):
    """K: flat 1000 to 10:00; signal at 10:00; entry quotes 10:00:01-10:00:03 (two snapshots + one re-sent);
    10:01 high 1003 (+30 bp) final at 10:02:00.5; trade 997.0 at 10:02:10 triggers the stop; exit partially fills."""
    d = Driver([lsig(K, at("10:00"))] + list(extra_signals), tmp=tmp, entry_block=entry_block, values=values, **kw)
    d.custom = {(K, at("10:00")): candle(at("10:00"), h=1008.0), (K, at("10:01")): candle(at("10:01"), h=1003.0)}
    for k in (K, K2):
        d.candles(k, "09:15", "10:12")
    q1 = quote(K, at("10:00", 1), asks=((1000.05, 100),), ltt=at("10:00", 0.9))
    d.add(q1)
    d.add(quote(K, at("10:00", 2), asks=((1000.10, 100),), ltt=at("10:00", 1.9)))
    d.add(FeedTick(**{**q1.__dict__, "t_recv": at("10:00", 1.5)}))               # same snapshot re-sent
    # traded at 10:02:00.2, BEFORE 10:01's candle became final (10:02:00.5), received after: below the new stop,
    # above the old one -> must not trigger (never retroactive)
    d.add(FeedTick(key=K, mode="full", t_recv=at("10:02", 0.7), ltp=996.5, ltt=at("10:02", 0.2), ltq=10))
    d.add(trade(K, at("10:02", 5), 997.10))                                         # after activation: triggers
    d.add(trade(K, at("10:02", 10), 997.0))
    if exit_quotes:
        d.add(quote(K, at("10:02", 11), bids=((996.90, 60),), asks=((997.0, 10),), ltt=at("10:02", 10.9)))
        d.add(quote(K, at("10:02", 40), bids=((996.80, 40),), asks=((996.9, 10),), ltt=at("10:02", 39.9)))
    return d


class SessionLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_partial_entry_average_replan_and_risk(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:01", 30))
        s = d.s
        o = s.entries[K]
        self.assertEqual((o.filled, o.state), (100, "cancelled"))              # S5 window expired after 2 fills
        fills = ev(s, "fill_partial", K)
        self.assertEqual([f["data"]["qty"] for f in fills], [50, 50])
        rej = [r for r in ev(s, "fill_rejected", K) if "snapshot already consumed by this order" in r["data"]["reasons"]]
        self.assertEqual(len(rej), 1)                                          # the re-sent snapshot
        p = s.book["positions"][K]
        avg = (1000.05 * 1.0001 * 50 + 1000.10 * 1.0001 * 50) / 100
        self.assertEqual(p["qty"], 100)
        self.assertAlmostEqual(p["entry_price"], avg, places=9)
        plan1 = L.plan_exits(lsig(K, at("10:00")), 1000.05 * 1.0001)
        plan2 = L.plan_exits(lsig(K, at("10:00")), avg)
        self.assertEqual(p["stop"], max(plan1["stop"], plan2["stop"]))         # never loosened
        self.assertEqual(p["target"], plan2["target"])
        stages = [r["data"]["stage"] for r in ev(s, "risk_check", K) if "stage" in r["data"]]
        self.assertEqual(stages, ["entry", "post_fill", "post_fill"])
        cont = [r for r in ev(s, "risk_check", K) if r["data"].get("stage") == "post_fill"]
        self.assertAlmostEqual(cont[-1]["data"]["open_risk"], 100 * (avg - p["stop"]), places=6)
        self.assertEqual([c["data"]["position"]["qty"] for c in cont], [50, 100])
        self.assertAlmostEqual(cont[-1]["data"]["position"]["avg_entry"], avg, places=9)
        # continuation risk (risk.evaluate_continuation) ran before each further fill attempt: the second fill and
        # the re-sent snapshot
        self.assertEqual(len([r for r in s.records if r["event"] == "risk_check" and r["data"].get("kind") == "entry"]), 2)

    def test_u5_activation_and_no_retroactive_trigger(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:02", 4))
        s = d.s
        upd = ev(s, "stop_updated", K)
        trail = [u for u in upd if u["data"].get("source_minute")]
        self.assertEqual([u["data"]["source_minute"][11:16] for u in trail], ["10:01"])     # 10:00 excluded
        self.assertEqual(trail[0]["data"]["t_active"], at("10:02", 0.5).isoformat(timespec="milliseconds"))
        new_stop = trail[0]["data"]["stop_to"]
        old_stop = ev(s, "position_opened", K)[0]["data"]["stop"]
        self.assertTrue(old_stop < 996.5 < new_stop)
        self.assertEqual(ev(s, "exit_triggered", K), [])                       # 996.5 traded before activation
        self.assertEqual(s.book["positions"][K]["stop"], new_stop)             # book stop follows (open risk)
        d.play(until=at("10:02", 12))
        trig = ev(s, "exit_triggered", K)
        self.assertEqual(len(trig), 1)
        self.assertEqual((trig[0]["data"]["ltt"], trig[0]["data"]["level"]),
                         (at("10:02", 5).isoformat(timespec="milliseconds"), new_stop))

    def test_partial_exit_s11_block_and_unresolved(self):
        d = scenario(self.tmp.name, extra_signals=[lsig(K2, at("10:05"))])
        d.play(until=at("10:02", 12))
        s = d.s
        self.assertEqual(s.book["positions"][K]["qty"], 70)                    # 30 of 100 sold at 996.90
        closed = ev(s, "position_closed", K)[0]["data"]
        self.assertEqual((closed["qty"], closed["partial"], closed["remaining_qty"]), (30, True, 70))
        d.play(until=at("10:02", 30))
        self.assertEqual(len(ev(s, "exit_alert", K)), 1)                       # 3 expired 5 s attempts
        self.assertFalse(s.prot.can_enter())
        d.play(until=at("10:02", 41))
        self.assertEqual(s.book["positions"][K]["qty"], 50)                    # exits continue after S11
        d.play(until=at("10:06"))
        rej = [r for r in ev(s, "signal_rejected", K2) if any("entry block active:" in x and "S11" in x
                                                               for x in r["data"]["reasons"])]
        self.assertEqual(len(rej), 1)                                          # new entries blocked
        carry = s.end(at("15:31"))
        self.assertEqual(carry["unresolved"], {K: 50})
        self.assertTrue(carry["s11_active"])
        self.assertEqual(ev(s, "unresolved", K)[-1]["data"]["qty"], 50)
        self.assertFalse(any(r["event"] == "flatten_exit" for r in s.records))
        # realised P&L and charges reconcile exactly with the fills
        tr = s.book["closed"]
        self.assertEqual([t["qty"] for t in tr], [30, 20])
        exit_o = s.prot.exits[K]
        self.assertAlmostEqual(sum(f["charges_increment"] for f in exit_o.fills), exit_o.parent_charges()["total"])
        entry_o = s.entries[K]
        want_entry = CO.order_charges("buy", 100, entry_o.turnover / 100, D, E5["doc"], "execution@5", E5["sha256"])
        self.assertAlmostEqual(sum(f["charges_increment"] for f in entry_o.fills), want_entry["total"])
        self.assertAlmostEqual(s.book["costs_paid"], want_entry["total"] + exit_o.parent_charges()["total"])
        avg = s.book["positions"][K]["entry_price"]
        self.assertAlmostEqual(s.book["realised_gross"], sum((f["price"] - avg) * f["qty"] for f in exit_o.fills))
        self.assertAlmostEqual(sum(t["net_pnl"] for t in tr) - s.book["positions"][K]["entry_costs_open"],
                               s.book["realised_gross"] - s.book["costs_paid"])

    def test_s11_resets_only_after_fresh_prep_checks(self):
        pol = T.load(PAPER, "paper_safety", 4)["doc"]
        ok = {c: True for c in pol["s11_reset"]["required_checks"]}
        carry = {"day": "2026-12-18", "s11_active": True, "states": {},
                 "checks": {c: {"ok": True, "reason": "test"} for c in pol["s11_reset"]["derived_from_previous_session"]
                            if c != "faults_acknowledged"}}
        fa = {"ok": True, "problems": [], "unacknowledged": []}
        self.assertEqual(SS.prepare_session(carry, ok, policy=pol, day=D, faults=fa)["entry_block"], [])
        bad = dict(ok, clock_offset_ok=False)
        prep = SS.prepare_session(carry, bad, policy=pol, day=D, faults=fa)
        self.assertEqual((prep["entry_block"], prep["failed_checks"]), (["S11"], ["clock_offset_ok"]))
        self.assertEqual(SS.prepare_session(carry, {}, policy=pol, day=D, faults=fa)["entry_block"], ["S11"])
        d = Driver([lsig(K, at("10:00"))], tmp=self.tmp.name, entry_block=prep["entry_block"])
        for k in (K, K2):
            d.candles(k, "09:15", "10:01")
        d.play(until=at("10:01", 30))
        self.assertTrue(any("S11" in x for x in ev(d.s, "signal_rejected", K)[0]["data"]["reasons"]))

    def test_journal_replay_reconstructs_state(self):
        d = scenario(self.tmp.name, extra_signals=[lsig(K2, at("10:05"))])
        d.play(until=at("10:06"))
        d.s.end(at("15:31"))
        rp = RP.reconstruct(Path(self.tmp.name) / "journal.jsonl")
        s = d.s
        for oid, o in s.orders.items():
            r = rp["orders"][oid]
            self.assertEqual((r["requested"], r["filled"], r["remaining"], r["fills"]),
                             (o.requested, o.filled, o.remaining, len(o.fills)), oid)
            self.assertAlmostEqual(r["charges"], o.charges_booked)
            self.assertEqual(r["state"], o.state, oid)
        self.assertEqual(set(rp["positions"]), set(s.book["positions"]))
        for k, p in s.book["positions"].items():
            r = rp["positions"][k]
            self.assertEqual(r["qty"], p["qty"])
            self.assertAlmostEqual(r["avg_entry"], p["entry_price"], places=9)
            self.assertEqual((r["stop"], r["target"]), (p["stop"], p["target"]))
            self.assertAlmostEqual(r["entry_costs_open"], p["entry_costs_open"], places=9)
        self.assertAlmostEqual(rp["realised_gross"], s.book["realised_gross"], places=9)
        self.assertAlmostEqual(rp["costs_paid"], s.book["costs_paid"], places=9)
        self.assertEqual([round(c["net_pnl"], 9) for c in rp["closed"]],
                         [round(c["net_pnl"], 9) for c in s.book["closed"]])
        self.assertTrue(rp["s11"])
        self.assertTrue(J.verify(Path(self.tmp.name) / "journal.jsonl")["ok"])
        first = J.read(Path(self.tmp.name) / "journal.jsonl")["records"][0]
        self.assertEqual(first["event"], "session_started")
        self.assertEqual(first["data"]["identity"]["execution"]["ref"], "execution@5")
        self.assertEqual(first["data"]["identity"]["protective_stop_policy"]["ref"], "paper_protection@1")

    def test_no_depth_snapshot_over_consumed(self):
        d = scenario(self.tmp.name)
        d.play(until=at("10:06"))
        dep = d.s.depth
        snaps = {}
        for r in d.s.records:
            if r["event"] in ("fill", "fill_partial"):
                for lv in r["data"]["levels"]:
                    snaps[(r["data"]["snapshot_id"], lv["level"])] = lv["displayed_qty"]
        for (sid, lvl), shown in snaps.items():
            used = sum(v for (k, s, side, l), v in dep.used.items() if s == sid and l == lvl)
            self.assertLessEqual(used, math.floor(0.5 * shown))

    def test_only_mode_a(self):
        with self.assertRaises(SS.SessionError):
            SS.PaperSession(mode="C", day=D, symbols={K: "A"}, strategy_ref="lsrr@4", strategy_folder=REAL,
                            paper_folder=PAPER, source=ScriptedSignals([]), journal_path=Path(self.tmp.name) / "j",
                            run_id="x", start=at("09:00"), tick_size_by_key={K: 0.05}, runtime_dir=Path(self.tmp.name))


# ====================================================================== 5. reconciliation

class StopReconciliationTests(unittest.TestCase):
    def run_cmp(self, bars, finals, trades):
        return RC.compare_stop_models(key=K, entry_price=1000.0, stop=995.0, target=1020.0,
                                      decision=lsig(K, at("10:00")), spec=SPEC, policy=POLICY, bars=bars,
                                      t_final=finals, trades=trades)

    def test_activation_timing_difference_is_counted_and_explained(self):
        bars = [candle(at("10:00"), o=1000.0, h=1000.5, l=999.8), candle(at("10:01"), o=1000.2, h=1003.0, l=1000.1),
                candle(at("10:02"), o=1001.0, h=1001.5, l=997.5, c=1001.0), candle(at("10:03"), o=1001, l=1000.6)]
        finals = {b.start: b.start + timedelta(minutes=1, seconds=12) for b in bars}
        # 10:02: the low 997.5 trades at 10:02:05, before 10:01's candle becomes final at 10:02:12
        trades = [(at("10:00", 30), 1000.0), (at("10:01", 30), 1003.0), (at("10:02", 5), 997.5),
                  (at("10:02", 30), 1001.0), (at("10:03", 30), 1000.6)]
        r = self.run_cmp(bars, finals, trades)
        self.assertEqual(r["historical"]["exit"]["minute"], at("10:02"))       # historical: stop 998.0 hit
        self.assertIsNone(r["live"]["exit"])                                    # live: 995.0 active at 10:02:05
        self.assertEqual(r["unexplained"], 0)
        self.assertEqual(r["counts"], {"activation_timing": 2})                 # stop path + exit
        self.assertIn("never retroactive", RC.__doc__)
        self.assertTrue(all(d["explanation"] for d in r["differences"]))

    def test_entry_minute_difference(self):
        bars = [candle(at("10:00"), o=1000.0, h=1004.0, l=999.9), candle(at("10:01"), o=1001, h=1001.5, l=1000.5),
                candle(at("10:02"), o=1001, h=1001.2, l=998.9)]
        finals = {b.start: b.start + timedelta(minutes=1, seconds=1) for b in bars}
        trades = [(at("10:00", 30), 1004.0), (at("10:01", 30), 1001.0), (at("10:02", 30), 998.9)]
        r = self.run_cmp(bars, finals, trades)
        self.assertEqual(r["unexplained"], 0)
        self.assertIn("entry_minute_excluded", r["counts"])
        self.assertEqual(r["historical"]["exit"]["minute"], at("10:02"))       # stop 999.0 from the entry bar
        self.assertIsNone(r["live"]["exit"])

    def test_identical_when_no_timing_effect(self):
        bars = [candle(at("10:00"), o=1000.0, h=1000.4, l=999.8), candle(at("10:01"), o=1000, h=1000.3, l=994.0)]
        finals = {b.start: b.start + timedelta(minutes=1, seconds=1) for b in bars}
        trades = [(at("10:00", 30), 1000.0), (at("10:01", 30), 994.0)]
        r = self.run_cmp(bars, finals, trades)
        self.assertEqual(r["differences"], [])
        self.assertEqual((r["historical"]["exit"]["minute"], r["live"]["exit"]["minute"]), (at("10:01"), at("10:01")))


if __name__ == "__main__":
    unittest.main()
