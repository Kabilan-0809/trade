# Kotak Neo vs Upstox V3 as live market-data provider

Date: 2026-12-23. Status: evaluation only. No code, configuration, dependency or dataset changed; neither broker's
API was contacted. Sources are public documentation, public SDK source and our own repository.

## 1. Recommendation

**Retain Upstox as the only provider for now. Do not switch. Keep Kotak as a documented candidate for a second,
observation-only feed, to be considered after the Upstox feed has been validated in market hours.**

Reasons, in order of weight:

1. **Kotak's live feed has no 1-minute candle.** Our `CandleBuilder` makes a minute final from the provider's own
   1-minute candle (`FeedTick.i1`). Upstox Full mode sends one; no documented SFeed message does. With Kotak, most
   minutes would probably end UNAVAILABLE under our current rules (section 5), so a new candle policy would be needed.
2. **The strategies' history is Upstox data.** A Kotak live feed would be compared with, and warmed up from, another
   provider's candles. That equality is unmeasured, as it still is for Upstox live vs Upstox historical (Q6).
3. **Kotak's feed login yields a full trading session** (TOTP + MPIN). Upstox documents a read-only token for its feed.
4. **Kotak has real advantages** (larger limits, simple decoding, exact integer prices), but none fixes a problem we have
   today at 504 instruments.

**No claim is made about which feed is better in practice.** We have no market-hours evidence for either. Our only
live Upstox feed evidence is the after-close trial of 2026-12-22; for Kotak there is none.

**One useful finding does not involve Kotak:** Upstox's free Analytics Token lasts 1 year, is read-only, and covers
WebSocket and historical data without a static IP [U5]. It could remove the daily-token step (section 8).

### Evidence labels

- **DOC**: stated in official documentation. **SRC**: read in Kotak's official SDK source.
- **USER**: reported by one user on the SDK's public issue tracker; not confirmed by us.
- **LOCAL**: observed in our repository, dataset or trial. **ASSUMED**: our inference; needs a test.

## 2. Side-by-side comparison

### 2.1 Live feed

| Topic | Upstox V3 | Kotak Neo SFeed |
|---|---|---|
| Login | OAuth code, or TOTP + PIN endpoint (DOC [U4]) | API access token, then TOTP login, then MPIN validate (DOC [K2]) |
| Feed credential | Bearer token; GET authorize returns a single-use `wss` URI (LOCAL) | JSON message after connecting: UCC + session `sid` (DOC [K1]); the SDK also sends the trade token (SRC) |
| Credential life | Standard token: until 03:30 IST next day (DOC [U4]). Analytics Token: 1 year, read-only (DOC [U5]) | Session lifetime **not found** in the current docs. Resetting the API token ends all sessions at once (DOC [K6]) |
| Can the credential trade? | Analytics Token: no. Standard token: yes | Yes: "Trade" session. No read-only feed credential found |
| Wire format | Protobuf; requests are JSON in binary frames (DOC [U1]) | JSON text control frames; packed little-endian binary data, several packets per frame (DOC [K1]) |
| Connections | 2 per user (5 with Plus) (DOC [U1]) | 5 per account; a 6th silently drops the oldest (DOC [K3]) |
| Instruments | Full 2,000 alone, 1,500 when modes are combined; LTPC 5,000 (DOC [U1]) | 3,000 in total across all levels (DOC [K1]) |
| Our 504 keys | Fits; 504/504 subscribed after close (LOCAL) | Fits on paper; untested |
| Depth | 5 levels; 30 with Plus, max 50 keys (DOC [U1]) | Touch line 1 level; "Depth" and "Full depth" row counts **not stated** for the feed (REST quotes give 5, DOC [K5]). Full depth is in the SDK guide but not in the protocol guide |
| Order count per level | Not in our decoded model | Yes (DOC [K1]) |
| 1-minute candle in feed | **Yes** (I1 in Full mode; LOCAL, proto) | **No**: day OHLC only (DOC [K1]) |
| Cumulative volume | Yes, `vtt` | Yes, `volume_traded_today` at touch line and depth |
| Indices | Full mode; Nifty 50, Bank and 500 received (LOCAL) | Separate index subscription by exact name; all three names are in Kotak's quotes list (DOC [K5]). No volume field |
| Circuit limits in feed | Not in our decoded model | Yes, upper and lower (DOC [K1]) |
| Market status | `market_info` is the first message (DOC [U1], LOCAL) | Separate `subscribeExchange` (DOC [K3]); an initial status message is not documented |
| Closing auction data | Yes (DOC [U1]) | Yes; two packet sizes in use (SRC) |
| Keep-alive | Server pings when idle (DOC [U1]) | WebSocket ping/pong only (DOC [K1]) |
| Reconnect | Client: new authorize, resubscribe. Built with 5/15/30/60 s backoff; real disconnect **untested** | Client: re-authenticate, resubscribe everything (DOC [K1]) |
| Protocol stability | V3, pinned `.proto`; optional fields added 2026-12-11 (DOC [U3]) | Previous feed deprecated 2026-09-15 (DOC [K7]); SFeed reconnect bugs fixed as late as 2026-12-21 (DOC [K8]) |

### 2.2 Historical and instrument data

| Topic | Upstox V3 | Kotak Neo |
|---|---|---|
| 1-minute history | From January 2022 (DOC [U2]) | Start date **not documented**. One user obtained October 2025 minutes (USER [K10]) |
| Range per 1-minute request | 1 month (DOC [U2]) | 30 days (DOC [K4]) |
| Range per daily request | 10 years, from 2000 (DOC [U2]) | 180 days (DOC [K4]) |
| Today's candles | Separate intraday endpoint | Same endpoint; end date may be today (DOC [K4]) |
| Rate limit | 50/s, 500/min, 2,000 per 30 min (DOC [U6]) | FAQ: 10/s across APIs (DOC [K6]); quotes: 25/s (DOC [K5]); historical: no figure given. One user measured about 1/s (USER [K9]) |
| 504 instruments, today's minutes | About 1 min at 500/min (calculated) | About 8.4 min at 1/s, 12.6 min at 1.5 s spacing (calculated from USER) |
| Delisted instruments | We hold a dataset with recorded exceptions | Not returned (DOC [K4]) |
| Weekend special sessions | Present in our dataset, e.g. 70 bars for FINCABLES on 2026-11-08 (LOCAL) | No 1-minute candles for 2026-11-08 or 2026-02-01; user says Kotak confirmed this for Muhurat (USER [K10]) |
| Forming / late candles | Final vs live equality unmeasured (Q6) | One user saw NSE **F&O** minutes lag about 5 min on 2026-12-23, padded with the previous close and zero volume (USER [K11]). Cash equity not reported |
| Split / bonus adjustment | Undocumented; measured in our 20-stock pilot (LOCAL) | Not found in the docs |
| Timestamps | ISO 8601, `+05:30` | ISO 8601, `+0530` (checked: parses on our Python 3.11) |
| Instrument key | `NSE_EQ\|<ISIN>` | `nse_cm\|<pSymbol>`, a numeric token |
| Mapping route | Existing keys | Scrip-master CSV has `pISIN`, `pGroup`, `pTrdSymbol` (DOC [K5]); join on ISIN **and** series, since one ISIN has several rows |
| Instrument file | Public JSON, about 06:00 daily | Dated CSV links from an endpoint needing the API token |
| Quotes per request | 500 (DOC [U6]) | 50 (DOC [K5]) |
| Static IP | Not needed for quotes, history or WebSocket with the Analytics Token (DOC [U5]) | Enforced only for order APIs; data and WebSocket exempt (DOC [K12]) |

## 3. Kotak's Python SDK

`kotakneoapi` 3.0.15 (2026-12-21), MIT licence [K8, K13].

| Check | Result |
|---|---|
| Python | Requires 3.11 to 3.15; we run 3.11.0. **Compatible** |
| `websockets` | Requires 12 or later; our pin 15.0.1 satisfies it |
| Dependencies | 11 direct: numpy, pandas, PyJWT, httpx, websocket-client, structlog, tenacity, python-decouple, pyotp, websockets, pydantic. Installing would add python-decouple and pyotp and **upgrade websocket-client** (1.8.0 here; 1.9.0 or later needed) |
| Project rule | Conflicts with "standard library only unless agreed" |
| Order code | Same client object can place, modify and cancel orders. Conflicts with our no-order-code principle; `test_no_order_code` scans only our files and would not notice it |

**Compatible, but not recommended.** The protocol is public and fixed-layout, so the standard library's `struct` plus the
`websockets` package we already pin are enough. SDK behaviours that would hurt us (SRC unless noted):

- It holds back ticks while a subscription acknowledgement is pending (up to 5 s) and keeps only the latest one. Kotak's
  own source says not to rely on that window for tick-by-tick volume.
- Reconnect is 5 attempts at a fixed 5 s, then the stream ends. Our policy keeps retrying with backoff.
- Internal message queue has no size limit.
- A missing price divider silently becomes 100. We should refuse instead.

**Kotak's documentation and SDK disagree in places,** so a custom decoder must settle each one with real frames:

| Point | Protocol guide [K1] | SDK source |
|---|---|---|
| Code 1119 | Does not indicate login success | Accepted as success |
| Mini touch line `close_price` | Not scaled | Divided by the divider |
| Symbol in acknowledgement | Nested under `data` | Read from a top-level `trading_symbols` |
| Full depth (level 16) | Absent | Supported |

## 4. What our adapter would need

### 4.1 What is already broker-neutral

`FeedTick`, `DepthLevel`, `Candle`, `Quote`, `Health` (`marketdata/models.py`), the `MarketDataProvider` interface,
`MarketState`, `RateLimiter`/`Backoff` and the Observer's inputs (`on_state`, `on_decoded`).

### 4.2 Upstox-specific points outside `brokers/upstox/`

| Where | Coupling |
|---|---|
| `config.py` `market_data_settings` | Rejects any provider but `upstox` |
| `marketdata/factory.py` | Builds only the Upstox provider |
| `__main__.py` `cmd_feed`, `feed_instruments` | Imports the Upstox client and feed directly |
| `live/observe.py` `snapshot` | Hard-codes `upstox_v3_websocket` |
| `live/candles.py` | Finality depends on the provider's 1-minute candle |
| `marketdata/provenance.py`, `verification.py` | List only `upstox` as a real provider |
| `marketdata/ratelimit.py` | Default limits are Upstox's |
| `strategy/spec.py` `PREV_CLOSE_BASES` | Only `upstox_daily_close`. A **locked strategy decision**, not an adapter detail |
| `acquisition.py`, `qualification.py`, `datasets.py`, `scanner/restrictions.py`, MIS and calendar | Upstox data sources. Should **stay** Upstox under any option |
| `ui/api/trader_api/bridge.py` | Handles only `UPSTOX_ACCESS_TOKEN` |
| `tools/feed_validation.py` | REST comparison is Upstox-only |

### 4.3 Proposed files (not created)

| File | Interface |
|---|---|
| `nse_trader/brokers/kotak/__init__.py` | - |
| `nse_trader/brokers/kotak/client.py` | `KotakClient.from_env(limiter=, backoff=)`, `get(path, params=None)`. GET only. Reads the access token, base URL and session values from environment variables; error text redacted |
| `nse_trader/brokers/kotak/instruments.py` | `load(path)`, `key_map(rows, universe) -> ({canonical_key: "nse_cm\|token"}, unmapped)`. Joins ISIN + series; ambiguity = unmapped, never guessed |
| `nse_trader/brokers/kotak/marketdata.py` | `KotakMarketData(MarketDataProvider)`: `health`, `quotes`, `intraday_candles`, `historical_candles`, `daily_candles` |
| `nse_trader/brokers/kotak/feed.py` | `auth_frame(session)`, `parse_auth(text) -> dividers`, `requests(tokens, level)`, `split(frame)`, `decode(frame, t_recv, dividers, key_map) -> {"type", "current_ts", "market_info", "ticks"}`, `stream(...)` |
| `tests/test_kotak_feed.py`, `tests/test_kotak_marketdata.py` | Offline: Kotak's published worked example, synthetic packets, truncated batch, missing divider refused, wrong auth code, redaction, mapping ambiguity |

Existing files that would change: `config.py`, `marketdata/factory.py`, `marketdata/provenance.py`, `verification.py`,
`live/observe.py` (provider name as an argument), `__main__.py` (`feed run --provider`), `tests/test_no_order_code.py`
(apply the GET-only check to `brokers/kotak`), and the capability and architecture documents.

Design rules for that work:

- **Canonical key stays `NSE_EQ|<ISIN>`** everywhere above the adapter; Kotak tokens never leave `brokers/kotak/`.
- **Login stays outside the engine.** It needs POST requests with TOTP and MPIN. The user would log in separately and set
  only session values. How to do that conveniently is an open question.
- `stream()` is not directly reusable: Upstox authorises before connecting and sends binary requests; Kotak authenticates
  after connecting and sends text. Start with a separate Kotak `stream` using the same state names and callbacks. Merge
  only if real duplication appears.

## 5. Can both feeds share the same tick and candle interfaces?

**Ticks: yes, with stated differences. Candles: the data type yes, the finality rule no.**

| `FeedTick` field | Kotak source (touch line or depth) | Note |
|---|---|---|
| `ltp`, `ltq`, `vtt` | `last_traded_price`, `last_trade_qty`, `volume_traded_today` | Direct |
| `ltt` | `last_trade_time` | Unit undocumented; see section 6 |
| `cp` | `close_price` | Documented as previous close only for indices; ASSUMED for stocks |
| `depth` | bid and ask rows | Order counts would be dropped |
| `i1` | none | **Always empty** |
| `msg_ts` | `last_update_time` | No message send time exists; meaning ASSUMED |

**Why candles are the blocker.** Without `i1`, `CandleBuilder` can only rebuild a minute from ticks, and only when the
trade quantities received add up exactly to the rise in cumulative volume. One missed or merged trade makes the minute
UNAVAILABLE. Neither broker documents that every trade is delivered, so active stocks would probably fail often
(ASSUMED; measurable in one session). Options, each a decision for you:

| Option | Problem |
|---|---|
| A. Keep today's rule | Safe, but probably very few usable minutes |
| B. Accept candles built from sampled ticks | Volume from `vtt` can be good; open, high, low and close can be wrong. Weakens a data-quality rule |
| C. Poll Kotak's 1-minute history | At about 1 request/s, 504 instruments take over 8 minutes per pass. Not viable for the universe |
| D. Upstox candles, Kotak ticks as a cross-check | Keeps the current rules. The only option that adds evidence without loosening anything |

A Kotak source must also be labelled separately in provenance; candles from two providers must never be mixed in a series.

## 6. Practical risks

| Risk | Upstox | Kotak |
|---|---|---|
| Token expiry | Standard token ends 03:30 IST; expiry during a run untested | Session lifetime not found. Kotak's order-stream guide says token expiry ends that connection [K14]; SFeed behaviour undocumented. TOTP + MPIN cannot be repeated unattended without storing secrets |
| Credential exposure | Smaller with the read-only Analytics Token | Larger: a leaked session can trade |
| IP whitelisting | Not needed for market data [U5]. Our profile call did return a static-IP error (LOCAL) | Not needed for data; needed for orders [K12] |
| Tick timestamps | Milliseconds | "Opaque" epoch per the guide. The guide's sample value and an SDK placeholder both fit **Unix seconds** (calculated); not confirmed on real data |
| Effect of 1 s resolution | None | Our rule S3 accepts quotes at most 1 s old, so whole-second times could make good quotes look up to 1 s older and be rejected. S3 must not be loosened to fit |
| Epoch base | One base seen | Kotak needs a 315,511,200 s offset for NSE F&O expiries, so different bases exist in its data. Validate every timestamp against the receipt time |
| Price scaling | Decimal values (`double`) | Integers with a per-exchange divider (100 for NSE cash). Exact, but a wrong divider corrupts every price: refuse if missing, cross-check against a REST quote |
| Missing ticks | No sequence number in our decoded data; detectable only through volume | `seq_no` exists but is "informational" and one byte. Same volume check applies |
| Live vs historical candles | Q6 unmeasured | Same question, plus candles would be ours, not the provider's |
| Zero-volume minutes | Q5 unresolved | Padding seen once in F&O [K11]: a zero-volume flat bar might be a placeholder, not a quiet minute |
| Connection loss | 2-connection limit | An extra login or script can silently displace our oldest connection |
| SDK or protocol churn | Pinned `.proto` | Six SDK releases listed from August to December; no machine-readable schema to pin |

## 7. Advantages and disadvantages of adding Kotak

**Advantages:** independent source to detect wrong or missing Upstox data; more instruments and connections; simple binary
format needing no protobuf; exact integer prices; order counts and circuit limits in the feed; history, quotes and
instrument files need only the API token, though the REST guide takes the base URL from the login response (DOC [K4, K5]).

**Disadvantages:** no 1-minute candle; history depth and historical rate limit not documented; weekend special sessions
missing at 1 minute; whole-second timestamps (probable); trading-capable session; daily TOTP + MPIN step likely; new
key mapping; second adapter to maintain; no evidence from us of any kind.

| Option | Verdict |
|---|---|
| Retain Upstox | **Recommended now** |
| Switch to Kotak | **Rejected on current evidence**: needs a new candle policy and breaks the link with our Upstox history |
| Support both | **Later, observation only**, using option D, if Upstox validation shows a gap a second source would close |

## 8. Unresolved questions and next steps

**Kotak: ask support@kotakneo.com or test**

1. How long do the session and the API token last? Does an open SFeed connection survive session expiry?
2. Is there a read-only credential for SFeed?
3. Units and time zone of `last_trade_time` and `last_update_time`?
4. Is every trade delivered, or are updates merged? At what rate?
5. Number of rows at Depth and Full depth?
6. How far back do 1-minute candles go, and what is the historical rate limit?
7. When is a historical minute final? Are padded minutes marked? Are prices adjusted for splits and bonuses?
8. Do the terms allow local storage and automated research use? Not reviewed here.

**Upstox: still open**

9. Everything in market hours: tick rate, candle timing and revisions, Q5, Q6, reconnect, token expiry.
10. Does the Analytics Token work with our authorize call? DOC says WebSocket is covered. Untested.

**Suggested order**

1. Create an Upstox Analytics Token yourself and use it as `UPSTOX_ACCESS_TOKEN` when you next run the feed. Declare it with
   `UPSTOX_TOKEN_TYPE=ANALYTICS` (supported since 2026-12-23; setup in `SYSTEM_CAPABILITIES.md` section 7).
2. Run the postponed Upstox market-hours validation.
3. Decide on Kotak only after that report. If pursued, begin with a short observation-only trial of a few instruments
   beside Upstox, answering questions 3, 4 and 5 before any adapter is integrated.

## 9. Sources

Read 2026-12-23. Kotak's documentation is on the `main` branch and may change.

**Kotak**
- [K1] [SFeed protocol guide](https://github.com/Kotak-Neo/Kotak-Neo/blob/main/docs/market-data-apis/websocket.md)
- [K2] [Authentication](https://github.com/Kotak-Neo/Kotak-Neo/blob/main/docs/authentication.md)
- [K3] [SDK SFeed guide](https://github.com/Kotak-Neo/kotak-neo-python/blob/main/docs/guides/websocket.md)
- [K4] Historical data: [REST](https://github.com/Kotak-Neo/Kotak-Neo/blob/main/docs/market-data-apis/historical-data.md), [SDK](https://github.com/Kotak-Neo/kotak-neo-python/blob/main/docs/functions/market_data/historical_data.md)
- [K5] Quotes: [REST](https://github.com/Kotak-Neo/Kotak-Neo/blob/main/docs/market-data-apis/quotes.md), [SDK](https://github.com/Kotak-Neo/kotak-neo-python/blob/main/docs/functions/market_data/quotes.md); [instruments](https://github.com/Kotak-Neo/Kotak-Neo/blob/main/docs/market-data-apis/instruments.md); [scrip search](https://github.com/Kotak-Neo/kotak-neo-python/blob/main/docs/functions/market_data/search_scrip.md)
- [K6] [Troubleshooting and FAQ](https://github.com/Kotak-Neo/Kotak-Neo/blob/main/docs/troubleshooting.md)
- [K7] [Feed migration notice](https://www.kotakneo.com/bulletins/trade-api-market-feed-migration-15-september-2026/)
- [K8] [SDK changelog](https://github.com/Kotak-Neo/kotak-neo-python/blob/main/CHANGELOG.md)
- [K9] [Issue 35: historical rate limit](https://github.com/Kotak-Neo/kotak-neo-python/issues/35) (user report)
- [K10] [Issue 60: weekend sessions](https://github.com/Kotak-Neo/kotak-neo-python/issues/60) (user report)
- [K11] [Issue 71: lagging F&O minutes](https://github.com/Kotak-Neo/kotak-neo-python/issues/71) (user report)
- [K12] [Static IP rules](https://www.kotakneo.com/platform/kotak-neo-trade-api/static-ip-details/)
- [K13] SDK: [pyproject.toml](https://github.com/Kotak-Neo/kotak-neo-python/blob/main/pyproject.toml), [feed source](https://github.com/Kotak-Neo/kotak-neo-python/tree/main/neo_api_client/websocket/feed)
- [K14] [Order streaming guide](https://github.com/Kotak-Neo/Kotak-Neo/blob/main/docs/order-position-streaming-api.md)

**Upstox**
- [U1] [Market Data Feed V3](https://upstox.com/developer/api-documentation/v3/get-market-data-feed/)
- [U2] [Historical candles V3](https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/), [intraday candles V3](https://upstox.com/developer/api-documentation/v3/get-intra-day-candle-data/)
- [U3] [Closing auction and feed field changes](https://upstox.com/developer/api-documentation/announcements/cas-expiry-settlement-changes/)
- [U4] [Get Token](https://upstox.com/developer/api-documentation/get-token/)
- [U5] [Analytics Token](https://upstox.com/developer/api-documentation/analytics-token/)
- [U6] [Rate limits](https://upstox.com/developer/api-documentation/rate-limiting/)
