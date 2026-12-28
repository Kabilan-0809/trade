# Paper-trading engine: design (architecture approved, not implemented)

Status: **design only. Nothing in this document is implemented.** No code,
configuration, approval or runtime state described here exists yet.
- 2026-12-15: first draft.
- 2026-12-15: the user approved the overall architecture with decisions D1-D7
  and D9 as amended in section 12.
- 2026-12-15: the user approved D8 (section 8) with modifications, and
  approved the former open questions Q1-Q3 as decisions D10-D12.
- 2026-12-15: the user approved D13 (valuation ladder; was Q15), D14 (cash
  equities only; F&O out of scope) and D15 (critical system faults). Open
  parameter values stay unset.
- 2026-12-15: the user approved D16 (fault containment; was Q18), D17
  (recovery; was Q19) and D18 (monitoring independence, durable fault
  recording), and reframed Q9 (dynamic operating range, kept open). Open
  questions: Q4-Q17, Q20, Q21 (section 13).
The approved decisions are also recorded in `docs/ARCHITECTURE.md` (section 3g).
Each phase updates `SYSTEM_CAPABILITIES.md` only when it is built and tested.

> **PROJECT DEPENDENCY: paper-trading activation is blocked until this is resolved.**
> The historical in-sample baseline `baseline-is-20261212` was still running
> when this was written. A mid-run checkpoint (2026-12-15, 402 of 726
> momentum_continuation sessions, interim and unreviewed) showed:
> - the momentum book at about ₹47,000 from ₹10,00,000;
> - gross trade P&L about −₹5.95 lakh and costs about ₹3.57 lakh;
> - the daily-loss halt active in 292 sessions;
> - **27 recorded risk-limit breaches**.
>
> After the run completes, both the result and the risk behaviour (how losses
> of this size accumulated under a 0.25 %/trade, 1 %/day design, and what each
> breach was) must be investigated and reviewed with the user.
> **No mode activation for paper trading (Mode C) until that review is done.**
> Offline implementation phases and live observation (Mode B) are not paper
> trading. Mode B still needs its own approval (D1).

Phase gate (ARCHITECTURE.md section 4, unchanged): paper trading with simulated
fills (Mode C) follows "a strategy with out-of-sample evidence after costs".
Building the engine and running live observation (Mode B) can happen earlier;
switching on paper fills for a strategy that has not passed that gate needs the
user's explicit decision, recorded with the reason.

---

## 1. Goals and non-goals

Goals
- Run the **same** strategy, indicator, risk, fill, cost and slippage code that
  the backtester runs, on live Upstox market data, with simulated orders only.
- Make every live session reproducible offline: the finalised bars a paper
  session used are recorded, and replaying them in Mode A must reproduce the
  paper session's decisions exactly (section 5.10, parity).
- Measure the live pipeline (latency, missed bars, recovery) so paper results
  can be judged against the backtest honestly.

Non-goals
- No real orders, no order-placement endpoint, no broker order code of any kind.
- No new strategy logic, indicator logic, sizing, risk limits, cost or slippage
  rules. Anything that would change them is a new versioned spec, decided
  separately.
- No live trading path. Live mode stays refused in config, simulator and CLI.

## 2. Principles (apply to every component)

1. **One implementation.** The paper engine is an adapter that feeds live
   finalised bars into the existing simulator. It never re-implements a rule.
2. **Closed bars only.** Signals use completed 5-minute bars; fills and stops use
   completed 1-minute bars. A bar is used only after it is *finalised* (5.2).
3. **Fail closed.** Missing, stale, late, conflicting or unverified data means no
   new entries for the affected instrument (or for all, when the feed is down).
   Exits are never blocked by data checks; they wait for the next valid bar.
4. **Claude is not in the trade path.** The engine process runs, sizes, fills and
   protects positions without Claude. Claude reads, explains and can only make
   the system *safer* (kill switch), never looser.
5. **Durable state in `runtime/`**, atomic writes with SHA-256 (existing
   `portfolio/store.write_checked`), an append-only hash-chained journal.
6. **Every time is IST** via `nse_trader.clock`; every command accepts `--now`.
7. **Every number labelled**: `LIVE OBSERVATION`, `PAPER (simulated)`,
   `HISTORICAL REPLAY`, plus the existing assumption labels (costs unverified,
   liquidity fallback, circuit basis).

## 3. Architecture overview

```
 Upstox WebSocket (V3, protobuf)            Upstox REST (existing adapter)
          |                                     | (pre-open prep, post-market reconciliation
          |                                     |  only; never feeds live decisions, D2)
          v                                     v
 [1] FeedConnection ── decoded ticks ──> [2] CandleBuilder (1-min, finalisation)
      (reconnect, health)                       |  finalised 1-min bars (+ provenance)
                                                v
                         BarRecorder + QuoteRecorder (append-only, hash-chained)
                                                |
                                                v
             [3..9] existing Simulator (paper mode), fed incrementally
               derive() 5-min ─> StrategySignals (rank_universe, momentum/reversal)
               ─> risk.allocate / evaluate_entry ─> fills.py + costs.py ─> book.py
               stops/targets/time exits/15:10 square-off, daily loss, KILL
                                                |
                         checkpoint per minute  |  journal events
                                                v
            runtime/paper/<YYYY-MM-DD>/<run-id>/  (state, bars, journal, metrics)
                                                |
                     read-only CLI (`paper status|journal|metrics|report`)
                                                |
                    UI API (allowlisted, GET only)  +  Claude ticks (read-only)
```

One engine process per session day (`python -m nse_trader paper run ...`),
started by the user or by a Claude tick, never by the UI.

## 4. Reuse map (what exists, what is new)

| Need | Existing code reused unchanged | New code (thin) |
| --- | --- | --- |
| Strategy decisions | `simulator/signals.StrategySignals` → `strategy/momentum.py`, `strategy/reversal.py`, `strategy/common.rank_universe`, `rank_candidates` | none |
| Indicators | `indicators.py` via `common.indicators_at` | none |
| 5-min bars | `marketdata/datasets.derive` (same derivation as the backtest; partial buckets marked incomplete) | none |
| Feed validation (duplicates, out of order, invalid OHLC, off-grid) | `simulator/engine.validate_feed` | incremental entry point (5.3) |
| Fills, slippage | `execution/fills.py` (`adverse`, `scenario_bps`, stop/target rules) | quote-based achievable fill function and the paper spec `execution@5` (D4; drafted as `execution@3`, see 5.6); historical specs unchanged |
| Costs | `execution/costs.order_charges` (execution@2 schedule) | none |
| Book, P&L, halts, intent ids | `portfolio/book.py` | none |
| Risk gate, sizing, daily loss, KILL | `portfolio/risk.py`, `book.check_daily_loss`, `risk.kill_switch_active` | none |
| Persistence | `portfolio/store.write_checked/read_checked`, `simulator/engine.save_run/load_run` | paper run folder layout |
| Previous close | `strategy/common.previous_close` | pre-open preparation step |
| Lookback window / history | `window.py`, `marketdata/history.py` | none |
| Eligibility evidence | `scanner/restrictions.py`, `brokers/upstox/mis.py`, `reference/limits.py` | dated "today" evidence file |
| Clock, calendar, token expiry | `clock.py`, `brokers/upstox/marketdata.token_expiry` | none |
| REST candles / quotes | `brokers/upstox/marketdata.UpstoxMarketData` (pre-open preparation and post-market reconciliation only, never live decisions, D2) | none |
| Metrics | `backtest/metrics.py` | latency metrics (section 8) |
| Stage-5 scanner | `scanner/scan.py` (display/diagnostics only, see 5.4) | none |
| WebSocket feed | — | **new**: `brokers/upstox/feed.py` (transport + protobuf decoding) |
| Candle construction | — | **new**: `live/candles.py` (pure) |
| Session runner | — | **new**: `live/runner.py` (wires feed → builder → simulator) |
| Mode approvals | — | **new**: `live/approvals.py` |

Broker-specific code (WebSocket, protobuf) stays in `nse_trader/brokers/upstox/`
and returns the normalised `Candle` / `Quote` models (CLAUDE.md rule).

## 5. Components

### 5.1 Upstox WebSocket connection and reconnection

Facts from the official V3 feed docs (read 2026-12-15; **not verified live**):
- Authorize: the V3 authorize endpoint (`GET .../feed/market-data-feed/authorize`) with `Authorization:
  Bearer <token>` returns `authorized_redirect_uri` (`wss://...`) whose `code`
  is single-use. Every (re)connect needs a fresh authorize call.
- Server messages are protobuf (`MarketDataFeed.proto` V3, published by
  Upstox; **not yet read** — it must be downloaded by the user or with their
  approval, pinned by SHA-256 and stored in the repo).
- Client requests are JSON `{"guid", "method": "sub"|"unsub"|"change_mode",
  "data": {"mode", "instrumentKeys"}}` sent as **binary** frames.
- First message `market_info` (segment status), then a snapshot `live_feed`,
  then live `live_feed` updates. Server sends WebSocket pings when idle.
- Limits (standard account): 2 connections per user; `full` mode 2,000 keys
  per category; `ltpc` 5,000. The universe (501 equities + 3 indices) fits in
  **one** `full`-mode connection.
- Token expires at the next 03:30 IST (existing `token_expiry`). Not stated in
  the feed docs whether an open socket survives expiry; treated as unknown.

Design
- `FeedConnection` (Upstox-specific) owns: authorize → connect → subscribe
  (`full` mode, all universe keys + NIFTY 50/500 indices) → read loop → decode →
  hand normalised tick records to the candle builder with `t_recv` (local IST
  wall clock and a monotonic counter).
- **Transport is injected.** Tests use a fake transport replaying recorded or
  synthetic frames; no test touches the network (CLAUDE.md).
- States: `DISCONNECTED → AUTHORIZING → CONNECTING → SUBSCRIBING → STREAMING →
  DEGRADED → RECONNECTING`, every transition journalled.
- **Connection health (S2, approved as amended).** Health comes only from
  the connection and documented protocol behaviour, never from how often a
  stock or index trades:
  - the socket state;
  - WebSocket ping/pong;
  - close and error frames;
  - the feed's `market_info` segment status.

  A quiet market (a connected, healthy socket with few or no ticks) is **not**
  a fault. A disconnected or unresponsive connection is. Section 8 (S2) gives
  the exact rule. While the connection is DOWN there are no new entries; it
  becomes healthy again only after the S2 recovery period.
- A connection that stays up but stops delivering data does not need a tick
  frequency assumption to be caught: no candles finalise, S1 makes them
  unavailable, and S8 blocks the decision window.
- **Reconnection (O8, approved as clarified).**
  - Exponential backoff 1, 2, 4, 8, 16, 30 s, capped at 30 s, with ±20 %
    jitter.
  - A new authorize call on every attempt.
  - **At most 1 connection open** (half the account limit, leaving one for the
    user's own tools).
  - A *reconnect cycle* is one authorize → connect → subscribe attempt. After
    **three consecutive failed cycles**, raise `FEED_DOWN`: new entries are
    blocked and the user is alerted. **Recovery attempts continue** at the
    30 s cap until the session ends.
  - An auth error (401/403) also raises `FEED_DOWN` with its own alert.
    Attempts continue, because the user may refresh the token (S10).
  - Protective exits, risk monitoring and journaling continue throughout. Open
    positions follow the outage rule in 5.10.
- After reconnect: the snapshot message is **not** treated as a bar. Minutes
  missed during the gap stay **unavailable** for live decisions (D2/D3). They
  are filled only by post-market reconciliation, labelled as such.

### 5.2 Live 1-minute candle construction and validation

Data policy (D2, approved with amendments; D3 approved):
- **Primary live source: the Upstox live feed.** The candle for minute m is the
  feed's `marketOHLC` entry with `interval "I1"` (open, high, low, close, vol,
  ts). It is Upstox's own 1-minute candle, the closest match to the Upstox V3
  historical data the backtest used.
- **Validation against ticks.** Every feed candle is compared with the ticks
  received for that minute (`ltpc`: ltp, ltt, ltq; `vtt`). The ticks must lie
  inside the candle's high-low range, and the tick volume must not exceed the
  candle volume. Each candle gets a validation status:
  - `VALIDATED`: consistent, with tick coverage;
  - `UNCHECKED_NO_TICKS`: no ticks in the minute;
  - `INVALID`: inconsistent.
- **Tick reconstruction only when tick completeness is verified.** Ticks are
  complete for minute m only when the `vtt` increase over m equals the sum of
  `ltq` of the ticks seen in m, with continuous `vtt` from the minute before
  and none of S1-S9 active. A reconstructed candle (`source:
  tick_reconstructed`) is used only when the feed candle is absent and ticks
  are complete. Otherwise there is no candle. Whether Upstox feed ticks are
  ever complete is unknown (Q4).
- **Missing or invalid candles fail closed.** No bar is invented and there is no
  forward fill. The instrument takes no new entries while its required bars are
  unavailable.
- **Historical / REST API: post-market reconciliation only.** It is never used
  to finalise a live candle, never during the session to fill a gap, and never
  to retroactively generate a live signal or fill.
- **Provenance on every bar:** `source` (`feed_I1` | `tick_reconstructed`),
  `t_exchange` (feed `ts`), `t_recv`, `t_final`, `validation_status`, and the
  tick-check numbers.

Finalisation rule for minute m (bar `[m, m+1)`), per instrument (D3):
1. **Final** when the feed shows an `I1` candle with `ts > m` (the next minute
   has started for that instrument). The last `I1` seen for m is used.
2. The deadline is `m + 1 min + 20 s`. A candle that is not final by then
   (and cannot be reconstructed from complete ticks) is **unavailable for live
   decisions**, permanently for this session.
3. If the candle arrives after the deadline, it is recorded with `late: true`,
   for reconciliation only. It never enters the simulator's live feed.
4. Zero-volume minutes follow the existing provider rule
   (`quality.provider_emits_zero_volume_bars`). Whether the live `I1` stream
   emits zero-volume candles is unknown (Q5). Until it is established, an
   absent candle is unavailable, never "no trades".
Validation reuses `Candle.is_sane` and `simulator.validate_feed` (wrong
interval, incomplete, off-session timestamp, invalid OHLC, out of order,
conflicting duplicate). A bar revised after finalisation (feed sends a
different value for an already-final minute) is a `duplicate_conflicting`
fault: the instrument takes no new entries for the rest of the session,
exactly as the simulator already handles it.

### 5.3 5-minute aggregation and completed-candle detection

- 5-minute bars are **derived**, never taken from the feed: `datasets.derive`
  over finalised 1-minute bars, as in the backtest. A bucket with fewer than five
  finalised minutes is marked incomplete (existing behaviour) and the strategy
  modules already refuse incomplete bars.
- Decision time T (10:20, 10:25, ... per `common.is_decision_time`) is
  **ready** when every universe instrument's minutes `[T-5, T)` are final or
  missing (deadline passed). The runner never evaluates T earlier.
- **Simulator change (the only one)**: today the simulator validates the whole
  arrival-ordered feed in `__init__`. Paper needs `Simulator.ingest(bars,
  known_at)` that appends finalised bars and re-runs the same `validate_feed`
  over the arrival order, then `run(until=last_ready_minute)`. Acceptance:
  streaming a session minute by minute produces a state byte-identical to the
  batch run (phase P1). No rule changes.

### 5.4 Nifty 500 scanner and candidate ranking

There are two "scanners" today; the design keeps their roles separate so paper
results stay comparable with the backtest:
- **Trading path** = what the backtest used: `common.rank_universe` (top 10
  gainers / losers by change from the validated previous close at T) →
  `momentum.evaluate` / `reversal.evaluate` → `common.rank_candidates`, all via
  `StrategySignals.decide(view)`. Nothing else may create a candidate.
- **Display path** = `scanner/scan.py` (Stage 5: trend classification, long /
  short lists). It may run on the same finalised bars for the dashboard, but its
  output never feeds the simulator. Its live block (`ScanError`) is lifted only
  for Mode B/C by an approval (section 6), never by a config default.
- Universe = the backtest's universe (current Nifty 500 list, survivorship bias
  label kept) intersected with today's verified tradability evidence.
- **Scope: NSE cash equities only (D14).** F&O instruments, F&O data, F&O
  ban lists and F&O-specific restrictions are **out of scope**. They are not a
  readiness dependency for paper trading. A cash-equity instrument is **not**
  excluded because it also has derivatives listed.
  - Each instrument still passes the existing **cash-market** eligibility
    checks on its own evidence, including the existing `circuit` check (room
    to the instrument's cash-market price limit), which is unchanged. Where an
    instrument's cash-market limit is unknown, that check fails closed for
    that instrument only, as it does today.
  - Ordinary fixed price bands and the dynamic operating range of securities
    with derivatives are different limits. What Upstox exposes for the
    dynamic range, and whether it is current after a flex, is open question
    Q9. Eligibility is not loosened until that is verified; no rule is
    changed by this design.

### 5.5 Strategy signal generation

- `StrategySignals.decide(view)` at each ready T. The view holds only bars that
  were final by T's readiness (no lookahead; the simulator already builds it).
- Each decision record (every rule, value, threshold) is journalled, including
  rejections (`strategy_rejections`), exactly as in backtest session records.
- Intent id = `risk.intent_id(strategy, key, T)`: one signal, one intent,
  stable across restarts.
- In Mode B the decision records are written and **stop there** (no orders, no
  book changes) — implemented by running the simulator with entries disabled by
  a mode flag that the risk gate also checks (defence in depth).

### 5.6 Paper order and fill simulation

> **Paper execution version numbering (corrected 2026-12-20).** This design
> was drafted on 2026-12-15 naming the paper execution spec `execution@3`.
> That number was later taken by the LSRR historical entry convention
> (2026-12-18), which is a bar-based backtest spec and never a paper spec. The
> paper execution therefore became:
> - `execution@4` (U3, U6, 2026-12-20): the best ask / best bid of an
>   S3-qualifying quote plus an additional 1 bps per side. It has no quantity
>   rule. It stays locked and unused, superseded for paper use by `execution@5`.
> - **`execution@5`** (Q7, U5, 2026-12-20): `execution@4` plus the
>   depth-aware quantity rule, per-parent-order charges and the protective-stop
>   policy `paper_protection@1`. **This is the current paper execution spec.**
>   `lsrr@4` references it (`lsrr@3` references `execution@4`; both keep
>   `lsrr@2`'s rules).
>
> Below, "the paper execution spec" means `execution@5`. Decision-table rows
> keep their original wording, with a pointer to this note.
> `execution@1`-`3` are historical (bar-based) specs and are unchanged.

- Orders exist only inside the simulator. There is no broker order class, no
  order endpoint, and the Upstox client has no order method (verified by a test
  that greps the package for order endpoints, P0).
- Costs: `costs.order_charges` (unchanged), charged **per parent order**
  (approved 2026-12-20). The brokerage minimum applies once per parent order.
  Turnover charges apply to the cumulative filled turnover. Entry and exit are
  separate parent orders, and each partial fill journals its increment.
  Slippage: the paper spec's additional 1 bps per side on top of the quoted
  price (U6). It replaces the historical scenario bps.
- **Achievable post-signal execution (D4, approved: Option 1).** Paper fills
  follow the paper execution spec, `execution@5` (see the numbering note
  above; drafted as `execution@3`). `execution@1`-`4` and every locked
  baseline stay unchanged. Rules:
  - An order exists only from `t_order` = `t_signal` + measured processing
    delay. **An already-passed candle open is never used as a fill price.**
  - **Market-type paper orders** (entries, time exits, the 15:10 square-off,
    flatten) fill against the first quote snapshot received at or after
    `t_order` whose age is within S3.
    - Buy: best ask, plus the additional 1 bps (`fills.adverse`).
    - Sell: best bid, minus the additional 1 bps. The spread and the
      additional slippage are recorded separately (U6).
    - Fill quantity (Q7, approved 2026-12-20, superseding the draft "walk
      the depth" rule): at most 50 % of the displayed quantity of each
      consumed level. Entries take the best ask only; exits may walk bid
      levels 1-5, each priced at its own level minus 1 bps. The existing
      participation cap (10 % of recent 1-minute volume) applies cumulatively
      per stock per minute. A quote snapshot's level is never consumed twice
      by the same order. Partial fills are allowed. Entries retry until the S5
      window (60 s) expires, then the remainder is cancelled, with risk
      re-checked before every further fill. Exits stay pending until filled
      or session end (then UNRESOLVED). Displayed depth is a paper model, not
      proof of executable liquidity.
  - **No fresh quote, crossed or empty book ⇒ no fill** (fail closed). An
    unfilled entry expires under the existing rules; an unfilled exit retries
    on the next valid quote and is flagged.
  - Every fill records the quote it used: bid, ask, sizes, quote time,
    `t_order`, delay, slippage applied and the levels consumed.
  - Stops and targets: live price-crossing triggers, then the next qualifying
    quote (Q1, approved; 5.8).
- **Comparability.** The historical dataset has no bid/ask, so the paper
  execution spec (`execution@5`) cannot be backtested on it. The bar
  simulator refuses it. Every paper day is therefore also replayed in Mode A
  from the recorded bars under the strategy's historical execution spec
  (`execution@2`; for LSRR `execution@3`) (5.10). The difference
  between the two is reported as the measured execution and latency cost.

### 5.7 Independent paper portfolio and ledger

- One book per strategy (separate books, as in the baseline), `book.mode =
  "paper"`, capital from `portfolio@2` (₹10,00,000 each). Separate from every
  backtest and simulator run: `runtime/paper/books/<book-id>.json`.
- Capital carries from day to day (realised equity only); positions never carry
  (intraday; 15:10 square-off).
- **Valuation of open positions (D12, D13 approved).** The valuation
  ladder, applied per open long at every mark, takes the first level that
  applies:
  1. **Primary: fresh valid best bid.** The bid comes from a quote that
     passes the S3 validity checks (valid book, no more than 1 s old).
     Valuation status `VALUED`.
  2. **Fallback A: last valid bid / last trade.** Used only when both are
     within the maximum-age policy. Valuation is the lower of the last valid
     best bid and the last trade price, less the run's conservative adverse
     slippage. Status `UNCERTAIN`. The age limits are open parameters:
     `valuation_max_bid_age` and `valuation_max_trade_age` (Q15).
  3. **Fallback B: last trade with a haircut.** Used when no usable bid exists
     within the age policy, but a last trade does. Valuation is the last trade
     price less a separately configured conservative haircut. Status
     `UNCERTAIN`. The haircut is an open parameter, `valuation_trade_haircut`
     (Q15).
  4. **Unvalued.** Used when neither price is trustworthy. Status
     `UNVALUED`, with an **urgent risk alert**. The book's equity cannot be
     computed, so the daily-loss check for that book is reported `UNKNOWN`,
     never OK. If a position stays unvalued beyond an open escalation period
     (`unvalued_escalation`, Q15), it becomes a critical system fault (5.13).

  Rules for every level:
  - Every fallback valuation (A, B) is marked uncertain. The journal records
    the level used, the input prices with their source timestamps and ages,
    the slippage or haircut applied, and the calculation method.
  - **Fallback valuations are never executable prices.** They are never used
    as a fill price, and never as a quote for S3. Fills come only from
    qualifying quotes.
  - **New entries are blocked** (entry block, 5.9) while any position in the
    book is `UNCERTAIN` or `UNVALUED`, consistent with the existing rule that
    `book.equity` returns None for an unmarked position and callers fail
    closed.
  - Exits are not blocked by valuation status.
  - No values are set for the open parameters in this design. They are
    configured only after the user reviews them (Q15).
- Ledger = the book's closed trades plus the append-only fill ledger
  (`fills.jsonl`): every simulated fill with intent id, order id, qty, price,
  slippage, charges breakdown, cost-model reference and labels.
- Paper eligibility: `risk.py` already requires **VERIFIED** tradability in
  paper mode. The pre-open step (5.12) produces today's dated evidence (MIS
  list, suspended list, restrictions, circuit limits); anything unverified ⇒
  that side of that stock is ineligible.
- **Long-only (D5, approved).** Paper trading starts long-only, matching the
  baseline, which rejected all shorts. Short signals are still generated and
  journalled as `rejected: short side disabled in paper (D5)`. Enabling shorts
  later is a separate decision with its own approval.

### 5.8 Stop-loss, target and square-off monitoring

The existing simulator steps decide **when** an exit is due:
- step 7: time exits and the 15:10 square-off, on completed 5-minute bars;
- step 4: stop and target levels.

**Stop and target triggers (Q1, approved): live price-crossing detection.**
- A long stop triggers on the first live trade price (`ltp`, received
  during a healthy connection) at or below the stop level.
- A long target triggers on the first `ltp` above the target level. Trading
  *through* the target is the same rule the baseline uses for targets.
- The triggered exit is then executed at the **next qualifying quote** (S3)
  as a market-type paper order under the paper execution spec (`execution@5`;
  drafted as `execution@3`), selling at the best bid minus the additional 1 bps,
  with the Q7 quantity rule. The trailing-stop timing is fixed by U5
  (`paper_protection@1`): a new level is active only once its source candle
  is final, the entry minute is excluded, and it is never applied
  retroactively. After 3 consecutive expired exit attempts, S11 raises an
  urgent alert and blocks new entries, while exits continue and nothing is
  flattened. It is never filled at the stop or target price
  itself, and never at a passed open.
- If a quote fails S3, that fill is rejected. An exit is never abandoned: it
  retries on each next qualifying quote until filled, and every rejected
  attempt is journalled.
- The journal records the gap between the trigger level and the actual fill
  as additional loss (or gain).
- Time exits and the 15:10 square-off are decided on completed 5-minute bars
  (step 7, unchanged) and executed the same way.

These triggers run inside the engine, so they do not depend on Claude; they
do depend on data arriving. With no ticks for an open position (connection
DOWN or the instrument silent), the position is flagged `EXIT_DATA_GAP` in
the journal and on the dashboard, and the outage rule in 5.10 applies. At session end
anything still open is UNRESOLVED (existing behaviour, never a fabricated
square-off).

### 5.9 Daily loss limit and emergency kill switch

- Daily loss: `book.check_daily_loss` with `portfolio@2` (1 % of the day's
  starting equity) halts new entries for the day; exits continue.
- Kill switch: `runtime/KILL` (existing, read-only for code). Effect, as today:
  no new entries, exits continue. It is created by the user or by Claude. The
  engine itself never creates KILL; code never deletes it; clearing it is the
  user's action.
- **Entry blocks (S-limits).** An engine fault never uses a generic kill
  switch, and never disables safety operations (S6, S9 approved as amended).
  Each fault raises a named **entry block**, journalled with its reason and
  shown on the dashboard. Entry blocks:
  - connection DOWN / `FEED_DOWN` (S2, O8);
  - clock offset (S4);
  - slow processing or checkpoint write failure (S6);
  - restart conditions not met (S7);
  - systemic gap (S8);
  - resources (S9);
  - token (S10);
  - calendar not verified for today;
  - reconciliation mismatch;
  - uncertain or unvalued position (D13).

  An entry block stops **new entries only**. Protective operations (stops,
  targets, time exits, 15:10 square-off, flatten, risk monitoring, marking,
  the daily-loss check, checkpoints, journaling) keep running **and their own
  health is monitored** (5.13). An ordinary safety fault never stops them. If
  their health cannot be verified, that is a critical system fault, not an
  entry block, and the system never reports them as running. Each block
  clears automatically when its condition clears, except blocks the rules
  make session-long (for example daily loss).
- **Flatten-all (D6, approved).** A separate control, `runtime/FLATTEN`. Its
  effect:
  - an immediate KILL-equivalent "no new entries";
  - every open **paper** position closes as a market-type paper order under
    the paper execution spec `execution@5` (achievable quote, never a passed open);
  - the reason is journalled.

  It is created by the user, by the CLI `paper flatten` (TTY confirmation), or
  by Claude. It acts only on the simulator's paper book. It cannot reach any
  broker route: no order code exists, and a test asserts it.
  KILL keeps its current meaning (no entries, exits continue). Code never
  deletes FLATTEN; it remains in force until the next session.
- These controls are evaluated inside the engine on every minute and on every
  tick that can trigger an exit. Claude cannot
  disable them; there is no override parameter (existing `risk.py` property).

### 5.10 Persistent state, restart recovery and trade journal

Layout: `runtime/paper/<YYYY-MM-DD>/<run-id>/`
- `session.json` — identity: mode, approval reference, spec refs and SHA-256s,
  code fingerprint, universe hash, evidence hash, created at.
- `bars/<HHMM>.jsonl` — finalised 1-minute bars for that minute, all keys, with
  provenance; each file's SHA-256 chained to the previous (`prev_sha`).
- `quotes/<HHMM>.jsonl` — best bid/ask and depth snapshots used or usable for
  paper (`execution@5`) fills, plus the tick-check inputs, hash-chained like `bars/`.
- `late/` — candles that arrived after the D3 deadline (reconciliation only).
- `sim.json` — simulator checkpoint after every processed minute
  (`save_run`, atomic, SHA-256).
- `journal.jsonl` — append-only, one JSON event per line, each with `seq`,
  `prev_sha`: feed state changes, faults, decisions, signals, rejections (with
  reasons), risk decisions, simulated fills, halts, KILL, approvals,
  reconnects, latency samples, Claude notes (labelled, non-binding).
- `metrics.json` — latency and data-quality counters (section 8).
- `heartbeat.json` — engine liveness every 5 s.

Restart recovery (process crash, Windows restart):
1. Load `sim.json` (refuse corrupt; never restart the session from scratch
   silently — same rule as the backtest checkpoint).
2. Re-ingest recorded `bars/` after the checkpoint clock (verified chain).
3. Minutes missed while down are **unavailable** (D2). Nothing is fetched to
   fill them during the session.
4. **Outage rule (Q2, approved). Fills are never invented.**
   - Decision times that fell inside the outage are recorded `missed_outage`
     and produce no orders.
   - Open positions are managed again from the first live data after
     recovery.
   - If the first valid live price shows a stop or target level crossed (or
     a time exit or square-off became due during the outage), the exit is
     executed at the **first qualifying quote** (S3) as `OUTAGE_EXIT`. No
     price from the outage is used.
   - The journal records the outage gap: start, end, duration, minutes
     unavailable, open positions affected, the level that was due, the
     actual fill, and the **additional loss** versus that level.
   - Post-market reconciliation (historical data) reconstructs what happened
     during the outage. It is reported separately and never changes the paper
     book.
5. No new entries until the restart conditions in S7 are met.
6. Duplicates are impossible by construction: `book.processed` intent ids, the
   minute clock in the checkpoint, and journal `seq` continuity. A test kills
   the runner at every minute of a recorded session and checks the result is
   identical to an uninterrupted run (excluding outage-labelled entries).

Parity replay (after close, Mode A): the recorded `bars/` are replayed through
the same simulator in historical mode. Two checks:
- **Decision parity:** signals and rejections must match the live run exactly.
  Any difference is a bug.
- **Execution comparison:** the recorded quotes are replayed under
  the paper execution spec (`execution@5`), and the result must equal the live
  paper fills. The recorded bars are also replayed under the strategy's
  historical execution spec (`execution@2`; LSRR `execution@3`), and that result is reported side
  by side as the backtest-equivalent outcome.

### 5.11 Dashboard integration and AI Control Centre

Dashboard (existing read-only UI, `ui/`):
- New allowlisted read-only CLI commands: `paper status`, `paper journal
  --since SEQ --limit N`, `paper metrics`, `paper report --date D`,
  `paper bars --key K --date D`. GET routes only; the UI can never start,
  stop or arm anything (unchanged UI rule).
- Pages: Live session (mode banner, feed health, last finalised minute per
  instrument, missed/late counts), Paper books (positions, equity, halts),
  Signals & rejections (with reasons), Latency, Daily reports.
- Data labels: `LIVE OBSERVATION`, `PAPER (simulated)`.

AI Control Centre (Claude Code, attended, at a 5-15 minute cadence; a skill
`.claude/skills/paper-session/`):
- Each tick: `status` → `paper status` → `paper journal --since <last seq>` →
  short summary for the user (what happened, which rejections, any faults).
- Claude **may**: explain decisions, spot anomalies, create `runtime/KILL`
  with a reason, write a labelled note to the journal (`paper note`), prepare
  the end-of-day review.
- Claude **may not**: approve or switch modes, arm, veto or size trades, change
  configs or limits, delete KILL, or edit runtime state. Its notes are never
  read by the engine's decision path.
- **D7 (approved).** There is no per-trade human or Claude approval. The
  strategy rules decide trades autonomously inside the engine, so paper tests
  exactly the rules that were backtested. ARCHITECTURE.md section 2 ("Claude
  arms trade intents") does not apply to the rules-based baseline strategies
  in paper mode; see ARCHITECTURE.md 3g. Explicit human approval is still
  required to activate a mode (D1). A Claude-in-the-loop variant would be a
  separate, labelled experiment needing its own decision.

### 5.12 Pre-open preparation, end-of-day reconciliation and reporting

Pre-open (`paper prepare`, 08:30-09:10):
- calendar verified for today, token valid until after 15:35, clock offset OK;
- lookback window complete (`window.prepare`), previous close per instrument
  (`common.previous_close`), today's eligibility evidence (MIS, suspended,
  restrictions, circuit limits) dated today;
- readiness verdict with every reason; any failure ⇒ that instrument (or the
  whole session) is not eligible for entries. Mode B may still observe.

End of day (`paper eod`, after 15:35):
- **Bar reconciliation**: finalised live bars vs REST intraday 1-minute
  candles for the day (and, next day, vs V3 historical): count matches,
  OHLCV differences by tolerance, missing/late per instrument.
- **Book reconciliation**: book positions vs the fill ledger (`book.reconcile`,
  existing). Must be flat; anything UNRESOLVED is reported.
- **Parity replay** (5.10).
- Report (`runtime/paper/<date>/report.json` + markdown): sessions, signals by
  strategy, rejections by reason, trades, realised P&L after costs and
  slippage, win rate, profit factor, expectancy, drawdown, by time window,
  latency and data-quality metrics, anomalies, labels. No profitability claim;
  cumulative figures are shown with the number of sessions behind them.

### 5.13 Critical system faults: failure of the protective system itself (D15-D18)

Ordinary safety faults (S1-S10, data, valuation) raise entry blocks while
protective operations keep running (5.9). That holds **only while those
operations are independently verified healthy.** When the protective system
fails, or its health cannot be verified, the result is a **critical system
fault (CSF)**. The system never implies that exits or risk monitoring
continue when that cannot be verified, and never assumes an exit succeeded.

**Fault classes**

| Class | Condition (any of) | Group |
| --- | --- | --- |
| F1 Protective engine down | engine process gone; engine heartbeat stale; the per-minute protective cycle (exit triggers, exit execution, marking, risk checks) overdue beyond `protective_cycle_max_lag` (open, Q17) | **Emergency** |
| F2 Exit processing failure | an exception in exit triggering or execution; an exit that is due but neither filled nor journalled as a rejected-and-retrying attempt within `exit_processing_max_lag` (open, Q17) | **Emergency** |
| F3 Position-state integrity | checkpoint or book SHA mismatch; book vs fill-ledger reconciliation mismatch; journal hash-chain break; a duplicate intent or fill detected; a negative or inconsistent position quantity | **Emergency** |
| F4 Critical risk monitoring | marking, the daily-loss check or the open-risk computation raises an error or does not complete within its cycle; a position `UNVALUED` beyond `unvalued_escalation` (open, Q15) | **Emergency** |
| F5 Fault recording / primary storage | the journal, checkpoint or fault record cannot be written durably | Contained, if the conditions below hold |
| F6 Monitoring chain | the watchdog's or the supervisor's heartbeat is stale | Contained, if the conditions below hold |

**Monitoring chain (D18): three independent layers.** Each layer checks the
layer above it, so no single failure can leave a stale "healthy" status.
1. **Engine.** Writes a heartbeat with one timestamp per protective subsystem:
   - last completed exit-trigger cycle;
   - last exit-execution cycle;
   - last mark;
   - last daily-loss and open-risk check;
   - last checkpoint verified;
   - last journal append.

   Each timestamp states which minute it covered. The engine also checks the
   watchdog's heartbeat.
2. **Watchdog (`paper watchdog`).** A separate process, standard library only
   and read-only on engine state. It verifies the engine's subsystem
   timestamps against the limits and writes its own heartbeat.
3. **Supervisor (operating-system level).** It checks that both the engine
   and the watchdog are alive and current, and independently re-verifies the
   engine's subsystem timestamps. It needs no long-running Python process of
   its own, so it does not fail with them. The mechanism (for example a
   Windows Task Scheduler task running a stdlib check every minute) is open
   (Q20). Creating it is a persistent system change that needs the user's
   approval at implementation.

**Protection status.** Computed by every reader (dashboard, CLI, Claude) from
the heartbeats it can actually read, never stored as a flag and never
inferred:
- `PROTECTED`: engine subsystem timestamps current, **and** the watchdog
  current, **and** the supervisor current, all within their freshness limits
  (Q17).
- `DEGRADED`: entry blocks are active, or one monitoring layer (watchdog or
  supervisor) is stale **while the other still independently verifies** the
  engine's exit processing and position integrity. The stale layer is named.
- `PROTECTION_UNVERIFIED`: any Emergency fault (F1-F4); or neither
  independent layer can verify the engine; or a reader cannot read the
  heartbeats.

A watchdog or supervisor failure therefore never leaves the system showing
`PROTECTED`. "Exits continue" is displayed only under `PROTECTED` or
`DEGRADED`, verified within the last check period.

**Containment by group (D16, was Q18)**
- **Contained (F5, F6).** Protective exit management continues, status
  `DEGRADED`, **only if exit processing and position integrity are each
  independently verified healthy** by a monitoring layer that is still
  current. Otherwise the fault is treated as Emergency.
- **Emergency (F1-F4, or any fault where exit processing, position integrity
  or risk monitoring cannot be trusted): enter the emergency state.**
  - Entry block for the rest of the session.
  - No automated trading action of any kind. No new orders, and no flatten:
    flatten would rely on the untrusted exit path.
  - Open paper positions are declared **UNPROTECTED** in the fault record and
    on every surface.
  - Exits that were in flight at the fault get status **UNKNOWN**. They are
    never assumed filled or not filled until reconciliation settles them.
  - No fills are invented. Nothing represents the positions as managed.
- **No automatic flatten merely because an unrelated protective component
  failed** (for example a watchdog fault while exits are verified healthy).
  Flatten-all remains only the explicit D6 control.

**Alerting and fault recording (D18)**
- **Primary path.** The sticky marker `runtime/CRITICAL_FAULT` (code never
  deletes it), a dashboard full-width alert, the journal entry, and the fault
  record `runtime/paper/faults/<ts>-<class>.json`, written atomically with
  SHA-256 and independently of the journal.
  - The record contains:
    - class and condition;
    - detecting layer and detection time;
    - the last verified-healthy time of each subsystem and layer;
    - open positions from the last verified checkpoint (quantity, entry,
      stop, target, last valuation and its status);
    - every automated action attempted and its result.
  - Claude ticks check `CRITICAL_FAULT` first.
- **Independent alert path** (used whenever a CSF occurs, and essential when
  the journal or primary storage fails). It must not depend on `runtime/` or
  on the primary disk path. The candidates:
  - a desktop notification raised directly from memory;
  - an operating-system event-log entry;
  - a secondary fault log on a different volume, if one exists;
  - the off-desk channel (Q16).

  Which mechanisms, and their order, is open (Q21).
- **Durability is verified, never assumed.** A fault record counts as
  recorded only after the write, fsync and a read-back SHA check succeed.
  - If that fails, the alert says **"fault NOT durably recorded"**, gives the
    reason, and is raised on the independent path.
  - No surface, report or Claude summary may claim a fault was recorded when
    the write failed.

**Recovery (D17, was Q19)**
1. **Recovery is a user action:** `paper recover`, in an interactive
   terminal. It runs the integrity checks (checkpoint SHA, book vs fill
   ledger, journal chain, intent and fill uniqueness) and reconciles open and
   in-flight positions. It writes a recovery report (durability verified as
   above).
2. **What recovery may restore.** It may restore **protective management**
   only, after the integrity checks pass and the monitoring chain is current:
   - exit triggers and exit execution under the outage rule (D11): first
     qualifying quote, no invented fills, gap and additional loss recorded;
   - marking and risk monitoring.
3. **New entries stay blocked for the rest of that trading session.**
   Recovery never restores entry permission, and nothing restores it
   automatically.
4. **Reconcile the fault interval** post-market, the same way as an outage,
   reported separately and never changing the book.
5. **Clearing the marker.** The user clears `CRITICAL_FAULT` after reviewing
   the recovery report.
6. **Entries in a later session** need a cleared marker and a new mode
   approval (D1).
7. **Paper only.** These positions are simulated, so no real money is at
   risk. The records must still state plainly what was and was not protected.

## 6. Operating modes

| | Mode A — Historical / replay | Mode B — Live observation | Mode C — Paper trading |
| --- | --- | --- | --- |
| Data | historical dataset or recorded live bars | live Upstox feed | live Upstox feed |
| Indicators, signals | yes | yes (hypothetical) | yes |
| Paper orders / fills / book | yes (backtest books) | **no** | yes (paper books) |
| Network | none | WebSocket; REST read-only for pre-open prep and post-market reconciliation only | same as B |
| Real orders | never | never | never |
| Label | HISTORICAL REPLAY | LIVE OBSERVATION | PAPER (simulated) |

Switching (D1, approved):
- Mode B and Mode C each need their **own** approval. An approval for one never
  implies the other, and a Mode C approval does not cover observation-only use.
- Approvals live in `runtime/approvals/<YYYY-MM-DD>-<mode>.json`. They are
  written only by `python -m nse_trader approve-mode --mode observation|paper`,
  which **requires an interactive terminal** and the user typing the exact
  phrase shown (for example `APPROVE LIVE OBSERVATION 2026-12-16` or `APPROVE
  PAPER TRADING 2026-12-16`). Without a TTY (Claude's tools, the UI,
  schedulers) the command refuses.
- Each approval records the time, the typed phrase, the reason the user enters,
  and the spec and code fingerprints in force. It is **valid for one trading
  day**: the named session date only, expiring after that session's 15:30
  close.
- The engine checks the approval at start and every minute. Missing, expired,
  wrong-date, wrong-mode or fingerprint-mismatched ⇒ no live connection at
  start; mid-session ⇒ no new entries and an alert.
- Mode C additionally requires the project dependency at the top of this
  document to be cleared, recorded in the approval.
- B→C never happens inside a running session: it needs a new approval and a new
  run.
- Honest limit: this protects against accidents and unattended automation; it is
  not a security boundary against a determined local process.

## 7. Safety requirements and where they are enforced

| Requirement | Enforcement | Test (phase) |
| --- | --- | --- |
| No real orders / order APIs | no order code; Upstox client has no order method; config `mode` must be `paper`; simulator refuses `live` | package scan for order endpoints/HTTP verbs to order paths; config refusal (P0, P3) |
| No live scanning without approval | `ScanError` kept; lifted only with a valid approval file | no approval ⇒ refusal; expired ⇒ refusal (P6) |
| Risk independent of Claude | engine process applies `risk.py`, daily loss, KILL every minute; no override parameters | engine run with no Claude process; KILL honoured (P4) |
| No signals from incomplete candles | finalisation rule; `derive` marks partial buckets; strategies refuse incomplete | late/missing minute fixtures (P2, P4) |
| Missing / stale data fails closed | safety limits S1-S10 (section 8); feed STALE ⇒ no entries; unavailable bar ⇒ instrument blocked for entries; no quote ⇒ no fill | silence, gap, late, conflicting revision, stale quote fixtures (P2, P3) |
| No retroactive live signals | historical/REST data is never read by the live runner; outage minutes are unavailable | runner has no REST candle dependency (static check) + outage fixture (P4) |
| Protective-system failure is never hidden | engine → watchdog → OS supervisor chain; CSF classes F1-F6; emergency state; `CRITICAL_FAULT` marker; independent alert path; verified-durable fault records; status computed from heartbeats, never inferred (5.13) | hung-engine, exit-exception, integrity-mismatch, storage-write-failure, stale-watchdog and stale-supervisor fixtures; status never PROTECTED with a stale layer; "not durably recorded" alert on a failed write; no entry permission after recovery (P4, P6) |
| Flatten never reaches a broker | flatten acts on the simulator book only; no order code exists | package scan + flatten fixture (P4) |
| Restart never duplicates trades | intent ids, checkpoint clock, journal seq, no retroactive entries | kill-at-every-minute test (P4) |
| Everything recorded | journal events for signal, rejection, risk decision, fill, halt, approval | journal completeness check vs simulator events (P4) |
| Credentials | token only from env / `.env`; never logged; authorize URL (single-use code) redacted in logs | log redaction test (P3) |

## 8. Measurements, safety limits and performance objectives (D8: APPROVED 2026-12-15, with the user's modifications)

Two separate kinds of threshold:
- **Safety limits (S)** are mandatory and fail closed. A breach raises a named
  **entry block** inside the engine, without Claude. An entry block stops
  **new entries only**. Protective operations (exits, risk monitoring,
  marking, the daily-loss check, checkpoints, journaling) keep running; no
  safety limit uses a generic kill switch. Protective operations are
  themselves health-monitored. A failure of the protective system is a
  **critical system fault** (5.13), not an entry block. Only the user can loosen a limit, by an explicit
  recorded decision. Tightening also needs approval.
- **Performance objectives (O)** never gate trading, except where the user
  attached an action (O8). They are measured and reported, and a miss is
  reviewed with the user. They are never relaxed after the fact to make a
  phase "pass".

Each number states its basis:
- **Approved rule:** an approved decision.
- **Structural:** follows from the 1-minute and 5-minute grid.
- **Measured offline:** from an offline measurement of this code.
- **Policy choice:** a judgement call.

No objective is backed by live evidence yet. They are re-examined with the
user after the observation period (P8).

Timestamps recorded per item:
- `t_exch`: exchange or feed time from the message (`ltt`, candle `ts`, or the
  message `currentTs`; which field dates a depth snapshot is Q14).
- `t_recv`: frame received, local clock.
- `t_final`: candle finalised.
- `t_ready(T)`: all inputs for decision time T final or unavailable.
- `t_signal`: decision computed.
- `t_order`: paper order created.
- `t_fill`: paper fill recorded.
- `t_journal`: event written to the journal.

The local clock is checked against NTP (stdlib SNTP query) at `paper prepare`
and every 15 minutes. Latencies against `t_exch` are offset-corrected. Every
distribution is reported as count, p50, p95, p99 and max per session, in
`metrics.json` and the end-of-day report. The approved values go into a
versioned, locked file `config/paper/thresholds.v1.json` in P0.

### 8.1 Mandatory safety limits (approved)

| ID | Limit | Action on breach | Basis |
| --- | --- | --- | --- |
| S1 | A 1-minute candle not final within **20 s** after its interval ends is unavailable for live decisions for the rest of the session | the instrument takes no new entries while a required bar is unavailable; late arrival is recorded for reconciliation only | approved rule (D3) |
| S2 | **Connection health from documented mechanisms, never from tick frequency.** The connection is DOWN on any of: (a) the socket closes or errors, including a close frame; (b) the engine sends a WebSocket ping every **5 s** and gets no pong within **10 s**, using RFC 6455's required pong response; Q13 asks P7 to verify that Upstox answers; (c) the server's own heartbeat pings, which Upstox documents as periodic when there is no data, stop for longer than the measured server ping interval × 3, once that interval is measured in P7 (Q13); (d) `market_info` reports the NSE equity segment not open while the calendar says the regular session is open (status mismatch). A quiet market (healthy connection, few or no ticks) is **not** DOWN. Recovery: healthy continuously for **60 s** | engine: entry block while DOWN and for the 60 s recovery; exits, monitoring and journaling continue | approved rule (S2 as amended) + structural: 10 s is half of S1, so a dead connection is detected before any candle deadline passes. A connection that stays up but stops delivering data is caught by S1 and S8, not by a tick-rate assumption |
| S3 | A paper fill uses only a quote that **(1)** arrived after the paper order was created; **(2)** has a valid order book, meaning a non-empty best bid and ask with positive sizes, not crossed (bid < ask), and prices on the instrument's tick grid; **(3)** is **no more than 1 s old** at the moment of use (`t_use − t_exch`, offset-corrected); and **(4)** arrives within a **maximum 5 s wait** after `t_order`. Otherwise the fill is rejected | entry: rejected (the order expires); exit: rejected attempt journalled, retried on the next qualifying quote (an exit is never abandoned) | approved rule (S3 as amended; D4) |
| S4 | Local clock offset from NTP **> 2.0 s** (warning > 0.5 s) | engine: entry block until back within the limit | structural: 10 % of S1 |
| S5 | Signal validity: **60 s** maximum. A signal whose paper order would be created more than 60 s after its decision time T is void (`signal_expired`) | that signal: no order | approved rule (S5) |
| S6 | Processing one minute takes longer than **60 s**, or a checkpoint write fails | engine: entry block. Protective exits, risk monitoring and journaling continue; no generic kill switch is used. The block clears after a minute is processed within the limit and a checkpoint is committed | approved rule (S6 as amended) |
| S7 | After any restart or reconnect: no new entries until the checkpoint is verified, the approval is valid, the connection has been healthy for the S2 recovery period, and a decision time arrives whose whole `[T−5, T)` window was received live | engine: entry block until all four hold | approved rule (S7; D1, D2) |
| S8 | Any instrument with an unavailable candle in `[T−5, T)` is **always excluded** at T. If **5 or more** universe instruments are unavailable in that window, **no new entries at all** for that decision window | instrument exclusion; window-wide entry block | approved rule (S8 as amended) |
| S9 | Engine memory **> 3 GB**, free RAM **< 1 GB**, or free disk **< 5 GB** | engine: entry block + alert; safe operations (exits, monitoring, journaling, checkpoints) continue | approved rule (S9) + measured offline (the backtest process used 0.66-0.96 GB) |
| S10 | Token validity is **verified before the market opens and through 15:45 IST**: (a) at `paper prepare`, a read-only profile call succeeds and the documented expiry (next 03:30 IST) is after 15:45; (b) during the session, the token is re-verified by a read-only profile call every 30 min (within the REST rate limits); (c) any 401/403 from the feed or REST raises an entry block immediately | no live start (a) or entry block (b, c) + alert; recovery attempts continue (O8) | approved rule (S10 as amended) |

Existing limits are unchanged and not repeated here: risk per trade, open risk,
the daily loss limit, position counts, KILL, the 15:10 square-off.

### 8.2 Performance objectives (approved)

| ID | Metric (definition) | Objective | Basis |
| --- | --- | --- | --- |
| O1 | WebSocket data latency: `t_recv − t_exch` per message, offset-corrected | p50 ≤ 0.5 s, p95 ≤ 1 s, p99 ≤ 2 s | structural |
| O2 | Candle finalisation: `t_final − (m + 1 min)` | p95 ≤ 5 s, p99 ≤ 10 s; ≥ 99.5 % of instrument-minutes final within S1 (≥ 99.9 % for NIFTY 100 names) | structural (below S1) |
| O3 | Scanner and decision compute for 501 instruments: `t_signal − t_ready(T)` | p95 ≤ 2 s, max ≤ 5 s | measured offline (~0.1 s per simulated minute) |
| O4 | Decision readiness: `t_ready(T) − T` | p95 ≤ 10 s (ceiling 20 s via S1) | structural |
| O5 | Signal to paper order: `t_order − t_signal` | p95 ≤ 0.5 s | structural |
| O6 | Order to fill: `t_fill − t_order`; entries rejected by S3 | p95 ≤ 2 s; rejected ≤ 1 % of entries | structural (below S3's 5 s wait) |
| O7 | AI (Claude) tick latency: tick start to summary written; missed ticks | p95 ≤ 180 s at a 5-15 min cadence | policy choice; never in the trade path |
| O8 | Reconnection: disconnect detected to first `live_feed` after resubscribe; reconnects per session. **Exponential backoff** (1, 2, 4, 8, 16, 30 s cap, ±20 % jitter). **After three consecutive failed reconnect cycles: entry block (`FEED_DOWN`) and alert, while recovery attempts continue** until the session ends | p95 ≤ 15 s; ≤ 3 reconnects per session | approved rule (O8 as clarified) |
| O9 | Recovery: process start to "ready" (excluding the S7 wait) | ≤ 120 s; no heavy rebuild on the live path (pre-open preparation cached) | structural |
| O10 | Candle availability, reported in **separate** categories per instrument-minute. **Genuine missing:** no candle while the instrument was trading or its state is unknown. **Legitimate zero-trade minute:** no trades, proven by evidence (Q5). **Late:** arrived after S1. **Invalid** | late ≤ 0.5 %; genuine missing ≤ 1 %; zero-trade minutes reported, never counted as missing; minutes that cannot be classified are reported as **unknown**, never silently counted as zero-trade | approved rule (O10 as clarified); classification method depends on Q5 |
| O11 | Candle parity: live finalised candles vs Upstox historical 1-minute candles, post-market. Measured **separately**: (a) exact OHLCV match; (b) OHLC within **one tick** (the instrument's tick size from the instrument master) with exact volume; (c) volume differences. Comparisons account for **timestamp alignment** (the provider's candle-start convention is checked per source, and both are normalised to interval start in IST before matching), **corporate actions** (instruments with a corporate action effective that day or later are compared on unadjusted prices or excluded and listed), and **historical corrections** (the historical candles are retrieved twice, after the close and again on a later day with retrieval times recorded; a change between retrievals is reported as a provider correction, not a live-feed error) | exact match **≥ 99.5 %, provisional target**; every mismatch listed with its category | approved rule (O11 as clarified); policy choice for 99.5 % |
| O12 | Resources: engine memory, CPU, per-minute processing time, disk written per session, journal write time | memory p95 ≤ 1.5 GB; mean CPU ≤ 25 % of one core; per-minute processing p95 ≤ 5 s; disk ≤ 1 GB per session; journal write p99 ≤ 50 ms | measured offline (memory); policy choice pending P4 measurement (others) |

## 9. Risks (open questions: section 13)

- Feed `I1` semantics (when a minute is final, whether it is revised) are not
  documented; verified only by Mode B observation (P7).
- Whether an open socket survives the 03:30 token expiry is unknown (not
  relevant in market hours; the token must be refreshed each morning by the
  user before `paper prepare`).
- Upstox's market-data policy allows private paper trading (5.x of
  SYSTEM_CAPABILITIES). The NSE-website data question (`docs/
  DATA_PERMISSION_REQUESTS.md`) still applies to any NSE-website reference data
  used for eligibility; until answered, paper uses only Upstox-sourced evidence
  where possible and labels the rest.
- Windows Update restarts (two baseline runs interrupted) apply equally to a
  paper session: pause updates during paper weeks; recovery handles the rest.
- Per-minute processing cost: the baseline backtest processes a whole session
  (375 minutes, ~500 instruments, one strategy) in ~30-40 s offline, i.e.
  roughly 0.1 s per minute. That is not a live measurement (no decoding, no
  I/O wait); it must be measured in P4 before Mode B.

## 10. Dependencies (D9, approved)

- `websockets` and `protobuf` are the only new runtime dependencies. They are
  imported only by `nse_trader/brokers/upstox/feed.py`. The rest of the
  package stays standard library only, enforced by a test that scans imports.
- **Reproducible version locking.**
  - Exact versions are chosen at implementation time (P3), after the user
    approves them. No versions are named here.
  - They are pinned in `requirements-live.lock`, with every distribution's
    SHA-256 (`pip install --require-hashes -r requirements-live.lock`) and
    transitive dependencies included.
  - `pyproject.toml` declares an optional extra `live`. The offline test suite
    must keep passing without the extra installed.
- **Integrity checks.**
  - At engine start, `importlib.metadata` versions must equal the lock file.
    Any mismatch means no live connection.
  - The Upstox `MarketDataFeed.proto` file is pinned by SHA-256 in the repo,
    and so is the generated decoder (or the descriptor it was built from).
  - SYSTEM_CAPABILITIES lists the versions and hashes.
  - Downloading the packages or the proto file is a network action and needs
    the user's approval at that step.

## 11. Implementation sequence (small, reviewable phases)

Each phase ends with tests passing, docs updated, and a stop for review.
Phases P0-P6 are fully offline (no network, no token).
**No phase starts before the user approves it. P9 additionally needs the
momentum investigation (project dependency at the top) to be reviewed.**

| Phase | Scope | Tests | Acceptance |
| --- | --- | --- | --- |
| **P0** Decisions | D1-D12 recorded (done 2026-12-15); the approved D8 thresholds written into a versioned file `config/paper/thresholds.v1.json` with a lock entry; test that the package contains no order endpoint, order method or broker order route | package-scan test; thresholds file validation | thresholds file locked and matching section 8; scan test passes |
| **P1** Incremental simulator | `Simulator.ingest()` + per-minute `run(until)`; no rule change | streamed vs batch on synthetic presets and one recorded historical session | byte-identical state and SHA; full suite green |
| **P2** Candle builder (pure) | `I1` candles, tick validation, tick-completeness check, conditional reconstruction, D3 deadline, late recording, provenance; **no REST dependency** | fixtures: normal, late (after 20 s), missing, invalid, conflicting revision, out of order, idle instrument, complete vs incomplete ticks, clock skew | each fixture gives the documented bar or fault; no bar invented; static check that the builder cannot call REST |
| **P3** Feed module (mocked) + dependencies | lock file and integrity check (D9), protobuf decoding (pinned proto), sub/unsub binary frames, state machine, backoff, S2 STALE detection, token redaction | fake transport with recorded/synthetic frames; fake clock; version-mismatch refusal | decode matches fixtures; reconnect schedule exact; STALE ⇒ no entries; no network in tests |
| **P4** Session runner, Mode A on recorded feed | runner, bar and quote recorders, journal, per-minute checkpoint, recovery (S7), outage rule, the paper execution spec (`execution@5`; drafted as `execution@3`, see 5.6), KILL, FLATTEN, daily loss, S1-S10, valuation ladder (D13), watchdog, OS-supervisor check, emergency state, independent alert path and recovery (D15-D18), metrics | kill-at-every-minute recovery; outage window; S3/S5/S8 fixtures; flatten; valuation ladder levels and alerts; F1-F6 fault fixtures, stale watchdog/supervisor, failed fault-record write, `paper recover` restoring protection but never entries; journal completeness; parity replay (execution@2 and @3) | resumed == uninterrupted; zero duplicate intents; no retroactive signal; journal chain valid |
| **P5** Pre-open preparation | previous close, window, dated cash-market eligibility evidence (no F&O dependency, D14), long-only (D5), token check (S10), clock check (S4), cached preparation (O9) | fixtures for each failure reason | any missing evidence ⇒ ineligible with reason |
| **P6** Approvals + read-only surface | `approve-mode` (TTY-only, separate observation/paper approvals, one trading day), `paper status/journal/metrics/report`, UI allowlist + pages | no-TTY refusal, expiry, wrong mode/date, fingerprint mismatch; UI API GET-only tests; frontend tests | Claude's tools cannot approve; UI cannot start anything |
| **P7** First live contact (Upstox sign-in + Mode B approval) | Mode B for one session: connect, observe, record; post-market reconciliation | live run is evidence, not a unit test | session recorded end to end; S/O report produced; S2 ping/pong and server-ping evidence measured (Q13); quote timestamp semantics checked (Q14); tick completeness (Q4) and zero-trade minutes (Q5) measured |
| **P8** Observation period | Mode B for N sessions (proposed ≥ 5), one forced reconnect and one forced restart drill | reports per session | objectives reviewed with the user using measured data |
| **P9** Paper trading (Mode C) | enable paper fills, long-only, with a Mode C approval per day | daily EOD reports; comparison with backtest expectations | only after the momentum investigation review, a strategy passing the phase gate, and the user's decision |

## 12. Decision record

| ID | Decision | Status |
| --- | --- | --- |
| D1 | Mode activation by typed confirmation in an interactive terminal, valid for one trading day. Observation (B) and paper trading (C) need **separate** explicit approvals | **Approved** 2026-12-15 |
| D2 | Upstox live feed is the primary live source. Feed candles are validated against tick data, and reconstructed from ticks only when tick completeness is verified. Missing or invalid candles fail closed. Historical/REST retrieval is for post-market reconciliation only, never to retroactively generate live signals. Source, timestamps and validation status are preserved | **Approved** (amended by the user) 2026-12-15 |
| D3 | A candle not available 20 s after its interval ends is unavailable for live decisions. Late arrival is recorded for reconciliation only | **Approved** 2026-12-15 |
| D4 | Option 1: achievable post-signal execution using bid/ask, the processing delay and adverse slippage. An already-passed candle open is never used. New spec `execution@3`; `execution@2` unchanged | **Approved** 2026-12-15. Renumbered: implemented as `execution@4`, superseded by `execution@5` (see the 5.6 note) |
| D5 | Long-only paper trading initially | **Approved** 2026-12-15 |
| D6 | Separate flatten-all control for paper positions; never invokes real broker order routes | **Approved** 2026-12-15 |
| D7 | No per-trade human approval; strategy rules decide trades autonomously; explicit human approval still required to activate a mode | **Approved** 2026-12-15 |
| D8 | Safety limits S1-S10 (fail closed, entry blocks only, safe operations always continue) and performance objectives O1-O12, as in section 8 | **Approved with the user's modifications** 2026-12-15. The user modified S2, S3, S6, S8, S9 and S10, and clarified O8, O10 and O11 |
| D9 | Pinned `websockets` + `protobuf` with reproducible version locking (hash-checked lock file) and integrity checks | **Approved** 2026-12-15 |
| D10 (was Q1) | Stops and targets: live price-crossing detection, then execution at the next qualifying quote (S3) | **Approved** 2026-12-15 (5.8) |
| D11 (was Q2) | Outages: never invent fills; reconcile the outage period; execute at the first valid quote under the recovery policy; record the gap and any additional loss | **Approved** 2026-12-15 (5.10) |
| D12 (was Q3) | Long valuation at best bid. If that is unavailable or stale: a conservative fallback, valuation marked uncertain, and an old last-traded price never treated as executable | **Approved** 2026-12-15 (5.7) |
| D13 (was Q15) | Valuation ladder: fresh valid best bid; else the lower of the last valid bid and the last trade, less conservative slippage, within a maximum-age policy; else the last trade less a separately configured haircut; else UNVALUED with an urgent risk alert. All fallbacks are uncertain and journalled with their sources, timestamps and method. They are never executable prices. New entries are blocked while any valuation is uncertain | **Approved** 2026-12-15 (5.7). **Parameter values open** (Q15) |
| D14 | Scope: NSE cash equities only. F&O instruments, data and restrictions are out of scope and are not a cash-equity readiness dependency. F&O circuit-limit uncertainty does not block otherwise eligible cash-equity instruments | **Approved** 2026-12-15 (5.4). Fixed bands vs the dynamic operating range, and what Upstox exposes, stay open (Q9); no eligibility loosening until verified |
| D15 | Critical system faults: a failure of the protective engine, exit processing, position-state integrity or critical risk monitoring is classified as a critical system fault. It gets immediate alerting, a persistent fault record and an explicit emergency recovery policy. Protective operations are never reported as running when their health cannot be verified | **Approved** 2026-12-15 (5.13). Refined by D16-D18; thresholds and mechanisms open (Q16, Q17, Q20, Q21) |
| D16 (was Q18) | Protective exit management continues after a contained fault only if exit processing and position integrity are each independently verified healthy. If exit processing, position integrity or risk monitoring cannot be trusted, enter the emergency state: no automated trading actions, positions UNPROTECTED, in-flight exits UNKNOWN. No automatic flatten merely because an unrelated protective component failed. No invented fills; no assumed exits | **Approved** 2026-12-15 (5.13) |
| D17 (was Q19) | After a critical fault, explicit terminal recovery (`paper recover`) with reconciliation may restore protective management only. New entries stay blocked for the rest of that trading session, and entry permission is never restored automatically | **Approved** 2026-12-15 (5.13) |
| U1 (2026-12-20) | Full mode for the entire tradable universe; LTPC only for watch-only / display instruments (`docs/LIVE_PAPER_TRADING_PLAN.md` F1) | **Approved** 2026-12-20 |
| U2 (2026-12-20) | Long eligibility stays fail closed until reliable live surveillance and suspension evidence exists; Mode B records rejected signals and reasons | **Approved** 2026-12-20 |
| U3 (2026-12-20) | D4 becomes `execution@4` (not `execution@3`, which is the LSRR historical convention); new `lsrr@3` differs from `lsrr@2` only in `requires_execution`; `lsrr@2` unchanged | **Approved** 2026-12-20. Implemented 2026-12-20 (`execution.v4.json`, `lsrr.v3.json` locked; `current` unchanged) |
| U6 (2026-12-20) | Q8: paper fills use the live bid/ask spread **plus an additional 1 bps per side**, recorded separately from the spread; the 1 bps is configurable and versioned (`execution@4` `additional_slippage.bps_per_side`); historical execution models and strategy configs unchanged | **Approved** 2026-12-20 |
| U4 (2026-12-20) | LSRR v2: Mode B observation only; no Mode C exception | **Approved** 2026-12-20 |
| U5 (2026-12-20) | Paper trailing stop: unchanged `lsrr.update_stop` over final 1-minute candles with volume > 0, entry minute excluded, active only once its source candle is final, never retroactive; live LTP triggers; S3 quote exits; no fabricated fills; S11 (3 consecutive expired exit attempts → urgent alert, entry block, exits continue, no flatten) supplements D8; unresolved at session end | **Approved** 2026-12-20; `paper_protection@1` |
| P5-1 (2026-12-21) | Restart after a process crash follows D17 strictly: an F1 critical fault; recovery restores protective management only, and new entries stay blocked for the rest of that session. S7's restart conditions apply from the next session | **Approved** 2026-12-21; `paper_safety@1.restart` |
| P5-2 (2026-12-21) | A position UNRESOLVED at session end is exited the next session at the first qualifying quote (`CARRY_OVER_EXIT`, gap and additional loss journalled); entries stay blocked until it is flat and reconciled; S11 cannot clear while it exists | **Approved** 2026-12-21; `paper_safety@1.carry_over` |
| P5-3 (2026-12-21) | Q15 and Q17 values stay null (unresolved) in the locked config and fail closed: entries blocked; nothing that needs them reports verified; tests use labelled test-only values | **Approved** 2026-12-21; values still open (Q15, Q17) |
| P5-4 (2026-12-22) | Four carry states: CARRIED_RECONCILED, EXIT_OUTSTANDING, UNCERTAIN, INCONSISTENT. Valuation status is separate from position integrity. An exit closed and journalled as `unresolved` at session end is known and terminal: its remainder carries as reconciled, and the new exit names it (`replaces_order_id`). Only open or UNKNOWN exits are EXIT_OUTSTANDING | **Approved** 2026-12-22; `paper_safety@2.carry_over` |
| P5-5 (2026-12-22) | Blocked carries (including any carry from an emergency session) block entries regardless of S11, are never exited, flattened or discarded automatically, and are resolved only when the user accepts them in a verified review report (UNCERTAIN / EXIT_OUTSTANDING, at journal values). INCONSISTENT with a broken journal can never be accepted | **Approved** 2026-12-22 |
| P5-6 (2026-12-22) | CARRY_OVER clears only when flat, reconciled and protection is PROTECTED (DEGRADED is not enough), with the CARRY_OVER block itself excluded from that status | **Approved** 2026-12-22 |
| P5-7 (2026-12-22) | Fault acknowledgement: a verified review report, an acknowledgement bound to it, and the user deletes the marker; preparation and session start fail closed otherwise. Offline `paper status / review / acknowledge` CLI; in-session recovery stays a method until the runner exists | **Approved** 2026-12-22; `paper_safety@2.fault_acknowledgement` |
| Q7 (2026-12-20) | Depth-aware partial fills: 50 % of displayed depth per level, entries best ask only, exits bid levels 1-5 with 1 bps per level, per-snapshot-level consumption tracking, 10 % participation cap cumulative per stock per minute, entries retry for the S5 window, exits never abandoned, risk re-check per partial entry fill; charges per parent order | **Approved** 2026-12-20; `execution@5`, `lsrr@4` |
| D18 | Monitoring independence. The watchdog is itself monitored by an operating-system-level supervisor. A watchdog or supervisor failure never leaves the status PROTECTED. An independent alert path exists for journal or primary-storage failure. A fault counts as recorded only after a verified durable write; otherwise alerts say it was not recorded | **Approved** 2026-12-15 (5.13). Mechanisms open (Q20, Q21) |

## 13. Unresolved design questions

Not to be resolved by assumption. Each is answered by evidence (mostly from
P7/P8 observation) or by the user's decision.

- **Q4 Tick completeness.** Whether Upstox `full`-mode ticks ever satisfy
  the completeness rule (the vtt increase equals the sum of ltq) is unknown.
  If they rarely do, reconstruction almost never applies, and a missing feed
  candle is simply unavailable. Measured in P7.
- **Q5 Zero-volume / zero-trade minutes.** Unknown whether the live `I1` stream
  emits candles for minutes with no trades, and what evidence can prove a
  zero-trade minute. For example, `vtt` unchanged across snapshots spanning
  the minute on a healthy connection, but only if snapshots are sent when
  nothing trades. Until established: an absent candle is unavailable for
  decisions, and O10 reports such minutes as **unknown**.
- **Q6 Candle equality with historical data.** Unverified whether live `I1`
  candles equal Upstox historical 1-minute candles (open/close definition,
  volume, timestamp convention). The backtest's evidence transfers to paper
  only as far as they match (O11).
- **Q7 Fill quantity versus depth (DECIDED 2026-12-20, see 5.6 and
  `execution@5`).** Proposed cap: the displayed depth (5
  levels in `full` mode) and the existing participation cap. It is unverified
  whether displayed sizes are reliable enough to cap fills on.
- **Q8 paper slippage (drafted as "`execution@3` slippage"; DECIDED by U6 on
  2026-12-20: spread plus 1 bps).** Adding the conservative 5 bps on top of the
  bid/ask spread may double-count. Options:
  - (a) keep both (most conservative);
  - (b) spread only.

  Not decided.
- **Q9 NSE dynamic operating range (OPEN; reframed 2026-12-15).**
  - **Scope.** F&O membership stays out of scope **as an exclusion
    criterion**: no instrument is excluded for having derivatives.
  - **Two kinds of cash-market limit, never mixed:**
    - ordinary **fixed price bands** (exchange-published, for example 2, 5, 10
      or 20 %);
    - the **dynamic operating range** that applies to securities with
      derivatives. Per the user (2026-12-15), it starts at 10 % of the
      previous close and may be flexed during the session. The flex rules
      are to be confirmed against NSE's own circular; not verified here.
  - **Never assume the initial 10 % range is still valid after a flex.** A
    starting-range value is information, never the current limit (consistent
    with ARCHITECTURE 3c).
  - **To investigate (P7/P8 evidence, then the user's decision):**
    - exactly which Upstox fields expose a price limit for these instruments,
      in the quote API and in the feed;
    - how often they update;
    - whether they show the **current** exchange range or only the
      **initial** range. This needs a session in which NSE flexes a stock's
      range, compared with the exchange's own publication.
  - **No loosening until verified.** The existing per-instrument `circuit`
    check is unchanged and stays fail closed wherever the current limit is
    unknown.
- **Q10 Data permissions** (existing). The NSE-website terms question
  (`docs/DATA_PERMISSION_REQUESTS.md`, not sent) still applies to any
  NSE-website reference data used for eligibility.
- **Q11 Network fetches at implementation.** Downloading `MarketDataFeed.proto`
  and the pinned packages needs the user's approval at P3.
- **Q12 Momentum investigation scope** (project dependency). What the review
  must establish before Mode C:
  - why losses compounded under the risk design;
  - what each of the 27 breaches was;
  - whether costs per trade are realistic.
- **Q13 Connection-health evidence (S2).** RFC 6455 requires a pong reply to a
  ping, but it is not verified that Upstox's server answers client pings
  promptly. Upstox documents its own pings only as "periodic" when there is no
  data, with no interval stated. P7 must measure both. If either mechanism
  turns out unusable, S2 keeps the remaining ones and the user decides
  whether that is sufficient.
- **Q14 Timestamp semantics for S3 quote age.** Which feed field dates a depth
  (bid/ask) snapshot is not documented: the message `currentTs`, `ltt`, or
  something else. `currentTs` units look like epoch milliseconds in the
  examples but are not stated. Until verified in P7, quote age uses the most
  conservative available reading: the older of the candidate timestamps, and
  never the local receipt time alone.
- **Q15 Valuation parameters (D13).** Explicit open configuration
  parameters, with no values set until the user reviews them:
  - `valuation_max_bid_age`: maximum age of the last valid bid for Fallback A;
  - `valuation_max_trade_age`: maximum age of the last trade for Fallbacks A
    and B. A last trade older than this is not trustworthy, which leads to
    UNVALUED;
  - `valuation_trade_haircut`: the conservative haircut for Fallback B;
  - `unvalued_escalation`: how long a position may stay UNVALUED before it
    becomes a critical system fault (F4).
- **Q16 Off-desk alert channel (D15).** The dashboard and desktop
  notifications reach the user only at the computer. Whether critical faults
  also need a channel that reaches them away from it (for example a phone
  notification), and which, is undecided. Any external channel sends data
  off the machine, so it needs the user's choice.
- **Q17 Critical-fault detection thresholds (D15, D18).**
  - `protective_cycle_max_lag`;
  - `exit_processing_max_lag`;
  - the engine, watchdog and supervisor heartbeat intervals;
  - the freshness limits that define PROTECTED, DEGRADED and
    PROTECTION_UNVERIFIED.

  These are open parameters, with no values set.
- **Q20 Supervisor mechanism (D18).** Which operating-system-level mechanism
  checks the engine and the watchdog (for example a Task Scheduler task
  running every minute, or a Windows service) is undecided. Creating it is a
  persistent system change that needs the user's approval.
- **Q21 Independent alert path (D18).** Which mechanisms carry alerts when the
  journal or primary storage fails, and in what order, is undecided: a
  desktop notification, an OS event-log entry, a secondary log on another
  volume, an off-desk channel (Q16).
