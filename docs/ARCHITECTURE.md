# Architecture

Status: **proposed, foundation only** (2026-12-02). Decisions here are binding
until revised in this file. What is actually built is tracked in
`SYSTEM_CAPABILITIES.md`, not here.

## 0. Scope (decided 2026-12-03)

- Instruments: **NSE cash equities** (primarily the Nifty 500) and **NSE
  indices** (Nifty 50, Nifty Bank and others, for context and breadth).
- Strategies: intraday long and short **cash-equity** trading; momentum,
  trend, EMA 9/21, VWAP, volume and market breadth.
- **F&O is out of scope** for now: no F&O data, F&O widening records or F&O
  execution work. Cash stocks with derivatives keep failing closed where their
  dynamic circuit limit is unknown (3c, SYSTEM_CAPABILITIES 10.7).
- Required cash-equity controls: historical fixed price bands, EQ/BE series,
  short-selling restrictions, MIS availability, surveillance (ASM/GSM),
  corporate actions and point-in-time universe membership. Status per control:
  SYSTEM_CAPABILITIES section 10.
- NSE MCP (SYSTEM_CAPABILITIES 5.6): an interactive research and cross-check
  tool for Claude only, within its permitted use. Not part of the engine, not
  a data source for replays or backtests unless NSE confirms in writing.

## 1. The core question: can Claude Code orchestrate market hours without an LLM API?

Yes, with one constraint that shapes everything: **Claude Code must not be a
single point of failure for open positions.**

What Claude Code gives us: reasoning, judgment over messy inputs (news,
regime, "does this setup make sense"), the ability to run our scripts, and a
subscription-authenticated session (no API key).

What it does not give us:

| limitation | consequence |
| --- | --- |
| A session can stop: crash, laptop sleep, network loss, usage limit hit mid-day, a permission prompt nobody answers | Anything time-critical (stops, square-off) cannot depend on Claude being alive |
| Context grows over a 6-hour day and gets compacted | Trading state must live in files, never only in the conversation |
| One reasoning turn takes tens of seconds to minutes | Claude cannot be in the tick-by-tick loop; it works at 5-15 minute cadence |
| Usage is metered in rolling windows | Ticks must be cheap and bounded; cadence is a budget, not "as often as possible" |
| LLM arithmetic is unreliable | Every price, size, P&L and limit is computed in Python |

## 2. Decision: Claude is the trader, Python is its toolkit and limits (D19, 2026-12-29)

This replaces the earlier "deterministic core, AI supervisor" design and D7.

```
  Claude Code (the trader; short repeated runs)
     market -> radar -> stock -> decide: enter / wait / reject / hold / modify / exit
                        |  python -m nse_trader desk <cmd>   (CLI, JSON; the reasoning is stored first)
                        v
  One engine process (Python): live feed -> candles -> facts and snapshot
     request -> objective limits (fail closed) -> size -> wait for Claude's trigger -> paper fill
     stops, targets, square-off, loss locks, KILL / FLATTEN: all work WITHOUT Claude
                        |
  runtime/desk/: hash-chained journal + checkpoint (truth), SQLite memory (reasons, results, lessons)
```

- **Claude decides** which stock, when, on what plan, and when to leave. It needs no approval per trade.
- **Python calculates and enforces.** It may refuse for an objective reason; it never proposes, ranks or replaces a
  trade, and never judges whether one is attractive.
- **Python alone protects open positions**, whether or not Claude is running.
- **The user** starts and stops the desk, records data permissions, and changes limits.

Reasons: the rules-only strategies lost in every historical run, and the user wants judgment, not another rule set.
The safety core of the paper engine (P4 / P5) is reused unchanged through hooks; the strategy path keeps working for
its tests. Contract and operation: `docs/AI_DESK.md`.

**Refinements (2026-12-29, user's five points; details in `docs/AI_DESK.md` 6-8 and `docs/SWING_BOOK.md`).**

- **Surveillance evidence** comes from one consolidated exchange file under a recorded permission with the use
  `paper_trading`, picked up automatically by `desk prepare`. Daily manual downloads are not the architecture. No permitted
  source exists yet, so entries stay refused.
- **Desk limits are versioned configuration**: each change writes a new locked version with a reason, and `paper.lock.json`
  names the current one. Only the user changes them, never during a session. Risk limits stay in `portfolio@2`.
- **Observations can be recovered and are isolated**: own journal, checkpoint and fault records, so a planned kill never
  touches the trading runtime. Planned disconnects are refused outside observe mode.
- **The swing book is its own package and ledger** (`nse_trader/swing/`), not a mode of the intraday session. Unclear
  corporate actions freeze a position instead of guessing. Size is bounded by an overnight stress loss, not only the stop.

- **An unattended observe-only day** is started by the user with one command and run by Windows Task Scheduler as the
  signed-in user, without administrator rights or a stored password (`docs/OBSERVE_DAY.md`). The token is typed into a hidden
  prompt and handed over encrypted by Windows (DPAPI), only for that day. One supervisor process owns the engine; the task
  restarts it if it dies. This covers observation only: starting paper trading still needs D1's typed confirmation.

Rejected alternatives: Claude holding the feed or the stops itself (any interruption leaves positions unmanaged); Python
scoring opportunities for Claude (moves the decision back into rules); a message broker or a second service (files and
one process are enough); a Python daemon that calls an LLM API (excluded by the user).

## 3. Interaction contract between Claude Code and Python

1. Every capability is a subcommand: `python -m nse_trader <cmd> [args]`.
2. Output is one JSON envelope on stdout:
   `{"ok": bool, "command": str, "as_of": IST ISO time, "data": {...}, "warnings": [...], "errors": [...]}`.
3. Exit codes: `0` success, `1` a valid "no" (nothing found, blocked), `2` error.
4. Every time-dependent command accepts `--now "YYYY-MM-DD HH:MM"` (IST) so any
   day can be replayed and tested offline (adopted from the reference repo).
5. Skills (`.claude/skills/*/SKILL.md`) are thin: when to use, which command,
   how to read the output, what never to do. Logic lives in Python.
6. Durable state lives in `runtime/` (gitignored): snapshots, an append-only
   journal, the heartbeat, the `KILL` file. Each Claude tick is stateless: read
   state, decide, write intents, exit.

## 3a. Market data and broker layer (decided 2026-12-02)

- Broker: **Upstox** (market data and, later, orders).
- `nse_trader/marketdata/` is broker-neutral: `MarketDataProvider` interface,
  normalised `Quote` / `Candle` / `Health` models (IST datetimes), freshness
  checks, rate limiting. Nothing outside `nse_trader/brokers/<broker>/` may
  depend on a broker's payload formats.
- `nse_trader/brokers/upstox/` implements it over REST, stdlib only.
- Credentials: environment variables only (`UPSTOX_ACCESS_TOKEN`). The
  token type is declared by the user (`UPSTOX_TOKEN_TYPE`), never inferred.
  STANDARD (default) expires daily at 03:30 IST, so a fresh token is part of
  each day's start-up. ANALYTICS (one year, read-only) reports its declared
  expiry date, or UNKNOWN. Rules: `brokers/upstox/token.py`.
- Streaming (Market Data Feed V3) is protobuf over WebSocket and needs new
  dependencies. It will be added as a second transport behind the same
  interface, owned by the engine process (only 2 connections per user).
  Polling REST is acceptable for 5-minute decision cadence.
- Order execution is a separate future interface (`Broker`), not part of
  `MarketDataProvider`.

## 3b. Nifty 500 scanner (decided 2026-12-03)

Agreed with the user on 2026-12-03, with the user's seven adjustments.
Thresholds are research starting points. They are **not** validated or
profitable.

**Layering.** The scanner depends only on `MarketDataProvider` and the
normalised models. Live data comes from Upstox REST. Offline data comes from a
`ReplayProvider` over cached or synthetic candles. Both give identical results
for identical candles.

**Two stages.** Stage 1 ranks the whole universe from a price snapshot: 1-2
quote calls live, or completed candles in replay. It produces the top 10
gainers and top 10 losers and a configurable shortlist. Stage 2 fetches
5-minute candles for the shortlist only, computes indicators, checks data
quality and classifies each stock. The reason is Upstox's limits (500/min,
2,000/30 min), which rule out fetching candles for 500 stocks on every scan.
Past sessions come from a once-a-day history cache.

**Modules.** `universe.py` (official Nifty 500 list, mapped to instrument
keys by ISIN), `indicators.py` (pure functions),
`marketdata/history.py` (cache plus the completed-candle cutoff),
`marketdata/replay.py`, `scanner/` (per-stock features, quality, ranking,
classification, candidate lists), `config/scanner*.json` (versioned
thresholds).

**Time semantics (no lookahead).** A candle is identified by its **open
time** and covers `[open, open + interval)`. It is complete only when
`now >= open + interval`. The 09:15 five-minute candle becomes usable at
09:20:00. The same cutoff function is used in live and replay mode. Replay
never serves a candle, quote or daily bar that was not final at `--now`.
Today's daily candle is never used as a "previous" day.

**Classifications are separate from data quality.**
- Market classification (only for stocks whose quality is `ok`):
  `trending_up`, `trending_down`, `sideways_or_no_confirmed_trend`.
- Data-quality status, with distinct reasons: `ok`, `no_trade_interval` (the
  provider says no trades took place, e.g. zero-volume or absent bars for an
  illiquid stock; counted but not "missing"), `missing_provider_data` (bars
  the clock says should exist but the provider did not return), `stale_quote`,
  `invalid_ohlc`, `incomplete_candle` (forming bar, never used),
  `insufficient_history`, `no_data`, `at_circuit`. How to tell no-trade
  intervals from missing data is decided and tested in Stage 4 (below).

**Data quality vs trading eligibility** (Stage 4, 2026-12-03). Two separate
statuses per stock. `data_quality.status` says whether the data can be
trusted; `trading_eligibility.status` says whether a stock with trusted data
may be an intraday candidate. Valid data never implies eligibility.
`candidate_ready` requires both. Being at or near the circuit band moved from
data quality to eligibility (`circuit` check), because it is a trading
condition, not a data defect.
- Interval evidence rules (one function, live and replay): a present bar with
  volume > 0 and sane OHLC is traded; volume 0 with O=H=L=C is no-trade;
  volume 0 with a price range, insane OHLC, off-grid or duplicate bars are
  invalid. An **absent** bar is missing provider data if the quote's last
  trade time falls inside it or the source is declared to emit zero-volume
  bars; it is no-trade only if the source is declared not to emit them; with
  no declaration it is `unknown`, and unknown intervals fail quality by
  default. The declaration comes from a replay dataset's manifest
  (`source_behaviour.emits_zero_volume_bars`), else the config
  (`quality.provider_emits_zero_volume_bars`, a mapping keyed by the exact
  provider name). Since config 0.6.0 (2026-12-03, after live verification) it
  is `{"upstox": true}`; every provider not listed, including a real-data
  replay without a manifest, is undeclared. The declaration only decides how
  an absent bar is read; returned bars are classified from their own OHLC and
  volume. Forming bars are excluded; nothing is forward-filled or
  manufactured.
- Dataset provenance (decided 2026-12-03, v0.9.0). A replay must classify
  data by what its source declared when the data was downloaded, not by this
  machine's current config. Every dataset folder therefore has a
  `manifest.json` with a `provenance` block (format 1: provider,
  declarations, declared_from, recorded_at, adopted), validated strictly:
  `real` datasets only from a known live provider (`upstox`), `synthetic`
  only from `synthetic`, declarations exactly the known set with
  true/false/null. `history prepare` writes it once, atomically, before
  downloading; it is immutable, and a different provider or declaration
  needs a new folder. A pre-existing cache is adopted only if every session's
  `source` is the provider, with exact counts recorded; `recorded_at` is the
  manifest time and is kept apart from each session's `retrieved_at`.
  Replay reads declarations only from the manifest; live providers read
  config. Missing, unreadable, unsupported or inconsistent provenance refuses
  the replay; a session from another source fails only that stock. Old
  synthetic manifests (no `provenance`) remain valid through their own
  `source_behaviour`.
- Eligibility checks: series (`EQ` only by default; `BE`/`RR` stay in the
  universe with a recorded reason), instrument key, minimum price, 20-session
  average daily traded value and volume (any missing calendar session gives
  `unknown`), current traded value (from 09:45), no-trade fraction, circuit
  band present and not within 0.5%. `unknown` counts as a failure.
- Audit: each `quality` run writes every check (passes included) with value,
  threshold and detail to `runtime/audit/`.

**Ranking, classification and candidates** (Stage 5, 2026-12-03). Stage 1
ranks from quotes and the daily previous close only (no candles), so it works
within live rate limits. Stage 2 (shortlist; everyone in replay) adds Stage 4
quality and eligibility, indicators, classification and candidate rules. Each
rule is recorded with value, threshold and pass, and listed in human-readable
reasons. Rank never makes a candidate; zero candidates is normal. Short
candidate identification is kept apart from short-selling eligibility, which
stays `unverified` until MIS and surveillance data sources are agreed. Too
much bad data marks the scan `degraded` (`entries_allowed: false`). Every
scan is saved with its exact configuration and SHA-256 and the dataset
identity. Live scanning is refused in the library and the CLI until live
verification passes.

**Full-session replay and fail-closed rules** (Stage 6, 2026-12-03).
`replay-session` runs the unchanged `scan` at every five-minute decision
point 09:15-15:30 and stores one atomic file per point plus an identity
record, so a killed process resumes to the identical `session_sha256`.
Entries are allowed only when the scan is `ok`, the phase is `open`, the day
is a verified `trading_day` and bad data stays under the configured share;
otherwise the scan is `degraded` (exit 1) and candidates are diagnostics
only. A missing price snapshot makes the scan invalid (exit 2). Per-stock
source failures are isolated as `source_error` instead of aborting the scan.
Every report carries a `data_label`; synthetic data is always labelled.
Recorded decision: the scanner is a validated offline candidate generator,
**not yet a basis for real-data backtests** (prerequisites in
SYSTEM_CAPABILITIES 10.6).

**Indicator results** (Stage 2, 2026-12-03). Each indicator returns a value
plus a status (`valid`, `insufficient_history`, `unsettled`, `gaps_in_window`,
`no_volume`, `zero_baseline`, `invalid_input`). The value is withheld unless
it is valid. EMA and ATR count as settled only once the seed's residual
weight is ≤ `seed_weight_tolerance`. The engine is pure (bars + `now` in,
results out) and never sees broker formats.

**Fixed lookback window** (Stage 3, 2026-12-03). It is the same rule live,
in replay and in backtests: the `history.lookback_sessions` (10) regular
sessions before today, taken from the trading calendar, read from a
`HistoryCache`, plus today's completed bars from the provider. Live uses
`data/history` (kind `real`) with Upstox. Replay uses a dataset's own cache
with `ReplayProvider`. Synthetic data lives only in `data/synthetic/` (kind
`synthetic`); the two cache kinds refuse each other's data. Calendar year
statuses: `verified` (a person checked the NSE circular), `provider` (Upstox
public holiday API), `unverified`, `missing`. A day without data is never
inferred to be a holiday.

**Liquidity filters** (configurable): minimum price, minimum 20-day average
traded value, minimum 20-day average volume, minimum traded value today so
far.

**Previous close.** From daily candles (read-only daily support added to the
Upstox adapter, tested on its own). Whether Upstox's daily close equals NSE's
official closing price (a weighted average of the last 30 minutes) is
**unverified** and is documented as such.

**Fail closed.** A stale universe, too many unusable stocks, or a live run
outside market hours makes the scan `degraded` (exit 1). **Live scanning is
blocked until live market-data verification (SYSTEM_CAPABILITIES 9.2)
passes.** Replay and synthetic scans are always allowed.

**Universe source.** NSE's official constituent file
`ind_nifty500list.csv`: primary `archives.nseindia.com/content/indices/`,
fallback `www.niftyindices.com/IndexConstituent/`. If both fail,
`universe import <file>` loads a manual download. The file has no effective
date, so we record the fetch time and a SHA-256 hash. The index is rebalanced
twice a year, so an old list is flagged as stale. The live file of
2026-12-03 has 501 members, including series `BE` (trade-to-trade, delivery
only) and `RR` (REIT units). The scanner must exclude non-intraday series from
candidate lists (configurable, Stage 4/5).

## 3c. Data permissions and historical reference data (decided 2026-12-03)

Context: NSE's and NSE Indices' website terms forbid automated collection
and storage without written permission (SYSTEM_CAPABILITIES 5.5).

- **Permission registry.** `config/data_permissions.json` (gitignored) is
  the only place that says what a data source allows. The code only reads
  it. The user creates or changes records from evidence the user holds;
  Claude never writes, edits or infers one. Format:

  ```json
  {"format": 1, "permissions": [{
    "permission_id": "...", "licensor": "...",
    "basis": "written_permission | licence | vendor_licence",
    "datasets": ["..."], "coverage_from": "YYYY-MM-DD|null", "coverage_to": "YYYY-MM-DD|null",
    "uses": {"automated_retrieval": false, "local_storage": false,
             "personal_backtesting": false, "redistribution": false},
    "post_expiry_use": {"local_storage": null, "personal_backtesting": null, "redistribution": null},
    "granted_on": "YYYY-MM-DD", "valid_from": "YYYY-MM-DD", "expires_on": "YYYY-MM-DD|null",
    "evidence": {"kind": "email|letter|licence_agreement|other", "description": "...",
                 "sha256": "<64 hex>", "file": "<path>|null"},
    "recorded_at": "<ISO +05:30>", "recorded_by": "user", "revoked": null}]}
  ```

  Each use is separate. After expiry, retrieval stops; continued storage,
  backtesting or redistribution of data acquired while valid follows the
  recorded `post_expiry_use` (true / false / null = not recorded, fail
  closed). Expiry is not assumed to forbid continued use. Validity is
  judged against the real clock.
- **Sources are gated separately.** Every automated source has its own
  dataset id and needs its own permission (`universe.SOURCES`; NSE archives
  and NSE Indices are different licensors). Without one it is paused and never
  contacted. Manual import stays possible, with a warning.
- **Reference store, separate from candles.** `data/reference/<dataset>/`:
  an immutable manifest (kind `synthetic` or `licensed`, licensor,
  `permission_id`, retrieval method) and one immutable file per session and
  published version. Fields and validation: SYSTEM_CAPABILITIES section 3.
  Synthetic reference data is used only with synthetic candles and licensed
  data only with real candles. Licensed data needs `local_storage` and
  `personal_backtesting` for the dataset and each session's date.
- **Three kinds of limit, never mixed.** Ordinary fixed bands use the
  exchange-published absolute limits (`fixed_published`). F&O stocks have a
  dynamic operating range: the published starting range is information only
  and is **never** the circuit limit. The actual intraday limit is known only
  from a source-certified complete widening record (`dynamic_flex_complete`);
  otherwise it is unknown. Absolute limits before 08-07-2024 are unknown by
  policy. Nothing is derived from previous closes or band percentages.
  Unknown fails the existing `circuit` check (fail closed, thresholds
  unchanged).
- **Point in time.** Replay uses the newest version published by 09:15 on
  the session. A later correction makes the changed securities unknown for
  that session. A published limit contradicted by a completed bar makes the
  limit unknown.
- **Series** in a replay with reference data comes from that session's
  record, not today's universe snapshot. Missing means unknown, which means
  ineligible.
- **Live is unchanged** (Upstox quote circuit fields) and **blocked**. Whether
  those fields follow intraday F&O widening is mandatory blocker B1
  (SYSTEM_CAPABILITIES 10.7). If it cannot be verified, F&O stocks fail
  closed live too.
  *2026-12-15 (3g, D14):* F&O is not a readiness dependency for the
  cash-equity paper engine. The per-instrument cash-market `circuit` check
  still applies. Fixed bands and the dynamic operating range are distinct;
  what Upstox exposes for the dynamic range, and whether it is current after
  a flex, is open (paper design Q9). No loosening until verified. Code
  unchanged.
- Acquisition: written-permission and vendor enquiries in parallel
  (`docs/DATA_PERMISSION_REQUESTS.md`). The user sends them; nothing is sent
  on the user's behalf. An importer or fetcher is built only after a source
  is chosen and its permission recorded.

## 3d. Read-only UI (decided 2026-12-03, Stage 1)

Requested by the user; the stack (React + TypeScript, Vite, Tailwind,
TradingView Lightweight Charts, TanStack Table, FastAPI) was named by the
user and is the agreed exception to "standard library only". The exception
covers `ui/` only; the engine (`nse_trader`) stays standard library.

- **Separate project** in `ui/` (`ui/api`, `ui/web`). Nothing in `nse_trader`
  imports or depends on it, so a UI or API failure cannot affect the engine
  or any future position-protection process.
- **Bridge, not a second engine.** The FastAPI service runs
  `python -m nse_trader <command>` as a subprocess (timeout, short TTL cache)
  from an allowlist of read-only commands and flags, and returns the CLI
  envelope unchanged plus a data label. It never imports engine modules, so
  every value has exactly one source: the Python engine.
- **No calculations in JavaScript.** The UI formats numbers for display only.
  Anything the engine does not expose (for example per-bar EMA/VWAP series
  for chart overlays) is shown as unavailable until Python provides it.
- **Read-only.** GET routes only; no order, mode, limit, kill-switch or
  config change is possible. Scans are read from saved audits in
  `runtime/scans/`; the UI cannot start one. Live scanning stays blocked.
- **Data labels.** `LIVE` (provider data now), `HISTORICAL REPLAY` (a real
  cached dataset), `SYNTHETIC` (generated, never NSE data), `MOCK` (test
  data), `SYSTEM` (engine state and configuration). Unknown provenance is
  never shown as live.
- **Local only.** Both servers bind to 127.0.0.1; CORS allows the local dev
  origin and GET only. The token stays in the API process environment and
  is never returned.
- **No external LLM API.** Claude Code remains the orchestrator.

Stage 1.1 additions (2026-12-03):

- **Verification is evidence, health is current.** A passed live verification
  is a dated record in the engine (`nse_trader/verification.py`, reported by
  `status`). It is never displayed as current health. Current health comes
  only from `md-health`; the API derives the state in Python: `healthy` (check
  passed and younger than 120 s), `stale`, `degraded` (check failed or
  unhealthy, even if the past verification passed) or `unverified` (no record
  for the provider). The UI shows `UNKNOWN` when the API cannot be reached.
- **Bridge hardening.** Per-command flag allowlist with strict value patterns
  (values never start with `-`), `--replay` confined to `data/`, no shell,
  bounded stdout, discarded stderr, clamped timeouts with process kill, a cap
  of four concurrent CLI processes, token redaction, and errors without paths
  or stack traces.
- **Local-only, read-only HTTP.** Loopback clients only, `Host` must be
  `127.0.0.1`/`localhost` (DNS-rebinding protection), non-read methods get
  405, no interactive docs. `python -m trader_api` has no host option.
- **Indicator series for charts (Stage 1.2).** Chart overlays come from
  `indicators --series`: for each completed bar of the session, the existing
  `ema()` and `session_vwap()` are evaluated on the bars completed at that
  bar's close. There is deliberately no incremental or vectorised second
  implementation, so a chart line can never disagree with the value the
  scanner uses at the same moment. Missing bars are listed without values,
  non-valid values are null, and the UI turns both into line breaks. The API
  builds replay and synthetic dataset paths itself from a source name.
- **Readiness audit (2026-12-03).** Readiness is computed in Python
  (`readiness`), not in the UI: a registry of audited controls whose statuses
  can only be made stricter by probes of the local files. `READY` requires
  every critical control to be verified or not applicable; the UI additionally
  shows `NOT READY` for any inconsistent or missing answer. The audit is a
  report: it changes no eligibility rule and no live-scan restriction.
  Details: `docs/CASH_EQUITY_READINESS_AUDIT.md`.
- **Stage 1.3: side eligibility and fail-closed restrictions (2026-12-03).**
  Agreed with the user as the Stage 1.3 milestone. Decisions:
  - Each stock gets one **common** decision (Stage 4 checks, series from a
    verified source, MIS, corporate-action guard) and separate **long** and
    **short** decisions (surveillance effect per side; short selling on the
    short side only). A candidate needs its side to be eligible. Code:
    `nse_trader/scanner/restrictions.py`, called from `scanner/assess.py`.
  - Five control states: VERIFIED and RESTRICTED pass; UNVERIFIED, UNKNOWN
    and BLOCKED reject. Unknown never passes.
  - Surveillance keeps the **restriction** (what the classification means)
    separate from its **effect per side**, and a rule only applies once it is
    marked verified; an unverified rule rejects.
  - **Series sources are separated by context**: live uses only the Upstox
    instrument file with a fetch record (`NSE.meta.json`, SHA-256 bound)
    fetched on the session date at or after `series_master_fresh_after`
    (06:30 IST, a margin after Upstox's early-morning publication), with
    key/ISIN/symbol/series agreement; synthetic replays use their manifest;
    real replays use only a point-in-time `--reference` record, never
    today's file.
  - **Corporate-action guard** (`nse_trader/corporate_actions.py`): only split
    and bonus with a verified, sourced factor are adjusted, in memory only;
    cached data is never changed and no factor is computed. Everything else,
    and any unexplained session-to-session gap above
    `max_unexplained_gap_pct` (20 %), is unresolved and rejects the stock
    (unresolved stocks are not ranked). `price_basis` is recorded.
  - Facts for MIS, surveillance, short selling and corporate actions come
    only from synthetic manifests (generator v4) until the user agrees a real
    source; real data is therefore rejected. Live scanning stays blocked.
- **Stage 1.4: Upstox V3 historical-data qualification (2026-12-03).**
  Agreed as the Stage 1.4 milestone. Decisions:
  - Qualification reuses the existing provider and client (one raw V3
    request per call, `candle_rows`); no parallel historical-data system.
  - The pilot stores **no raw candles**: it analyses them in memory and
    writes one report (`runtime/qualification/`), which the UI reads through
    `qualify show` only. The checks are pure functions with offline tests.
  - Expected sessions come from an index's own Upstox bars (no verified NSE
    calendar for 2022-2025); short sessions use the index's slots.
  - Corporate-action behaviour is measured against dated events with
    published factors and against recorded raw NSE values, never assumed.
  - The full-download design in `docs/UPSTOX_V3_DATA_QUALIFICATION.md` 6
    (1-minute bars in the existing `HistoryCache`, a price-basis field
    recording "split/bonus adjusted as of the download date", resumable
    per-month requests under the 2,000-per-30-minute limit) is a
    **proposal**, not a decision: it needs the user's agreement, as does any
    change to the Stage 1.3 price basis or using the MIS file for eligibility.
- **Stage 1.5: historical data acquisition and versioned storage (2026-12-03).**
  Agreed as the Stage 1.5 milestone (the user's Stage 1.5 brief accepts the
  Stage 1.4 proposal). Decisions:
  - **One cache, versioned.** The dataset extends `HistoryCache`: a version
    folder `data/history/versions/<prefix>-vNNN/` holds one HistoryCache root
    per month (`months/<YYYY-MM>/<interval>/<key>.json`, so a month is one
    small file instead of a 22 MB per-stock file rewritten 60 times) plus a
    daily probe cache. Same validation, checksums and merge rules: within a
    version a different re-download is a conflict and the stored data wins.
    A new download or a changed adjustment basis is a new version folder; a
    folder is never reused. `HistoryCache.merge` gained optional per-session
    `annotations` (derivation records, closing-window flags).
  - **Immutable manifest, append-only journal.** The manifest (checksummed)
    records what the version is; progress lives in `journal.jsonl` (one fsync-ed
    line per probe, unit and run). A unit is complete only on a `validated`
    record whose files still have the recorded sizes; a failed request writes
    a `failed` record and no shard. Status is derived from the journal, and
    expected candle counts are recomputed from the reference there, so a
    corrected rule applies to already-stored units without rewriting history.
  - **Canonical 1m; 5m/15m derived locally** from the stored (re-read) 1m
    bars, aligned to 09:15, never filling missing minutes; volume
    conservation and alignment are checked per session.
  - **Price basis label** `UPSTOX_SPLIT_BONUS_ADJUSTED_AS_OF_DOWNLOAD` in every
    manifest; the volume basis is measured live before a version is created
    (`acquire init` refuses without it) and recorded separately. A stock whose
    units span more than one retrieval date is not backtest-eligible until
    checked (a split between the dates would mix bases).
  - **Throttle** at 80 % of Upstox's binding 2,000-per-30-minute limit
    (10/s, 250/min, 1,600/30 min); bounded exponential backoff (2, 4, 8, 16 s,
    5 attempts); stop on token or static-IP errors, after 5 consecutive
    failures, or 10 minutes before the token's expiry (STANDARD 03:30 IST;
    ANALYTICS only when its expiry date is declared). One request
    is prefetched while the previous unit is stored (one fetch thread).
  - **Anomalies are data, not code**: `config/data_anomalies.json` holds
    quarantines (VEDL daily, DRREDDY 2024-10-17), identity validity
    (HEGRAPHITE from 2026-11-27) and unresolved corporate actions; gaps above
    20 % are unresolved until explained. Quarantined data is stored unchanged
    and never backtest-eligible.
  - **Universe basis**: current Nifty 500 constituents, recorded as
    `CURRENT_CONSTITUENTS_AS_OF_<date>` with a survivorship-bias statement;
    the manifest has a `point_in_time_membership` slot (null) for a future
    dated membership source.
  - **MIS file** is a restriction fact source (`mis_from_file`): VERIFIED only
    live, for today's published file, matched by key + exchange token + ISIN;
    absence UNKNOWN; never retrospective; no short-selling or leverage
    inference. Not wired into the scan in this milestone (live-scan
    restrictions unchanged).
- **Frontend.** Route-level lazy loading; tests with Vitest and Testing
  Library (dev dependencies only) cover data labels, unavailable and error
  states, and that saved scans are never presented as live.

## 3e. Strategy research programme (Phase 1 decided 2026-12-04; later phases proposed)

The user's master implementation prompt (2026-12-04) sets the programme:
two independent cash-equity strategies (momentum continuation, VWAP
reversal), portfolio and risk engine, 1-minute execution simulator,
event-driven backtester, experiments with chronological validation, then
paper trading. F&O stays out of scope (section 0).

**Decided and built (Phase 1):** research specifications are versioned,
immutable, machine-readable files in `config/strategies/`, locked by SHA-256
in `baselines.lock.json` (a change is a new version file, never an edit).
Experiments change exactly one parameter of one baseline. Everything is
loaded and validated by pure code (`nse_trader/strategy/spec.py`), exposed
read-only as `strategy list|show|validate`. Safety rules (valid
indicators, rejecting unknown short eligibility, no pyramiding, one position
per stock) cannot be switched off by config. Details:
`docs/STRATEGY_SPECIFICATIONS.md`.

**Decided 2026-12-04 (user decisions Q1-Q11) and built (Phase 3):** the
v2 baselines encode them. Strategies are pure functions
(`nse_trader/strategy/common.py`, `momentum.py`, `reversal.py`) over the
existing indicator engine, with modes `historical` and `paper` only.
Historical eligibility follows option (c): longs run under a labelled
UNVERIFIED HISTORICAL TRADABILITY ASSUMPTION, never reported as verified;
shorts without dated evidence are rejected; missing circuit limits are an
execution uncertainty. Stops and targets are planned from the actual entry.
Intrabar fills belong to the execution simulator.

**Phase 3 corrections and Phase 4, built 2026-12-04 (after the user's Phase 3 review):**
- Execution rules are a pure library (`nse_trader/execution/fills.py`,
  `costs.py`): a signal fires only after the 4th pattern bar / the 5-minute
  bar closes, entry at the next available 1-minute open, never the signal
  bar's close; adverse slippage on every fill except a target limit; a stop
  never guarantees its price (a gap fills at the bar's open plus slippage);
  stop first when stop and target share a bar. Charges are computed per order
  from the date-effective schedule, each charge configurable, with the
  applied rates, schedule entry and cost-model ref + SHA-256 returned.
- Historical circuit scenarios (`common@3`): A `strict` excludes trades that
  depend on unverified circuit limits; B `exploratory` allows them under the
  UNVERIFIED CIRCUIT-LIMIT ASSUMPTION. Counts are reported separately
  (`common.circuit_counts`); paper stays strict.
- Portfolio and risk (`nse_trader/portfolio/`): a virtual book (`book.py`,
  modes historical / paper / synthetic, never live), restart-safe persistence
  with SHA-256 (`store.py`, `runtime/portfolio/<mode>/<id>.json`; a tampered
  or corrupt file is refused, never repaired), and an independent
  deterministic risk manager (`risk.py`). The risk manager has no override
  parameter; its limits come only from the validated portfolio spec, which
  cannot disable a safety rule. Gates: kill switch (`runtime/KILL`, read only),
  halts (daily loss until the next day, reconciliation mismatch until a later
  match), duplicate intent and position (no pyramiding), eligibility per side
  (paper needs VERIFIED), unmarked positions (equity unknown = fail closed),
  position counts. Sizing: the minimum of risk budget, remaining open risk,
  remaining gross exposure, capital at 1x equity and the liquidity cap;
  allocation of simultaneous signals in a deterministic order (rank, strategy,
  symbol, key), each acceptance consuming capacity. Read-only views:
  `portfolio show`, `risk show`, `/api/portfolio/books`, `/api/risk/limits`.

**Phase 5, built 2026-12-04: execution simulator (`nse_trader/simulator/`, spec `simulator@1`, corrected as `simulator@2`).**
One deterministic event loop over one session of 1-minute bars, reusing the
Phase 4 book, risk manager, fill and cost modules (no second implementation).

*1m / 5m alignment.* A 1-minute bar starting at s covers [s, s + 1 min) and is
known at s + 1 min. A 5-minute bar starting at m covers [m, m + 5 min) and is
complete at m + 5 min. Decision times are 5-minute boundaries b. At b the
strategy sees only bars ending at or before b; 5-minute bars are derived from
those 1-minute bars (`datasets.derive`), a partial bucket is marked incomplete,
and a decision whose time is not b is refused (lookahead guard). The entry for
a decision at b executes at the open of the first valid 1-minute bar in
[b, b + 5 min) before the 14:30 cutoff, never at the signal bar's close.

*Event order for each 1-minute bar start s (09:15 ... 15:29):*
1. Validate the bar (duplicate, out-of-order, invalid OHLC, off-session,
   wrong interval, incomplete). A fault blocks new entries for that instrument.
2. Open: gap-through stops / targets fill at the open with adverse slippage;
   pending exits fill at the open.
3. Open: scheduled entries, re-checked by the risk manager (eligibility, limits,
   capital, counts, liquidity) and filled up to the participation cap.
4. Intrabar stop / target on the same bar (stop first if both).
Then, when b = s + 1 min is a decision time:
5. Completed 5-minute signals from the strategy modules.
6. Accepted signals are scheduled for the next eligible 1-minute open.
7. Completed-bar time exits (momentum 12, reversal 6) and the 15:10
   square-off are scheduled for the next open.
8. Every minute: marks at the bar close, daily-loss check, audit events.

*Never invented.* A missing or zero-volume bar fills nothing. An entry
remainder ends with its window; an exit remainder stays pending and is retried
at each next bar; at 15:29 it is reported UNRESOLVED and the position stays
open in the book. State is persisted with SHA-256 after a run or checkpoint
and resumes from its clock only with the same dataset, mode, spec hashes and
simulator version. Modes: synthetic, historical replay, paper (simulated);
live raises. Read-only views: `simulator show`, `/api/simulator/runs`.

**Phase 5 corrections, built 2026-12-04 after the user's Phase 5 review (`simulator@2`; v1 superseded and refused by the engine):**
- *Exit liquidity is never unlimited.* Exit capacity is the participation cap
  of the session's prior completed 1-minute bars (`risk.exit_capacity`). With
  fewer bars than the lookback the run's explicit liquidity scenario decides:
  `strict` (default) fills nothing and the exit stays pending (retried; at
  15:29 UNRESOLVED); `exploratory` applies the documented fallback, the same
  participation % of the mean volume of the k >= 1 bars that exist, labelled
  LIQUIDITY ASSUMED on every fill and reported separately (quantity and % of
  exit quantity). With no bar at all nothing fills in either scenario. v1's
  "fill the remaining quantity" fallback is removed. Entries always need full
  evidence. Within one session the fallback cannot occur (an entry needs the
  same lookback, so every later exit has it); it matters for positions that
  exist before the session has evidence, which only a future continuation
  policy could create.
- *Risk after actual fills.* Pre-trade sizing uses the last completed close
  moved against the trade by the scenario slippage and reduces the quantity
  until the limits hold on the equity after the order's own estimated charges
  (`post_cost_projection`; only ever tighter). After every actual fill (entry,
  continuation, exit) `risk.post_fill_check` re-checks open risk at the actual
  entry prices, gross exposure and capital at 1x against the configured limits
  of the current equity (after every charge paid), with no tolerance. A breach
  is recorded (`risk_limit_breach` event) and halts new entries for the
  trading day through the existing halt gate (later entries and continuations
  are rejected by the risk manager). Open positions keep their stops, targets,
  time exits and square-off; the check never closes or resizes anything. The
  former 0.5 % test allowance is removed.
- *Unresolved positions.* At session end a position without an executable
  exit stays OPEN and is reported with its remaining quantity and, separately,
  its last known price, time and valuation (labelled valuation only, not
  realised). The run is flagged `contains_unresolved_exposure`. Nothing is
  squared off at the last close. A saved run cannot be continued on another
  day: `session_continuation_policy` is `none` and the engine refuses; a
  multi-session backtest needs an explicit continuation policy agreed first.

**Built in Phase 6 (section 3f):** the backtester over the simulator above.

**Proposed, to be agreed before it is built:**
- The paper engine runs as its own detached process with persisted state.
  It must never depend on a Claude Code session, which was learned when the
  acquisition died with its session on 2026-12-04.

Open decisions are listed in `docs/IMPLEMENTATION_AUDIT.md` section 7.
Historical eligibility is the decisive one: under the current fail-closed
rules a real backtest takes no trades.

## 3f. Backtesting engine (Phase 6, built 2026-12-04; synthetic fixtures only)

**What it is.** `nse_trader/backtest/` coordinates the existing components and
re-implements none of them:

```
sessions (chronological) -> InputBuilder (data.py: prior-session 5m history, previous close,
  20-session average traded value, dated eligibility / circuit evidence; only data before the session)
  -> signal source (simulator.signals.StrategySignals over strategy/momentum.py and reversal.py;
     ScriptedSignals in synthetic scenario tests only)
  -> one simulator@2 session (Simulator: 8-step event order, completed 5m signals, 1m execution,
     portfolio book, risk manager, fills, costs)
  -> session result (trades with MAE/MFE, window, assumption flags; rejections; liquidity; faults)
  -> session-boundary policy -> next session
```

- *Sources.* `SyntheticWorld` (invented `SYN|*` instruments, labelled
  SYNTHETIC; presets `demo` and `demo_short_evidence`) and `HistoricalSource`
  (the versioned dataset, read-only). `HistoricalSource` is refused unless a
  readiness report of the current gate version (4) for the exact dataset state
  passed (version and fingerprint match: manifest checksum, journal SHA-256,
  review SHA-256, anomaly register SHA-256). Its excluded-session and
  not-tradeable-session lists and its regular reference sessions must equal
  those re-derived from the journal and anomaly register. It has two views:
  `bars_1m` (history: excluded sessions withheld, not-tradeable sessions served)
  and `trading_bars` (the replayed session: both withheld). A served session
  whose stored status is not complete / incomplete, or that holds an invalid
  OHLC bar, is refused (DataError). The input builder and the engine refuse any
  bars of an excluded or not-tradeable session that reach the replay (fail
  closed). `daily_close` never returns a quarantined daily bar; the previous
  close is then `missing` (observation rejected), never "unchecked" and never a
  1-minute substitute. A historical run whose longest rolling lookback (max of
  RVOL sessions and ADTV sessions, now 20) exceeds the register's post-event
  warm-up is refused.
- *Bounded memory (decision 2026-12-04).* `HistoricalSource` streams session by
  session. Its `ShardStore` keeps one packed entry per (instrument, month): status,
  minute offsets as `array('H')` and OHLCV/OI as `array('d')`, with the JSON
  document released at once. Each 1-minute file's SHA-256 is checked against the
  journal before use. The store is an LRU with explicit `max_bytes` (default
  512 MB) and `max_entries`, plus `release_before(month)`. Daily closes are kept
  per (instrument, month) in a second bounded LRU. The journal is not retained,
  only the (instrument, month) → file and SHA map. `InputBuilder` keeps only
  `SessionFeatures` per (instrument, session) inside the rolling window: cleaned
  5m bars with partial buckets marked, traded value, and the 1m tail from the
  previous-close cross-check time. After each build it drops older features and
  releases shard months before the previous session. Memory is therefore bounded
  by instruments × window, not by the number of sessions. Features are a pure
  function of the source, so a run started or resumed at any session builds
  identical inputs. Tests check equality with the former unbounded algorithm.
- *Session rules* (`marketdata/session_rules.py`, one implementation for
  `acquire status`, the gate and the source). Every stored session is
  **excluded** (reason codes; data withheld), **not tradeable** (`POST_EVENT_WARMUP`,
  `PRICE_BAND_SESSION`; history only) or **eligible**. User-classified events in
  the anomaly register (`classified_events`, decision 2026-12-04) map to fixed
  behaviour:
  - `DEMERGER_EX_DATE`, `SPECIAL_DIVIDEND_EX_DATE`, `DATA_RESUMPTION`: event
    excluded, then warm-up;
  - `PRICE_BASIS_BREAK`: event excluded, all earlier sessions
    `PRICE_BASIS_QUARANTINE`, then warm-up;
  - `PRICE_BAND_MOVE`: session not tradeable;
  - `OPENING_BAND_PRINT`, `ORDINARY_DIVIDEND`: annotation only.

  The warm-up is `post_event_warmup.sessions` (20) **complete** sessions after
  the event. Prices are never adjusted. The gap rule compares the open with the
  validated official previous close of the previous ACTUAL session (decision
  2026-12-06). Special sessions (Muhurat, budget weekends, DR live sessions,
  detected from the reference index: flagged special / non-trading, or every
  bar outside 09:15-15:29) are reference sessions but never strategy sessions:
  always excluded from signals, indicator windows, warm-up counts and execution.
  Their official close, validated against the session's own last 30 minutes,
  is the next session's previous close (gap rule and input builder); a
  missing / invalid / unvalidated special close makes the next session
  `PREVIOUS_SESSION_UNVERIFIED` (fail closed). After a regular session the
  daily close is cross-checked against its 1m bars from 15:00 ±0.1 %, falling
  back to the last 1m close (gap rule only). **Previous-close reference (decision
  2026-12-09, gate v5):** one function, `session_rules.previous_close_reference`,
  is used by the gate and by the input builder (hence the strategy): the daily
  close if it passes that cross-check; if no 1m bar from 15:00 exists, the daily
  close labelled unchecked (common@3); if the daily close is missing or
  quarantined by the register, the previous session's validated final 1m close
  (`LAST_1M_CLOSE`; also for special sessions); a daily close that disagrees and
  is not quarantined is never substituted. A session whose previous actual
  session (dataset calendar) gives no usable reference - disagreement, neither
  source, previous session excluded or not stored, or the first session - is
  `PREVIOUS_CLOSE_UNVERIFIED`: data kept as history, not tradeable, and the
  strategy rejects it. The builder refuses a register cross-check that differs
  from the strategy's. `acquire status` does not apply this rule (it would read
  every 1m shard). An `OPENING_BAND_PRINT` session is tradeable only
  if minute data shows trading away from the print before 09:20; otherwise
  `PRICE_BAND_SESSION`. An unclassified gap beyond 20 % is
  `UNEXPLAINED_GAP`. Units retrieved on more than one day give `BASIS_UNVERIFIED`.
- *Readiness gate* (`backtest/readiness.py`, gate version 5, 13 checks; report
  fields `special_reference_closes` (compared by the source) and
  `previous_close_references` (counts by source):
  acquisition complete (journal and status only; if it fails, nothing heavier
  runs), manifest, shard and raw checksums, every shard readable, instrument
  coverage, regular reference-session coverage, duplicate / unordered timestamps (all
  sessions), OHLC, excluded sessions, stored 5m equal to 5m re-derived from 1m
  (all sessions), a human corporate-action / anomaly review file, provenance,
  survivorship. OHLC (decision 2026-12-04, user-approved): every eligible or
  not-tradeable session must be valid; an excluded session with invalid OHLC passes only if
  its exclusion is verified with reason code `INVALID_OHLC` in both the journal
  summary and the checksummed shard validation record. Every excluded session
  carries instrument, date, status `excluded`, machine-readable reason codes
  and an audit reference (journal line, unit, shard file and SHA-256); a missing
  or unclassifiable reason, or a journal / shard disagreement for any session,
  fails. Excluded, not-tradeable and eligible sessions are reported separately
  (with counts by code and annotations). A successful
  download journal alone never passes. The gate only reads; it never repairs or
  rewrites a downloaded file.
- *Modes.* synthetic, historical (gated), paper (simulated, on synthetic worlds
  only; no circuit scenario, missing limits fail closed). Live is refused.
- *Books.* The portfolio spec's `books` decides the chains: `separate` (baseline)
  = one chain per strategy with its own capital, reported separately and
  combined; `shared` (`portfolio_shared_capital`) = one chain.
- *Capital between sessions.* Each session starts from the previous session's
  realised equity (initial + realised net) minus capital locked in UNRESOLVED
  positions; the source is recorded with the session.
- *Session-boundary policies* (explicit, backtest level):
  `FLAT_AT_SESSION_END` (default) leaves a position without an executable exit
  UNRESOLVED, with no square-off fabricated: it goes to the run's unresolved
  ledger with its last-price valuation (never realised), its entry-cost capital
  is locked for later sessions, and the run is flagged. `REJECT_UNRESOLVED`
  stops the chain; later sessions are listed as not run. Overnight carry and
  next-day execution are not implemented.
- *Eligibility.* Longs run under the labelled UNVERIFIED HISTORICAL
  TRADABILITY ASSUMPTION; shorts need dated evidence for that session
  (`EvidenceStore`: each record is used for its own session only, never
  retroactively). Circuit uncertainty is separate: strict excludes signals
  without dated limits, exploratory labels them. Long and short results are
  reported separately.
- *Determinism and restart.* No randomness; fixed chain and key order.
  Decision 2026-12-12 (after the first historical run was lost to a Windows
  restart because the CLI wrote state only at the end): `backtest run` commits
  the whole run state to disk after EVERY completed session
  (`engine.run_checkpointed` / `engine.save`: `<run>.json.tmp`, flush, fsync,
  `os.replace` retried on Windows `PermissionError`; SHA-256 over the canonical
  state; `checkpoint_format` 1; a deterministic `progress` block names the last
  completed and next session of each chain) and again at the end or at
  `--until` (inside a session it holds the simulator checkpoint). A crash
  before a commit leaves the previous checkpoint valid; that session is re-run
  on resume. `--resume` (`engine.open_run`) needs an existing, readable,
  checksum-valid, structurally complete checkpoint with the same run id, mode,
  configuration hash (config + spec hashes + data fingerprint + backtest
  version; for historical runs the data fingerprint is the readiness-gate
  fingerprint), data fingerprint and code fingerprint (SHA-256 of the
  backtest, simulator, strategy, risk, fill, cost, indicator and dataset
  modules); it continues at the next uncompleted session and gives the
  identical state. Never a silent restart: `--resume` without a checkpoint and
  a new run over an existing one are refused. Every failure during a run is
  exit 2 with the last committed checkpoint named; progress lines go to stderr.
  The historical source still re-derives the gate's exclusion step on every
  start, including a resume (about an hour on the real dataset; unchanged).
- *Metrics* (`backtest/metrics.py`): realised basis only. A trade is a fully
  closed position; partial exits are summed. Equity / drawdown / exposure use
  the 1-minute mark path. Daily returns = realised session net / session
  starting capital; Sharpe and Sortino annualised with sqrt(252), risk-free 0.
  Fewer than 30 closed trades: INSUFFICIENT SAMPLE on every report.
- *Experiments and validation* (`backtest/experiments.py`): variants over
  strategy (momentum only, reversal only, both separate, both shared), side
  (all, long only, short only), window, slippage x3, circuit x2, liquidity x2,
  built only from versioned experiment files (two added: `rev_long_only`,
  `rev_short_only`; one parameter each; locked baselines untouched). Each
  variant has its own configuration hash. Chronological split (in-sample,
  validation, out-of-sample; never shuffled), selection on validation only,
  and an out-of-sample lock per dataset fingerprint and range that refuses
  any other configuration on that range. Walk-forward folds select on the
  train window only and aggregate test windows only.
- *Interfaces.* `backtest show | experiments` (read-only), `run`, `study`,
  `readiness`. The UI API exposes only `show` and `experiments`
  (`/api/backtest/runs`, `/api/backtest/runs/{id}`, `/api/backtest/experiments`).
  The Backtesting Lab is read-only: its selectors filter saved runs and compose
  a CLI command to copy; it never starts a run. Launching runs from the UI
  would be a write path through the API (a change to 3d) and needs a decision.

**Known boundary.** The exploratory liquidity fallback cannot trigger inside a
backtest: every in-session exit has the full lookback (entries need it) and
positions never carry. It stays tested at simulator level with seeded positions.

## 3g. Paper-trading engine (architecture approved 2026-12-15; NOT implemented)

Full design: `docs/PAPER_TRADING_DESIGN.md`. Nothing below is built. The
decisions bind the implementation phases P0-P9, each of which needs its own
approval.

**Project dependency (blocking Mode C).** The interim momentum_continuation
result of the in-sample baseline (about Rs 10,00,000 to about Rs 47,000 after
402 of 726 sessions, mid-run, unreviewed) and its 27 recorded risk-limit
breaches must be investigated after the historical run completes. Paper
trading (Mode C) is not activated until the results and the risk behaviour
have been reviewed with the user.

Architecture: a thin live layer feeds finalised live bars into the existing
simulator in paper mode. Strategies, indicators, the risk manager, book, fills,
costs and slippage are reused unchanged. The only planned change to existing
code is incremental bar ingestion in the simulator, which must be
byte-identical to batch runs. Broker-specific feed code stays in
`brokers/upstox/`. There is no order code anywhere.

Modes: A historical/replay; B live observation (signals only, no orders, no
book); C paper trading (simulated orders and fills only). No real orders in
any mode; live mode stays refused.

Decisions (user, 2026-12-15):

| ID | Decision |
| --- | --- |
| D1 | Mode activation only by typed confirmation in an interactive terminal (refused without a TTY), valid for one trading day. Observation (B) and paper trading (C) need separate explicit approvals. |
| D2 | The Upstox live feed is the primary live source. Feed candles are validated against tick data; candles are reconstructed from ticks only when tick completeness is verified. Missing or invalid candles fail closed. Historical/REST retrieval is used only for post-market reconciliation, never to retroactively generate live signals. Source, timestamps and validation status are kept for every candle. |
| D3 | A 1-minute candle not available 20 s after its interval ends is unavailable for live decisions. Late arrivals are recorded for reconciliation only. |
| D4 | Paper execution models achievable post-signal fills from bid/ask, the processing delay and adverse slippage. An already-passed candle open is never used. This becomes a new versioned spec `execution@3`; `execution@2` and the locked baselines are unchanged. |
| D5 | Paper trading is long-only initially. |
| D6 | A separate flatten-all control for paper positions, which can never reach a real broker order route. KILL keeps its meaning (no entries, exits continue). |
| D7 | **Superseded 2026-12-29 by D19: Claude is the discretionary paper trader.** Original: No per-trade human or Claude approval: the strategy rules decide trades autonomously inside the engine. Human approval is required only to activate a mode. For the rules-based baseline strategies in paper mode, this replaces section 2's "Claude arms trade intents". Claude supervises, explains, and may only make the system safer (for example KILL). |
| D8 | Approved 2026-12-15 with the user's modifications (design doc section 8). Mandatory fail-closed **safety limits** S1-S10 raise named **entry blocks**: they stop new entries only, while protective exits, risk monitoring, marking, the daily-loss check, checkpoints and journaling keep running and are themselves health-monitored (a failure there is a critical system fault, D15). No safety limit uses a generic kill switch; the engine never creates KILL. **Performance objectives** O1-O12 are measured and reported and do not gate trading, except O8. Key values: S1 candle deadline 20 s. S2 connection health from documented mechanisms only (socket state, ping/pong, close frames, server pings, `market_info` status), never from tick frequency, so a quiet market is not a fault; 60 s recovery. S3 a fill needs a quote that arrived after the order, has a valid book, is at most 1 s old and comes within a 5 s wait, otherwise the fill is rejected. S4 clock offset 2 s. S5 signal validity 60 s. S6 processing over 60 s blocks entries only. S7 restart conditions. S8 individually missing stocks always excluded, and 5 or more missing blocks the window. S9 memory 3 GB, free RAM 1 GB, free disk 5 GB. S10 token verified before the open and through 15:45. O8 exponential backoff; after three failed reconnect cycles, entry block and alert while recovery continues. O10 genuine missing candles reported separately from zero-trade and unknown minutes. O11 exact versus within-one-tick parity, accounting for timestamp alignment, corporate actions and historical corrections; 99.5 % is provisional. |
| D9 | `websockets` and `protobuf` are the only new dependencies, isolated to the feed module, pinned in a hash-checked lock file (`--require-hashes`), with version and proto-file integrity checks at engine start. This is the agreed exception to "standard library only". |
| D10 | Stops and targets: live price-crossing detection (long stop: a live trade price at or below the stop; long target: a live trade price above the target), then execution at the next qualifying quote (S3) as a market-type paper order. An exit is never abandoned: a rejected fill retries on the next qualifying quote. |
| D11 | Outages: fills are never invented. Signals inside the outage are recorded as missed. Exits that became due execute at the first qualifying quote after recovery. The outage gap and any additional loss versus the due level are recorded. The outage period is reconciled post-market and reported separately, never changing the book. |
| D12 | Long positions are valued at the best bid. If no valid bid is available: a conservative fallback, the position marked `valuation_uncertain` (which raises an entry block), and an old last-traded price never treated as executable. Superseded in detail by D13. |
| D13 | **Superseded 2026-12-22 by B2 (paper_safety@3): VALUED from a fresh valid bid, otherwise UNVALUED; no fallbacks, no escalation.** Original: Valuation ladder for open longs: (1) a fresh valid best bid; (2) otherwise the lower of the last valid bid and the last trade, less conservative slippage, only within a maximum-age policy; (3) otherwise the last trade less a separately configured conservative haircut; (4) otherwise UNVALUED with an urgent risk alert. All fallback valuations are marked uncertain, and their source timestamps and calculation method are journalled. Fallbacks are never executable prices. New entries are blocked while any valuation is uncertain. Parameter values (maximum bid and trade age, haircut, unvalued escalation) are open and unset (design doc Q15). |
| D14 | Scope restated: NSE cash equities only. F&O instruments, data, ban lists and F&O-specific restrictions are out of scope and are not a cash-equity readiness dependency; F&O circuit-limit uncertainty does not block otherwise eligible cash-equity instruments. Each instrument still passes the existing cash-market eligibility checks, including the unchanged per-instrument `circuit` check. Ordinary fixed price bands and the dynamic operating range of securities with derivatives are distinct. Per the user, that range starts at 10 % of the previous close and may be flexed intraday; this is to be confirmed against NSE's circular. A starting range is never assumed valid after a flex. What Upstox exposes, how often it updates, and whether it is current, is open (design doc Q9). Eligibility is not loosened until verified. The existing code is unchanged, and the live-scan block still names B1 until an approved implementation changes it. |
| D15 | **Amended 2026-12-22 by B1 (paper_safety@3): detection is in-process only; no watchdog exists and hung-process detection is not claimed.** Original: Critical system faults (design doc 5.13). Failure of the protective engine, exit processing, position-state integrity, critical risk monitoring, fault recording or the watchdog is a critical system fault, detected by the engine and by an independent watchdog process. It triggers immediate alerting, a sticky `runtime/CRITICAL_FAULT` marker, a persistent fault record independent of the journal, and an emergency recovery policy. Recovery uses a user-run `paper recover` in an interactive terminal and a new mode approval, with no automatic return to trading. Protective operations are never reported as running when their health cannot be verified. Refined by D16-D18. Thresholds and mechanisms are open (design doc Q16, Q17, Q20, Q21). |
| D16 | **Superseded 2026-12-22 by B1: every fault class F1-F5 is an emergency; there are no contained faults.** Original: Fault containment. After a contained fault (fault recording or a monitoring layer), protective exit management continues only while exit processing and position integrity are each independently verified healthy. If exit processing, position integrity or risk monitoring cannot be trusted, the system enters the emergency state: no automated trading actions (no orders, no flatten), positions declared UNPROTECTED, in-flight exits UNKNOWN until reconciled. Positions are never flattened automatically merely because an unrelated protective component failed. Fills are never invented and exits never assumed. |
| D17 | Recovery. Explicit terminal recovery (`paper recover`) with integrity checks and reconciliation may restore protective management only. New entries stay blocked for the rest of that trading session, and entry permission is never restored automatically. Later sessions need a cleared `CRITICAL_FAULT` marker and a new mode approval. |
| D18 | **Superseded 2026-12-22 by B1 (monitoring layers) and B3 (acknowledgement): one in-process HEALTHY / DEGRADED / EMERGENCY state; `paper acknowledge` deletes the marker after a durable, verified acknowledgement.** Original: Monitoring independence. Three layers: the engine heartbeat with per-subsystem timestamps, an independent watchdog process, and an operating-system-level supervisor that checks both (mechanism open, Q20). Protection status is computed by readers from the heartbeats, and a stale watchdog or supervisor never leaves it PROTECTED. An independent alert path that does not depend on `runtime/` or primary storage exists for journal or storage failures (mechanisms open, Q21). A fault counts as recorded only after a verified durable write (fsync and read-back SHA); otherwise alerts state that it was not durably recorded. |
| D19 | (User, 2026-12-29; replaces D7.) Claude is the autonomous discretionary decision-maker for paper trading. It may enter, manage and exit paper positions through the Python tools without per-trade approval. Python validates objective safety and may refuse, but never substitutes its own trading opinion. The user keeps control of starting, stopping and configuring. D1 (typed activation), D5, D6, D14, D17, U1, U2 and every limit stay in force. Section 2 and `docs/AI_DESK.md`. |

**Numbering note (2026-12-18).** The user's LSRR v1 approval (3h) assigns `execution@3` to the
historical "first open strictly after the decision" convention. The quote-based paper execution of
D4 will therefore be a later version (expected `execution@4`); D4's decision itself is unchanged.

**Live paper-trading decisions U1-U4 (user, 2026-12-20; plan `docs/LIVE_PAPER_TRADING_PLAN.md`).**

| ID | Decision |
| --- | --- |
| U1 | Subscriptions: **Full mode for the entire tradable universe**; LTPC only for watch-only / display instruments, which can never be traded. A two-stage LTPC → Full promotion is not used for tradable instruments, because LTPC cannot build validated candles and D2 forbids filling pre-promotion minutes from REST. |
| U2 | Long eligibility stays **fail closed** in paper mode until reliable live surveillance and suspension evidence exists (no such source today, so every paper long is rejected). Mode B records every rejected signal with its reasons. |
| U3 | The D4 paper execution becomes a new locked spec **`execution@4`**, and a new **`lsrr@3`** that differs from `lsrr@2` **only** in `requires_execution` (`execution@4`). `lsrr@2` and `execution@3` stay unchanged. |
| U4 | LSRR v2 is approved for **Mode B (live observation) only**. No Mode C exception (it has not passed the phase gate). |
| U6 | Paper slippage (Q8): **live bid/ask spread plus an additional 1 bps per side**. A buy fills at the best ask, a sell at the best bid of an S3-qualifying quote, each moved adversely by `additional_slippage.bps_per_side` (1.0) in `execution@4`. The spread cost and the additional slippage are recorded separately per fill. The 1 bps is an unverified assumption; changing it needs a new execution version. Historical execution models (`execution@1-3`) and existing strategy configurations are unchanged. |

U6 approved 2026-12-20 (row above). U5 and Q7 approved 2026-12-20 (below). U7-U14 are open (plan section 10).

| id | decision (user, 2026-12-20) |
| --- | --- |
| U5 | Paper trailing stop: the unchanged `lsrr.update_stop` over final 1-minute candles with volume > 0; entry minute excluded unconditionally; a new stop is active only once its source candle is final, never retroactively; live LTP crossings trigger; exits fill at the first S3-qualifying quote (bid/ask + 1 bps); missing or rejected quotes never fill, exits retry; unresolved at session end. **S11:** 3 consecutive expired 5 s exit attempts raise an urgent alert and block new entries (not cleared automatically; rest of session), protective exits continue, no automatic flatten. S11 supplements the D8 limits S1-S10, which are unchanged. Versioned as `config/paper/paper_protection.v1.json` (locked in `paper.lock.json`). |
| Q7 | Depth-aware partial fills: at most 50 % of displayed depth per consumed level; entries best ask only; exits bid levels 1-5, 1 bps against the trader per level; a snapshot's level is never consumed twice by one parent order; the existing 10 % participation cap applies cumulatively per stock per minute; entries retry for the S5 60 s window, then the remainder is cancelled; exits stay pending until filled or session end; risk re-checked before every further entry fill. Charges are per parent order (brokerage minimum once; turnover charges on cumulative filled turnover). |

Versioning: `execution@5` (Q7 model, `protective_stop_policy: paper_protection@1`) and `lsrr@4` (= `lsrr@2`
rules, `requires_execution: execution@5`) are locked. `execution@4` and `lsrr@3` stay byte-identical, locked
and unused. The lock's `current` is unchanged. `run_record.identity` names the exact strategy, execution,
protective-policy, threshold and subscription versions and SHA-256s; a Mode C identity for LSRR is refused (U4).
Implementation: `execution/depth_fills.py`, `live/paper_orders.py`, `live/protection.py`, `live/run_record.py`
(pure; no runner yet).

P4 offline integration (2026-12-21):
- **Shared depth accounting (Q7 correction, user 2026-12-21).** Consumption is aggregated across all paper
  orders, per instrument, snapshot, side and level, and is capped at 50 % of each displayed level. A new
  snapshot is a new observation.
- **`live/session.py`** is the session core. The shadow incremental simulator supplies decisions only; paper
  fills, the book and risk are separate. Trailing-stop updates also update the book stop, so open risk uses the
  live stop. S11 is cleared only by `prepare_session` after fresh checks.
- **Run identity Mode A** covers synthetic or recorded replay with paper fills; U4 applies to B and C only.
- **`live/replay.py`** reconstructs the session from the journal alone. **`live/reconcile.py`** classifies
  live-vs-historical stop differences, which are never forced to match.

P5 session safety and recovery (2026-12-21; user decisions recorded the same day):
- **`paper_safety`** is the versioned, hash-locked session safety policy (v1 superseded by v2 and removed
  2026-12-22; v2 superseded by v3 and removed the same day; neither was used by a run). The lock file's
  SHA-256 is the integrity check; the validator checks only shape.
- **Open values** (Q15, Q17) were null and blocked every entry; B1 / B2 (2026-12-22) removed them.
- **Restart = D17 strict.** A process restart is an F1 critical fault. Recovery restores protective management
  only, after the checkpoint matches journal-only replay (paper_safety@3: no monitoring chain). New entries
  stay blocked for the rest of the session. This resolves the S7 versus D17 conflict in favour of D17.
- **Carry-over.** An UNRESOLVED position is exited the next session at the first qualifying quote. Entries stay
  blocked until it is flat and reconciled, and S11 cannot clear while it exists.
- **S11** clears only in next-session preparation, after every required check in the config passes.
- **Structure.** Decisions about faults are pure (`live/faults.py`), and the session applies them. Fault
  records and the marker are written independently of the journal. Alert sinks are injectable until Q21 is
  decided.

paper_safety@2 (P5 review decisions, user 2026-12-22):
- **Four carry states** (`live/carry.py`): CARRIED_RECONCILED, EXIT_OUTSTANDING, UNCERTAIN and INCONSISTENT,
  decided from the final checkpoint and journal-only replay. Valuation status is kept separate from position
  integrity.
- **Exits closed at session end are known.** An exit closed as `unresolved` is a terminal state. Its remainder
  is carried, and the next exit names it (`replaces_order_id`).
- **Blocked states never resolve themselves.** They block entries regardless of S11, get no automatic exit and
  are skipped by FLATTEN. They are inherited until the user accepts the position in a verified review report.
  Only UNCERTAIN and EXIT_OUTSTANDING can be accepted, at journal values.
- **CARRY_OVER** cleared only under PROTECTED (superseded by paper_safety@3: flat and reconciled).
- **Fault acknowledgement (D18)** lives in `live/fault_ack.py`:
  - review reports and acknowledgements are SHA-verified files;
  - the marker is deleted only by the user;
  - preparation and every session start fail closed on unacknowledged faults or marker inconsistencies.
- **CLI.** `paper status`, `paper review` and `paper acknowledge` were offline commands (merged by B3).

paper_safety@3 (simplification decisions B1-B4, user 2026-12-22):
- **B1 health state.** One in-process state: HEALTHY, DEGRADED (named entry blocks) or EMERGENCY (any F1-F5
  fault). The watchdog / supervisor design, the eight Q17 thresholds, contained F5/F6 faults and the
  `monitor` / `monitoring` / `verifier` inputs are removed. Nothing detects a hung process while it runs; a dead
  process is seen at the next start (F1 record, D17 restart). D17 recovery needs the operator and clean
  journal reconciliation. CARRY_OVER clears when the carried positions are flat and reconcile with the journal.
- **B2 valuation.** VALUED from a fresh S3-valid best bid, otherwise UNVALUED: entries blocked (VALUATION),
  daily loss UNKNOWN (DAILY_LOSS_UNKNOWN), exits continue and a pending exit waits for a qualifying quote. No
  fallbacks, no Q15 values, no F4 escalation.
- **B3 acknowledgement.** One interactive `paper acknowledge`: verify fault records, journals, earlier
  acknowledgements and the marker (any problem refuses and keeps the marker; an unverifiable fault record is
  never acknowledged); show the report; typed confirmation; write the report and the acknowledgement (atomic,
  fsync, SHA, read back; operator = OS user where available, and time); re-verify; then delete the marker. Any
  failure keeps entries blocked. Carry acceptance is `paper acknowledge --accept`.
- **B4 reconciliation.** `session_report.report` is a minimal after-close integrity report built on the same
  journal reconciliation used by D17 and CARRY_OVER (`PaperSession._reconcile_with_journal`); the stop-model
  comparison is a separate function (`stop_model_differences`). `live/reconcile.py` is unchanged.
- **Kept separate (B5):** the four paper config files.

paper_safety@4 (B6 option a, user 2026-12-22; v3 removed, never used by a run):
- A CARRIED_RECONCILED position's protective stop is active from the first grid minute (pre-open prints are
  ignored). Protective risk takes priority: a trigger starts the ordinary stop exit at once (ordinary reason,
  carry context in its label).
- The scheduled CARRY_OVER_EXIT starts at the first minute where the existing participation-cap function gives
  evidence, or at 09:25 IST (injected session time), whichever is first. It only creates the order, with
  `t_order = now`; the participation, displayed-depth, ledger and S3 rules are unchanged.
- Any exit started first (stop, FLATTEN, outage) supersedes the scheduled one; there is one exit per position.
- The waiting state (`carry_pending`) is checkpointed. A checkpoint with a key both waiting and started fails
  restore (F3). S11 counting is unchanged: it starts when each exit order is created.

Restart feed cutoff (2026-12-22): the recovery time is a hard feed cutoff. Records received before it, and trade,
depth or provider-minute parts stamped before it, never reach candles, stop triggers, fills or valuation. The whole
minute covering recovery is UNAVAILABLE (its provider bar is discarded and it is never rebuilt from ticks);
candles resume at the next complete minute. A quote
older than the latest one used for its instrument is ignored in any session.

Implementation (2026-12-20): `config/strategies/execution.v4.json` and `lsrr.v3.json` are locked baselines.
The lock's `current` versions are unchanged (`lsrr@2`, so historical runs still resolve `execution@3`).
`spec.run_refs` and the bar simulator refuse a quote-based execution spec. `execution@4` fills are priced
only by `nse_trader/execution/quote_fills.py`, against an S3-qualified quote. Q7 (quantity versus displayed
depth) remains open and is listed in the spec's `open_items`.

## 3h. Additive extension for LSRR v1 (approved 2026-12-18, Option A; synthetic tests only)

Design and the user's decisions 1-8 and corrections A-D: `docs/LSRR_V1_DESIGN_PROPOSAL.md`.
The engine was not rewritten. Every change is additive and active only for a strategy that
declares it. Momentum and VWAP-reversal runs resolve to the same specs and produce byte-identical
complete outputs (`tests/test_legacy_regression.py`).

- **Optional stop-update interface.** A strategy module may declare `HAS_STOP_UPDATE` and
  `update_stop(side, entry_price, current_stop, target, bars_1m, decision, spec) -> float | None`.
  The simulator calls it after step 4 of every 1-minute bar s (sub-step 4b, `strategy_stop_update`)
  with the position's completed, traded (volume > 0) bars up to s; a zero-volume bar never moves a stop
  and a zero-volume bar at s causes no update (audit C1, 2026-12-18). It accepts a proposal only if it is finite, > 0,
  strictly more protective than the current stop and on the protective side of the target. The
  accepted stop is the position's stop from bar s+1, so the bar that produced it can never
  trigger it. Triggering, gaps, slippage, partial fills and the stop-first rule stay in the
  existing steps 2 and 4 (`fills.exit_on_bar`); there is no second execution engine. Events:
  `stop_updated`, `stop_update_rejected`. A continuation entry fill of a hook strategy re-plans
  from the new average fill but never loosens the working stop.
- **`execution@3`.** A new versioned execution spec; `execution@2` is unchanged. Entry is at the
  open of the first complete traded 1-minute bar starting strictly after the decision time, in
  [T+1, T+6) (`fills.entry_fill_after`). It is a historical convention, not verified live
  execution, and every run carries that label. `spec.validate_execution` accepts this entry rule
  only from version 3 and only with that disclaimer in the description.
- **Isolated strategies.** `spec.ISOLATED_STRATEGIES = ("lsrr",)`. A strategy spec may name
  `requires_execution`. `current_refs()` leaves isolated strategies out, so existing runs resolve
  as before. `run_refs()` gives an isolated strategy its required execution spec and refuses
  mixed runs; the backtester and the simulator refuse them too.
- **Registration.** `signals.STRATEGY_MODULES` gains `lsrr`. `StrategySignals` takes an optional
  `tick_by_key` (validated per-instrument tick sizes), passed only to modules declaring
  `ACCEPTS_TICK`.
- **Unchanged.** Shared risk limits, `book.open_risk`, the portfolio and risk managers, costs,
  data, momentum and reversal logic, `simulator@2`'s event-order spec, `execution@2`, and the UI.
  Open risk is overstated once a trailing stop passes break-even; this is accepted and documented
  (decision 7).
- **LSRR v2 (2026-12-19, audit items M1-M3, approved by the user).** The rule changes are a new
  locked baseline `lsrr@2`, because locked baselines are immutable; `lsrr@1` stays loadable with its
  original behaviour, and `current` names `lsrr@2`. v2 gates on `spec.version >= 2` inside
  `strategy/lsrr.py` only: signal-candle same-slot RVOL as the entry filter (cumulative RVOL as a
  diagnostic), per-level duplicates with fallback to the nearest qualifying non-duplicate level.
  Strict tick-size provenance (M1) applies to both versions: a reference needs verified, a
  recognised point-in-time source, units INR, an applicable effective date and a sane value, else
  the labelled assumption. No simulator, risk, cost, execution or other-strategy change.

## 4. Operating phases

| phase | what runs | gate to next phase |
| --- | --- | --- |
| 0 Foundation (now) | clock, status, docs | agreed architecture |
| 1 Research | NSE data ingestion, indicators, backtester with Indian charges | a strategy with out-of-sample evidence after costs |
| 2 Paper, attended | engine + paper broker, Claude ticks during market hours, user watching | weeks of paper results matching backtest expectations |
| 3 Paper, unattended | scheduled/stateless ticks, recovery drills | clean recovery from killed sessions, stale data, restarts |
| 4 Live, minimal size | real broker adapter | user's explicit decision |

**Live orders.** Claude (the assistant) will not place live orders itself. D19 covers paper trading only.
Live mode requires a human confirmation step per armed intent (or the user
operating the live engine themselves). The paper path is fully automatable.

## 5. Main technical risks

### Session continuity
- Session dies mid-day -> engine heartbeat check: no Claude tick for N minutes
  means *no new entries*; positions still managed by broker stops and timed
  square-off.
- Context compaction -> no state in conversation; every tick starts with
  `status` and reads `runtime/`.
- Usage limits -> fixed tick cadence, compact JSON outputs, no large dumps
  into context.
- Unattended permission prompts -> narrow allowlist for read-only and paper
  commands only; anything live stays on "ask".
- Machine sleep / reboot -> keep-awake during sessions; engine restart path
  must reconcile with the broker before doing anything (broker is source of truth).

### Market data reliability
- No free, official, real-time NSE feed. Yahoo `.NS` data is unofficial and
  delayed; scraping nseindia.com is fragile and against its terms. Realistic
  source: the chosen broker's market-data API (websocket + historical).
- Stale or missing data -> every bar/quote carries a timestamp; stale beyond a
  threshold = fail closed (no entries).
- Gaps, halts, circuit limits, pre-open auction, corporate actions (splits,
  bonuses) in historical data -> validated in ingestion, flagged, never
  silently filled.
- Holiday calendar errors -> calendar is a data file that must be marked
  verified per year; unverified = warning now, no trading later.

### Safe order execution
- Duplicates / retries -> idempotent client order tags, intent fingerprints
  (reference repo pattern), one intent -> at most one entry.
- Local state drifting from broker -> reconcile positions and orders on
  start and every cycle; mismatch = halt new entries.
- Stop not resting at broker, partial fills, rejections, price bands,
  circuit freezes -> explicit order state machine, alerts, square-off fallback.
- Broker auto square-off of MIS (~15:15-15:25) with a charge -> our own
  square-off earlier.
- Regulation: SEBI's retail algo framework (broker API orders, algo
  identification, static IP, order-rate thresholds) must be verified with the
  chosen broker before any live order. Treat as an open item.
- Costs: brokerage, STT, exchange charges, GST, stamp duty, SEBI fee and
  slippage are large relative to intraday edges. Every backtest includes them.

## P3 live feed (2026-12-22, user-approved scope: observation only)

- Dependencies: `websockets==15.0.1`, `protobuf==5.29.5` (hash-pinned, `requirements-live.txt`), imported only by
  `nse_trader/brokers/upstox/feed.py`, lazily. The official `MarketDataFeedV3.proto` is SHA-pinned; message classes
  are built at runtime by a strict loader (no protoc, no generated code); a changed file is refused.
- Flow: `feed run` -> authorize (single-use URI) -> WebSocket -> protobuf decode -> FeedTick -> existing
  `MarketState` + `CandleBuilder` -> `runtime/live/feed/` files -> `feed status` -> API -> dashboard. Readers never
  touch the socket. Nothing else consumes the feed yet.
- Validation evidence (2026-12-22, preflight fixes): the per-minute health log keeps feed staleness (no message
  received for 60 s, by receipt time) separate from inactivity (no trade for 60 s, by exchange trade time), so an
  illiquid stock is never reported as a feed fault. Every `feed run` writes its own `status.json` with `outcome`
  (completed / interrupted / failed) and `ever_up`, including a startup failure before connecting, and
  `tools/feed_validation.py` refuses a status file of another day or of a failed, unfinished or never-UP run.
  The comparison with REST candles reports duplicate REST rows (identical: compared once; conflicting: not
  compared) and classifies each live minute: final, 15:29 unavailable by design (finalisation needs the next
  minute's I1 and 15:30 is outside the grid), unavailable while the feed was down, genuinely missing, not observed.

