"""P2: live candle builder and S3 quote qualification (SYNTHETIC feed records, fake times, no network)."""
import ast
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path

from nse_trader.clock import IST
from nse_trader.live import candles as CB
from nse_trader.live import market_state as MS
from nse_trader.marketdata.models import Candle, DepthLevel, FeedTick

DAY = date(2026, 12, 21)
K, K2 = "NSE_EQ|SYNTHAAA", "NSE_EQ|SYNTHBBB"
S3 = {"quote_must_arrive_after_order": True, "require_valid_book": True, "quote_max_age_seconds": 1.0,
      "max_wait_after_order_seconds": 5.0}


def at(hhmm: str, sec: float = 0.0) -> datetime:
    return datetime.combine(DAY, time(int(hhmm[:2]), int(hhmm[3:])), IST) + timedelta(seconds=sec)


def c(hhmm, o=100.0, h=100.5, l=99.5, cl=100.2, v=1000, complete=False):
    return Candle(at(hhmm), o, h, l, cl, v, 0.0, 1, complete)


def i1(key, hhmm, recv, **kw):
    return FeedTick(key=key, mode="full", t_recv=recv, i1=c(hhmm, **kw))


def trade(key, ltt, price, qty, vtt=None, recv=None):
    return FeedTick(key=key, mode="full", t_recv=recv or ltt + timedelta(milliseconds=200), ltp=price, ltt=ltt,
                    ltq=qty, vtt=vtt)


def builder(keys=(K,)):
    return CB.CandleBuilder(day=DAY, keys=keys, deadline_seconds=20)


def kinds(out, kind):
    return [r for r in out if r["kind"] == kind]


class CandleBuilderTests(unittest.TestCase):
    def test_normal_final_when_next_minute_starts(self):
        b = builder()
        out = b.on_tick(trade(K, at("10:00", 10), 100.1, 400))
        out += b.on_tick(i1(K, "10:00", at("10:00", 30)))
        self.assertEqual(kinds(out, "final"), [])                 # not final until the next minute's I1
        out = b.on_tick(i1(K, "10:01", at("10:01", 2), o=100.2, h=100.3, l=100.1, cl=100.2))
        f = kinds(out, "final")
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["minute"], at("10:00"))
        self.assertTrue(f[0]["candle"].complete)
        self.assertEqual(f[0]["provenance"]["validation_status"], "VALIDATED")
        self.assertEqual(f[0]["provenance"]["source"], "feed_I1")
        self.assertEqual(f[0]["provenance"]["tick_volume"], 400)

    def test_last_i1_of_the_minute_is_used(self):
        b = builder()
        b.on_tick(i1(K, "10:00", at("10:00", 20), cl=100.0))
        b.on_tick(i1(K, "10:00", at("10:00", 50), cl=100.4, v=1500))
        f = kinds(b.on_tick(i1(K, "10:01", at("10:01", 1))), "final")[0]
        self.assertEqual((f["candle"].close, f["candle"].volume), (100.4, 1500))

    def test_no_ticks_is_unchecked(self):
        b = builder()
        b.on_tick(i1(K, "10:00", at("10:00", 59)))
        f = kinds(b.on_tick(i1(K, "10:01", at("10:01", 1))), "final")[0]
        self.assertEqual(f["provenance"]["validation_status"], "UNCHECKED_NO_TICKS")

    def test_late_after_20_seconds(self):
        b = builder()
        out = b.advance(at("10:01", 19.999))
        self.assertEqual([r for r in out if r["minute"] == at("10:00")], [])
        out = b.advance(at("10:01", 20))
        self.assertEqual(b.status(K, at("10:00")), "unavailable")
        self.assertTrue(any(r["minute"] == at("10:00") for r in kinds(out, "unavailable")))
        late = b.on_tick(i1(K, "10:00", at("10:01", 25)))
        self.assertEqual(len(kinds(late, "late")), 1)
        self.assertEqual(b.status(K, at("10:00")), "unavailable")          # a late candle never becomes final
        self.assertIsNone(b.blocked(K))

    def test_final_needs_next_minute_before_deadline(self):
        b = builder()
        b.on_tick(i1(K, "10:00", at("10:00", 40)))
        out = b.on_tick(i1(K, "10:01", at("10:01", 21)))       # next minute only after the deadline
        self.assertEqual(b.status(K, at("10:00")), "unavailable")
        self.assertEqual(kinds(out, "final"), [])

    def test_missing_minute_is_unavailable_and_not_filled(self):
        """10:01 never arrives: 10:00 cannot be closed by a later candle before its deadline either, so both
        are unavailable; 10:02 (closed by 10:03) is final; nothing is invented."""
        b = builder()
        b.on_tick(i1(K, "10:00", at("10:00", 40)))
        b.on_tick(i1(K, "10:02", at("10:02", 1)))
        out = b.on_tick(i1(K, "10:03", at("10:03", 1)))
        self.assertEqual([r["minute"] for r in kinds(out, "final")], [at("10:02")])
        self.assertEqual((b.status(K, at("10:00")), b.status(K, at("10:01"))), ("unavailable", "unavailable"))

    def test_invalid_candle_rejected(self):
        b = builder()
        b.on_tick(i1(K, "10:00", at("10:00", 40), h=99.0, l=100.0))
        out = b.on_tick(i1(K, "10:01", at("10:01", 1)))
        u = kinds(out, "unavailable")
        self.assertEqual(len(u), 1)
        self.assertIn("INVALID", u[0]["detail"])

    def test_ticks_outside_range_or_excess_volume_invalid(self):
        for tk, why in ((trade(K, at("10:00", 5), 101.0, 10), "outside"),
                        (trade(K, at("10:00", 5), 100.1, 5000), "tick volume")):
            b = builder()
            b.on_tick(tk)
            b.on_tick(i1(K, "10:00", at("10:00", 50)))
            u = kinds(b.on_tick(i1(K, "10:01", at("10:01", 1))), "unavailable")
            self.assertIn(why, u[0]["detail"])

    def test_conflicting_revision_blocks_instrument(self):
        b = builder()
        b.on_tick(i1(K, "10:00", at("10:00", 40)))
        b.on_tick(i1(K, "10:01", at("10:01", 1)))
        self.assertEqual(b.on_tick(i1(K, "10:00", at("10:01", 3))), [])          # identical repeat ignored
        out = b.on_tick(i1(K, "10:00", at("10:01", 5), cl=100.4))
        self.assertEqual(len(kinds(out, "conflict")), 1)
        self.assertIsNotNone(b.blocked(K))
        self.assertEqual(b.status(K, at("10:00")), "final")                       # the first final value stands

    def test_out_of_order_older_i1(self):
        b = builder()
        b.on_tick(i1(K, "10:05", at("10:05", 30)))
        out = b.on_tick(i1(K, "10:03", at("10:05", 31)))                         # long after its deadline
        self.assertEqual(len(kinds(out, "late")), 1)

    def test_idle_instrument_does_not_finalise_others(self):
        b = builder((K, K2))
        b.on_tick(i1(K, "10:00", at("10:00", 40)))
        b.on_tick(i1(K, "10:01", at("10:01", 1)))
        self.assertEqual(b.status(K, at("10:00")), "final")
        self.assertIsNone(b.status(K2, at("10:00")))
        b.advance(at("10:01", 20))
        self.assertEqual(b.status(K2, at("10:00")), "unavailable")

    def _prev_minute_vtt(self, b, vtt=10_000):
        """09:59: one trade carrying vtt, no provider candle: 09:59 is unavailable at its deadline, but its
        last vtt is the continuity anchor for 10:00."""
        b.on_tick(trade(K, at("09:59", 50), 100.0, 100, vtt=vtt))
        b.advance(at("10:00", 20))
        self.assertEqual(b.status(K, at("09:59")), "unavailable")

    def test_reconstruction_only_with_complete_ticks_and_no_provider_candle(self):
        b = builder()
        self._prev_minute_vtt(b)
        b.on_tick(trade(K, at("10:00", 10), 100.2, 300, vtt=10_300))
        b.on_tick(trade(K, at("10:00", 40), 100.1, 200, vtt=10_500))
        out = b.advance(at("10:01", 20))
        f = [r for r in kinds(out, "final") if r["minute"] == at("10:00")]
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["provenance"]["source"], "tick_reconstructed")
        self.assertEqual((f[0]["candle"].open, f[0]["candle"].high, f[0]["candle"].low, f[0]["candle"].close,
                          f[0]["candle"].volume), (100.2, 100.2, 100.1, 100.1, 500))

    def test_unfinalised_provider_candle_is_never_replaced_by_ticks(self):
        b = builder()
        self._prev_minute_vtt(b)
        b.on_tick(trade(K, at("10:00", 10), 100.2, 300, vtt=10_300))
        b.on_tick(i1(K, "10:00", at("10:00", 30)))
        b.advance(at("10:01", 20))
        self.assertEqual(b.status(K, at("10:00")), "unavailable")

    def test_incomplete_ticks_never_reconstructed(self):
        for ticks in ([trade(K, at("10:00", 10), 100.2, 300, vtt=10_400)],     # vtt +400 vs ltq 300: missed tick
                      [trade(K, at("10:00", 10), 100.2, 300, vtt=None)]):      # no vtt
            b = builder()
            self._prev_minute_vtt(b)
            for tk in ticks:
                b.on_tick(tk)
            b.advance(at("10:01", 20))
            self.assertEqual(b.status(K, at("10:00")), "unavailable")
        b = builder()                                                         # no previous-minute vtt at all
        b.on_tick(trade(K, at("10:00", 10), 100.2, 300, vtt=10_300))
        b.advance(at("10:01", 20))
        self.assertEqual(b.status(K, at("10:00")), "unavailable")
        b = builder()                                                         # gap: 10:00 has no ticks at all
        self._prev_minute_vtt(b)
        b.advance(at("10:01", 20))
        b.on_tick(trade(K, at("10:01", 10), 100.2, 300, vtt=10_300))
        b.advance(at("10:02", 20))
        self.assertEqual(b.status(K, at("10:01")), "unavailable")             # continuity broken by 10:00

    def test_no_reconstruction_while_a_safety_limit_is_active(self):
        b = builder()
        self._prev_minute_vtt(b)
        b.on_tick(trade(K, at("10:00", 10), 100.2, 300, vtt=10_300))
        b.advance(at("10:01", 20), healthy=False)
        self.assertEqual(b.status(K, at("10:00")), "unavailable")

    def test_snapshot_is_never_a_bar(self):
        b = builder()
        b.on_tick(i1(K, "10:00", at("10:00", 40)), snapshot=True)
        b.on_tick(i1(K, "10:01", at("10:01", 1)), snapshot=True)
        self.assertIsNone(b.status(K, at("10:00")))

    def test_clock_skew_uses_local_now_for_deadlines(self):
        """Trade times 30 s behind the local clock do not delay or advance a deadline."""
        b = builder()
        b.on_tick(trade(K, at("10:00", 5), 100.1, 10, recv=at("10:00", 35)))
        b.on_tick(i1(K, "10:00", at("10:00", 50)))
        b.on_tick(i1(K, "10:01", at("10:01", 10)))
        self.assertEqual(b.status(K, at("10:00")), "final")
        b2 = builder()
        b2.on_tick(i1(K, "10:00", at("10:00", 50)))
        b2.on_tick(FeedTick(key=K, mode="full", t_recv=at("10:01", 30), i1=c("10:01")))
        self.assertEqual(b2.status(K, at("10:00")), "unavailable")

    def test_off_grid_and_unknown_key_ignored(self):
        b = builder()
        out = b.on_tick(i1(K, "15:30", at("15:30", 5)))
        self.assertEqual(kinds(out, "ignored")[0]["minute"], at("15:30"))
        out = b.on_tick(i1("NSE_EQ|OTHER", "10:00", at("10:00", 5)))
        self.assertEqual(len(kinds(out, "ignored")), 1)

    def test_window_ready_and_s8(self):
        b = builder((K, K2))
        T = at("10:05")
        for m in ("10:00", "10:01", "10:02", "10:03", "10:04", "10:05"):
            b.on_tick(i1(K, m, at(m, 1)))
        self.assertFalse(b.window_ready(T))
        b.advance(at("10:05", 20))
        self.assertTrue(b.window_ready(T))
        self.assertEqual(b.unavailable_in(T), [K2])

    def test_builder_has_no_rest_or_network_imports(self):
        for mod in ("candles.py", "market_state.py"):
            tree = ast.parse((Path(CB.__file__).parent / mod).read_text(encoding="utf-8"))
            names = set()
            for n in ast.walk(tree):
                if isinstance(n, ast.Import):
                    names |= {a.name for a in n.names}
                elif isinstance(n, ast.ImportFrom):
                    names.add(n.module or "")
            bad = {x for x in names if any(s in x for s in ("brokers", "urllib", "http", "socket", "requests",
                                                              "websocket", "history", "replay"))}
            self.assertEqual(bad, set(), mod)


def quote(recv, bid=100.0, ask=100.05, bq=10, aq=10, msg=None, ltt=None, mode="full"):
    return FeedTick(key=K, mode=mode, t_recv=recv, ltp=bid, ltt=ltt or recv - timedelta(milliseconds=300),
                    depth=(DepthLevel(bid, bq, ask, aq),) if mode == "full" else (), msg_ts=msg)


class QuoteQualificationTests(unittest.TestCase):
    def q(self, tk, order=at("10:05", 1), now=None):
        return MS.qualify(tk, t_order=order, now=now or tk.t_recv, s3=S3, tick_size=0.05)

    def test_valid_quote(self):
        r = self.q(quote(at("10:05", 1.5)))
        self.assertTrue(r["ok"], r["reasons"])

    def test_each_condition(self):
        cases = {
            "before the order": quote(at("10:05", 0.5)),
            "crossed": quote(at("10:05", 2), bid=100.1, ask=100.05),
            "size": quote(at("10:05", 2), bq=0),
            "tick grid": quote(at("10:05", 2), ask=100.07),
            "old": quote(at("10:05", 2), ltt=at("10:05", 0.5)),
            "after the order >": quote(at("10:05", 7)),
            "no order book": quote(at("10:05", 2), mode="ltpc"),
        }
        for why, tk in cases.items():
            r = self.q(tk)
            self.assertFalse(r["ok"], why)
            self.assertTrue(any(why.split()[0] in x for x in r["reasons"]), (why, r["reasons"]))

    def test_age_uses_older_exchange_timestamp_never_receipt(self):
        tk = quote(at("10:05", 2), msg=at("10:05", 1.9), ltt=at("10:04", 59))
        self.assertFalse(self.q(tk)["ok"])                    # ltt is older and > 1 s
        tk = FeedTick(key=K, mode="full", t_recv=at("10:05", 2), depth=(DepthLevel(100.0, 1, 100.05, 1),))
        r = self.q(tk)
        self.assertFalse(r["ok"])
        self.assertTrue(any("no exchange-side timestamp" in x for x in r["reasons"]))

    def test_unknown_tick_size_fails_closed(self):
        r = MS.qualify(quote(at("10:05", 2)), t_order=at("10:05", 1), now=at("10:05", 2), s3=S3, tick_size=None)
        self.assertFalse(r["ok"])

    def test_market_state_keeps_newest(self):
        s = MS.MarketState([K])
        s.update(quote(at("10:05", 2), ltt=at("10:05", 1.8)))
        s.update(quote(at("10:05", 3), bid=99.0, ltt=at("10:05", 1.0)))     # older exchange time arrives later
        self.assertEqual(s.view(K, at("10:05", 3))["bid"], 100.0)
        s.update(FeedTick(key="NSE_EQ|X", mode="ltpc", t_recv=at("10:05", 3)))
        self.assertEqual(s.unknown, {"NSE_EQ|X": 1})
        self.assertFalse(s.view(K2, at("10:05", 3))["available"])


if __name__ == "__main__":
    unittest.main()
