# Technical handoff: NSE paper-trading agent

> **Update 2026-12-29.** R1 is decided: the user replaced D7 with **D19**. Claude is the autonomous paper trader and
> Python enforces limits and executes. The first version is built and tested offline only (`docs/AI_DESK.md`,
> `SYSTEM_CAPABILITIES.md` 10.14). Text below that says D7 applies or that this is undecided is history.

Prepared 2026-12-28 (IST) for architecture planning in ChatGPT. This is an assessment only: no trading logic was
changed and nothing new was built.

**How to read this**

- **[DECIDED]** = the user approved it (date or decision number given). **[FACT]** = read from code, a file or a
  command run on 2026-12-28. **[RECOMMENDATION]** = my proposal; not approved.
- All paths are relative to the repository root. Times are IST.
- Status terms used throughout:

| Term | Meaning here |
| --- | --- |
| Implemented and verified | Works, tested offline, and checked against the real provider or real data within the stated scope |
| Implemented, not verified live | Built and tested offline, usually on synthetic data; never proven in market hours |
| Partially implemented | Some required pieces exist; the capability as a whole does not work |
| Designed, not implemented | Written down in `docs/`, no code |
| Missing | No code and no agreed design |
| Blocked | Cannot work until an outside condition or a user decision changes |

**Where the code is.** Everything described here is on `main` in the private GitHub repository. The paper engine
(`nse_trader/live/`), the WebSocket feed, `execution@4/5`, `lsrr@3/4` and `config/paper/` were added in commit
`adf34fb` (2026-12-28). `data/` and `runtime/` are gitignored, so datasets, run results and logs exist only on the
user's PC.

---

## 1. Executive summary

**What exists.** A careful, well-tested deterministic Python core for *intraday, long-only, rule-driven* paper
trading of NSE cash equities, plus an observation-only live data feed and a read-only dashboard.

**What does not exist.** A running trader. No process connects the live feed to the paper engine, nothing is
scheduled, Claude has no way to propose a trade, there is no memory store, and there is no swing trading, news or
sector analysis.

**The five facts that matter most for planning**

1. **The live feed and the paper engine are not connected.** `PaperSession` (`nse_trader/live/session.py`) is only
   ever constructed by tests. It accepts Mode "A" (synthetic or replay) only and labels its journal `SYNTHETIC`.
2. **The feed has never been observed in market hours.** It was checked once, after the close, on 2026-12-22.
3. **Today every paper long would be rejected**, because no source exists for surveillance and suspension status.
   Keeping that fail-closed was a user decision (U2).
4. **`PaperSession` is too slow for 501 stocks as written.** Measured 2026-12-28 on synthetic data: 7.4 s of
   processing for the 12th minute and rising by about 0.6 s per minute. The approved target is 5 s, and the hard
   limit is 60 s. Section 9.2 has the cause.
5. **No strategy here has evidence of an edge.** Momentum, VWAP reversal and LSRR v2 all lost heavily after
   modelled costs. The new system starts without a proven strategy.

**The biggest design decision ahead.** The approved design (D7) says fixed strategy rules decide entries and
Claude only supervises. The new vision has Claude *proposing* trades. That reverses D7 and must be agreed
explicitly (section 13, R1).

**Recommended shape:** one always-on Python engine that owns data, risk, paper fills and stops; short, repeated
Claude runs that read a compact snapshot and submit structured proposals; one local memory database. Swing and
intraday get separate books, rules and reports.

**Recommended next milestone:** one full market-hours feed observation, using code that already exists
(section 14).

---

## 2. Conversation-history decisions

### 2.1 How the project evolved

| When (2026) | What happened |
| --- | --- |
| 2 Dec | Project starts: an NSE **intraday** agent, Claude Code as orchestrator in market hours, deterministic Python, no external LLM API, paper before live. Upstox chosen |
| 2–3 Dec | Read-only Upstox REST adapter and Nifty 500 scanner built. Live REST reads verified on 3 Dec. Automated NSE downloads paused for lack of written permission. F&O ruled out |
| 3–12 Dec | 1-minute history from January 2022 acquired and checked. Strategy, risk, simulator and backtester phases |
| 12–15 Dec | First baseline: both strategies lost. Momentum forensic audit found no code defect |
| 14–15 Dec | Paper-trading design approved (D1–D18) |
| 17–22 Dec | LSRR v1 and v2 built and tested. LSRR v2 lost in every period |
| 20 Dec | Focus moves from backtesting to a live paper bot. Decisions U1–U6 and Q7 |
| 21–22 Dec | User asks for **simplification**: too much infrastructure, not enough observing. Watchdog/supervisor design removed |
| 22–24 Dec | Live WebSocket feed built (observation only). The 23 Dec market-hours check was cancelled (no internet) |
| 28 Dec | New phase requested: continuous paper agent, swing **and** non-scalping intraday, Claude proposing, persistent memory |

### 2.2 Confirmed decisions still in force

**Roles**
- [DECIDED] Claude Code is orchestrator and analyst. Python does every price, size, P&L, indicator, limit and time
  calculation (`CLAUDE.md`).
- [DECIDED] Open positions must be protected without Claude (`docs/ARCHITECTURE.md` §1–3).
- [DECIDED] Durable state lives in `runtime/`, never only in a conversation. Claude reaches the engine through
  `python -m nse_trader <command>` and its JSON output.
- [DECIDED] No external LLM API. Skills are thin: when to call, how to read, what never to do.
- [DECIDED, D7] No per-trade approval by Claude or the user; strategy rules decide. Claude may only make the system
  safer. **The new vision conflicts with this.**

**Safety**
- [DECIDED] Paper mode only. No order-placement code may exist (`tests/test_no_order_code.py` enforces it).
- [DECIDED] Fail closed: missing, stale or inconsistent data means no new entries.
- [DECIDED] Never loosen a limit, delete `runtime/KILL` or change the mode to make something pass.
- [DECIDED] Credentials only in environment variables or a gitignored `.env`.
- [DECIDED] No profitability claims without backtest **and** paper evidence that includes Indian costs and slippage.

**Data and broker**
- [DECIDED] Upstox is the data provider. Kotak Neo was evaluated on 23 Dec: my recommendation was to stay with
  Upstox (`docs/KOTAK_VS_UPSTOX_EVALUATION.md`); no change has been requested.
- [DECIDED, D2] The live WebSocket is the primary source for live decisions. REST must not generate live signals
  or fill gaps in them.
- [DECIDED, U1] Full mode for the whole tradable universe (501 stocks + 3 indices). Light LTPC mode only for
  watch-only instruments.
- [DECIDED] NSE cash equities and indices only. F&O is out of scope.
- [DECIDED] The Upstox MCP is for manual account checks only; the engine must not depend on it.
- [DECIDED] No automated NSE website downloads until written permission is recorded by the user.

**Paper execution**
- [DECIDED, D5] Long-only at first. [DECIDED, D6] FLATTEN closes all paper positions.
- [DECIDED, D4/D10] Fill at a bid/ask quote that arrives *after* the order. Stops trigger on live prices, then fill
  at the next valid quote. [DECIDED, D11] Outages never create invented fills.
- [DECIDED, U6] Live spread plus 1 bp slippage per side.
- [DECIDED, Q7] Use at most 50 % of displayed depth; entries at best ask only; exits across bid levels 1–5; at most
  10 % participation per stock per minute.
- [DECIDED, U5/S11] Approved trailing-stop timing. Three failed 5-second exit attempts raise an alert and block new
  entries; exits keep trying.
- [DECIDED, D17] After a restart, protection is restored but new entries stay blocked for the rest of that session.
- [DECIDED, D1] Live observation (Mode B) and paper trading (Mode C) need separate, typed, one-day approvals.
  Neither has been given.
- [DECIDED, U2] Longs stay blocked until reliable live surveillance and suspension evidence exists.
- [DECIDED, U4] LSRR is approved for observation only.

**Simplicity**
- [DECIDED, B1] One in-process HEALTHY / DEGRADED / EMERGENCY state. No watchdog or supervisor. The system must not
  claim it can detect its own hang.
- [DECIDED, B2] A position is valued at a fresh bid or is UNVALUED. [DECIDED, B3] One interactive
  `paper acknowledge` command clears faults.
- [DECIDED, B5] Keep the paper config files separate for now.

### 2.3 Rejected or postponed

| Item | Status |
| --- | --- |
| One long Claude `/loop` session doing everything | Rejected (single point of failure) |
| Python calling `claude -p` for each trade decision | Rejected as the core model; kept as a possible later way to start Claude runs |
| Human "yes" for every paper order | Rejected (D7) |
| Two-stage live subscriptions (light scan, then Full) for tradable stocks | Rejected (U1); a stock promoted mid-day has no complete bars |
| Watchdog/supervisor process, four-level valuation ladder | Built or designed, then removed (B1, B2) |
| F&O | Out of scope |
| Off-desk alerts (phone, email) | Open, never decided (Q16/Q21) |
| Six Claude paper-trading skills | Designed in `docs/LIVE_PAPER_TRADING_PLAN.md` §4, not built |
| News, catalysts, corporate announcements | Never designed in detail |
| Swing trading | **Never previously in scope.** New |

### 2.4 Do not reopen without a clear reason

- Whether Python or Claude computes numbers, sets sizes, or guards stops: Python.
- Watchdog and supervisor frameworks, and new config layers without a behaviour change.
- Tuning the three losing strategies on the periods already tested. Those periods are used up as fresh evidence.
- Broker choice, F&O scope, and the no-real-orders rule.

### 2.5 Still open from earlier work

- Tick completeness (Q4), zero-volume minutes (Q5), live versus historical candle match (Q6), ping behaviour (Q13)
  and timestamp meaning (Q14). All need market-hours data.
- Live circuit limits for stocks with derivatives (Q9, blocker B1 in `SYSTEM_CAPABILITIES.md` §10.7).
- NSE data permission (Q10).
- The user's review of the momentum losses and 27 risk-limit breaches (Q12). It is a stated precondition for paper
  trading.
- Alert channel (Q16/Q21), who may start the engine (U9), journal detail (U12), observation length (U14).
- How to resolve an INCONSISTENT carried position. No path exists.

---

## 3. Current repository architecture

```
 Upstox REST ──► brokers/upstox/marketdata.py ──► CLI: quote, candles, daily, history
                                                    └► scanner (replay only; live refused)

 Upstox WebSocket V3 ──► brokers/upstox/feed.py ──► live/observe.py Observer
                          (`feed run`)                ├ MarketState, CandleBuilder
                                                      └► runtime/live/feed/*.json(l) ──► dashboard

                                  ✗  NO CONNECTION  ✗

 Synthetic ticks (tests only) ──► live/session.py PaperSession
                                    ├ CandleBuilder ► simulator (shadow) ► strategy decision
                                    ├ portfolio/risk.py ► paper_orders.py ► depth fills
                                    ├ protection.py (stops, targets)
                                    └ journal.py + checkpoint.py + carry.py

 1-minute history ──► backtest/ + simulator/ ──► runtime/backtest/

 Dashboard: React (ui/web) ► FastAPI (ui/api, GET only) ► allowlisted CLI commands
 Claude Code: CLAUDE.md + 3 read-only skills ► CLI commands, on demand
```

[FACT] Every command is a single call that exits, except `feed run` and `acquire run`. No scheduled task for this
project exists in Windows Task Scheduler, and none was running on 2026-12-28.

---

## 4. Directory and module inventory

### 4.1 Top level

| Path | Purpose |
| --- | --- |
| `nse_trader/` | Python package, about 22,200 lines |
| `config/` | Settings, scanner thresholds, locked strategy specs, locked paper rules, holidays |
| `tests/` | 1,066 offline tests |
| `ui/api`, `ui/web` | Read-only FastAPI bridge and React dashboard |
| `tools/` | Test runner, feed validation, demos, benchmarks |
| `docs/` | Architecture, designs, audits |
| `.claude/skills/` | `market-status`, `market-data`, `scanner` |
| `data/` (gitignored) | Historical dataset, instruments, universe, synthetic data. Very large: do not search it |
| `runtime/` (gitignored) | Results, logs, live-feed output |

### 4.2 Entry points

- **CLI:** `nse_trader/__main__.py`, dispatch table `COMMANDS`. Commands: `clock, status, md-health, quote,
  candles, instruments, universe, calendar, daily, history, synthetic, indicators, quality, scan, replay-session,
  reference, readiness, qualify, acquire, mis, feed, strategy, portfolio, risk, simulator, backtest, paper`.
- **JSON envelope:** `ok, command, as_of, data, warnings, errors`. Exit 0 = ok, 1 = valid "no", 2 = error.
- **Dashboard API:** `python -m trader_api` in `ui/api` (127.0.0.1:8765). **Dashboard:** `npm run dev` in `ui/web`
  (port 5173). Both are in `.claude/launch.json`.
- [FACT] `status` omits `feed` and `paper` from its `capabilities` list. Cosmetic.

### 4.3 Python modules

| Area | Files and main names |
| --- | --- |
| Time and config | `clock.py` (`now_ist`, market phase, holidays), `config.py`, `calendar_sync.py` |
| Upstox | `brokers/upstox/client.py` `UpstoxClient`; `marketdata.py` `UpstoxMarketData`; `feed.py` (`authorize`, `decode`, `ws_connect`, `stream`); `token.py` `TokenInfo`; `instruments.py`; `mis.py`; `calendar.py` |
| Market data | `marketdata/models.py` (`Quote`, `Candle`, `FeedTick`, `DepthLevel`, `Health`); `provider.py` `MarketDataProvider`; `freshness.py`; `history.py` `HistoryCache`; `replay.py`; `session_rules.py`; `ratelimit.py`; `window.py` |
| Universe and references | `universe.py`; `corporate_actions.py`; `reference/{permissions,limits,store}.py` |
| Indicators | `indicators.py`: `ema`, `ema_slope`, `session_vwap`, `vwap_crossings`, `wilder_atr`, `relative_volume`, `efficiency_ratio`, `compute` |
| Scanner | `scanner/scan.py` (`run_scan`, `rank`, `classify`, `momentum`); `assess.py`; `quality.py`; `eligibility.py`; `restrictions.py` |
| Strategies | `strategy/momentum.py`, `reversal.py`, `lsrr.py`, each with `evaluate`, `plan_exits`, `bar_exit`; `common.py` (`eligibility`, `rank_universe`); `spec.py` (validation, locks) |
| Portfolio and risk | `portfolio/book.py` (`new_book`, `open_position`, `add_fill`, `reduce_position`, `check_daily_loss`, `reconcile`); `risk.py` (`evaluate_entry`, `evaluate_continuation`, `post_fill_check`, `allocate`, `intent_id`, `kill_switch_active`); `store.py` |
| Execution models | `execution/costs.py` `order_charges`; `fills.py` (bars); `quote_fills.py`; `depth_fills.py` (`walk`, `DepthLedger`) |
| Live paper layer | See 4.4 |
| Research | `simulator/engine.py` `Simulator` (`ingest`, `run`), `simulator/signals.py` (`StrategySignals`, `ScriptedSignals`), `backtest/*`, `session_replay.py`, `synthetic.py` |
| Data acquisition | `acquisition.py`, `qualification.py`, `readiness.py` |

### 4.4 `nse_trader/live/` in detail

| File | Role | Used by real live data? |
| --- | --- | --- |
| `market_state.py` | Latest price and depth; `qualify` checks a quote is fresh and valid | Yes (`feed run`) |
| `candles.py` `CandleBuilder` | Final 1-minute candles with a 20 s deadline | Yes (`feed run`) |
| `observe.py` `Observer`, `read_status` | Writes feed status, candles and health files | Yes |
| `session.py` `PaperSession` | One paper trading day | **No, tests only** |
| `paper_orders.py` `ParentOrder`, `ParticipationLedger` | Order lifecycle and partial fills | No |
| `protection.py` `TrailingStop`, `Protection` | Stops, targets, exit orders | No |
| `journal.py` `Journal` | Append-only, hash-chained event log | No |
| `checkpoint.py`, `replay.py`, `carry.py` | Save, rebuild and check state | No |
| `faults.py`, `fault_ack.py` | Fault records and user acknowledgement | CLI `paper status` / `acknowledge` only |
| `valuation.py`, `run_record.py`, `session_report.py`, `reconcile.py`, `thresholds.py` | Valuation, versions, report, comparison, locked limits | `thresholds.py` only |

### 4.5 Claude Code configuration

- `CLAUDE.md` holds the project rules. `.mcp.json` defines one server, `upstox` (`https://mcp.upstox.com/mcp`): 18
  read-only account tools, **no market data**. It currently needs the user to sign in again.
- No project hooks, agents or `.claude/settings.json`.

| Skill | Does | Limits |
| --- | --- | --- |
| `.claude/skills/market-status/SKILL.md` | Market phase, mode, kill switch | Read-only |
| `.claude/skills/market-data/SKILL.md` | Quotes, candles, health, universe, history | Read-only |
| `.claude/skills/scanner/SKILL.md` | Explains replay scans | Replay or synthetic only |

---

## 5. Existing capability matrix

### 5.1 Infrastructure

| # | Capability | Status | Evidence and limits |
| --- | --- | --- | --- |
| 1 | IST clock and 2026 calendar | Implemented and verified | 2026 holidays come from Upstox, not cross-checked with NSE. **2027 is empty**: from 1 Jan 2027 every weekday reads `calendar_unverified` |
| 2 | Upstox REST quotes and candles | Implemented and verified | Live in market hours, 3 Dec 2026, 11:38–11:46 only |
| 3 | Upstox token handling | Implemented and verified (STANDARD); not verified live (ANALYTICS) | STANDARD tokens expire at 03:30 daily. The one-year read-only Analytics Token has never been tried |
| 4 | WebSocket feed | Implemented, not verified live in market hours | Connected after the close on 22 Dec: 504 keys, 7 frames, 0 decode errors. No real disconnect seen |
| 5 | Live 1-minute candles | Implemented, not verified live | No market-hours candle has ever been built |
| 6 | Universe (Nifty 500) | Implemented and verified | 501 members mapped by ISIN; file from 3 Dec 2026. Refresh paused (permission); manual import works |
| 7 | Historical 1-minute dataset | Implemented and verified | `upstox-v3-1m-v001`, Jan 2022 to 2 Dec 2026. Current constituents only (survivorship bias) |
| 8 | Dashboard | Partially implemented | 10 read-only pages work. No live paper positions, decision trace or agent activity |
| 9 | Scheduling / continuous running | Missing | — |
| 10 | Logging | Partially implemented | Structured files and a journal; no general application log, no log rotation |
| 11 | Alerts | Missing | Only an in-code hook that prints to stderr |
| 12 | Database | Missing | Files only: JSON, JSONL, gzip |

### 5.2 Trading

| # | Capability | Status | Evidence and limits |
| --- | --- | --- | --- |
| 13 | Indicators | Implemented and verified | Tested offline and run on real history. Intraday 5-minute focus |
| 14 | Scanner | Implemented; live use **blocked** in code | `scan` without `--replay` exits 2 (`LIVE_BLOCKED` in `scanner/scan.py`) |
| 15 | Intraday strategies (3) | Implemented; negative results | Section 5.3 |
| 16 | Swing strategy | Missing | — |
| 17 | Risk manager | Implemented, not verified live | `portfolio@2`: 0.25 % risk per trade, 1 % total open risk, 1 % daily loss, 5 positions, 3 per side, 100 % exposure |
| 18 | Order lifecycle and depth fills | Implemented, not verified live | Synthetic quotes only |
| 19 | Live stop and target protection | Implemented, not verified live | Synthetic trades only; long only |
| 20 | Restart recovery | Implemented, not verified live | Tested with simulated restarts, no real process has been killed |
| 21 | Paper engine process | Missing | No runner or start command |
| 22 | Eligibility for paper longs | **Blocked** | U2: no live surveillance or suspension source |
| 23 | Transaction costs | Partially implemented | Intraday schedule only, marked unverified. **No delivery charges** |
| 24 | Kill switch | Partially implemented | Enforced inside `PaperSession`; no live process uses it yet. FLATTEN likewise |
| 25 | Claude trade proposals | Missing | Early "trade intent" idea in `docs/ARCHITECTURE.md`, superseded by D7 |
| 26 | News, announcements, sectors | Missing | The universe file does contain an `industry` for every stock |
| 27 | Agent memory | Missing | — |

### 5.3 Strategy evidence (simulated, historical)

Starting book ₹10,00,000 each. Costs and slippage are modelled and marked unverified. Longs relied on an
unverified assumption that the stocks were tradable.

| Strategy | Period | Trades | Net result |
| --- | --- | --- | --- |
| Momentum v2, conservative slippage | In-sample, 726 sessions | 7,572 | −99.8 % |
| VWAP reversal v2, conservative slippage | In-sample, 726 sessions | 700 | −23.7 % |
| LSRR v2, base slippage | In-sample, 737 sessions | 7,880 | −99.3 % |
| LSRR v2, base slippage | Validation, 248 sessions | 3,296 | −68.5 % |
| LSRR v2, base slippage | Out-of-sample, 225 sessions | 3,150 | −52.3 % |

- LSRR v2 lost under all three slippage settings in all three periods (out-of-sample −52 % to −83 %).
- All three lost money **before charges** too, after modelled slippage (LSRR v2 out-of-sample: −₹1,17,464), so
  charges are not the only problem.
- High trade counts multiplied the damage: about 14 trades a day out-of-sample. This supports the new
  "non-scalping" requirement.
- Sources: `docs/MOMENTUM_FORENSIC_AUDIT.md`, `runtime/backtest/historical/`,
  `runtime/research/lsrr2-20261219/logs/`.

### 5.4 Tests (run 2026-12-28)

| Suite | Result |
| --- | --- |
| Python | **1,066 of 1,066 passed**, 0 skipped, 352 s in parallel. Golden regression outputs unchanged |
| Dashboard API | 42 of 42 passed |
| Dashboard web | 95 of 95 passed; type check clean |

These tests are offline. They show the code follows its rules on synthetic data. They do not show live readiness.

---

## 6. Reusable components

### 6.1 Preserve as they are

| Component | Why |
| --- | --- |
| `clock.py`, JSON envelope, `--now` | Sound foundation for every new command |
| `brokers/upstox/client.py`, `marketdata.py`, `token.py` | Verified live; credentials handled safely |
| `portfolio/risk.py` | Cannot be overridden by a caller; every rejection carries reasons. Right place to check Claude's proposals |
| `execution/depth_fills.py`, `live/paper_orders.py` | Realistic partial fills; no double use of liquidity |
| `live/journal.py` | Tamper-evident record of what happened. Measured at about 1.8 ms per event |
| Versioned, locked specs (`strategy/spec.py`) | Gives strategy version history for free |
| `tests/test_no_order_code.py` | Enforces "no real orders" |

### 6.2 Extend

| Component | Extension needed |
| --- | --- |
| `cmd_feed` / `Observer` | Becomes the engine's input loop |
| `scanner/scan.py` | Live input, plus discovery signals beyond top gainers and losers |
| `PaperSession` | Live labels and mode, other signal sources, more than one strategy, speed |
| `portfolio/book.py` | Holding period, setup type, thesis and invalidation; separate swing and intraday books |
| `universe.py` `industry` field | Basis for sector grouping |
| `ui/api` allowlist and `ui/web` | Positions, proposals, decisions, memory, agent activity |

### 6.3 Correct before live use

| Problem | Where |
| --- | --- |
| Whole-day data re-checked for every single candle | `Simulator.ingest` called from `PaperSession._candles` |
| Mode, journal label, book and simulator modes fixed to "A" / synthetic | `PaperSession.__init__`, `_new_shadow` |
| Processing time over 60 s (part of S6), clock (S4), many-missing-stocks (S8), memory/disk (S9) and token (S10) limits are configured but not enforced in the session | `config/paper/paper_thresholds.v1.json` versus `live/session.py` |
| Entry blocked for the whole day after any restart (D17) | Correct as approved, but costly for an all-day agent; reconsider |
| `pyproject.toml` lists only 4 packages, so an installed copy would lack `live`, `scanner` and others | Works only when run from the repo root |

### 6.4 Duplicate or superseded

- `execution@4` and `lsrr@3` were superseded before use by `execution@5` and `lsrr@4`. Locked files; leave them.
- Two fill models exist on purpose: `fills.py` (historical bars) and `depth_fills.py` (live quotes). Keep separate.
- `PaperSession` runs a second "shadow" simulator just to obtain strategy decisions. An engine driven by proposals
  may not need it. Removing it would also remove the main speed problem.

### 6.5 Can the simulator become a persistent live paper engine?

**[RECOMMENDATION] No: use the paper layer (`live/`) instead.** `simulator/engine.py` fills from completed bars,
refuses live mode, and enters at bar opens, which cannot be reproduced live. `PaperSession` was built for this job
and already covers most of the list, on synthetic data:

| Need | In `PaperSession` | Gap |
| --- | --- | --- |
| Order lifecycle | Yes: working, partial, filled, cancelled, expired, unresolved | Long only; market-style entry only. No limit or breakout-trigger orders |
| Fill simulation | Yes: live depth, partials, slippage | Assumptions unmeasured against real quotes |
| Position persistence | Yes: checkpoint each minute and each fill | One day per session; multi-day holding is treated as an exception |
| Restart recovery | Yes, checked against the journal | Never exercised on a real process; no start command |
| Stop-loss monitoring | Yes, on live trade prices | Never run on live ticks |
| Duplicate-order prevention | Yes: `intent_id`, one position per stock | Per book only; needs a rule across swing and intraday |
| Transaction costs | Yes: intraday | Delivery charges missing; rates unverified |
| Any source other than the 3 strategies | Partly: `ScriptedSignals` injects prepared decisions | `STRATEGY_MODULES[...]` still supplies stop, target and exit rules |

---

## 7. Incomplete components and blockers

### 7.1 Blockers

| # | Blocker | Blocks | Who can clear it |
| --- | --- | --- | --- |
| 1 | No surveillance (ASM/GSM/ESM) or accepted suspension source (U2) | Every paper long | User decision; see below |
| 2 | Feed never observed in market hours | Trusting any live candle, stop or fill | One observed session |
| 3 | No engine process | Everything continuous | Development |
| 4 | `PaperSession` too slow at full universe | Paper trading on 501 stocks | Development |
| 5 | D7 versus Claude proposing trades | Proposal interface | User decision |
| 6 | No strategy with evidence; Q12 review outstanding | Paper trading under the approved phase gate | Recorded user decision |
| 7 | 2027 calendar empty | Fail-closed behaviour from 1 Jan 2027 | `calendar refresh` once Upstox publishes 2027, or a reviewed manual entry |
| 8 | Live circuit limits for derivative stocks unverified (Q9) | Lifting the live-scan block | Market-hours evidence |

**On blocker 1:** Upstox publishes a public suspended-instruments file that `brokers/upstox/mis.py` already
downloads and matches (`suspended_by_token`). It is **not** currently accepted as eligibility evidence, and the
local copy is from 3 Dec. It could plausibly settle *suspension*, after review. It does **not** cover ASM, GSM or
ESM, so surveillance stays unsolved.

### 7.2 Dependencies between unfinished parts

```
market-hours feed check ─► trusted live candles ─► live radar ─► proposals ─► paper entries
                                              └─► live stops ─────────────────────┘
engine process ─► snapshot files ─► Claude runs ─► proposals
eligibility decision ───────────────────────────────────────────► paper entries
delivery costs + multi-day positions + corporate actions ───────► swing paper trading
memory store ─► useful review and learning
```

### 7.3 Gap analysis for the new system

| Area | Exists | Missing |
| --- | --- | --- |
| **A. Early movers** | Relative volume, ranking, trend rules, opening-range and previous-day levels (inside `lsrr.py`) | Live scan; compression, breakout-distance, volume-surge, gap and relative-strength measures; ranking by *change* rather than by day's gain |
| **B. Swing** | Daily candles over REST, previous close, corporate-action guard | Everything else: daily indicators, setups, multi-day positions, gap risk, delivery costs, corporate-action handling while holding, separate limits |
| **C. Non-scalping intraday** | Three strategies, 5-minute engine, 15:10 exit | A setup with evidence; limits on trades per day, minimum expected move versus cost, cool-down after a loss |
| **D. Catalysts** | Nothing in Python. Claude can search the web interactively | Permitted source, timestamps, symbol matching, de-duplication, reliability label. NSE announcement access has the same permission problem (Q10) |
| **E. Sector rotation** | `industry` for all 501 stocks (20 groups; the largest has 98) | Sector returns, breadth and relative strength; history; sector index subscriptions |
| **F. Trade planning / portfolio** | Sizing, open risk, exposure, daily loss | Plan object (thesis, trigger, invalidation, expiry); sector and correlation limits; combined view of both books |
| **G. Memory and learning** | Journal and spec versions | See section 10 |
| **H. Autonomous paper execution** | Orders, fills, stops, journal (offline) | Engine process, live mode, proposals, eligibility |
| **I. Orchestration** | Claude Code can be scheduled (section 9) | Tick skills, snapshot command, schedule, missed-run handling |
| **J. Dashboard** | Feed, scanner replays, risk limits, health | Positions, proposals, decisions, memory, agent activity, alerts |

Swing and intraday must stay separate in B and C: different data (daily versus 1–5 minute), costs (delivery versus
intraday), exits, risk limits, books and performance reports.

---

## 8. Paper-trading readiness

**Verdict: not ready.** The offline engine is strong; the live path does not exist.

| Requirement | State |
| --- | --- |
| Live prices arrive and are trustworthy | Unproven in market hours |
| Decisions made from live data | Not connected |
| Longs can pass eligibility | No (U2) |
| Risk checks before every entry | Built, offline |
| Realistic paper fills | Built, offline; assumptions unmeasured |
| Stops work without Claude | Built, offline |
| Recovery after a crash | Built, offline; restart command missing |
| Runs at 501 stocks | No (section 9.2) |
| Positions held overnight on purpose | No |
| User can see positions and reasons | No |

`readiness` on 2026-12-28 reports NOT READY: 11 of 15 critical live controls unresolved. Part of that audit
predates the paper layer, so treat it as a checklist, not a score.

---

## 9. Continuous-operation readiness

### 9.1 Direct answers

**Can Claude Code run repeatedly?** Yes. Facts below are from the official documentation (read 2026-12-28) and this
machine's tools. None has been tried for this project.

| Method | Works for this project? | Limits |
| --- | --- | --- |
| `/loop` or in-session cron | Good for attended days | Minimum 1 minute; only while the session is open and idle; may start late; expires after 30 days; context keeps growing |
| Desktop scheduled task | **Best fit for unattended runs** | Fresh session each run; app must be open and PC awake; starts may be delayed by minutes; after a gap, one catch-up run |
| `claude -p` from Windows Task Scheduler | Possible alternative | `claude.exe` is installed. Loads `CLAUDE.md` and skills unless `--bare`; needs explicit tool permissions; how subscription runs are billed was not confirmed |
| Cloud scheduled task | No | Minimum 1 hour; no access to the local files or engine |

Because start times are approximate, **nothing time-critical may depend on a Claude run.**

**How do Python processes stay active?** Today, only while the terminal running `feed run` is open. A program
started by the Claude app may stop when the app updates, so the engine should be started by the user's terminal or
Windows Task Scheduler. Note that B1 rejected *supervisors*; a simple start-of-day task is a different thing, but it
needs the user's agreement.

**How do Claude and Python communicate?** By CLI commands returning JSON, and files under `runtime/`. This is
enough. No server or message queue is needed.

**Polled or streamed?** REST commands are polled. The feed is streamed.

**Is there a WebSocket implementation?** Yes: `brokers/upstox/feed.py` `stream`, with reconnection and backoff.
Reconnection is tested offline only.

**Recovery after a crash?** `PaperSession(resume=...)` restores from checkpoint plus journal and refuses if they
disagree. No command calls it. `feed run` restarts cleanly but earlier minutes stay unavailable for that day.

**Are open positions protected if Claude is unavailable?** By design yes: stops live in Python. In practice no,
because nothing runs live. **If the Python engine or PC stops, paper positions are unprotected**; nothing detects a
hang (B1). For paper money that is tolerable if clearly shown.

**Machine:** 15.7 GB RAM (3.6 GB free when checked), 138 GB disk free. Sleep is disabled in the active power plan;
closing the lid may still sleep it.

### 9.2 Measured problem: speed at full universe

Probe on 2026-12-28: `PaperSession`, synthetic candles only, no trades, no signals. Other probes were running in
parallel, so treat values as approximate.

| Stocks | Minute 5 | Minute 10 | Latest measured |
| --- | --- | --- | --- |
| 100 | 0.25 s | 0.38 s | 1.6 s at minute 50 |
| 501 | 3.1 s | 6.1 s | 7.4 s at minute 12 |

- **Cause (profiled):** each finalised candle calls `Simulator.ingest`, which re-validates every bar of every stock
  for the whole day. In the profile, this took about half the total time. The full-state checkpoint and a scan of
  all stocks and minutes (`_ready_minute`) were next.
- **Consequence:** if growth stays near 0.6 s per minute, processing would pass 60 s after roughly 100 minutes.
  Signals expire after 60 s, so entries would stop. This is an extrapolation; I did not run a full day.
- **Not affected:** the feed observer (`Observer`) does not use this code.
- **Fixes to consider:** ingest once per minute in one batch; validate only new bars; write checkpoints
  incrementally; or track only shortlisted and held stocks in the paper engine.

### 9.3 What a day would need

| Time | Python | Claude |
| --- | --- | --- |
| 08:30–09:00 | Token, calendar, instruments, eligibility files, start engine | Pre-market brief: overnight news, open swing positions, watchlist |
| 09:15–09:45 | Stream, build candles, protect positions. No early entries unless the strategy allows | Read opening snapshot; update watchlist |
| 09:45–14:30 | Radar each minute, check proposals and triggers, manage stops | Review every 10–15 minutes, or sooner when the radar flags something |
| 14:30–15:10 | No new intraday entries; close intraday positions | Decide on swing candidates |
| 15:10–15:40 | Finish exits | — |
| After 15:45 | Reconcile, daily report, daily candles | Post-market review; write lessons |

The entry cutoff (14:30) and square-off (15:10) come from `config/strategies/common.v3.json`. According to Upstox's
announcement (read 23 Dec, not re-checked), since 7 Dec 2026 stocks in the closing auction trade continuously until 15:30, followed by the auction to 15:40; Upstox squares off
intraday positions at 15:20.

---

## 10. Memory readiness

[FACT] There is no agent memory. What survives a restart today is market data, backtest files and, if a paper
session ran, its journal and checkpoint.

| Information | Today | Build |
| --- | --- | --- |
| Market observations | Feed files only (prices, health) | `observations`: time, symbol or sector, type, computed evidence, source |
| Watchlists and invalidation | None | `watchlist`: thesis, trigger, **invalidation**, expiry, state history |
| Claude's analyses and decisions | None (`agent_note` exists only as a journal event name) | `decisions`: what was seen, considered, chosen **and rejected**, with snapshot id |
| Trade plans | None | `plans`: strategy, version, entry, stop, target, expiry, reason |
| Paper orders and fills | Journal format exists | Keep the journal as the source of truth |
| Open and closed positions | Book inside the checkpoint | Keep; add a queryable copy |
| Outcomes | `book["closed"]` | `outcomes`: P&L, R, best and worst excursion, followed plan or not |
| Performance by strategy | Backtest metrics only | Python report per strategy and version, always with trade count |
| Repeated mistakes | None | `lessons`: tag, linked trades, count, status (candidate / confirmed / retired) |
| Strategy versions and approvals | `baselines.lock.json`, `docs/` | `changes`: proposal, evidence, user approval, version |

**[RECOMMENDATION] Use one SQLite file** (`runtime/memory/agent.db`). It is in Python's standard library, so it
needs no new dependency, and questions like "what happened the last five times we traded this setup?" become simple
queries. Rules:

- The hash-chained journal stays the truth for orders, fills and positions. SQLite holds a rebuildable copy of
  these, plus Claude's observations and lessons, which exist only there and need a backup.
- Only Python writes, through commands such as `memory add`. Claude never edits the file.
- **Learning means proposing changes, not making them.** A lesson becomes a rule only through a new locked version
  that the user approves. With few trades, results are mostly noise; Python should print the sample size with every
  statistic.

---

## 11. Proposed target architecture

[RECOMMENDATION] throughout. The aim is the smallest reliable design that reuses this repository.

```
            Upstox WebSocket + REST (read-only)
                          │
        ┌─────────────────▼──────────────────┐
        │ PYTHON ENGINE  (one process)        │
        │  feed ► candles ► market radar      │
        │  proposal checks ► risk ► triggers  │
        │  paper orders ► fills ► STOPS       │
        │  books: INTRADAY │ SWING            │
        └───┬───────────────┬────────────────┘
   snapshot │        journal│checkpoint          ▲ proposal files
            ▼               ▼                    │ (checked, may be refused)
        runtime/engine/   runtime/paper/         │
            │                                    │
        ┌───▼────────────────────────────────────┴───┐
        │ CLAUDE CODE  (short run every 10–15 min)    │
        │  skills: brief · radar review · intraday    │
        │  planner · swing planner · catalyst · EOD   │
        └───┬────────────────────────────────────────┘
            ▼
        memory (SQLite) ◄── Python commands      Dashboard: read-only view of all
```

**Division of work**

| Python only | Claude only |
| --- | --- |
| Every number, indicator, size, limit, fill, cost and P&L | Which stocks deserve attention, and why |
| Accepting or refusing a proposal | Writing a thesis, invalidation and plan |
| Triggers, stops, targets, time exits | Reading news and judging relevance |
| Saving state and recovery | Reviewing outcomes; proposing rule changes |

**Proposal contract (the key new interface).** Claude submits; it never executes.

- Fields: `strategy` (`swing` or `intraday`), setup and version, symbol, side, entry trigger, stop, target,
  valid-until, thesis, invalidation, evidence ids, snapshot id.
- Claude chooses prices **from levels Python has computed** and passes a reference to them, so the rule that Claude
  never calculates prices still holds.
- Claude does not send a quantity. Python sizes the trade.
- The engine refuses a proposal that is stale, duplicated, ineligible, over a limit or badly formed, and records the
  reason.
- Claude may cancel a plan, tighten a stop or request an exit. It may not loosen a stop or increase risk.

**Suggested new files**

| Path | Purpose |
| --- | --- |
| `nse_trader/engine/runner.py` | The loop: feed, clock, radar, books, state files |
| `nse_trader/engine/proposals.py` | Validate and store proposals |
| `nse_trader/radar/` | Early-mover, unusual-volume, breakout and sector measures |
| `nse_trader/swing/` | Daily-bar setups and multi-day position rules |
| `nse_trader/memory/store.py` | SQLite access |
| `config/strategies/portfolio_intraday.v1.json`, `portfolio_swing.v1.json` | Separate limits |
| `.claude/skills/<name>/SKILL.md` | One small skill per task |

**Keep out:** message brokers, containers, multiple services, a second watchdog, more config layers. The user has
rejected this kind of growth before.

---

## 12. Recommended implementation sequence

Every step ends with tests, an updated `SYSTEM_CAPABILITIES.md` and a review.

| Step | Deliver | Done when |
| --- | --- | --- |
| **0** | Decisions R1–R6 (section 13); 2027 calendar when published | Decisions recorded in `docs/ARCHITECTURE.md` |
| **1** | One observed market session with existing code | Section 14 criteria |
| **2** | Engine process: feed, candles, snapshot, health. **No trading** | Runs a full session; survives one forced restart; meets the 5 s target at 501 stocks |
| **3** | Radar: unusual volume, near-breakout, relative strength, sector strength | Live list on the dashboard, each entry with its evidence and first-seen time |
| **4** | Memory store and first Claude skills: pre-market, review, end of day | Claude's observations are saved and later scored against what happened |
| **5** | Proposals in **shadow**: accepted or refused, never filled | Several sessions with full reasons recorded |
| **6** | Intraday paper trading, one setup, small limits | Fills, stops, restart and kill switch verified live |
| **7** | Swing paper trading: delivery costs, multi-day positions, corporate actions | A position held over several days, including a restart |
| **8** | Catalysts, once a permitted source is agreed | Every item has a source, time and symbol |
| **9** | Weekly review and approved strategy versions | First user-approved change backed by paper outcomes |

**Why observe before trading:** steps 1–5 produce useful evidence about whether the radar spots moves early,
without needing the eligibility blocker solved. **Why intraday first:** the existing engine already fits it. Swing
needs new costs, positions and corporate-action rules.

---

## 13. Important risks and design decisions

### 13.1 Decisions needed from the user

| # | Decision | Recommendation |
| --- | --- | --- |
| **R1** | May Claude propose paper trades? This replaces D7 | Yes, with Python able to refuse, no quantity from Claude, and no loosening of risk |
| **R2** | How may longs qualify while surveillance data is missing (U2)? | Keep blocked through step 5. Then choose: a permitted source, or a user-maintained list with a date that expires daily. Do not silently assume eligibility |
| **R3** | Paper trading without a proven strategy (phase gate, Q12) | Record it explicitly as an experiment to gather evidence, not as an expected profit |
| **R4** | Separate capital for swing and intraday? | Yes: two books, plus a combined exposure cap and a rule for the same stock in both |
| **R5** | Does D17 (no entries after any restart) still suit an all-day agent? | Keep for now; revisit after real restart data |
| **R6** | What starts the engine each day? | Manual start in steps 1–3, then a Windows start-of-day task |
| **R7** | Must the engine track all 501 stocks for trading? | Radar on all; trading engine only on shortlisted and held stocks. All stay streamed in Full mode, so U1 is respected |
| **R8** | Where do announcements come from? | Undecided. Needs a licence check before any automated download |

Existing decisions that a **swing** book would change: square-off and carry-over rules (positions held overnight are
currently treated as an error to be exited next morning), the intraday-only cost schedule, and MIS-based eligibility
(delivery trades do not need MIS).

### 13.2 Risks

| Risk | Why it matters | Mitigation |
| --- | --- | --- |
| No edge | All three tested strategies lost after costs | Few, larger-target trades; compare against doing nothing and against the index |
| Learning from noise | A few dozen trades prove little | Sample size on every figure; user approves rule changes |
| Claude inventing evidence | Language models can state unsupported facts | Every claim must cite a snapshot, journal or source id; Python rejects missing references |
| News text containing instructions | Web pages may try to steer Claude | Treat news as data; proposals still pass Python's checks |
| Paper fills too optimistic | Displayed depth is not guaranteed liquidity | Keep conservative rules; measure real spreads |
| PC sleep, update or internet loss | No protection while stopped | Show "unprotected" clearly; consider an off-desk alert |
| Daily token | Someone must renew it each morning | Consider the read-only Analytics Token after a test |
| Usage limits | A run every 10–15 minutes is roughly 25–35 runs a day | Compact snapshots; skip a run when nothing changed |
| Overbuilding | The user has already had to stop this twice | One visible result per step |

---

## 14. Exact next implementation milestone

### Milestone 1: observe one complete market session

**Goal:** find out whether the live data can be trusted, before building anything on it. The code exists; this
needs no new trading features.

**Needs from the user:** approval for a live read-only session (none is currently active), a valid token set in
their own terminal, internet from 09:00 to 15:45, and the PC awake. 29, 30 and 31 December 2026 are the last
trading days the current calendar covers.

**Steps**

1. Refresh the public Upstox instrument and MIS files.
2. Start `feed run` before 09:15 and leave it running until about 15:45.
3. Once during the session, disconnect the internet for about a minute, then reconnect.
4. After the close, run `tools/feed_validation.py` with and without `--fetch`.
5. Record the answers to Q4, Q5, Q6, Q13 and Q14.

**Done when**

| Check | Target |
| --- | --- |
| Feed stays connected, or recovers by itself after the forced drop | Yes, with the gap recorded |
| Decode errors | 0, or each explained |
| Candles final within 20 s | At least 99.5 % (approved objective O2), or a measured reason why not |
| Live candles equal Upstox's own 1-minute candles | At least 99.5 % (provisional objective O11), differences listed |
| Quiet stocks | It is known whether missing minutes are "no trades" or lost data |
| Report saved | `runtime/live/feed/validation-<date>/report.json` |

**Can be built alongside, offline:** the speed fix in section 9.2, with a test that processes 501 stocks for a full
synthetic day within the 5 s target.

**Not in this milestone:** proposals, paper orders, Claude scheduling, swing, news.

**If the check fails:** fix the data layer first. A radar or stop built on wrong candles would be wrong too.

---

## 15. Commands to run and test the current project

Run from the repository root in PowerShell. Python 3.11 is installed.

**Status (offline, safe any time)**

```powershell
python -m nse_trader status
```
```powershell
python -m nse_trader calendar show --days 6
```
```powershell
python -m nse_trader feed status --summary
```
```powershell
python -m nse_trader paper status
```
```powershell
python -m nse_trader risk show
```
```powershell
python -m nse_trader readiness
```

Exit code 1 is a valid "no": expected today from `feed status` (not running), `readiness` (not ready) and
`calendar show` (when the range reaches 2027). `scan` without `--replay` exits 2 by design.

**Tests (offline, no token)**

```powershell
python -m unittest discover -s tests -t .
```

This takes roughly 18 minutes in one process. For one area, for example the paper engine:

```powershell
python -m unittest tests.test_paper_session tests.test_paper_safety tests.test_paper_carry_faults
```

Dashboard tests:

```powershell
Push-Location ui/api; python -m unittest discover -s tests -t .; Pop-Location
```
```powershell
Push-Location ui/web; npm test; Pop-Location
```

**Dashboard** (two terminals, then open http://localhost:5173)

```powershell
Push-Location ui/api; python -m trader_api --port 8765
```
```powershell
Push-Location ui/web; npm run dev
```

**Live, read-only (needs `UPSTOX_ACCESS_TOKEN` set by the user in the same terminal; only with their approval)**

```powershell
python -m nse_trader md-health
```
```powershell
python -m nse_trader instruments refresh
```
```powershell
python -m nse_trader mis refresh
```
```powershell
python -m nse_trader feed run
```

After the session, replacing the date:

```powershell
python tools/feed_validation.py --day 2026-12-29 --fetch
```

**Further reading, in order:** `CLAUDE.md`, `docs/ARCHITECTURE.md`, `SYSTEM_CAPABILITIES.md` (§1, §3, §10.13),
`docs/PAPER_TRADING_DESIGN.md` (§8, §12, §13), `docs/LIVE_PAPER_TRADING_PLAN.md`,
`docs/SIMPLIFICATION_PROPOSAL.md`.
