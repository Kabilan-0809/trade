"""Upstox Market Data Feed V3 (WebSocket) adapter, P3 (2026-12-22). Observation only: it receives market data and
never sends anything but subscription requests.

The only importer of `websockets` and `protobuf` (pinned in requirements-live.txt; imported lazily so the offline
suite and backtests never need them).

- authorize(client): GET /v3/feed/market-data-feed/authorize -> the single-use wss URI (it carries a one-time code;
  never logged or shown: errors pass through redact()).
- messages(): message classes built at runtime from the official MarketDataFeedV3.proto (SHA-256 pinned below) by a
  strict loader that accepts only the constructs that file uses (no protoc needed). Anything unexpected fails closed.
- decode(frame, t_recv): one FeedResponse -> {"type", "current_ts", "market_info", "ticks": [FeedTick, ...]}.
  An instrument's older I1 candles come first as i1-only ticks, then one tick with ltpc, depth, vtt and the newest
  I1, so the candle builder sees every provider minute in order.
- requests(keys): binary JSON "sub" requests in batches (Upstox requires binary frames).
- stream(...): connect, subscribe (paced), read frames, reconnect with the backoff schedule. Transport, authorize,
  sleep and stop are injected (tests use fakes; no network).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from ... import USER_AGENT
from ...clock import IST
from ...marketdata.models import Candle, DepthLevel, FeedTick
from ...marketdata.provider import ProviderError

PROTO = Path(__file__).resolve().parent / "proto" / "MarketDataFeedV3.proto"
PROTO_SHA256 = "f6c32e37320edb95ed1fe1f67ebeeb6f6a96d4edf5cabe9dd1cecb6a4f0e1e53"   # downloaded 2026-12-22
PROTO_URL = "https://assets.upstox.com/feed/market-data-feed/v3/MarketDataFeed.proto"
AUTHORIZE_PATH = "/v3/feed/market-data-feed/authorize"
FATAL_CODES = {"UDAPI100050", "UDAPI1221"}          # token invalid / static IP required: retrying cannot help


class FeedError(ProviderError):
    pass


class FeedDecodeError(FeedError):
    pass


# ------------------------------------------------------------------ redaction

_SECRET_QS = re.compile(r"(code|requestId|token|access_token)=[^&\s'\"]+", re.I)
_BEARER = re.compile(r"Bearer\s+\S+", re.I)


def redact(msg: str, uri: str | None = None) -> str:
    """Remove the single-use feed URI, its query codes and any bearer token from a message."""
    if uri:
        msg = msg.replace(uri, "<feed-uri>")
    return _BEARER.sub("Bearer <redacted>", _SECRET_QS.sub(r"\1=<redacted>", msg))


def authorize(client) -> str:
    data = client.get(AUTHORIZE_PATH)
    uri = (data or {}).get("authorized_redirect_uri") if isinstance(data, dict) else None
    if not (isinstance(uri, str) and uri.startswith("wss://")):
        raise FeedError("authorize: no wss authorized_redirect_uri in the response")
    return uri


# ------------------------------------------------------------------ proto loader

_SCALARS = {"double": "TYPE_DOUBLE", "int64": "TYPE_INT64", "string": "TYPE_STRING", "bool": "TYPE_BOOL"}
_WRAPPERS = {"google.protobuf.DoubleValue"}
_TOKEN = re.compile(r'[A-Za-z_][\w.]*|\d+|"[^"]*"|[{}<>=;,]')
_CACHE: dict = {}


def _parse(text: str) -> dict:
    text = re.sub(r"//[^\n]*", "", text)
    toks, i = _TOKEN.findall(text), 0
    if "".join(toks) != re.sub(r"\s+", "", text):
        raise FeedError("proto: unsupported syntax")

    def take(expect=None):
        nonlocal i
        if i >= len(toks):
            raise FeedError("proto: unexpected end")
        t = toks[i]
        if expect is not None and t != expect:
            raise FeedError(f"proto: expected {expect!r}, got {t!r}")
        i += 1
        return t

    def field(oneof=None, repeated=False, typ=None):
        typ = typ or take()
        name = take()
        take("=")
        num = int(take())
        take(";")
        return {"name": name, "type": typ, "number": num, "repeated": repeated, "oneof": oneof, "map": None}

    out = {"package": None, "imports": [], "messages": {}, "enums": {}}
    while i < len(toks):
        t = take()
        if t == "syntax":
            take("=")
            if take() != '"proto3"':
                raise FeedError("proto: not proto3")
            take(";")
        elif t == "package":
            out["package"] = take()
            take(";")
        elif t == "import":
            out["imports"].append(take().strip('"'))
            take(";")
        elif t == "enum":
            name, values = take(), []
            take("{")
            while toks[i] != "}":
                v = take()
                take("=")
                values.append((v, int(take())))
                take(";")
            take("}")
            out["enums"][name] = values
        elif t == "message":
            name, fields, oneofs = take(), [], []
            take("{")
            while toks[i] != "}":
                if toks[i] == "oneof":
                    take()
                    oneofs.append(take())
                    take("{")
                    while toks[i] != "}":
                        fields.append(field(oneof=len(oneofs) - 1))
                    take("}")
                elif toks[i] == "map":
                    take()
                    take("<")
                    k = take()
                    take(",")
                    v = take()
                    take(">")
                    f = field(repeated=True, typ="<map>")
                    f["map"] = (k, v)
                    fields.append(f)
                elif toks[i] == "repeated":
                    take()
                    fields.append(field(repeated=True))
                else:
                    fields.append(field())
            take("}")
            out["messages"][name] = {"fields": fields, "oneofs": oneofs}
        else:
            raise FeedError(f"proto: unsupported construct {t!r}")
    if out["imports"] not in ([], ["google/protobuf/wrappers.proto"]) or not out["package"]:
        raise FeedError("proto: unexpected imports or no package")
    return out


def messages() -> dict:
    """{message name: class} from the pinned proto. Raises FeedError if the file changed or cannot be loaded."""
    if "classes" in _CACHE:
        return _CACHE["classes"]
    raw = PROTO.read_bytes()
    if hashlib.sha256(raw).hexdigest() != PROTO_SHA256:
        raise FeedError(f"{PROTO.name}: SHA-256 differs from the pinned file (re-review before use)")
    try:
        from google.protobuf import descriptor_pb2, descriptor_pool, message_factory, wrappers_pb2
    except ImportError:
        raise FeedError("protobuf is not installed: python -m pip install --require-hashes -r "
                        "requirements-live.txt") from None
    spec = _parse(raw.decode("utf-8"))
    pkg = spec["package"]
    F = descriptor_pb2.FieldDescriptorProto
    fd = descriptor_pb2.FileDescriptorProto(name="upstox/MarketDataFeedV3.proto", package=pkg, syntax="proto3",
                                            dependency=["google/protobuf/wrappers.proto"])
    for name, values in spec["enums"].items():
        e = fd.enum_type.add(name=name)
        for v, n in values:
            e.value.add(name=v, number=n)

    def set_type(f, typ):
        if typ in _SCALARS:
            f.type = getattr(F, _SCALARS[typ])
        elif typ in _WRAPPERS:
            f.type, f.type_name = F.TYPE_MESSAGE, "." + typ
        elif typ in spec["enums"]:
            f.type, f.type_name = F.TYPE_ENUM, f".{pkg}.{typ}"
        elif typ in spec["messages"]:
            f.type, f.type_name = F.TYPE_MESSAGE, f".{pkg}.{typ}"
        else:
            raise FeedError(f"proto: unknown type {typ!r}")

    for name, m in spec["messages"].items():
        d = fd.message_type.add(name=name)
        for o in m["oneofs"]:
            d.oneof_decl.add(name=o)
        for f in m["fields"]:
            x = d.field.add(name=f["name"], number=f["number"],
                            label=F.LABEL_REPEATED if f["repeated"] else F.LABEL_OPTIONAL)
            if f["map"]:
                entry = d.nested_type.add(name=f["name"][0].upper() + f["name"][1:] + "Entry")
                entry.options.map_entry = True
                for n, (fname, ftyp) in enumerate((("key", f["map"][0]), ("value", f["map"][1])), start=1):
                    set_type(entry.field.add(name=fname, number=n, label=F.LABEL_OPTIONAL), ftyp)
                x.type, x.type_name = F.TYPE_MESSAGE, f".{pkg}.{name}.{entry.name}"
            else:
                set_type(x, f["type"])
            if f["oneof"] is not None:
                x.oneof_index = f["oneof"]
    pool = descriptor_pool.DescriptorPool()
    pool.AddSerializedFile(wrappers_pb2.DESCRIPTOR.serialized_pb)
    pool.Add(fd)
    classes = {n: message_factory.GetMessageClass(pool.FindMessageTypeByName(f"{pkg}.{n}")) for n in spec["messages"]}
    _CACHE["classes"] = classes
    return classes


# ------------------------------------------------------------------ decode

def _ts(ms: int) -> datetime | None:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone(IST) if ms > 0 else None


def _enum_name(msg, field: str, value: int) -> str:
    v = msg.DESCRIPTOR.fields_by_name[field].enum_type.values_by_number.get(value)
    return v.name if v else str(value)


def _ticks(key: str, f, t_recv: datetime, cur: datetime | None) -> list[FeedTick]:
    which = f.WhichOneof("FeedUnion")
    if which == "ltpc":
        l, ff, mode = f.ltpc, None, "ltpc"
    elif which == "fullFeed":
        u = f.fullFeed.WhichOneof("FullFeedUnion")
        if u is None:
            return []
        ff = getattr(f.fullFeed, u)
        l, mode = ff.ltpc, "full"
    else:
        return []                                       # option greeks: never subscribed
    traded = l.ltt > 0 and l.ltp > 0
    depth, vtt, i1 = (), None, []
    if ff is not None:
        if ff.DESCRIPTOR.name == "MarketFullFeed":
            depth = tuple(DepthLevel(q.bidP or None, int(q.bidQ), q.askP or None, int(q.askQ))
                          for q in ff.marketLevel.bidAskQuote)
            vtt = int(ff.vtt)
        i1 = sorted((o for o in ff.marketOHLC.ohlc if o.interval == "I1" and o.ts > 0), key=lambda o: o.ts)
    candles = [Candle(_ts(o.ts), o.open, o.high, o.low, o.close, int(o.vol), 0.0, 1, False) for o in i1]
    out = [FeedTick(key=key, mode=mode, t_recv=t_recv, i1=c, msg_ts=cur) for c in candles[:-1]]
    out.append(FeedTick(key=key, mode=mode, t_recv=t_recv, ltp=l.ltp if traded else None,
                        ltt=_ts(l.ltt) if traded else None, ltq=int(l.ltq) if traded else None,
                        cp=l.cp or None, vtt=vtt, i1=candles[-1] if candles else None, depth=depth, msg_ts=cur))
    return out


def decode(frame: bytes, t_recv: datetime) -> dict:
    R = messages()["FeedResponse"]
    r = R()
    try:
        r.ParseFromString(frame)
    except Exception as e:                              # google.protobuf.message.DecodeError
        raise FeedDecodeError(f"undecodable frame: {type(e).__name__}") from None
    cur = _ts(r.currentTs)
    out = {"type": _enum_name(r, "type", r.type), "current_ts": cur, "market_info": None, "ticks": []}
    if r.HasField("marketInfo"):
        mi = r.marketInfo
        en = mi.DESCRIPTOR.fields_by_name["segmentStatus"].message_type.fields_by_name["value"].enum_type
        out["market_info"] = {"segment_status": {k: getattr(en.values_by_number.get(v), "name", str(v))
                                                 for k, v in sorted(mi.segmentStatus.items())}}
    for key in sorted(r.feeds):
        out["ticks"] += _ticks(key, r.feeds[key], t_recv, cur)
    return out


# ------------------------------------------------------------------ subscription and stream

def requests(keys: list[str], *, mode: str = "full", per_request: int = 100, method: str = "sub") -> list[bytes]:
    keys = list(keys)
    return [json.dumps({"guid": f"nse-trader-{method}-{n + 1:03d}", "method": method,
                        "data": {"mode": mode, "instrumentKeys": keys[i:i + per_request]}}).encode("utf-8")
            for n, i in enumerate(range(0, len(keys), per_request))]


def ws_connect(uri: str, *, ping_interval: float, ping_timeout: float):
    """The real transport (websockets >= 14 asyncio client). Server pings are answered by the library."""
    try:
        from websockets.asyncio.client import connect
    except ImportError:
        raise FeedError("websockets is not installed: python -m pip install --require-hashes -r "
                        "requirements-live.txt") from None
    return connect(uri, ping_interval=ping_interval, ping_timeout=ping_timeout, open_timeout=15,
                   max_size=2 ** 24, user_agent_header=USER_AGENT)


async def stream(*, authorize_fn: Callable[[], str], connect: Callable, keys: list[str],
                 on_frame: Callable[[bytes], None], on_state: Callable[[str, str | None], None],
                 stop: Callable[[], bool], backoff: list[float], requests_per_second: float,
                 per_request: int, sleep=asyncio.sleep) -> None:
    """Run until stop() is true. States: CONNECTING, SUBSCRIBING, UP, DOWN (with a redacted reason).
    A token or static-IP rejection stops the stream (FeedError); anything else reconnects after the backoff."""
    failures = 0
    while not stop():
        on_state("CONNECTING", None)
        uri = None
        try:
            uri = await asyncio.to_thread(authorize_fn)
            async with connect(uri) as ws:
                on_state("SUBSCRIBING", None)

                async def subscribe() -> None:
                    for req in requests(keys, per_request=per_request):
                        await ws.send(req)
                        await sleep(1.0 / requests_per_second)
                # messages are read while the requests go out: waiting unread they would later look seconds late
                sub, up = asyncio.create_task(subscribe()), False
                await asyncio.sleep(0)
                try:
                    while not stop():
                        if not up and sub.done():
                            sub.result()
                            on_state("UP", None)
                            up, failures = True, 0
                        try:                                                     # stop() checked every second
                            frame = await asyncio.wait_for(ws.recv(), timeout=1.0 if up else 0.1)
                        except asyncio.TimeoutError:
                            continue
                        if isinstance(frame, (bytes, bytearray)):
                            on_frame(bytes(frame))
                finally:
                    sub.cancel()
                    await asyncio.gather(sub, return_exceptions=True)
                reason = "stopped"
        except ProviderError as e:
            if getattr(e, "code", None) in FATAL_CODES or getattr(e, "status", None) == 401:
                on_state("DOWN", redact(str(e), uri))
                raise FeedError(redact(str(e), uri)) from None
            reason = redact(f"{type(e).__name__}: {e}", uri)
        except (OSError, asyncio.TimeoutError) as e:
            reason = redact(f"{type(e).__name__}: {e}", uri)
        except Exception as e:                          # websockets ConnectionClosed / InvalidStatus / InvalidURI
            reason = redact(f"{type(e).__name__}: {e}", uri)
        if stop():
            on_state("STOPPED", None)
            return
        delay = backoff[min(failures, len(backoff) - 1)]
        failures += 1
        on_state("DOWN", f"{reason}; reconnecting in {delay:g} s")
        await sleep(delay)
    on_state("STOPPED", None)
