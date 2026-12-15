# Implementation audit: Phase 0 (2026-12-04)

This is a read-only audit made before implementing the strategy, backtest and
paper-trading programme (the "master implementation prompt" of 2026-12-04).
No code or data was changed during the audit. The historical acquisition was
running throughout. It was inspected only by parsing its append-only journal;
no data file was opened, hashed or listed.

Status labels follow the prompt: Implemented / Unit-tested /
Integration-tested / Replay-tested / Paper-tested / Live-tested / Planned /
Unverified.

## 1. Existing implemented capabilities

| capability | status | evidence |
| --- | --- | --- |
| IST clock, session phases, NSE calendar (2026 from Upstox, not cross-checked) | Implemented, unit-tested | `clock.py`, `tests/test_clock.py`, `tests/test_calendar.py` |
| Upstox REST read path: health, quotes, intraday and historical candles, daily candles, instrument master | Implemented, unit-tested (mocked), live-tested read-only 2026-12-03 | `brokers/upstox/*`, SYSTEM_CAPABILITIES 9.2 |
| History cache with per-session provenance; replay provider that serves only what was knowable at `--now` | Implemented, unit-tested, replay-tested (synthetic) | `marketdata/history.py`, `marketdata/replay.py` |
| Indicator engine: EMA 9/21 (SMA seed, settles at 30 / 70 bars), session VWAP, Wilder ATR14 (78 bars), RVOL vs the same time of day over 10 sessions, ER12 (13 closes, today only), EMA21 3-bar slope, VWAP crossings over 12 bars; completed bars only | Implemented, unit-tested, replay-tested (synthetic) | `indicators.py`, `tests/test_indicators.py`, `tests/test_indicator_series.py` |
| Data quality and trading eligibility per stock, with separate long and short decisions (MIS, surveillance, short selling, series, corporate actions fail closed) | Implemented, unit-tested; every real stock is currently rejected (no real restriction source) | `scanner/quality.py`, `scanner/eligibility.py`, `scanner/restrictions.py` |
| Scanner: top 10 gainers and losers from the previous close; trend classification whose rules equal momentum conditions 2-8; long/short candidates with RVOL and session-direction rules | Implemented, unit-tested, replay-tested (synthetic only) | `scanner/scan.py`, `tests/test_scan.py` |
| Full-session replay, 76 decision points, lookahead mutation tests, restart determinism | Implemented, replay-tested (synthetic) | `session_replay.py`, `tests/test_session_replay.py` |
| Point-in-time reference store (series, price bands) | Implemented with synthetic fixtures only; no real data (permission) | `reference/*` |
| Readiness audit (28 controls) | Implemented; NOT READY | `readiness.py`, `docs/CASH_EQUITY_READINESS_AUDIT.md` |
| Upstox V3 qualification pilot | Implemented, live-tested (20 stocks) | `qualification.py`, `docs/UPSTOX_V3_DATA_QUALIFICATION.md` |
| Versioned 1-minute dataset acquisition with immutable manifest, journal, raw responses, derived 5m/15m, anomaly register, MIS file | Implemented, unit-tested, live-tested (end-to-end + resume); full run in progress | `acquisition.py`, `marketdata/datasets.py`, `docs/HISTORICAL_DATA_ACQUISITION.md` |
| Read-only UI: FastAPI bridge (127.0.0.1, command allowlist) and React dashboard (Market Overview, Scanner, Stock Analysis, System Health, Settings, placeholders for Backtesting Lab, Portfolio, Risk, AI Control Centre) | Implemented, API and frontend tests | `ui/` |
| Safety: paper mode only, kill-switch file, live scanning blocked, no order code anywhere | Implemented | `config.py`, `__main__.py` |

## 2. Partially implemented

- **Momentum conditions.** The scanner's trend rules plus `momentum()` already
  cover long/short conditions 1-9. Missing: the strategy object, entries,
  exits, sizing and ranking.
- **Eligibility.** Common/long/short separation exists. For history there is
  **no dated evidence** for MIS, short selling, surveillance or circuit
  bands, so the fail-closed rules reject every real stock on every past date.
- **Calendar.** 2026 comes from the provider and is not cross-checked. For
  2022-2025, expected sessions are inferred from the Nifty 50 index in the
  dataset.
- **Corporate actions.** There is a register of unresolved events (dividends,
  demergers) and quarantine. Splits and bonuses are adjusted by Upstox as of
  the download date. Nothing else is adjusted.
- **Risk.** The kill switch and paper-only mode exist. No position, exposure
  or loss limit exists.

## 3. Missing

- Strategy specifications and versioned machine-readable strategy configs.
- The two strategy modules (momentum continuation, VWAP reversal), including
  ranking, entries and exits.
- Portfolio accounting, position sizing and a risk manager.
- An execution simulator: 1-minute fills, gaps, same-bar stop and target,
  costs, slippage scenarios, circuit and liquidity handling.
- An event-driven multi-stock backtester, its metrics, reports, experiment
  runner and chronological (walk-forward) validation.
- Indian transaction-cost model with sourced, verified rates.
- Paper-trading engine with persisted state, restart reconciliation and
  independent position protection.
- UI: Backtesting Lab, Portfolio and Risk content, and the AI Control Centre
  activity log.

## 4. Known defects and open problems

1. **Session-start fragility.** Background processes started from a Claude
   Code session die with the session. This killed the acquisition at 00:45 on
   2026-12-04. It resumed cleanly, now as a detached process. A paper engine
   must not depend on a Claude session, which is a design requirement for
   Phase 8.
2. **Historical restrictions do not exist** (MIS, short-sale eligibility,
   surveillance, circuit bands). Under the current fail-closed rules a real
   backtest takes **zero trades**. This needs a decision (section 7, Q1).
3. **Liquidity threshold mismatch.** The scanner config uses an average daily
   traded value of ₹20 crore; the prompt's research default is ₹5 crore.
   Both stay. The strategy config carries its own value, and the scanner
   config is unchanged.
4. **ER12 and VWAP crossings need 13 and 12 bars of today's session.** They
   are valid from 10:20 and 10:15 on 5-minute bars, so momentum cannot fire
   in the 09:20-10:20 part of the "Opening" window unless ER is allowed to
   cross sessions (`er_cross_sessions`, currently false).
5. **Index sessions 2022-2023** contain off-session bars and are stored as
   invalid. This matters for any index-based context such as breadth or
   Nifty trend.
6. **Previous close.** NSE's official close is a weighted average of the
   last 30 minutes, not the last trade. The dataset holds Upstox daily bars
   (from the listing probe) and 1-minute bars. Which one defines "previous
   close" for the backtest must be fixed and documented (Q4).
7. **Closing-window bars (15:15-15:28 flat, 15:29 large)** since 2026-08-03
   in CAS-eligible stocks. The 15:10 square-off avoids them for exits, but
   indicator calculations after 15:15 on those days are distorted.
8. The calendar for 2022-2025 is not verified.

## 5. Historical dataset status (2026-12-04 01:18 IST, journal only)

| item | value |
| --- | --- |
| dataset | `data/history/versions/upstox-v3-1m-v001` (501 stocks + 3 indices, 2022-01-01..2026-12-02) |
| state | **running** (PID 16616, started 00:57:53 as a detached process); no `run_end`; error log empty |
| runs | 4 `run_start`: 20:22 (killed for the speed fix), 20:27 (crashed 22:41 on IncompleteRead, fixed), 22:52 (cut at 00:45 when the session closed), 00:57 |
| units | 13,704 validated, 0 validation-failed, 0 failed; 251 instruments with units; 248 listing probes |
| journal | 0 unparseable lines |
| checksums | per-file SHA-256 recorded in every unit record; `acquire verify` has **not** been run on the full dataset, which waits for completion |
| expected end | about 03:20 IST (token-expiry stop). Roughly 130 instruments will remain for a second run after a new token. |

**The dataset is incomplete and must not be used to claim coverage or
backtest validity until acquisition is confirmed complete and verified.**

## 6. Existing tests

- Python: 435 offline tests, all passing on 2026-12-04 at 01:02 (93 s).
- UI API: 37 tests. Frontend: 72 tests (Vitest), as of 2026-12-03.
- No strategy, portfolio, execution or backtest tests exist, because none of
  that code exists.

## 7. Questions that needed a decision

**Answered by the user on 2026-12-04 and applied as v2 baselines**
(`docs/STRATEGY_SPECIFICATIONS.md` section 0):
- Q1 (c);
- Q2: no EMA-cross exit in the baseline;
- Q3: confirmed;
- Q4: cross-check, quarantine on disagreement;
- Q5: lexicographic;
- Q6: date-effective Upstox schedule;
- Q7: 10:20, today-only warm-up;
- Q8: ₹10,00,000 placeholder;
- Q9: 10 % of the mean volume of the prior 5 one-minute bars;
- Q10: 2 / 5 / 15 bps;
- Q11: consecutive closes.

The original questions follow.

1. **Historical eligibility in backtests.** There is no dated MIS,
   short-selling, surveillance or circuit-band evidence for 2022-2026. The
   options are:
   - (a) fail closed, which means no trades;
   - (b) a clearly labelled research assumption, e.g. `ASSUMED_FROM_CURRENT`
     or `ASSUMED_ELIGIBLE`, that every report marks as unverified;
   - (c) longs under an assumption, shorts always rejected.

   Phase 1 encodes the choice as an explicit config field whose default is
   **fail closed**.
2. **Momentum "signal failure: opposite EMA crossover".** It is listed in the
   baseline exits, but the prompt also says "first baseline: fixed stop and
   target". Phase 1 baseline **includes** the crossover exit, evaluated on
   completed 5-minute bars, and adds an `ema_exit` variant (exit when the
   close crosses EMA9) as a separate experiment.
3. **Reversal stop.** Phase 1 takes "recent three-bar swing extreme" as the
   lowest low (long) or highest high (short) of the last 3 completed 5-minute
   bars **including the signal bar**, ± 0.1 × ATR14. The **VWAP target is
   fixed at the signal bar's VWAP**; a moving-VWAP target would be a separate
   variant.
4. **Previous close** for the % change: the Upstox daily bar close of the
   previous regular session (official-close basis, split/bonus-adjusted),
   not the last 1-minute bar.
5. **Ranking**: lexicographic in the stated order (e.g. momentum: |session
   % change| desc, then RVOL desc, then EMA separation / ATR desc, then
   symbol). No invented weights.
6. **Transaction costs**: rates must come from a source you accept (broker
   tariff, NSE/SEBI circulars). Phase 1 keeps them in config marked
   `verified: false`, and every report will say so until they are verified.
7. **Opening-window momentum** (defect 4): keep ER and crossings
   today-only (no momentum before 10:15-10:20), or allow cross-session ER?

8. **Initial capital** for research books (placeholder ₹10,00,000).
9. **Liquidity participation limit** (placeholder: 10 % of the entry
   1-minute bar's volume).
10. **Slippage scenarios** (placeholders: 2 / 5 / 15 bps per side, plus 3 /
    10 / 30 bps extra on stops).
11. **Reversal "previous two bars closed lower"**: lower than the prior
    close (implemented interpretation), or each bar bearish (close < open)?

## 8. Proposed implementation sequence

As in the prompt, phases 1 → 9. While the acquisition runs, only Phase 1
(specifications and configuration) and pure strategy logic with synthetic
fixtures (Phase 3, then 4-5 where they do not need real data) proceed.
Phase 2 (data readiness) starts only after the user confirms acquisition is
complete. The backtester (Phase 6) is a major architectural addition: its
design is recorded in `docs/ARCHITECTURE.md` after agreement.
