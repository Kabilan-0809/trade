# Trader UI (Stage 1, read-only)

A separate project inside the Trader repository. It **shows** what the Python
engine reports; it never computes prices, indicators or limits, never runs a
scan, and cannot place or modify orders.

```
ui/
  api/   FastAPI service (read-only bridge to `python -m nse_trader`)
  web/   React + TypeScript + Vite + Tailwind + Lightweight Charts + TanStack Table
  docs/screenshots/   screenshots of each page
```

## How it is isolated

- The API runs the engine CLI as a **subprocess** (no shell), from an
  allowlist of read-only commands (`status`, `clock`, `md-health`,
  `calendar show`, `universe show`, `history show`,
  `reference permissions|sources`, `qualify show`, `acquire status`, `mis show`, `quote`, `candles`, `indicators`). Each
  command has its own allowed flags; every value must match a strict pattern
  and may not start with `-`, so request input cannot add arguments or paths.
  Output is bounded, stderr is discarded, timeouts kill the process, at most
  four CLI processes run at once, and the token is redacted from responses.
- It never imports engine code and has **no write routes**: anything but
  GET/HEAD/OPTIONS returns 405. It answers only loopback clients with a
  `127.0.0.1`/`localhost` Host header, and the interactive docs are disabled.
- Scanner data comes only from saved audit files in `runtime/scans/`. The UI
  cannot start a scan. Live scanning stays blocked in the engine.
- If the UI or the API crashes or is stopped, the engine is unaffected:
  nothing in `nse_trader` depends on either.
- Every response carries a data label: `LIVE`, `HISTORICAL REPLAY`,
  `SYNTHETIC`, `MOCK` or `SYSTEM`. A capability that does not exist is shown
  as an "unavailable" panel, never with placeholder numbers.
- The Upstox token is read by the engine from `UPSTOX_ACCESS_TOKEN` in the
  API's environment. The UI never sees or shows it. For an Analytics Token also
  set `UPSTOX_TOKEN_TYPE` (see `SYSTEM_CAPABILITIES.md` section 7).

## Start

Prerequisites: Python 3.11+, Node.js 20+.

1. API (terminal 1, from the repository root):

   ```powershell
   pip install -r ui/api/requirements.txt
   $env:UPSTOX_ACCESS_TOKEN = "<token>"   # optional; without it live panels show unavailable
   cd ui/api
   python -m trader_api            # always binds 127.0.0.1; optional --port 8765
   ```

2. Frontend (terminal 2):

   ```powershell
   cd ui/web
   npm install
   npm run dev          # http://127.0.0.1:5173
   ```

   Or a production build: `npm run build`, then `npx vite preview` (http://127.0.0.1:4173).
   Both proxy `/api` to `127.0.0.1:8765`.

3. Offline test status for the System Health page (optional, ~2 minutes):

   ```powershell
   python tools/run_tests.py     # writes runtime/test_status.json
   ```

Stop either process with Ctrl+C. Both bind to `127.0.0.1` only.

## Tests

```powershell
cd ui/api
python -m unittest discover -s tests -t .     # API: allowlist, guards, read-only, health states

cd ui/web
npm test                                     # frontend: labels, unavailable/error/loading states, scans
npm run build                                # type-check and production build
```

`npm test` starts Vitest through `scripts/run-vitest.mjs`, which switches to
the canonical path first (on Windows a lower-case drive letter in the working
directory otherwise makes every suite fail).

## Market-data health vs verification

The top bar and System Health show the **current** health check (state
`HEALTHY`, `CHECK STALE` after 120 s, `DEGRADED`, `UNVERIFIED`, or `UNKNOWN`
when the API is unreachable). The 2026-12-03 live verification is shown
separately as a dated, historical record. It never makes the state healthy and
does not unblock live scanning.

## Readiness audit

`GET /api/system/readiness` runs `python -m nse_trader readiness` (no
arguments) and returns the engine's audit unchanged (label SYSTEM; exit code 1
means NOT READY, which is a valid answer). System Health shows the summary,
the eligibility controls, historical-data readiness and backtesting
prerequisites; Risk Control shows the per-stock restriction controls and the
risk controls. The UI never shows READY unless the engine says READY with no
unresolved critical control.

## Eligibility states (Stage 1.3)

Control states come from the engine and are shown as VERIFIED, RESTRICTED
(both pass), UNVERIFIED, UNKNOWN and BLOCKED (all reject). A missing state is
shown as UNKNOWN, never as a pass. The scan detail endpoint adds, per
candidate, `long_eligibility`, `short_eligibility` (status and failed
controls) and `corporate_actions` (status, detail, price basis, source); audits
written before Stage 1.3 return null for them, shown as NOT RECORDED.

## Historical data coverage (Stage 1.4 pilot)

`GET /api/system/historical-coverage` runs `python -m nse_trader qualify show`
and returns the latest saved qualification report (label SYSTEM; exit code 1
means no report yet). The allowlist accepts only `show`: the UI can never run
the pilot or download data. System Health shows it with a PILOT badge; every
number (completeness percentages included) comes from the Python report.

## Historical data acquisition and MIS file (Stage 1.5)

`GET /api/system/acquisition` runs `python -m nse_trader acquire status` and
`GET /api/system/mis` runs `python -m nse_trader mis show` (label SYSTEM; exit
code 1 means no dataset yet, or an MIS file that is not fresh for today). The
allowlist accepts only `status` and `show` with no flags: the UI can never
start, resume or verify a download, or refresh the MIS file. System Health
shows the dataset version, price and volume basis, progress, completed and
pending month ranges, failed requests, storage, data-quality exceptions and
coverage per instrument, and keeps three counts apart: units **downloaded**,
units **validated**, and sessions **backtest-eligible**. A CURRENT
CONSTITUENTS · SURVIVORSHIP BIAS badge marks the universe basis.

## Indicator series (chart overlays)

`GET /api/stock/indicator-series?symbol=RELIANCE[&source=live|replay|synthetic][&date=YYYY-MM-DD][&dataset=NAME]`
runs `python -m nse_trader indicators --symbols RELIANCE --series [--replay <data/history or data/synthetic/NAME> --now "DATE 15:30"]`
and returns the engine's answer unchanged with its label. Each point is the
engine's EMA 9, EMA 21 and VWAP as of that bar's close (same rules as the
latest values). The chart breaks a line wherever a bar is missing or a value
is not `valid`; it never calculates or interpolates.

## Pages and data

| page | real data | unavailable (by design, not faked) |
| --- | --- | --- |
| Market Overview | Nifty 50 / Nifty Bank / Nifty 500 quotes (LIVE, Upstox REST), market clock, universe snapshot, 7-day calendar | breadth (no engine capability), live gainers/losers (live scan blocked) |
| Scanner | saved scan audits from `runtime/scans/` with candidates, indicators, reasons and exclusions (labelled by dataset kind); long and short eligibility per stock (ELIGIBLE / INELIGIBLE / NOT ASSESSED / NOT RECORDED), MIS, surveillance and short-selling states on candidates, failed controls on excluded stocks, and an eligibility detail panel (click a symbol) listing each failed control with its state, reason, evidence source and data time | running a scan |
| Stock Analysis | 5-minute candles with EMA 9 / EMA 21 / VWAP overlay lines from the engine's per-bar series (legend, toggles, series status), latest indicator values; live, historical replay or synthetic source (`/stock?symbol=RELIANCE&source=replay&date=2026-12-02`, `&source=synthetic&dataset=demo&date=…`) | cash-equity controls |
| System Health | Stage 1.5 historical acquisition (dataset version, price/volume basis, progress, downloaded vs validated vs backtest-eligible, failed requests, storage, exceptions, per-instrument coverage) and MIS file freshness; current Upstox health check (separate from the historical verification record), engine status, universe freshness, history-cache provenance, last offline test run, cash-equity readiness audit (eligibility controls, historical data, backtesting prerequisites), current series source and freshness (instrument file, fetch record, rule) and corporate-action readiness per context, data-source permissions; historical data coverage of the Upstox V3 pilot (badged PILOT, not Nifty 500 readiness: symbols, first/last bars, completeness per interval, corporate-action verdicts, validation failures, last successful download) | - |
| Risk Control | mode, kill switch, order capability (none), readiness summary, MIS / surveillance / short-selling state per context (live, real replay, synthetic) with what each blocks, the surveillance rules (restriction, long and short effect, verification state), trading-restriction and risk-control audit statuses | risk limits and gate (not built; shown as MISSING) |
| AI Control Centre | engine command list | agent activity (no heartbeat or journal) |
| Settings | engine settings and scanner thresholds (read-only) | editing |
| Backtesting Lab, Portfolio | - | not implemented |
