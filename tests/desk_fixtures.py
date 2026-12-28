"""Shared SYNTHETIC driver for the AI desk tests (fake clock, no network)."""
from datetime import timedelta
from pathlib import Path

from nse_trader.desk.session import DeskSession
from nse_trader.marketdata.models import FeedTick
from tests import paper_test_config as PT
from tests.sim_fixtures import REAL
from tests.test_paper_session import D, K, K2, at, candle, quote, trade
from nse_trader.marketdata.models import Candle

S1, S2 = K.split("|")[1], K2.split("|")[1]


def eligible(symbol, price, now):
    return {"eligible": True, "failures": []}


def enter(symbol=S1, *, kind="now", level=None, max_price=1001.0, stop=990.0, target=1020.0, expires="11:00", **kw):
    d = {"action": "enter", "symbol": symbol, "book": "intraday", "setup": "pre_breakout", "reason": "test",
         "attention": "radar", "why_now": "test", "market_context": {"regime": "range"}, "evidence": ["E1"],
         "change_mind": "a close below the stop", "alternatives": ["no trade"],
         "entry": {"type": kind, "max_price": max_price}, "stop": stop, "target": target, "expires_at": expires,
         "thesis": {"expected": "up", "why": "test", "holding": "1 hour", "supporting": ["a"], "opposing": ["b"],
                    "invalidation": "below stop"}}
    if level is not None:
        d["entry"]["level"] = level
    return {**d, **kw}


def simple(action, symbol=S1, **kw):
    return {"action": action, "symbol": symbol, "book": "intraday", "reason": "test", "change_mind": "x",
            "market_context": {"regime": "range"}, "evidence": ["E1"], **kw}


class Desk:
    def __init__(self, tmp, *, keys=(K, K2), elig=eligible, run="desk-test", **kw):
        self.tmp, self.keys = Path(tmp), keys
        paper = PT.make_folder(self.tmp)
        rt = self.tmp / "runtime"
        rt.mkdir(exist_ok=True)
        self.kw = dict(mode="A", day=D, symbols={k: k.split("|")[1] for k in keys}, equities=set(keys),
                       eligibility=elig, strategy_folder=REAL, paper_folder=paper, tick_size_by_key={k: 0.05 for k in keys},
                       journal_path=self.tmp / "journal.jsonl", checkpoint_path=self.tmp / "checkpoint.json",
                       runtime_dir=rt, run_id=run, alert_sinks=[lambda *a: None])
        self.kw.update(kw)
        self.s = DeskSession(start=at("09:00") if "start" not in kw else kw["start"], **{k: v for k, v in
                                                                                       self.kw.items() if k != "start"})
        self.s.connection(True, at("09:00") if "start" not in kw else kw["start"])

    def minutes(self, first, last, keys=None, px=1000.0):
        """Final live candles for every stock from first to last (minute starts), and a trade in each."""
        m = at(first)
        while m <= at(last):
            for sec in (0.5, 59.5):
                for k in keys or self.keys:
                    c = candle(m, o=px)
                    t = m + timedelta(seconds=sec)
                    self.s.feed(FeedTick(key=k, mode="full", t_recv=t, ltp=px, ltt=t - timedelta(milliseconds=100),
                                         i1=Candle(m, c.open, c.high, c.low, c.close, c.volume, 0.0, 1, False)), t)
            m += timedelta(minutes=1)
        self.s.advance(m + timedelta(seconds=5))
        return m + timedelta(seconds=5)

    def quote(self, t, bid=1000.0, ask=1000.05, key=K, qty=4000):
        self.s.feed(quote(key, t, bids=((bid, qty),), asks=((ask, qty),)), t)

    def trade(self, t, px, key=K):
        x = trade(key, t, px)
        self.s.feed(x, x.t_recv)

    def filled(self, **kw):
        """An open position in K: entered 'now' at 10:06:06."""
        now = self.minutes("10:00", "10:05")
        r = self.s.request("D1", enter(**kw), now)
        assert r["accepted"], r
        self.quote(now + timedelta(seconds=1))
        assert K in self.s.book["positions"]
        return now + timedelta(seconds=1)

    def events(self, name):
        return [r for r in self.s.records if r["event"] == name]


__all__ = ["Desk", "D", "K", "K2", "S1", "S2", "at", "enter", "simple", "eligible", "quote", "trade"]
