"""P3 Upstox V3 feed adapter and live observation. Offline: protobuf frames built in the test, a fake WebSocket
transport and a fake sleep; no network, no token."""
import asyncio
import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from nse_trader import __main__ as CLI
from nse_trader.brokers.upstox import feed as F
from nse_trader.clock import IST
from nse_trader.live import candles as CB
from nse_trader.live import observe as O
from nse_trader.marketdata.models import Candle, DepthLevel, FeedTick
from nse_trader.marketdata.provider import ProviderError

try:
    import google.protobuf  # noqa: F401
    HAVE_PB = True
except ImportError:
    HAVE_PB = False

DAY = date(2026, 12, 22)


def at(hhmm: str, sec: float = 0.0) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(2026, 12, 22, h, m, tzinfo=IST) + timedelta(seconds=sec)


def ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def frame(build) -> bytes:
    r = F.messages()["FeedResponse"]()
    build(r)
    return r.SerializeToString()


@unittest.skipUnless(HAVE_PB, "protobuf not installed (requirements-live.txt)")
class ProtoAndDecodeTests(unittest.TestCase):
    def test_pinned_proto_loads_and_a_changed_file_is_refused(self):
        self.assertIn("FeedResponse", F.messages())
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "x.proto"
            bad.write_bytes(F.PROTO.read_bytes() + b"\n// changed\n")
            with mock.patch.object(F, "PROTO", bad), mock.patch.dict(F._CACHE, clear=True):
                with self.assertRaises(F.FeedError):
                    F.messages()

    def test_loader_refuses_constructs_it_does_not_know(self):
        for text in ('syntax = "proto2"; package a;', 'syntax = "proto3"; package a; service S {}',
                     'syntax = "proto3"; package a; message M { reserved 2; }',
                     'syntax = "proto3"; package a; import "other.proto";'):
            with self.subTest(text=text), self.assertRaises(F.FeedError):
                F._parse(text)

    def test_equity_full_feed(self):
        def b(r):
            r.type, r.currentTs = 1, ms(at("10:00", 1))
            mf = r.feeds["NSE_EQ|INE002A01018"].fullFeed.marketFF
            mf.ltpc.ltp, mf.ltpc.ltt, mf.ltpc.ltq, mf.ltpc.cp = 1235.0, ms(at("10:00", 0.5)), 7, 1235.5
            mf.vtt = 8_660_628
            for bp, bq, ap, aq in ((1234.9, 10, 1235.0, 12), (1234.8, 5, 0.0, 0)):
                q = mf.marketLevel.bidAskQuote.add()
                q.bidP, q.bidQ, q.askP, q.askQ = bp, bq, ap, aq
            for start, c in ((at("10:00"), 1235.0), (at("09:59"), 1234.0)):   # sent newest first on purpose
                o = mf.marketOHLC.ohlc.add()
                o.interval, o.ts, o.open, o.high, o.low, o.close, o.vol = "I1", ms(start), c, c + 1, c - 1, c, 900
            o = mf.marketOHLC.ohlc.add()
            o.interval, o.ts, o.open = "1d", ms(at("09:15")), 1230.0
        d = F.decode(frame(b), at("10:00", 1.2))
        self.assertEqual((d["type"], d["current_ts"]), ("live_feed", at("10:00", 1)))
        old, t = d["ticks"]
        self.assertEqual((old.i1.start, old.ltp, old.depth), (at("09:59"), None, ()))   # older minute first
        self.assertEqual((t.ltp, t.ltt, t.ltq, t.cp, t.vtt, t.mode), (1235.0, at("10:00", 0.5), 7, 1235.5,
                                                                     8_660_628, "full"))
        self.assertEqual(t.i1, Candle(at("10:00"), 1235.0, 1236.0, 1234.0, 1235.0, 900, 0.0, 1, False))
        self.assertEqual((t.depth[0].bid_price, t.depth[0].bid_qty, t.depth[1].ask_price), (1234.9, 10, None))
        self.assertEqual(t.msg_ts, at("10:00", 1))

    def test_index_ltpc_untraded_and_market_info(self):
        def b(r):
            r.type, r.currentTs = 2, ms(at("09:00"))
            r.marketInfo.segmentStatus["NSE_EQ"] = 0
            r.marketInfo.segmentStatus["NSE_INDEX"] = 2
            ix = r.feeds["NSE_INDEX|Nifty 50"].fullFeed.indexFF
            ix.ltpc.ltp, ix.ltpc.ltt, ix.ltpc.cp = 25465.2, ms(at("08:59")), 25562.55
            r.feeds["NSE_EQ|A"].ltpc.cp = 100.0                                   # no trade yet
        d = F.decode(frame(b), at("09:00", 0.1))
        self.assertEqual(d["type"], "market_info")
        self.assertEqual(d["market_info"], {"segment_status": {"NSE_EQ": "PRE_OPEN_START", "NSE_INDEX": "NORMAL_OPEN"}})
        a, ix = d["ticks"]
        self.assertEqual((a.key, a.mode, a.ltp, a.ltt, a.cp), ("NSE_EQ|A", "ltpc", None, None, 100.0))
        self.assertEqual((ix.ltp, ix.vtt, ix.depth, ix.i1), (25465.2, None, (), None))

    def test_garbage_frame_is_a_decode_error(self):
        with self.assertRaises(F.FeedDecodeError):
            F.decode(b"\xff\xff\xff\xff", at("10:00"))


class RequestTests(unittest.TestCase):
    def test_full_mode_binary_batches(self):
        keys = [f"NSE_EQ|K{i:03d}" for i in range(504)]
        reqs = F.requests(keys, per_request=100)
        self.assertEqual(len(reqs), 6)
        self.assertTrue(all(isinstance(r, bytes) for r in reqs))
        docs = [json.loads(r) for r in reqs]
        self.assertEqual({(d["method"], d["data"]["mode"]) for d in docs}, {("sub", "full")})
        self.assertEqual(sum((d["data"]["instrumentKeys"] for d in docs), []), keys)
        self.assertEqual(len({d["guid"] for d in docs}), 6)

    def test_redaction(self):
        uri = "wss://feed.example/market-data-feed/v3?requestId=r-123&code=SECRET1"
        msg = F.redact(f"failed to open {uri}; also code=SECRET2 and Bearer tok.en", uri)
        for s in ("SECRET1", "SECRET2", "r-123", "tok.en", uri):
            self.assertNotIn(s, msg)


class FakeWS:
    def __init__(self, frames, end):
        self.frames, self.end, self.sent = list(frames), end, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def send(self, b):
        self.sent.append(b)

    async def recv(self):
        if self.frames:
            return self.frames.pop(0)
        raise self.end


class StreamTests(unittest.TestCase):
    def run_stream(self, conns, *, authorize=None, stop_after=None):
        states, frames, sleeps, uris = [], [], [], []
        it = iter(conns)

        def connect(uri):
            uris.append(uri)
            c = next(it)
            if isinstance(c, Exception):
                raise c
            return c

        async def sleep(s):
            sleeps.append(s)

        def stop():
            return len(uris) >= stop_after and states and states[-1][0] == "DOWN"

        coro = F.stream(authorize_fn=authorize or (lambda: f"wss://h/feed?code=C{len(uris)}"), connect=connect,
                        keys=[f"K{i}" for i in range(250)], on_frame=frames.append,
                        on_state=lambda s, r: states.append((s, r)), stop=stop, backoff=[5, 15, 30, 60],
                        requests_per_second=1, per_request=100, sleep=sleep)
        return asyncio.run(coro), states, frames, sleeps, uris

    def test_subscribe_receive_reconnect_backoff_and_reset(self):
        closed = ConnectionError("closed")
        c1, c3 = FakeWS([b"a", "text-ignored", b"b"], closed), FakeWS([b"c"], closed)
        _, states, frames, sleeps, uris = self.run_stream(
            [c1, OSError("refused code=X1"), c3], stop_after=3)
        self.assertEqual(frames, [b"a", b"b", b"c"])
        self.assertEqual([len(json.loads(r)["data"]["instrumentKeys"]) for r in c1.sent], [100, 100, 50])
        self.assertEqual([s for s, _ in states], ["CONNECTING", "SUBSCRIBING", "UP", "DOWN", "CONNECTING", "DOWN",
                                                  "CONNECTING", "SUBSCRIBING", "UP", "DOWN", "STOPPED"])
        self.assertEqual([s for s in sleeps if s != 1.0], [5, 15, 5])            # reset after a successful UP
        self.assertEqual(sleeps.count(1.0), 6)                                   # 1 request per second
        self.assertTrue(all("X1" not in (r or "") and "code=C" not in (r or "") for _, r in states))

    def test_messages_are_read_while_subscribing(self):
        log = []

        class WS(FakeWS):
            async def send(self, b):
                log.append("sent")

            async def recv(self):
                if len(log) < 4:
                    await asyncio.sleep(0.01)
                    return b"x"
                await asyncio.sleep(0.05)
                raise ConnectionError("closed")
        states = []
        asyncio.run(F.stream(
            authorize_fn=lambda: "wss://h", connect=lambda u: WS([], None), keys=[f"K{i}" for i in range(250)],
            on_frame=lambda b: log.append(states[-1]), on_state=lambda s, r: states.append(s),
            stop=lambda: bool(states) and states[-1] == "DOWN", backoff=[0], requests_per_second=20, per_request=100))
        self.assertIn("SUBSCRIBING", log)
        self.assertEqual(states[:2], ["CONNECTING", "SUBSCRIBING"])

    def test_failed_subscription_reconnects(self):
        class WS(FakeWS):
            async def send(self, b):
                raise ConnectionError("send failed")

            async def recv(self):
                await asyncio.sleep(5)
        _, states, *_ = self.run_stream([WS([], None)], stop_after=1)
        self.assertEqual([s for s, _ in states][:3], ["CONNECTING", "SUBSCRIBING", "DOWN"])
        self.assertIn("send failed", states[2][1])

    def test_token_rejection_stops_without_retry(self):
        def bad():
            raise ProviderError("Upstox: invalid token Bearer abc", code="UDAPI100050", status=401)
        with self.assertRaises(F.FeedError) as cm:
            self.run_stream([], authorize=bad, stop_after=99)
        self.assertNotIn("abc", str(cm.exception))


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.inst = {"NSE_EQ|A": {"symbol": "AAA", "kind": "equity"},
                     "NSE_INDEX|Nifty 50": {"symbol": "NIFTY 50", "kind": "index"}}
        self.o = O.Observer(instruments=self.inst, day=DAY, deadline_seconds=20, out_dir=self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def i1(self, m, t, c=100.0, v=50):
        return FeedTick(key="NSE_EQ|A", mode="full", t_recv=t, i1=Candle(at(m), c, c + 1, c - 1, c, v, 0.0, 1, False),
                        msg_ts=t)

    def candles(self):
        return [json.loads(x) for x in (self.tmp / "candles-2026-12-22.jsonl").read_text().splitlines()]

    def test_live_candles_prices_and_status(self):
        self.o.on_state("UP", None, at("09:15", 10))
        self.o.on_decoded({"ticks": [self.i1("09:15", at("09:15", 30), c=100.0)], "market_info": None},
                          at("09:15", 30))
        tick = FeedTick(key="NSE_EQ|A", mode="full", t_recv=at("09:16", 1), ltp=101.0, ltt=at("09:16", 0.5), ltq=5,
                        cp=100.0, vtt=1000, i1=Candle(at("09:16"), 101, 101, 101, 101, 5, 0.0, 1, False),
                        msg_ts=at("09:16", 1))
        self.o.on_decoded({"ticks": [self.i1("09:15", at("09:16", 1), c=100.5), tick],
                           "market_info": {"segment_status": {"NSE_EQ": "NORMAL_OPEN"}}}, at("09:16", 1))
        fin = [c for c in self.candles() if c["kind"] == "final"]
        self.assertEqual(len(fin), 1)
        self.assertEqual((fin[0]["minute"][11:16], fin[0]["close"], fin[0]["source"]), ("09:15", 100.5, "feed_I1"))
        snap = self.o.snapshot(at("09:16", 2))
        row = [r for r in snap["rows"] if r["symbol"] == "AAA"][0]
        self.assertEqual((row["ltp"], row["change_pct"], row["last_candle"]["close"]), (101.0, 1.0, 100.5))
        self.assertEqual(snap["rows"][0]["symbol"], "NIFTY 50")                 # indices first
        self.assertEqual((snap["status"], snap["with_data"], snap["mode"]), ("UP", 1, "observation"))
        self.o.on_state("DOWN", "closed", at("09:17"))                          # not healthy: unavailable at deadline
        self.o.advance(at("09:17", 21))
        self.assertEqual(self.o.cb.status("NSE_EQ|A", at("09:16")), CB.UNAVAILABLE)

    def test_minutes_before_start_are_counted_not_written(self):
        self.o.on_state("UP", None, at("10:00", 30))
        self.assertEqual(self.o.counts["unavailable_before_start"], 2 * 45)
        self.assertFalse((self.tmp / "candles-2026-12-22.jsonl").exists())

    def test_health_log_one_line_per_minute(self):
        self.o.on_state("UP", None, at("10:00", 5))
        self.o.on_decoded({"ticks": [FeedTick(key="NSE_EQ|A", mode="full", t_recv=at("10:00", 6), ltp=101.0,
                                              ltt=at("10:00", 5.5), ltq=1, cp=100.0, msg_ts=at("10:00", 6))],
                           "market_info": {"segment_status": {"NSE_EQ": "NORMAL_OPEN"}}}, at("10:00", 6))
        self.o.advance(at("10:01", 1))
        self.o.advance(at("10:02", 30))
        rows = [json.loads(x) for x in (self.tmp / "health-2026-12-22.jsonl").read_text().splitlines()]
        self.assertEqual([r["minute"][11:16] for r in rows], ["10:00", "10:01"])
        self.assertEqual((rows[0]["frames"], rows[0]["trade_ticks"], rows[0]["no_trade_today"], rows[0]["nse_eq"]),
                         (1, 1, 1, "NORMAL_OPEN"))                     # the index never traded
        self.assertEqual((rows[1].get("frames", 0), rows[1]["no_message_60s"], rows[1]["no_trade_60s"]), (0, 1, 1))

    def test_feed_staleness_and_inactivity_are_separate(self):
        self.o.on_state("UP", None, at("10:00"))
        self.o.on_decoded({"ticks": [FeedTick(key="NSE_EQ|A", mode="full", t_recv=at("10:00", 1), ltp=101.0,
                                              ltt=at("10:00", 0.5), ltq=1, cp=100.0, msg_ts=at("10:00", 1))],
                           "market_info": None}, at("10:00", 1))
        quote_only = FeedTick(key="NSE_EQ|A", mode="full", t_recv=at("10:02", 10), cp=100.0, msg_ts=at("10:02", 10),
                              depth=(DepthLevel(100.9, 5, 101.0, 5),))       # messages keep coming, no trade
        self.o.on_decoded({"ticks": [quote_only], "market_info": None}, at("10:02", 10))
        self.o.advance(at("10:02", 30))
        self.o.advance(at("10:03", 1))
        row = [json.loads(x) for x in (self.tmp / "health-2026-12-22.jsonl").read_text().splitlines()][-1]
        self.assertEqual((row["subscribed"], row["never_received"], row["no_message_60s"], row["no_trade_60s"],
                          row["no_trade_today"]), (2, 1, 0, 1, 1))
        r = [x for x in self.o.rows(at("10:03", 1)) if x["symbol"] == "AAA"][0]
        self.assertEqual((r["recv_age_seconds"], r["trade_age_seconds"]), (51.0, 180.5))
        self.assertNotIn("age_seconds", r)

    def test_run_outcome_recorded(self):
        self.o.on_state("UP", None, at("10:00"))
        self.o.finish("completed", None, at("10:05"))
        s = json.loads((self.tmp / "status.json").read_text())
        self.assertEqual((s["status"], s["outcome"], s["ever_up"]), ("STOPPED", "completed", True))

    def test_feed_run_startup_failure_overwrites_status_with_failed_outcome(self):
        rt = self.tmp / "rt"
        (rt / "live" / "feed").mkdir(parents=True)
        (rt / "live" / "feed" / "status.json").write_text(json.dumps({"day": "2026-12-21", "outcome": "completed"}))
        (rt / "live" / "feed" / "STOP").write_text("old")
        real = CLI.project_paths()
        paths = mock.Mock(root=real.root, universe_dir=real.universe_dir, runtime=rt)
        with mock.patch.object(CLI, "_context", return_value=(paths, {}, {}, [])), \
                mock.patch.dict("os.environ", {"UPSTOX_ACCESS_TOKEN": ""}):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = CLI.main(["feed", "run", "--limit", "2"])
        self.assertEqual(rc, 2)
        s = json.loads((rt / "live" / "feed" / "status.json").read_text())
        self.assertEqual((s["outcome"], s["ever_up"], s["frames"]), ("failed", False, 0))
        self.assertEqual(s["day"], CLI.now_ist().date().isoformat())
        self.assertFalse((rt / "live" / "feed" / "STOP").exists())           # a stale STOP never blocks a start

    def test_status_reader(self):
        self.assertFalse(O.read_status(self.tmp, at("10:00"))["running"])
        self.o.on_state("UP", None, at("10:00"))
        self.assertTrue(O.read_status(self.tmp, at("10:00", 5))["up"])
        stale = O.read_status(self.tmp, at("10:00", 11))
        self.assertEqual((stale["running"], stale["up"]), (False, False))
        self.o.on_state("STOPPED", None, at("10:00", 12))
        self.assertFalse(O.read_status(self.tmp, at("10:00", 13))["running"])

    def test_cli_feed_status_exit_codes(self):
        self.o.on_state("UP", None, at("10:00"))
        paths = mock.Mock(runtime=self.tmp.parent / "rt")
        (paths.runtime / "live").mkdir(parents=True)
        shutil.copytree(self.tmp, paths.runtime / "live" / "feed")
        with mock.patch.object(CLI, "_context", return_value=(paths, {}, {}, [])):
            for now, code in (("2026-12-22 10:00", 0), ("2026-12-22 10:05", 1)):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = CLI.main(["feed", "status", "--summary", "--now", now])
                self.assertEqual(rc, code)
                self.assertNotIn("rows", json.loads(buf.getvalue())["data"])
        shutil.rmtree(paths.runtime, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
