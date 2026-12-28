# Live NSE paper-trading bot: architecture audit and implementation plan

Status: **PROPOSAL, nothing implemented.** Written 2026-12-20 against HEAD
`4830b1b` (verified, working tree clean, equals `origin/main`). No code,
configuration, strategy, risk, execution or data was changed to write it.

This plan **extends the approved paper-trading design**
(`docs/PAPER_TRADING_DESIGN.md`, decisions D1-D18, approved 2026-12-15). It
does not replace it. Where this request conflicts with an approved decision or
with LSRR v2, the conflict is listed in section 0 and in section 10. It is not
resolved here by assumption.

**Decisions recorded 2026-12-20 (user):**
- **U1:** Full mode for the entire tradable universe; LTPC only for
  watch-only / display.
- **U2:** long eligibility stays fail closed; Mode B records rejected
  signals with reasons.
- **U3:** `execution@4` + `lsrr@3` (differs from v2 only in its execution
  reference); v2 unchanged.
- **U4:** LSRR v2 is Mode B only, with no Mode C exception.
- **U6 (2026-12-20):** paper fills use the live bid/ask spread plus an
  additional 1 bps per side. The spread and the additional slippage are recorded
  separately, and the 1 bps is configurable and versioned in `execution@4`.

- **U5 and Q7 (2026-12-20):** approved as recorded in `docs/ARCHITECTURE.md` 3g
  (`paper_protection@1`, `execution@5`, `lsrr@4`; S11 exit-attempt alert).

Also recorded in `docs/ARCHITECTURE.md` 3g and in `docs/PAPER_TRADING_DESIGN.md`
section 12. `execution@4` / `lsrr@3` and `execution@5` / `lsrr@4` are locked
(current versions unchanged). U7-U14 remain open.

Labels used:
- **TESTED (synthetic)**: implemented, offline unit tests on synthetic fixtures only.
- **TESTED (real data, offline)**: run on the real historical dataset.
- **LIVE-VERIFIED**: exercised against the real Upstox API (date given).
- **DESIGN ONLY**: approved or proposed in a document, no code.
- **MISSING**: neither designed nor built.
- **UNVERIFIED**: a fact taken from documentation and never checked live.

---

## 0. Findings that change the request (read first)

**F1. Two-stage subscriptions cannot feed LSRR v2.**

The request asks for broad LTPC monitoring plus dynamic Full subscriptions
for a shortlist. The plan cannot rest on that, for four reasons:

1. **LSRR evaluates every universe stock at every 5-minute decision time.**
   The decision replay confirms this: about 37,600 decisions a session,
   which is about 75 decision times × about 500 stocks. It is not a
   shortlist strategy.
2. **Each decision needs today's complete 5-minute bars from 09:15.** That
   covers ORH/ORL from the 09:15-09:25 bars, the previous completed bar
   (approach rule), the signal candle and ATR14 on 5-minute bars.
3. **LTPC carries only `ltp`, `ltt`, `ltq` and `cp`** (UNVERIFIED, per
   Upstox docs). It has no OHLC and no cumulative volume (`vtt`), so
   1-minute candles cannot be built from it with verified completeness.
   D2 allows tick reconstruction **only** when completeness is verified.
4. **A stock promoted to Full mid-session has no live bars for the minutes
   before promotion.** D2 forbids REST/historical data from filling live
   gaps or generating live signals. A promoted stock could therefore never
   produce a valid LSRR signal that day.

**Recommendation:** subscribe the whole tradable universe in **Full** mode on
one connection. That is 501 equities + 3 indices = 504 keys against a
documented Full limit of 2,000 (UNVERIFIED). This is the approved design
(5.1).

The tiering is still built, but as a **policy layer** with two parts:
- **Tradable tier (Full).** Everything the strategy may trade.
- **Watch tier (LTPC).** Instruments that can never be traded: extra
  indices, sector indices, and anything over the Full limit.

The screener still shows lightweight / detailed / shortlisted / rejected / held
states. "Shortlisted" is the scanner's display ranking, which never feeds
the simulator (design 5.4).

Dynamic promotion is implemented and tested, but with the default
configuration nothing tradable is ever LTPC-only. The alternative, amending
D2 to allow a labelled REST backfill at promotion, is listed as decision
U1. It is **not recommended**: it reintroduces REST-sourced bars into live
decisions.

**F2. With today's eligibility rules, paper mode rejects every long.**

- `common.eligibility` in paper mode passes a control only in the
  VERIFIED or RESTRICTED state.
- A long needs `series`, `suspension`, `mis` and `surveillance_long`, plus
  current circuit limits.
- No live source exists for surveillance (ASM/GSM/ESM) or suspension
  status, so both are UNKNOWN. The `scanner/restrictions.py` rules are all
  UNVERIFIED.
- Live MIS can be VERIFIED (fresh Upstox MIS file). Live series needs a
  fresh instrument file with a fetch record.

Mode C would therefore produce **zero paper trades**, and that is the
correct fail-closed result. Mode B (observation) is unaffected: signals
are still evaluated and journalled with the eligibility failure. This plan
does not invent a source. Decision U2.

**F3. The name `execution@3` is already taken.**

- The approved D4 paper execution (quote-based, bid/ask, S3) was to be
  "new spec `execution@3`".
- `execution@3` now exists as the **LSRR historical convention**: entry at
  the first 1-minute open in [T+1, T+6).
- `lsrr@2` has `requires_execution: "execution@3"`, and `spec.run_refs`
  enforces it.

So the paper execution spec must be a **new version (proposed
`execution@4`)**. Running LSRR on it needs one of two changes:
- a new `lsrr@3` that differs only in `requires_execution`; or
- a paper-only run-ref rule that lets paper mode name its own execution
  spec.

Both are spec-level changes that need approval. Decision U3. LSRR v2's
signal and exit rules stay untouched either way.

**F4. LSRR v2 did not pass the phase gate.**

The controlled research run that is still in progress has these
**interim** results (validation and out-of-sample not finished):

| In-sample costs | Return | Mean net R | Gross before slippage |
| --- | --- | --- | --- |
| Base | −99.3 % | −0.44 R | −0.014 R, CI [−0.039, +0.013] |
| Conservative | −99.9 % | −0.60 R | — |
| Severe | −99.97 % | −1.00 R | — |

Gross before slippage shows no edge before costs.

Under ARCHITECTURE section 4 and the design's project dependency:
- Paper trading (Mode C) needs a strategy with out-of-sample evidence
  after costs. **LSRR v2 does not have it.**
- Running Mode C anyway is allowed only by the user's explicit, recorded
  decision with the reason: "experimental, expected to lose, for pipeline
  validation".
- The earlier momentum-investigation dependency also still needs a
  recorded clearance.

Building everything and running **Mode B (observation)** is not blocked by
this. Decision U4.

**F5. Trailing-stop timing must be stated, not assumed.**

- The LSRR trailing stop moves on **completed 1-minute bars with volume >
  0**, active from the next bar (`simulator` step 4b).
- D10 triggers stops on **live `ltp` crossings**.

Proposal: the **stop level** keeps its existing rule (completed, finalised
1-minute bars only), and the **trigger** is the D10 live crossing. Decision
U5.

**F6. Slippage double-counting is still open (Q8).**

`execution@4` fills at bid/ask. Adding the conservative 5 bps on top may
double-count, which the request forbids. Q8 must be decided before Mode
C. Decision U6.

---

## 1. Current-state architecture audit

### 1.1 Market data and Upstox

| Component | Where | Status |
| --- | --- | --- |
| REST client (auth header, UA, retry/backoff, 429/5xx, no retry on 4xx) | `brokers/upstox/client.py`, `marketdata/ratelimit.py` | TESTED (mocks); **LIVE-VERIFIED 2026-12-03**, except rate limits (deliberately not tested) |
| Auth / token | env `UPSTOX_ACCESS_TOKEN` only; expiry rule 03:30 IST; `md-health` | LIVE-VERIFIED (token via market status; profile blocked by static-IP `UDAPI1221`). **No token-acquisition helper** (MISSING by design) |
| Quotes (≤ 500 keys/request, circuit limits, freshness) | `brokers/upstox/marketdata.py`, `marketdata/freshness.py` | LIVE-VERIFIED (501-key snapshot in 0.46 s) |
| Intraday / historical / daily candles | same | LIVE-VERIFIED (daily: mocked only) |
| Instrument master + ISIN mapping | `brokers/upstox/instruments.py`, `universe.py` | LIVE-VERIFIED (501/501 mapped) |
| MIS file (live-only VERIFIED when fresh) | `brokers/upstox/mis.py` | TESTED (mocks); not consumed by scan or strategy |
| **WebSocket Market Data Feed V3** | — | **MISSING** (DESIGN ONLY: design 5.1; D9 dependencies approved, not installed; proto not downloaded) |
| Live candle builder (I1, D3 20 s finalisation) | — | **MISSING** (DESIGN ONLY: design 5.2) |
| Subscription manager | — | **MISSING** (not in the design; new here) |

### 1.2 Scanner, universe, indicators

| Component | Status |
| --- | --- |
| Nifty 500 universe (current list; survivorship bias) | TESTED, LIVE-VERIFIED import |
| Indicator engine (EMA, VWAP, ATR, RVOL, ER) | TESTED (synthetic); run on real data in backtests |
| Stage-5 scanner `scan` + `replay-session` | TESTED (synthetic); **live scanning refused** (`ScanError`) by design |
| Data quality + eligibility (`quality`) | TESTED; live-verified for one stock (RELIANCE) |
| Side eligibility, restrictions (series, MIS, surveillance, short selling, corporate actions) | TESTED; **every real stock fails closed** (no live surveillance or corporate-action source) |

### 1.3 Strategy, simulator, risk, portfolio

| Component | Status |
| --- | --- |
| `lsrr@2` (`strategy/lsrr.py`) | TESTED (synthetic, 30 v2 tests). **TESTED (real data, offline)**: in the research run in progress; in-sample result in F4 |
| `StrategySignals.decide(view)` | TESTED; used by every backtest |
| `Simulator` (`simulator@2`): 8-step minute loop, stop-update hook 4b, unresolved reporting, `save_run`/`load_run` | TESTED; run on real data in backtests. **Batch only**: there is no `ingest()` (design P1 not built) |
| Execution `execution@3` (LSRR historical convention) | TESTED; HISTORICAL CONVENTION, not live execution |
| Quote-based paper execution (D4) | DESIGN ONLY; needs a new spec version (F3) |
| Costs (`execution/costs.py`) | TESTED; schedule **UNVERIFIED** |
| Book, risk gate, sizing, daily loss, KILL, reconciliation | TESTED (synthetic + backtests); KILL is read by the simulator |
| Paper mode in strategy / book / risk | Present as a mode value; paper rules (VERIFIED evidence, missing circuit rejected) TESTED (synthetic). **No paper session has ever run** |

### 1.4 Paper-trading design D1-D18

Everything below is **DESIGN ONLY**: approved 2026-12-15, nothing built.

- **D1 / approvals.** Approvals (TTY-only, one trading day; Mode B and
  Mode C separate).
- **D2 / D3 / S1.** Feed candles as the primary source; 20-second
  finalisation; REST for pre-open and post-market only.
- **D4.** Achievable quote-based fills.
- **D5.** Long-only.
- **D6.** Flatten-all.
- **D7.** No per-trade approval. Replaced 2026-12-29 by D19: Claude decides, Python limits and executes
  (`docs/AI_DESK.md`).
- **D8.** Limits S1-S10 and objectives O1-O12 (values approved). They
  are not written yet: `config/paper/thresholds.v1.json` does not exist.
- **D9.** Pinned `websockets` + `protobuf`.
- **D10-D13.** Stops, outages, valuation ladder; ladder parameters open
  (Q15).
- **D14.** Cash equities only.
- **D15-D18.** Critical faults, containment, recovery, monitoring chain;
  thresholds and mechanisms open (Q16, Q17, Q20, Q21).
- **Still open:** Q4-Q11, Q13-Q17, Q20, Q21.

### 1.5 API, dashboard, journal, health

| Component | Status |
| --- | --- |
| UI API (`ui/api`, FastAPI, loopback, GET-only, allowlisted CLI subprocess) | TESTED (40 tests) |
| Dashboard (`ui/web`, React): Market Overview, Scanner (saved audits), Stock Analysis, System Health, Risk Control, Portfolio, Backtesting Lab, AI Control Centre (placeholder), Settings (read-only) | TESTED (91 tests); live pages show REST data only |
| Append-only paper journal, heartbeats, watchdog, supervisor | **MISSING** (DESIGN ONLY 5.10, 5.13) |
| Health: `md-health`, `readiness`, `status`, test status | TESTED; `readiness` = NOT READY |

### 1.6 Claude Code skills and instruction files

- **Skills:** `.claude/skills/market-status`, `market-data` and `scanner`.
  All are read-only and replay-only for scanning.
- **Instruction files:** `CLAUDE.md`, `SYSTEM_CAPABILITIES.md`,
  `docs/ARCHITECTURE.md`.
- **Designed but not built:** the `paper-session` skill (design 5.11).

### 1.7 Safety posture today

- **Mode:** `mode` must be `"paper"`. Live is refused in config, the
  simulator, the backtester and the book.
- **Order code:** none in the package (no order endpoint or method). The
  P0 package-scan test that would prove this is **not yet written**.
- **Kill switch:** KILL is honoured by the simulator. Nothing live exists
  to honour it yet.

---

## 2. Proposed end-to-end architecture

Additive. The engine is an adapter that feeds **finalised live bars** into the
**existing** simulator (design principle 1). Claude is outside the trade path.

```
                    ┌──────────────────── PRE-OPEN (08:30-09:10, REST read-only) ───────────────────┐
                    │ paper prepare: calendar, token (S10), NTP (S4), universe∩evidence, 10-session  │
                    │ 5m history + 20-session daily (ADTV, PDH/PDL, slot RVOL baseline), prev close, │
                    │ MIS file, instrument file (series), circuit limits (quote) → prep/<date>.json   │
                    └───────────────────────────────────────┬──────────────────────────────────────┘
                                                            │ (frozen, hashed)
Upstox Feed V3 (wss, protobuf)                              v
   │  frames                          ┌──────────────── ENGINE PROCESS (paper run) ─────────────────┐
   v                                  │                                                             │
[A] FeedConnection ──ticks/quotes──> [C] MarketState (latest LTPC/Full per key, depth, ages)      │
   ^   (state machine, S2, O8)         │        │                                                    │
   │                                   │        v                                                    │
[B] SubscriptionManager <── policy ──  │  [D] CandleBuilder (I1 + tick validation, 20 s deadline)    │
   (tiers, limits, sub/unsub,          │        │ finalised 1m bars (+provenance) / unavailable      │
    retries, key mapping)              │        v                                                    │
                                       │  [E] Recorder: bars/, quotes/, late/ (hash-chained)         │
                                       │        │                                                    │
                                       │        v                                                    │
                                       │  [F] Simulator.ingest() + run(until) ── existing code:      │
                                       │      derive 5m → StrategySignals(lsrr@2) → risk.evaluate    │
                                       │      → paper fills (execution@4, MarketState quotes, S3)    │
                                       │      → book.py; stop hook 4b; 15:10 square-off; daily loss  │
                                       │        │                                                    │
                                       │  [G] ProtectiveLoop: ltp-crossing stop/target triggers      │
                                       │      (D10), valuation ladder (D13), KILL/FLATTEN, S1-S10     │
                                       │        │                                                    │
                                       │  [H] Journal (append-only, hash-chained) + checkpoint/min   │
                                       │      + heartbeat (per protective subsystem)                 │
                                       │  [I] DisplayScanner (Stage-5 scan on the same bars; display │
                                       │      only, never feeds [F])                                 │
                                       └──────────────┬──────────────────────────────────────────────┘
                                                      │ files under runtime/paper/<date>/<run>/
          ┌───────────────────────┬───────────────────┼──────────────────────┬──────────────────────┐
          v                       v                   v                      v                      v
  [J] Watchdog process    [K] OS supervisor   [L] read-only CLI      [M] UI API (GET,       [N] Claude skills
  (stdlib, read-only)     (Task Scheduler,    paper status|journal|  allowlisted CLI)       (read-only; may only
                          Q20, approval)      trace|trade|report…    → dashboard             create KILL/FLATTEN,
                                                                                            write paper note)
```

Process model:
- **One engine process per session** (`paper run`). It has no Claude
  dependency and no UI dependency, and it is started by the user. The
  approved design also allows a Claude tick to start it after a TTY
  approval exists: decision U9.
- **A watchdog process** and an **OS-level supervisor** (D18).
- **The UI and Claude are readers.**

---

## 3. Files to create and files to modify

### 3.1 New files

| Path | Purpose | Phase |
| --- | --- | --- |
| `config/paper/thresholds.v1.json` | D8 S1-S10 / O1-O12 values exactly as approved; lock entry | P0 |
| `config/paper/subscriptions.v1.json` | tier policy, limits (`max_full_keys`, `max_ltpc_keys`, `max_change_rate`), watch-list keys; locked | P0 |
| `config/paper/valuation.v1.json` | D13 parameters, **left unset until Q15 is decided** (the file refuses to load with nulls in Mode C) | P0 (structure), values later |
| `config/strategies/execution.v4.json` | D4 quote-based paper execution (U3, U6); new locked baseline | P4 (after approval) |
| `nse_trader/live/__init__.py` | package | P1 |
| `nse_trader/live/thresholds.py` | load/validate/lock-check the paper config files | P0 |
| `nse_trader/live/candles.py` | pure CandleBuilder: I1 finalisation, tick validation, completeness check, D3 deadline, late recording, provenance | P2 |
| `nse_trader/live/market_state.py` | pure latest-state store: LTPC/Full snapshots, depth, per-key ages, S3 quote qualification | P2 |
| `nse_trader/live/subscriptions.py` | pure SubscriptionManager: desired set from policy + held positions + scanner shortlist; diff → sub/unsub/change_mode batches under limits; retry and mapping-failure handling | P3 |
| `nse_trader/live/journal.py` | append-only hash-chained journal (`seq`, `prev_sha`, verified fsync), event schema, reader with chain verification | P1 |
| `nse_trader/live/recorder.py` | bars/quotes/late per-minute files, hash-chained | P4 |
| `nse_trader/live/protective.py` | ltp-crossing triggers (D10), valuation ladder (D13), FLATTEN, entry-block registry (S1-S10) | P4 |
| `nse_trader/live/runner.py` | session runner wiring A→H; checkpoint per minute; S7 restart; outage rule (D11) | P4 |
| `nse_trader/live/prepare.py` | `paper prepare` pre-open preparation (REST, read-only) | P5 |
| `nse_trader/live/approvals.py` | TTY-only `approve-mode` (D1) | P6 |
| `nse_trader/live/health.py` | heartbeats, protection status (PROTECTED / DEGRADED / PROTECTION_UNVERIFIED), fault records (D15-D18) | P4 |
| `nse_trader/live/watchdog.py` | watchdog process (stdlib, read-only) | P4 |
| `nse_trader/live/explain.py` | read-only projections over the journal: decision trace, trade lifecycle, session summary (facts only, never recomputed from current state) | P6 |
| `nse_trader/live/eod.py` | post-market bar reconciliation, parity replay, report | P7 |
| `nse_trader/brokers/upstox/feed.py` | WebSocket transport + authorize + protobuf decode → normalised records; injected transport; the only importer of `websockets`/`protobuf` | P3 |
| `nse_trader/brokers/upstox/proto/MarketDataFeedV3.proto` (+ generated module, SHA-pinned) | decoder | P3 (download needs approval, Q11) |
| `requirements-live.lock` | hash-pinned `websockets`, `protobuf` (D9) | P3 |
| `tests/test_live_journal.py`, `test_live_candles.py`, `test_live_market_state.py`, `test_live_subscriptions.py`, `test_live_feed.py`, `test_live_runner.py`, `test_live_protective.py`, `test_live_prepare.py`, `test_live_approvals.py`, `test_live_health.py`, `test_live_explain.py`, `test_no_order_code.py`, `test_simulator_incremental.py` | offline tests (fakes only) | per phase |
| `tests/live_fixtures.py` | synthetic feed frames, fake transport, fake clock | P2 |
| `.claude/skills/paper-operator/SKILL.md` … `eod-reviewer/SKILL.md` | six skills (section 4) | P6 |
| `ui/web/src/pages/Live*.tsx`, `ui/web/src/components/live/*.tsx` | nine views (section 6) | P6 |
| `ui/web/src/test/live*.test.tsx` | frontend tests | P6 |
| `docs/PAPER_OPERATIONS.md` | runbook: token refresh, prepare, start, stop, KILL, FLATTEN, recover | P6 |

### 3.2 Existing files to modify (additive)

| Path | Change |
| --- | --- |
| `nse_trader/simulator/engine.py` | add `ingest(bars, known_at)` and incremental `run(until)`, with streamed == batch byte-identical (P1); paper fill path calls an injected `quote_fill` (execution@4) instead of the bar open **only in paper mode**; historical paths unchanged and guarded by the legacy regression tests |
| `nse_trader/simulator/signals.py` | none expected (view and decide unchanged); a thin hook to journal every decision record, if not already exposed |
| `nse_trader/execution/fills.py` | add a pure `quote_fill(...)` for execution@4 (no change to existing functions) |
| `nse_trader/strategy/spec.py` | validator for `execution@4`; the paper run-ref rule or `lsrr@3` (U3) |
| `config/strategies/baselines.lock.json` | lock entries for new baselines only |
| `nse_trader/__main__.py` | new subcommands `paper prepare|run|status|journal|trace|trade|positions|subscriptions|health|metrics|report|eod|note|flatten|recover|watchdog`, `approve-mode` |
| `nse_trader/scanner/scan.py` | allow the live **display** scan only with a valid Mode B/C approval file (design 5.4, 7); no rule change |
| `pyproject.toml` | optional extra `live` |
| `ui/api/trader_api/bridge.py`, `app.py` | allowlist the read-only `paper …` commands and their flags; GET routes |
| `ui/web/src/App.tsx`, `components/Layout.tsx` | routes and navigation for the new views |
| `SYSTEM_CAPABILITIES.md`, `docs/ARCHITECTURE.md` (3g), `docs/PAPER_TRADING_DESIGN.md` | per phase, only for what is built and tested; record decisions U1-U14 |

The following are not modified:
- `strategy/lsrr.py`, `momentum.py` and `reversal.py`;
- `indicators.py`;
- `portfolio/risk.py`, `book.py` and limits;
- `execution@1-3`, `common@*` and `portfolio@*`;
- any dataset, research result or golden fixture.

---

## 4. Claude Code skills

Common rules for all six skills, stated in each `SKILL.md`:

- **Read only.** The only writes any skill may make are:
  - creating `runtime/KILL` or `runtime/FLATTEN` with a reason (Operator
    only; approved in design 5.9 and 5.11);
  - `paper note`, a labelled, non-binding journal note that the engine
    never reads.
- **Never:**
  - place or simulate an order;
  - call broker order endpoints (none exist);
  - change strategy, risk, execution or threshold files;
  - delete KILL, FLATTEN or CRITICAL_FAULT;
  - run `approve-mode` (it refuses without a TTY anyway);
  - run `paper recover`;
  - start a backtest.
- **Facts only from recorded output.** Every statement cites the command
  and the journal `seq` or event it came from.
  - "No recorded decision" is an answer; inventing a reason is forbidden.
  - A signal is called valid only if a recorded decision says so.
- **No profitability claims.** Session or cumulative figures always carry
  their sample size and the PAPER (simulated) label.
- **Uncertainty is reported as recorded.** Protection status is reported
  exactly as computed. If `paper health` cannot be read, report
  PROTECTION_UNVERIFIED, never "fine".

| # | Path | Responsibility | Context it receives | Permitted commands |
| --- | --- | --- | --- | --- |
| 1 | `.claude/skills/paper-operator/SKILL.md` | Overall operating rules and the tick routine: check `CRITICAL_FAULT` → `status` → `paper health` → `paper status` → `paper journal --since <seq>`; summarise; escalate. The only skill allowed to create KILL / FLATTEN, and only for a stated, recorded reason (data or system integrity, the user's request) | last processed journal seq (from `runtime/paper/<date>/claude_cursor.json`, written by `paper note`), today's approval state | `status`, `clock`, `paper health`, `paper status`, `paper journal`, `paper note`, create `runtime/KILL` / `runtime/FLATTEN` (with `paper note` reason) |
| 2 | `.claude/skills/market-scanner-analyst/SKILL.md` | Explain the screener: tiers (lightweight / detailed / shortlisted / rejected / held), display ranking, rule values, exclusions; states clearly that the display scan never creates a trade | the latest scanner snapshot recorded in the journal | `paper subscriptions`, `paper scan-snapshot --at T`, `paper journal --type scanner_*` |
| 3 | `.claude/skills/signal-explainer/SKILL.md` | Explain accepted and rejected LSRR decisions using the recorded decision (every rule, value, threshold, candidate status, eligibility failure, risk-gate result) | `paper trace --key K --at T` output | `paper trace`, `paper journal --type decision,signal,risk_*` |
| 4 | `.claude/skills/paper-portfolio-monitor/SKILL.md` | Positions, stops (with every recorded update), targets, fills (quote used, slippage, charges), valuation status, realised and unrealised (labelled) P&L | `paper positions`, `paper trade --id` | `paper positions`, `paper trade`, `paper journal --type fill,stop_*,exit_*,valuation_*` |
| 5 | `.claude/skills/system-health-monitor/SKILL.md` | Feed state, subscriptions vs limits, candle availability (S1/O10), quote quality (S3), entry blocks, protection status, watchdog / supervisor, journal chain, resources, token | `paper health`, `paper metrics` | `md-health` (REST, read-only, ≤ 1 per 5 min), `paper health`, `paper metrics`, `paper journal --type feed_*,fault_*,block_*` |
| 6 | `.claude/skills/eod-reviewer/SKILL.md` | Factual end-of-day summary from `paper report`: signal counts, rejection reasons, execution failures, trade list with lifecycle, costs, win/loss distribution, expectancy **with n**, reconciliation and parity results, data-quality incidents | `paper report --date D` (written by `paper eod`) | `paper report`, `paper trade`, `paper journal` |

The existing skills stay as they are. `scanner` remains replay-only. The
live display scan is reached only through the `paper` commands of skill 2.

---

## 5. Data flow and event flow

### 5.1 Minute pipeline (per minute m, per instrument)

```
frame ─decode─> record{key, mode, ltp, ltt, ltq, cp, vtt?, depth?, I1?, t_exch, t_recv}
   │
   ├─> MarketState.update(key)        (latest quote; age; book validity for S3)
   ├─> ProtectiveLoop.on_tick(key)    (ltp crossing a stop/target → exit intent; D10)
   └─> CandleBuilder.on_record(key)   (I1 candle for m; tick checks)
            │ when I1 with ts > m seen  → FINAL(m)                      ─┐
            │ when now > m+1min+20s and not final → UNAVAILABLE(m)       │ journal: candle_final /
            │ I1 for m after deadline → LATE (late/ only)                │ candle_unavailable /
            │ revised I1 for a final m → CONFLICT → entry block (key)   ─┘ candle_late / candle_conflict
            v
Recorder.bars/<HHMM>.jsonl  ──>  Simulator.ingest(final bars)  ──>  run(until=m)
```

### 5.2 Decision flow (each decision time T = 09:20, 09:25, …)

```
t_ready(T): every Full-tier key has [T-5,T) FINAL or UNAVAILABLE (≤ T+20 s)
   │  S8: unavailable keys excluded; ≥5 unavailable → window-wide entry block
   v
Simulator step 5: StrategySignals.decide(view@T)  ── lsrr@2 unchanged
   │  journal: decision (every rule/value/threshold/candidate status), signal | rejection
   v
risk.evaluate_entry (unchanged)  ── journal: risk_check {gate, values, limits, result}
   │  entry blocks (S1-S10, KILL, approval, valuation, D5 short disabled) checked here too
   v
paper order (t_order ≤ T+60 s, S5) ── journal: order_created
   v
execution@4 quote_fill: first S3-qualifying quote after t_order (≤ 5 s wait)
   │  journal: fill {quote used: bid/ask/sizes/t_exch/age, slippage, levels, charges}
   │           | fill_rejected {S3 reason}
   v
book.py open ── journal: position_opened {initial stop, target, plan}
```

### 5.3 Exit flow

```
completed 1m bar (vol>0) → step 4b LSRR trailing rule → stop_updated {old,new,bar}   (U5)
live ltp ≤ stop / ltp > target (D10)   → exit_triggered {level, ltp, t_exch}
15:10 / time exit (step 7)             → exit_due
KILL: entries only · FLATTEN: market-type paper exits for all
   v
execution@4 quote_fill (sell at bid − slippage) → fill | fill_rejected → retry next quote (never abandoned)
   v
position_closed {gross, slippage, charges, net, R, MFE, MAE, exit reason, trigger-vs-fill gap,
                 data-quality flags during the trade}
session end with an unfilled exit → UNRESOLVED (no fabricated square-off)
```

### 5.4 Event types (journal schema, `event` field)

Every event has: `seq`, `prev_sha`, `t_journal`, `event`, `t_exch?`,
`t_recv?`, `key?`, `run_id`, `label`, and a typed `data` object. Tick-level
data is **not** journalled line by line, because it is too large. It goes
to the hash-chained `bars/` and `quotes/` files. The journal records
per-minute feed statistics and references those files by SHA.

| Group | Events |
| --- | --- |
| Session | `session_started`, `approval_checked`, `prep_loaded`, `session_ended` |
| Feed | `feed_state` (each state transition), `feed_minute_stats` (frames, keys seen, latency p50/p95, per minute), `reconnect_attempt`, `reconnect_ok`, `feed_down` |
| Subscriptions | `sub_requested`, `sub_confirmed`, `sub_failed`, `unsub`, `mode_changed`, `key_mapping_failed`, `limit_reached` |
| Data quality | `candle_final` (summarised per minute, with the bar-file SHA), `candle_unavailable`, `candle_late`, `candle_conflict`, `quote_stale`, `clock_offset` |
| Scanner (display) | `scanner_snapshot` (ranking + tiers + reasons, every 5 min), `candidate_added`, `candidate_dropped` |
| Strategy | `decision` (full record), `signal`, `signal_rejected`, `signal_expired` |
| Risk | `risk_check`, `entry_block_raised`, `entry_block_cleared`, `daily_loss_halt` |
| Orders / fills | `order_created`, `fill`, `fill_partial`, `fill_rejected`, `order_expired`, `order_cancelled` |
| Positions | `position_opened`, `stop_updated`, `stop_update_rejected`, `target_set`, `exit_triggered`, `exit_due`, `exit_attempt`, `position_closed`, `unresolved` |
| Valuation | `valuation` (level, inputs, ages; on level change), `valuation_uncertain`, `unvalued_alert` |
| Controls | `kill_seen`, `flatten_seen`, `flatten_exit` |
| Agent | `agent_note` (labelled non-binding; skill name, cited seqs) |
| Faults | `fault` (F1-F6), `fault_record_written` (verified) / `fault_record_failed`, `emergency_state`, `recovery` |
| Reconciliation | `eod_bar_reconciliation`, `eod_book_reconciliation`, `parity_result` |

---

## 6. Dashboard plan

All views are fed **only** by read-only `paper …` CLI commands through the
existing GET-only allowlisted API, with labels LIVE OBSERVATION / PAPER
(simulated). The rules for every view:
- Past events come from the journal, never reconstructed from current
  state.
- No calculation happens in the UI.
- No controls exist except links.
- A missing value is shown as UNAVAILABLE.

| # | View | Content | Source command |
| --- | --- | --- | --- |
| 1 | Market Overview (extend) | indices (feed), breadth from the display scan, clock/phase, mode banner, entry-block summary | `paper status`, `paper scan-snapshot` |
| 2 | Live Screener | table of every universe key with tier chip (**LIGHTWEIGHT / DETAILED / SHORTLISTED / REJECTED / HELD**), last price + age, % change vs previous close, candle availability today, display-scan class and reasons, eligibility failures | `paper subscriptions`, `paper scan-snapshot` |
| 3 | Agent Perception | exactly what the engine has for a key at the latest minute: last finalised bar, unavailable minutes, levels PDH/PDL/ORH/ORL, ATR, slot RVOL baseline, quote/book and its S3 validity; a "data as of" stamp on each item | `paper trace --key K --at latest` |
| 4 | Decision Trace | per decision time and key: every rule with value/threshold/pass, candidate statuses per level, eligibility controls, risk-gate result, order/fill outcome; filters for accepted / rejected / by reason | `paper trace`, `paper journal --type decision,…` |
| 5 | Paper Portfolio | open positions: entry fill and quote used, current stop (+ history), target, valuation level and status, unrealised (labelled), open risk vs limits, halts | `paper positions` |
| 6 | Trade History | one row per trade; drill-down = full lifecycle (section 7) | `paper trade --id`, `paper report` |
| 7 | Agent Activity | Claude notes, KILL/FLATTEN created by Claude, tick times and lags (O7), cited seqs | `paper journal --type agent_note,kill_seen,flatten_seen` |
| 8 | System Health (extend) | protection status (computed), feed state machine + latency, subscriptions vs limits, candle availability (O10 categories), S1-S10 states, watchdog / supervisor heartbeats, journal chain check, resources, token expiry, faults | `paper health`, `paper metrics` |
| 9 | Settings (extend) | read-only views of locked specs (hashes), thresholds, subscription policy, approvals for today; **no editing** | `paper status --config` |

Components (new): `TierChip`, `ProtectionBanner`, `EntryBlockList`,
`RuleTable`, `CandidateLevelTable`, `QuoteUsedCard`, `StopHistoryChart` (an
overlay on the existing `CandleChart`), `LifecycleTimeline`, `JournalTable`
(paged by seq), `SampleSizeBadge`.

Polling: 5 s for status and health, and 15 s for the rest. The API keeps
its 4-process cap. The CLI reads files only, so it never touches the
engine or the feed.

---

## 7. Upstox V3 subscription strategy and limits

The facts below are **UNVERIFIED** (Upstox documentation, read 2026-12-02 and
2026-12-15). They are re-read when P3 starts and measured live in P7:

- **Per-connection key limits:** `ltpc` 5,000, `full` 2,000,
  `option_greeks` 3,000. Combined limits are lower. `full_d30` is Plus
  only.
- **Connections:** 2 per user on a standard account. The design uses at
  most **1**, leaving one for the user.
- **Authorize:** one-time URL per (re)connect from `GET
  /v3/feed/market-data-feed/authorize`.
- **Requests:** binary frames carrying JSON `{guid, method:
  sub|unsub|change_mode, data:{mode, instrumentKeys}}`.
- **Messages:** first message `market_info`, then a snapshot, then
  `live_feed`.
- **Full mode content:** ltpc, 5-level depth, `marketOHLC` (incl. `I1`),
  `vtt`, `atp`, `tbq`, `tsq`.
- **LTPC content:** `ltp`, `ltt`, `ltq`, `cp`.

Strategy:
- **Tradable tier = Full.** This is the universe ∩ today's prep (instruments
  with complete history and evidence), plus the indices the strategy or
  scanner needs (Nifty 50, Nifty 500). About 504 keys, which stays under
  `max_full_keys` (config, default 1,500 to leave headroom below 2,000).
- **Watch tier = LTPC.** This covers optional extra indices or sector
  indices, plus any overflow. It is display-only and can never be
  traded.
- **Promotion / demotion (policy, exercised in tests).** The desired Full set
  is computed each minute:
  - tradable universe;
  - ∪ held paper positions (always Full, never demoted while held);
  - ∪ display shortlist;
  - capped at `max_full_keys`.

  Priority: held > tradable > shortlist > watch. Changes are batched, at
  most one `sub`/`unsub`/`change_mode` request per second (config). Each
  change is journalled and must be confirmed by data arriving for the
  key within N seconds, or it is journalled `sub_failed` and retried with
  backoff.
- **A key promoted mid-session is display-only for the rest of the session**
  (no live bars before promotion; D2). It is marked `PROMOTED_LATE` in the
  screener and refused by the strategy. With the default config this never
  happens for tradable keys (F1).
- **Mapping failures.** A universe member whose key fails to subscribe or
  map gets `key_mapping_failed` and is excluded from entries all day. It
  counts toward S8 only if it was expected in the tradable tier. Unknown
  keys in frames are journalled and ignored.
- **Reconnect** (O8 approved):
  - backoff 1-30 s with jitter, and a new authorize call on every attempt;
  - the full desired set is resubscribed in batches;
  - the snapshot is never a bar, and missed minutes are unavailable;
  - three failed cycles raise `FEED_DOWN`.
- **Stale data:**
  - per-key quote age feeds S3, the valuation ladder and the screener age
    column;
  - connection health is never inferred from tick frequency (S2);
  - a silent key is caught by S1 (unavailable candles).

---

## 8. Safety and failure handling

| Failure | Detection | Effect on entries | Effect on protection | Recorded as |
| --- | --- | --- | --- | --- |
| Socket closed / error / no pong 10 s / server pings stop / `market_info` mismatch | S2 | entry block while DOWN + 60 s | exits continue on the next valid quote; outage rule for positions without data | `feed_state`, `entry_block_raised` |
| 3 failed reconnect cycles | O8 | `FEED_DOWN` block | as above; attempts continue | `feed_down` + alert |
| Auth 401/403 | S10 | block + alert | as above | `feed_down(auth)` |
| Candle not final by m+1:20 | S1 | that key: no entries while required | exits unaffected | `candle_unavailable` |
| ≥ 5 keys unavailable in [T−5,T) | S8 | window-wide block | — | `entry_block_raised(S8)` |
| Revised final candle | validate_feed | key blocked for the session | exits continue | `candle_conflict` |
| Quote stale / crossed / empty / off-tick | S3 | entry order rejected → expires | exit attempt rejected, retried, never abandoned | `fill_rejected` |
| Clock offset > 2 s | S4 | block | — | `clock_offset` |
| Signal > 60 s old at order | S5 | that signal void | — | `signal_expired` |
| Minute processing > 60 s / checkpoint write fails | S6 | block | continue; health monitored | `entry_block_raised(S6)` |
| Restart / reconnect | S7 | block until all four S7 conditions hold | outage exits at first qualifying quote (`OUTAGE_EXIT`), gap and extra loss recorded | `recovery`, `exit_attempt` |
| Memory / disk | S9 | block | continue | `entry_block_raised(S9)` |
| Position not validly valued | D13 | block while UNCERTAIN / UNVALUED | exits continue | `valuation_*` |
| Daily loss ≥ 1 % | portfolio@2 | halt for the day | exits continue | `daily_loss_halt` |
| KILL file | existing | no entries | exits continue | `kill_seen` |
| FLATTEN file | D6 | no entries | market-type paper exits for all | `flatten_exit` |
| Engine hang / exit exception / integrity mismatch / risk monitor failure | F1-F4 | rest of session | **emergency state**: positions UNPROTECTED, in-flight exits UNKNOWN, no automated action | fault record (verified durable) + CRITICAL_FAULT + independent alert |
| Journal / storage write failure | F5 | block | contained only if exits and integrity are independently verified | "fault NOT durably recorded" alert on the independent path |
| Watchdog / supervisor stale | F6 | — | status never PROTECTED | `fault(F6)` |
| Claude unavailable | — | none | none: the engine never depends on Claude | O7 metric only |
| Any order endpoint in code | test | — | — | `test_no_order_code` fails the suite |

Invariants (each with a test):
- No fill without a qualifying quote.
- No bar from REST during the session.
- No signal from an unfinalised or unavailable bar.
- Exits are never blocked by data checks.
- No override parameter exists.
- Claude's tools cannot approve a mode or recover.
- The UI has no write route.

---

## 9. Phased implementation sequence

The approved P0-P9 sequence is kept and extended. Every phase ends with:
- the full offline suite passing (847 tests plus the new ones);
- legacy regression and golden fixtures unchanged;
- docs updated for what was built;
- a stop for review.

**No commit or push without separate approval.** P0-P6 are offline: no
network, no token.

| Phase | Scope | Acceptance tests |
| --- | --- | --- |
| **P0** Decisions and guards | record U1-U14 answers; `thresholds.v1.json` (D8 values), `subscriptions.v1.json`, locked; `test_no_order_code` (package scan for order paths/verbs/methods) | thresholds equal section 8 of the design; edited file refused; scan test passes and fails on an injected `/order/place` string |
| **P1** Incremental simulator + journal library | `Simulator.ingest/run(until)`; `live/journal.py` | streamed minute-by-minute == batch, byte-identical state and SHA, on synthetic presets **and** one recorded real session per strategy (momentum, reversal, lsrr@2); journal: chain verified, tamper / truncation / torn last line detected, fsync-verified append |
| **P2** CandleBuilder + MarketState (pure) | D2/D3/S1, provenance, tick checks; S3 quote qualification | fixtures: normal, late (> 20 s), missing, invalid, conflicting revision, out-of-order, idle key, complete vs incomplete ticks, clock skew; no bar invented; static check: no REST import |
| **P3** SubscriptionManager + Feed (mocked) | `live/subscriptions.py`; `brokers/upstox/feed.py`; lock file + version check; proto pinned (**download needs approval**, Q11) | desired-set diff under limits; held key never demoted; mapping failure; rate of change; confirmation timeout/retry; reconnect resubscribes in batches; decode fixtures; state machine + backoff schedule exact; token / authorize URL redacted; offline suite passes **without** the `live` extra |
| **P4** Runner, protection, health (Mode A on recorded/synthetic feed) | runner, recorder, ProtectiveLoop (D10, D13 structure), execution@4 (after U3/U6), KILL/FLATTEN, S1-S10, outage rule, checkpoint/min, heartbeats, watchdog, protection status, fault records, `paper recover` | kill-at-every-minute recovery == uninterrupted; zero duplicate intents; outage window; S3/S5/S8 fixtures; flatten; F1-F6 fixtures; status never PROTECTED with a stale layer; failed fault write → "NOT durably recorded"; recover restores protection, never entries; journal completeness vs simulator events; parity replay (execution@3 vs @4 reported side by side) |
| **P5** Pre-open preparation | `paper prepare` (REST read-only) | each failure reason → ineligible with reason; long-only (D5); cached prep loads ≤ 120 s (O9) |
| **P6** Approvals, CLI, UI, skills | `approve-mode`; `paper status|journal|trace|trade|positions|subscriptions|health|metrics|report|note|flatten`; API allowlist; nine views; six skills | no-TTY refusal, expiry, wrong date/mode, fingerprint mismatch; API GET-only + allowlist tests; frontend tests for every view incl. UNAVAILABLE and label rules; skills reviewed against section 4 (no forbidden command named) |
| **P7** First live contact (Mode B, one session) | needs a Mode B approval and the token | live session recorded end to end; Q4/Q5/Q6/Q13/Q14/Q9 evidence measured; F1 limits confirmed; EOD bar reconciliation and S/O report |
| **P8** Observation period | Mode B ≥ 5 sessions, one forced reconnect, one forced restart | objectives reviewed with measured data; decisions on any S/O changes recorded by the user |
| **P9** Paper trading (Mode C) | per-day Mode C approval; long-only | only after U2, U3, U4, U6 and the Q15 values are decided; EOD reports; no profitability claim from the sample |

---

## 10. Unresolved decisions requiring approval

| # | Decision | Options (recommendation first) |
| --- | --- | --- |
| U1 | Subscription model for tradable stocks (F1) | (a) **Full for the whole tradable universe**; tiering only for watch / overflow / display; (b) true dynamic Full promotion, accepting that promoted stocks cannot trade that day; (c) amend D2 to allow a labelled REST intraday backfill at promotion (not recommended) |
| U2 | Live eligibility evidence for paper longs (F2): surveillance and suspension have no source, so every long is rejected | (a) keep fail-closed and run Mode B only until a permitted source exists (Q10 / NSE permission); (b) identify an Upstox-provided field, if one exists (to be checked in P7); (c) a recorded user decision on a labelled paper-only policy, which is **not** offered by this plan as a default |
| U3 | Paper execution spec naming and how LSRR uses it (F3) | (a) **new `execution@4`** (D4 rules) + new `lsrr@3` identical to v2 except `requires_execution`; (b) `execution@4` + a paper-mode run-ref rule; LSRR v2 untouched in both |
| U4 | Mode C for a strategy that failed the phase gate (F4), and clearance of the momentum-review dependency | (a) **build everything; Mode B observation only for LSRR v2**; (b) Mode C as a recorded "experimental, expected to lose, pipeline validation" exception |
| U5 | LSRR trailing stop in live paper (F5) | (a) **level from completed finalised 1-minute bars (existing rule), trigger by live ltp crossing (D10)**; (b) level on every tick (a rule change, not recommended) |
| U6 | Slippage on top of bid/ask (Q8) | (a) spread only (no double count); (b) spread + conservative bps (most conservative) |
| U7 | D13 valuation parameters (Q15) | values to be chosen by the user |
| U8 | Critical-fault thresholds, supervisor and alert path (Q16, Q17, Q20, Q21) | e.g. Task Scheduler every minute (Q20); desktop notification + Windows event log (Q21); off-desk channel yes/no (Q16) |
| U9 | Who may start `paper run` | (a) **the user, in a terminal only**; (b) also a Claude tick once a TTY approval exists (allowed by the approved design) |
| U10 | Approval to download `MarketDataFeed.proto` and the pinned `websockets` / `protobuf` versions (D9, Q11) | approve at P3 with exact versions and hashes |
| U11 | Display-scan live block | lift only under a valid Mode B/C approval (design 5.4), confirmed |
| U12 | Journal granularity for market data | (a) **per-minute stats + hash-chained bar/quote files**; (b) also raw compressed frames for full replay (disk ≈ to be measured, O12 ≤ 1 GB/session) |
| U13 | The request's "monitor using LTPC where appropriate" for indices | indices in Full (the decision timeline uses I1 candles) vs LTPC |
| U14 | Observation length before any Mode C (P8) | ≥ 5 sessions (design proposal) or longer |

Not decided here, and not to be assumed:
- **Q4-Q7, Q9, Q13, Q14.** Answered by P7/P8 evidence.
- **Q10.** NSE data permission.

---

## 11. What "why trades fail" will show (request part 7)

Every completed paper trade (`paper trade --id`) is a projection of its
journal events only:
- **Signal:** the decision record (rules, values, level, candidate statuses)
  and the decision timestamp T.
- **Entry:**
  - `t_order`;
  - the quote used (bid / ask / sizes / age);
  - the simulated fill;
  - slippage in ₹ and bps;
  - entry charges.
- **Plan:** the initial stop and target from the fill (with tick provenance:
  `TICK SIZE ASSUMED` while no verified tick exists).
- **Stop history:** every `stop_updated` (bar, old → new), and every
  `stop_update_rejected`.
- **Excursions:** MFE and MAE from finalised bars while held, labelled as
  bar-based.
- **Exit:**
  - the trigger (ltp, level, time) or the due reason;
  - every exit attempt and rejection;
  - the fill;
  - the trigger-vs-fill gap.
- **Money:** gross price move, slippage, charges, net, and the R multiple
  (net / initial risk).
- **Data and execution flags while open:**
  - unavailable or late candles;
  - S3 rejections;
  - feed state changes;
  - valuation level changes;
  - outage exits.

Session summary (`paper report`):
- **Counts:** decisions, signals, rejections by reason (strategy
  first-failure and eligibility), duplicates, RVOL failures, risk-gate
  rejections, S-limit blocks and execution failures.
- **Trade results:**
  - trades and win/loss distribution;
  - gross / slippage / charges / net;
  - expectancy and mean R;
  - all shown with **n** and the PAPER (simulated) label.
- **Checks:** reconciliation and parity results.

The report never claims profitability. Below the configured minimum sample
it states INSUFFICIENT SAMPLE, as the backtest metrics already do.
