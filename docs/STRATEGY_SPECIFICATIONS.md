# Strategy specifications (research baselines, current = v2)

Machine-readable source: `config/strategies/` (validated by
`python -m nse_trader strategy validate`). This document explains those files.
If the two disagree, the files are authoritative and this document is wrong.

**Status:** the specifications are implemented, and so are the strategy
modules (Phase 3, `nse_trader/strategy/`). They are unit-tested on synthetic
data only. No sizing, portfolio, risk manager, execution simulator,
backtester or paper engine exists yet. All thresholds are proposed research
baselines: not proven, not profitable by assumption, and not approved for
real money.

## 0. User decisions of 2026-12-04 (v2 baselines; v1 kept unchanged)

| decision | v2 rule | where |
| --- | --- | --- |
| Q1 historical eligibility | (c): historical **longs** pass undated restriction controls only as an **UNVERIFIED HISTORICAL TRADABILITY ASSUMPTION** (tradability `ASSUMED`, labelled, never `VERIFIED`); historical **shorts** without dated short-selling evidence are rejected; missing historical circuit limits are an **execution uncertainty** attached to the signal; paper mode fails closed on all of these. Long and short results are always reported separately | `common@2`, `strategy/common.py` `eligibility` |
| Q2 momentum exits | baseline = 1.2 ATR stop, 2R target, 12-bar time exit and 15:10 square-off only. The opposite-EMA-cross exit is the experiment `mom_opposite_ema_cross`; the close-crosses-EMA9 exit is `mom_ema_exit` | `momentum_continuation@2` |
| Q3 reversal stop and target | lowest low (long) / highest high (short) of the last 3 completed bars **including the signal bar**, ± 0.1 ATR; session VWAP **frozen at the signal time** as the target | `vwap_reversal@2` `exits.vwap_target` |
| Q4 previous close | Upstox daily close of the previous regular session, cross-checked: it must lie within that session's valid 1-minute low/high from 15:00 (± 0.1 % of the close; the tolerance is provisional), because NSE's official close is a weighted average of the last 30 minutes. Disagreement **quarantines** the observation with no substitute; with no valid 1-minute bars the close is used and labelled "not cross-checked" | `common@2` `previous_close` |
| Q5 ranking | lexicographic in the configured order, then symbol, then instrument key; no composite score | `strategy/common.py` `rank_candidates` |
| Q6 costs | date-effective schedule. Brokerage the lower of ₹20 and 0.1 % per order; STT 0.025 % on sells; stamp duty 0.003 % on buys; GST 18 % on brokerage, exchange, SEBI and IPFT charges; NSE transaction charge **0.00297 % through 2026-02-28** (its start date is not established, so earlier dates are a labelled ASSUMPTION) and **0.00307 % from 2026-03-01**; SEBI fee 0.0001 % and IPFT 0.0001 % included, unverified. Cost-sensitivity multipliers 1.0 / 1.25 / 1.5 | `execution@2` `cost_schedule`, `spec.costs_for` |
| Q7 opening momentum | earliest momentum decision 10:20; ER and VWAP crossings are today-only; no prior-session data in the baseline; any earlier-opening setup must be a separate experiment | `momentum_continuation@2` `entry.earliest_decision_time` |
| Q8 capital | ₹10,00,000, labelled PROVISIONAL RESEARCH PLACEHOLDER | `portfolio@2` |
| Q9 participation | ≤ 10 % of the mean volume of the 5 completed 1-minute bars **before** the entry bar (a volume-based execution proxy, not guaranteed liquidity); the entry bar's own volume is never used | `portfolio@2` `sizing` |
| Q10 slippage | 2 / 5 / 15 bps per side (base / conservative / severe), unverified, every report under all three; no extra stop slippage (gap-through fills model stop risk) | `execution@2` |
| Q11 reversal pattern | consecutive closes: long close(B−1) < close(B−2) and close(B−2) < close(B−3); short mirrored; **not** close vs own open. B−3..B0 must be today's contiguous bars, so the earliest reversal decision is 09:35 | `vwap_reversal@2` `entry.prior_trend_rule` |

## 1. Versioning and immutability

| file | content |
| --- | --- |
| `common.v1.json` | decision and execution intervals, universe, time windows, entry cutoff, square-off, common eligibility, historical-eligibility policy, previous-close basis |
| `momentum_continuation.v1.json` | Strategy A |
| `vwap_reversal.v1.json` | Strategy B |
| `portfolio.v1.json` | capital, books, risk limits, sizing |
| `execution.v1.json` | fill rules, tick size, slippage scenarios, Indian transaction costs |
| `baselines.lock.json` | SHA-256 of the canonical JSON (sorted keys, no whitespace) of every baseline |
| `experiments/<id>.json` | exactly **one** parameter change to one baseline |

- A baseline is never edited. Changing a file breaks its lock and makes every
  load fail. A change is a new file `<id>.v<N+1>.json` plus a new lock entry;
  older versions stay loadable, so old runs stay reproducible.
- An experiment names `base` (`id@version`), `purpose` (`sensitivity`,
  `variant` or `portfolio`) and one `change` `{path, value}`. The loader
  refuses unknown paths, frozen header fields, type changes, no-op changes
  (numbers compare by value), results that fail the baseline validators, and
  two experiments that resolve to the same spec. A run records the
  experiment's resolved SHA-256 and its base's SHA-256.
- `sides` is enforced by the strategy modules (fixed 2026-12-04, Phase 6: it was
  validated but not applied, so `mom_long_only` / `mom_short_only` had no
  effect before). A side the spec does not enable is rejected with the reason
  "side X not enabled by the spec". Baselines enable both sides, so baseline
  results are unchanged.
- 24 experiments exist. Phase 6 added `rev_long_only` and `rev_short_only`
  (`vwap_reversal@2` `sides`), needed for long-only / short-only runs of both
  strategies; no other experiment was added and no baseline changed.
- Unknown keys are refused everywhere (`_note` is allowed for comments).
- Rules marked "safety" in the validators cannot be switched off by config:
  `require_valid_indicators`, `reject_unknown_short_eligibility`,
  `pyramiding: false` and `max_positions_per_symbol: 1`.

## 2. Time and session rules (common@1)

- Signals are made on **completed 5-minute bars** on the 09:15 grid. A bar
  is named by its open time; the bar 09:15-09:20 is complete at 09:20.
- The **decision time** T is a bar's close time. Window membership is
  `start <= T < end`:
  - opening: T 09:20 … 10:25
  - mid_morning: T 10:30 … 11:55
  - afternoon: T 12:00 … 13:55
  - late: T 14:00 … 14:25
- **Entry** is the open of the 1-minute bar starting at T, i.e. the next
  available 1-minute open after the signal bar closed. A fill is never at
  the signal bar's close. Since every T < 14:30, no entry is filled at or
  after `entry_cutoff` 14:30.
- **Square-off** of everything still open: at the 15:10 1-minute open.
  Bars from 15:15 (`exclude_from`) are never used for execution, because of
  the unverified closing-window pattern.
- Only regular sessions of the trading calendar are traded. Special sessions
  are excluded. A date is never assumed to be a trading day.

## 3. Indicators (existing engine, `nse_trader/indicators.py`)

All are computed on completed 5-minute bars, as of T. With tolerance 0.01 on
the remaining seed weight:

| indicator | definition | valid after |
| --- | --- | --- |
| EMA(n) | α = 2/(n+1), seeded with the SMA of the first n closes of the supplied history, continuous across sessions | EMA9: 30 bars, EMA21: 70 bars |
| session VWAP | Σ(((H+L+C)/3)·V) / ΣV over today's completed bars; resets at 09:15 | first bar |
| ATR14 (Wilder) | TR = max(H−L, \|H−C₋₁\|, \|L−C₋₁\|), using the previous session's close on the first bar; seed = mean of the first 14 TRs; then ATR = (ATR·13 + TR)/14 | 78 bars |
| RVOL | today's cumulative volume through T ÷ mean cumulative volume through the same time of day over the previous 10 sessions (each without missing or invalid bars up to that time) | 10 clean prior sessions |
| ER12 | \|C_t − C_{t−12}\| ÷ Σ\|C_i − C_{i−1}\| over 12 changes (13 closes), today's session only | T ≥ 10:20 |
| EMA21 slope (3) | EMA21(T) − EMA21(three completed bars earlier) | as EMA21 |
| VWAP crossings (12) | number of times the close changed side of the running session VWAP over today's last 12 completed bars; a close exactly on VWAP keeps the previous side | T ≥ 10:15 |
| session % change | (close at T − previous close) / previous close × 100; previous close = Upstox daily close of the previous regular session (`upstox_daily_close`, split/bonus-adjusted as of download) | first bar |
| EMA separation / ATR | (EMA9 − EMA21) / ATR14, signed by side | as ATR |

An indicator that is not `valid` (insufficient history, unsettled seed,
gaps in its window, invalid OHLC) makes the stock ineligible at that T.
Nothing is filled or interpolated.

**Consequence:** because ER12 and the crossing count need 12-13 bars of
today's session, Strategy A can fire only from T = 10:20 (Q7: kept, and
enforced as `earliest_decision_time`). The opening window is effectively
10:20-10:25 for momentum.

## 4. Ranking universe (both strategies)

At each T, eligible stocks are ranked by session % change. The top 10 with
change > 0 are the gainers, the top 10 with change < 0 the losers. Ties
break by symbol, then instrument key. Only information available at T is
used.

## 5. Strategy A: momentum continuation (momentum_continuation@2)

**Long** at T, if all of these hold:
1. among the top 10 gainers;
2. EMA9 > EMA21;
3. close > VWAP;
4. EMA21 slope(3) > 0;
5. EMA9 − EMA21 ≥ 0.3 × ATR14;
6. RVOL ≥ 1.5;
7. ER12 ≥ 0.3;
8. VWAP crossings(12) ≤ 2;
9. session % change > 0;
10. common and long eligibility pass.

**Short** is the mirror: top 10 losers, EMA9 < EMA21, close < VWAP, slope
< 0, EMA21 − EMA9 ≥ 0.3 × ATR14, RVOL ≥ 1.5, ER12 ≥ 0.3, crossings ≤ 2,
change < 0, and common and short eligibility pass.

**Exits** (first event wins; fills simulated on 1-minute bars):
- **Stop:** actual entry price ∓ 1.2 × ATR14 (ATR at T).
- **Target:** entry ± 2R, where R = |entry − stop|.
- **Time:** at the 1-minute open after 12 completed 5-minute bars counted
  from the first 5-minute bar starting at or after entry.
- **Square-off** at 15:10.
- **Not in the baseline (Q2):** `mom_opposite_ema_cross` exits at the next
  1-minute open after a completed 5-minute bar on which EMA9 and EMA21 have
  crossed against the trade. `mom_ema_exit` exits when a completed close
  crosses EMA9 against the trade. Both are separate experiments. (v1 had the
  crossover exit in its baseline.)

**Ranking** when there are more candidates than free slots: |session %
change| desc, then RVOL desc, then EMA separation / ATR desc, then symbol.
The ordering is lexicographic, with no weights.

## 6. Strategy B: VWAP mean-reversion reversal (vwap_reversal@2)

Let B0 be the signal bar (completed at T), and B−1, B−2, B−3 the bars before it (today's session, contiguous).

**Long** at T, if all of these hold:
1. among the top 10 losers;
2. VWAP − close(B0) ≥ 1.5 × ATR14;
3. close(B−1) < close(B−2) and close(B−2) < close(B−3), i.e. the two
   previous completed bars each closed lower than the bar before them
   (Q11: consecutive closes, never close vs own open);
4. close(B0) > high(B−1);
5. close(B0) > EMA9;
6. RVOL ≥ 1.2;
7. common and long eligibility pass.

**Short** is the mirror: top 10 gainers, close − VWAP ≥ 1.5 × ATR14, two
higher closes, close(B0) < low(B−1), close(B0) < EMA9, RVOL ≥ 1.2, and
common and short eligibility pass.

**Exits:**
- **Stop:** long: min(low of B−2, B−1, B0) − 0.1 × ATR14. Short: max(high of
  B−2, B−1, B0) + 0.1 × ATR14. The swing includes the signal bar.
- **Target:** the session VWAP **at T**, fixed at the signal. A later VWAP is
  never used. The variant `rev_target_1_5r` uses a fixed 1.5R instead.
- **Minimum reward:** at the actual fill, if |target − entry| < 1.0 × |entry
  − stop| the trade is rejected and recorded as `insufficient_reward`. The
  same applies if the entry is already beyond the target or the stop.
- **Time:** after 6 completed 5-minute bars. **Square-off** at 15:10.

**Ranking:** VWAP extension / ATR desc, then RVOL desc, then confirmation
strength / ATR desc, then symbol. Confirmation strength: long (close(B0) −
high(B−1)) / ATR14; short (low(B−1) − close(B0)) / ATR14.

## 7. Eligibility (common@2)

- **Common** (both sides): series EQ; price ≥ ₹50; average daily traded
  value over 20 sessions ≥ ₹5 crore; all required indicators valid; no
  verified suspension; no blocking surveillance; circuit room ≥ 1 % between
  the price and the applicable band; liquidity (portfolio participation
  limit).
- **Long / short** are decided separately. An unknown short eligibility
  rejects the short.
- **Historical simulation** uses dated evidence only. Today's series,
  restrictions or MIS list are never applied to past dates.
  `historical_eligibility_policy` is **`longs_assumed_shorts_rejected`**
  (Q1, see section 0). A control passes as VERIFIED only when its evidence
  is dated for the session. Undated or unknown evidence makes a long ASSUMED
  (labelled) and rejects a short. BLOCKED rejects both sides. Circuit room is
  checked against both bands when limits are known. (v1: `fail_closed`.)
- These thresholds are research parameters, not exchange rules. The scanner's
  own config keeps its separate ₹20 crore threshold.

## 8. Portfolio and sizing (portfolio@2)

- Books: `separate` (one virtual book per strategy). The experiment
  `portfolio_shared_capital` puts both on one book.
- Limits:
  - at most 5 open positions, 3 long and 3 short;
  - risk per trade 0.25 % of current equity;
  - combined open risk ≤ 1 %;
  - daily loss ≤ 1 % of the day's starting equity;
  - gross exposure ≤ 100 % of equity;
  - no pyramiding; one position per stock.
- Quantity = floor(equity × 0.25 % / |entry − stop|). It is then capped by
  the cash and gross-exposure limits and by the participation limit (10 % of
  the mean volume of the 5 completed 1-minute bars before the entry bar;
  a provisional volume proxy, Q9), and a trade is
  rejected if it reaches 0. No leverage is assumed: MIS margin is never
  treated as guaranteed, and never as short-selling permission.
- `initial_capital` ₹10,00,000 is a PROVISIONAL RESEARCH PLACEHOLDER (Q8).
- **Implemented (Phase 4, `nse_trader/portfolio/risk.py`):** the binding
  constraint is the smallest of risk budget, remaining open risk, remaining
  gross exposure, capital (1x equity) and liquidity; it is recorded with every
  decision. Fewer than 5 prior completed 1-minute bars = liquidity
  unmeasurable = rejected. Daily loss halts new entries until the next trading
  day; a reconciliation mismatch halts until a later reconciliation matches;
  the kill switch `runtime/KILL` blocks new entries (exits continue).
  Simultaneous signals are allocated in the order rank, strategy id, symbol,
  instrument key. There is no override parameter.

## 9. Execution (execution@2; fill and cost rules implemented as a library, driven by the Phase 5 simulator, simulator@1)

Implemented as pure functions (`nse_trader/execution/fills.py`, `costs.py`,
tested in `tests/test_execution_rules.py`). Signal timing: all pattern bars are
completed bars of the current session; the signal exists only after the last
one closes; the entry is the first 1-minute bar starting at or after T and
before T + 5 minutes and the entry cutoff. A stop never guarantees its price.

**Historical circuit scenarios (common@3):** A `strict` excludes trades whose
entry depends on unverified circuit limits; B `exploratory` allows them under
the UNVERIFIED CIRCUIT-LIMIT ASSUMPTION. Reports show both, with the excluded
and assumption-dependent counts separately. Assumed is never labelled verified.
Paper mode refuses a scenario and needs verified circuit data.

**Costs:** each charge (brokerage, STT, stamp duty, exchange transaction, SEBI,
IPFT, GST and its base) is a separate configurable, date-effective field.
Every result stores the applied rates, schedule entry, cost-model ref and
SHA-256 (`portfolio/meta.py`), and carries "transaction costs UNVERIFIED".

Every backtest report must show these assumptions.

- **Entry:** the next 1-minute open (`next_1m_open`), adjusted by slippage
  against the trade.
- **Stop:** fills at the stop price adjusted by slippage (`stop_extra_bps` is 0 in v2).
  If a 1-minute bar opens beyond the stop (a gap), it fills at that open
  (`stop_or_worse_open_on_gap`), then slippage.
- **Target:** a limit fill only when a 1-minute bar trades **through** it
  (long: high > target; short: low < target), never on a close beyond it.
- **Same bar:** if stop and target are both reachable in one 1-minute bar,
  the stop is assumed first.
- **Missing 1-minute bar:** no fill in that minute. Nothing is invented. An
  exit that cannot be filled is retried at the next available bar and
  recorded.
- **Slippage scenarios** (bps per side; provisional, unverified; every
  report shows all three): base 2, conservative 5 (default), severe 15.
- **Costs:** the date-effective schedule of section 0 (Q6), looked up per
  trade date by `spec.costs_for`. Rates applied before their established
  date are labelled ASSUMED and need cost-sensitivity results. No entry is
  marked verified.
- **Tick size** 0.05 is unverified; NSE tick sizes vary by price band and
  period.
- Gross and net P&L are always reported separately.

### 9.1 Simulator (simulator@2 current; simulator@1 superseded)

`config/strategies/simulator.v2.json` (current) and `simulator.v1.json`
(kept for the record; the engine refuses it because its exit fallback filled
the remaining quantity without volume evidence), locked in `baselines.lock.json`.
The validator fixes the safety-relevant fields; they cannot be loosened by a
new version without a code change:

- `event_order`: the 8 steps in `docs/ARCHITECTURE.md` 3e (fixed).
- `entry_window_minutes` 5: an entry decided at b may fill only in [b, b + 5 min) and before 14:30 (fixed).
- `partial_fills` true; `fill_capacity` = participation cap on prior completed 1-minute bars, never the execution bar (fixed).
- `zero_volume_bar` no_fill; `data_fault_policy` no new entries for that instrument after a fault (fixed).
- `session_last_bar` 15:29: an exit not filled by then is UNRESOLVED, never filled at a made-up price (fixed).
- `max_stale_minutes`: 1-30 (default 5); stale data blocks new entries only.
- v1 only: `exit_capacity_unmeasurable` (`fill_remaining_labelled` or `hold_pending`).

v2 adds (all fixed by the validator unless stated):
- `liquidity_scenarios`: `strict` = `no_fill` when the volume evidence is
  insufficient (fixed); `exploratory` = `reduced_lookback` with
  `min_evidence_bars` 1-20 (default 1). `default_liquidity_scenario` strict.
  A run names its scenario; it is recorded in the metadata and must match on
  resume.
- `pre_trade_reference`: last completed close moved against the trade by the
  scenario slippage; `pre_trade_cost_projection` true.
- `post_fill_risk_check`: limits `max_open_risk_pct`, `max_gross_exposure_pct`,
  `capital_1x_equity`; `tolerance_pct` 0 (a tolerance would need a separately
  approved research scenario); `on_breach` `halt_new_entries_rest_of_trading_day`.
- `session_end`: `unresolved_positions_remain_open_and_reported`;
  `session_continuation_policy`: `none`.

### 9.2 Backtests (Phase 6; `docs/ARCHITECTURE.md` 3f)

- A backtest replays sessions in order through the simulator above; each
  session's inputs come only from earlier sessions (5-minute history, previous
  close, 20-session average traded value) and from evidence dated for that
  session.
- Session boundary: `FLAT_AT_SESSION_END` (default; an unresolved position is
  reported, its entry-cost capital locked, never squared off) or
  `REJECT_UNRESOLVED` (the chain stops). No overnight carry.
- Reports are on a realised basis; charges paid to open a position that stays
  unresolved are real costs and are shown as `costs_paid_outside_closed_trades`.
- Fewer than 30 closed trades: INSUFFICIENT SAMPLE. Sharpe / Sortino need 20
  sessions to be called meaningful.
- No result is evidence of profitability without a historical backtest that
  passed the readiness gate and paper evidence, both with Indian costs and
  slippage.

## 10. Remaining open points (not blocking Phase 3)

- The start date of the 0.00297 % NSE transaction charge, and the rates in
  force before it (pre-2026 cost history).
- The SEBI and IPFT rates and the GST base: included as supported charges
  but unverified.
- The previous-close cross-check tolerance (0.1 %, configurable `previous_close.tolerance_pct` in common; tested above and below) is provisional.
- Tick size by price band and period: unverified.
- Momentum ranking uses |session % change|. Since a long must be a gainer
  and a short a loser, this equals the signed move in the trade's direction.
