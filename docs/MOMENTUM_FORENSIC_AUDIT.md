# Momentum continuation: forensic audit of the in-sample historical baseline

**Status: READ-ONLY investigation, completed 2026-12-15. Awaiting user review.**

| | |
|---|---|
| Run | `baseline-is-20261212`, chain `momentum_continuation` (separate book) |
| Specs | `momentum_continuation@2`, `common@3`, `portfolio@2`, `execution@2`, `simulator@2` (hash-locked in `config/strategies/baselines.lock.json`) |
| Scenarios | slippage `conservative` (5 bps per side, 0 extra on stops), liquidity `strict`, circuit `exploratory` (UNVERIFIED CIRCUIT-LIMIT ASSUMPTION), session policy `FLAT_AT_SESSION_END` |
| Dataset | `upstox-v3-1m-v001`, readiness gate v5 passed |
| Period | 726 in-sample sessions, 2022-01-03 to 2024-12-13. Validation and out-of-sample blocks untouched. |
| Evidence base | A scratchpad copy of the checkpoint (checksum verified with `store.read_checked`). Signal-time indicators were recomputed read-only from the dataset with the project's own pure functions (section 3.0). |

Nothing in this document is evidence that any strategy is or is not profitable outside this in-sample block. **No profitability claim is made.** No code, configuration, strategy parameter, dataset, checkpoint or result was changed. The historical backtest was not rerun, and the running VWAP-reversal process (PID 15396) was not touched.

Wording used throughout:
- **Measured:** computed directly from the recorded results or the dataset.
- **Derived:** computed from recorded values with a stated formula.
- **Hypothesis:** not tested. Correlation is never presented as causation.

---

## 1. Executive summary

**Accounting is clean.**
- ₹10,00,000 − ₹9,98,006.23 = ₹1,993.77, exact to the paisa.
- Every session, trade, partial exit and charge reconciles. No trade, fill or charge is duplicated or missing.
- Charges recomputed independently agree within ₹19.69 of ₹3,95,161.
- **No implementation defect was found** in accounting, sizing, the daily-loss halt or the post-fill risk check.

**The 27 risk-limit breaches are real but immaterial.**
- All 27 are the gross-exposure / 1× capital limit, exceeded by ₹1–₹176 (≤ 0.026 % of equity) right after an entry filled above its pre-trade reference price.
- New entries were blocked for the rest of each day, and exits continued as designed.

**The 562 halted sessions:** 537 daily-loss halts + 27 breach halts − 2 overlaps. The daily-loss halt was always respected (0 entries after it). It fires after about 1 % of losses, mostly realised stops. By design it does not close positions, so the worst day lost 1.991 %.

**Where the money went (measured; R = 1.2 × ATR at the signal, recomputed for all 7,572 trades):**

| Component | ₹ | Sum in R | Per trade, R |
|---|---|---|---|
| Price movement before any friction | −1,99,172 | −171 R | −0.023 R (SE 0.014) |
| Slippage (5 bps per market fill, assumed) | −4,03,673 | −934 R | −0.123 R |
| Charges (unverified schedule) | −3,95,161 | −1,931 R | −0.255 R |
| **Net** | **−9,98,006** | **−3,036 R** | **−0.401 R** |

**Main finding (measured).** Before costs, the long-only momentum signal had no detectable edge. The mean raw result was −0.023 R per trade, profit factor 0.96, within about 1.7 standard errors of zero. Frictions of about 0.38 R per trade then turned a flat signal into a steady loss:
- **Why frictions are so large in R:** the stop is 1.2 × a 5-minute ATR, a median 0.8 % of price. With risk fixed at 0.25 % of equity, each position is about 27 % of equity in notional. Costs scale with notional, so a 32 bps round-trip friction becomes about 0.4 R.
- **The feedback loop:** as capital shrank, orders fell below ₹20,000 and brokerage switched from a flat ₹20 to 0.1 % per side. Charges per trade went from 0.12 R (2022) to 0.34 R (2024).

**Other measured facts:**
- Win rate 30.3 %; profit factor 0.57 (₹) / 0.49 (R); expectancy −₹131.8 per trade, −0.401 R.
- 52.9 % of trades hit the stop, and half of those never reached +0.25 R first.
- Only 18.7 % of trades touched 2 R before exiting.
- Time exits reached a median +1.0 R excursion but gave most of it back: +0.30 R raw, −0.08 R net.
- No year, time window or indicator bucket was positive after costs.
- The test is **long-only in practice**: all 47,166 short signals were rejected for lack of dated borrow evidence.

**Not established:** why the signal has no edge. The indicator, extension and regime patterns in section 3 are correlations with small effect sizes. They are hypotheses, not causes. Paper trading should stay blocked: this baseline gives no basis to expect positive results from this specification.

---

## 2. Investigation 1: accounting and result integrity

### 2.1 Reconciliation (measured)

| Check | Result |
|---|---|
| Checkpoint checksum (copy) | verified (`read_checked`) |
| Sessions | 726, unique, sorted, 2022-01-03 to 2024-12-13; chain `next` = 726, `current` = none, `stopped` = none |
| Starting capital | ₹10,00,000.00 |
| Ending capital (last session `end_equity_realised` = chain `capital`) | ₹1,993.77 |
| Sum of session `realised_gross` | −₹6,02,845.17 |
| Sum of session `costs` | ₹3,95,161.06 |
| Sum of session `realised_net` | −₹9,98,006.23 |
| Start + net − final | ₹0.000000 |
| Day-to-day capital chain (`start_capital[n+1] == end_equity_realised[n]`) | 0 breaks in 725 transitions (exact equality) |
| Per session: gross − costs − net | max abs difference 0 |
| Per session: start + net − end | max abs difference 0 |
| Per session: Σ trade gross vs session gross | max abs difference 0 |
| Per session: Σ trade costs vs session costs | max 9.1e-13 (floating point) |
| Per trade record: gross − costs − net | max 9.1e-13 |
| Per trade record: gross recomputed as (exit − entry) × qty | max abs difference 0 |
| Unresolved positions or locked capital | none (`unresolved_ledger` empty, `locked_capital` 0, no session with unresolved exposure) |
| Data faults or blocked instruments | 0 |

### 2.2 Trades, partial exits, duplicates and omissions (measured)

- There are 8,564 trade records for 7,572 distinct intents (one intent = one signal = one position).
- 519 intents have more than one record (up to 26). Every multi-record intent is a liquidity-limited exit filled over several 1-minute bars. All of them pass these checks:
  - `remaining_qty` decreases exactly by each fill's quantity and ends at 0;
  - every earlier record has `partial = true` and the last has `false`;
  - all records share one entry price and one exit reason;
  - no two records have the same exit time, quantity and price.
- **Duplicates:** none.
  - No intent appears on more than one day.
  - No trade exits on another day.
  - No entry precedes its decision time.
  - No exit precedes its entry.
- **Omissions:** none detected.
  - Recorded fills total 16,220 = 8,564 exit fills + 7,656 entry fills.
  - The 84 entry fills beyond one per intent are partially filled entry orders continuing in a later minute.
  - Every position opened was closed the same session.
- **Partial exits are counted correctly.** Entry charges are allocated pro rata to each exited quantity (`book.reduce_position`). The session cost total equals the sum of record costs, so no entry charge is counted twice or dropped.
- All trades are long. The historical eligibility policy `longs_assumed_shorts_rejected` rejects every short without dated borrow or ban evidence: 47,166 short signals passed the rules and were rejected as ineligible. **This test therefore measures long-only momentum, not the two-sided specification.**

### 2.3 Charges recomputed independently (derived)

Every entry and exit was repriced with `execution.costs.order_charges` at the recorded quantity and price, using schedule entry 0 (labelled ASSUMED and UNVERIFIED for these dates).

| | ₹ |
|---|---|
| Recomputed charges | 3,95,141.37 |
| Recorded charges | 3,95,161.06 |
| Difference | 19.69 (0.005 %) |

The difference sits in 78 intents, each under ₹1.12. It is consistent with the 84 continued entry fills: each fill is charged as its own order, while my recomputation priced each entry as one order at its average price. No charge is applied twice to the same fill.

### 2.4 Are the 27 breaches genuine? (summary; detail in section 5)

Yes, by the rule as written. The post-fill check has zero tolerance, and all 27 are real excesses of the configured limit. None comes from a calculation or reporting error. All 27 are economically immaterial (₹1.17 to ₹175.92, at most 0.026 % of equity) and are explained by a pricing-timing effect at entry (section 5.2).

---

## 3. Investigation 2: entry quality

### 3.0 How R and indicator values were obtained

The checkpoint stores per trade only quantities, prices, exit reason, costs and MAE/MFE per share. It does not store the stop, the ATR or any indicator. I therefore did two things:

1. **Derived R** for stop and target exits from the fill rules (`execution@2`):
   - stop exit: raw price = stop; filled price = stop × (1 − 0.0005);
   - target exit: filled at the target = entry + 2R.
2. **Recomputed the signal-time indicators read-only** (`a4_reconstruct.py`):
   - read the gated dataset through `HistoricalSource` (read-only), and built inputs with `InputBuilder.build` for the traded instruments only;
   - built the 5-minute view as the simulator does (`derive` plus `_with_incomplete`) and called `common.indicators_at` and `momentum.evaluate`;
   - computed R = 1.2 × ATR(at signal), and read the session price path and NIFTY 50 bars.

**Validation of the reconstruction (measured):**
- `momentum.evaluate`, run on the reconstructed view, **accepts all 7,572 traded signals** (top-10 membership supplied, since only the traded instruments were loaded).
- For the 5,367 stop and target exits, the stop distance derived from fill prices matches 1.2 × reconstructed ATR within 0.5 % in 5,350 cases. The 17 exceptions are all target exits filled in several parts: the later parts are market fills at later opens, so the price-based derivation does not apply to them.
- R below is therefore 1.2 × ATR at the signal for all 7,572 trades.
- Charges in R = charges ÷ (R per share × quantity). "Raw" = gross P&L with the derived slippage added back, i.e. the price move before any friction.

Statistical scale: per-trade net R has a standard deviation of 1.21, so the standard error of a mean over n trades is about 1.21/√n. That is about 0.014 for all trades and about 0.031 for a quintile of about 1,515 trades. Bucket differences below about 0.08 R should be treated as noise.

### 3.1 Headline statistics (per intent, net of all charges and slippage)

| Measure | Value (measured) |
|---|---|
| Trades (intents) | 7,572 (all long) |
| Win rate (net > 0) | 30.3 % (2,295 wins, 5,277 losses) |
| Win rate before friction (raw > 0) | 37.0 % |
| Average win / average loss (₹) | +₹574 / −₹439. Rupee values are dominated by 2022, when capital was largest. |
| Average win / average loss (R) | +1.265 R / −1.126 R |
| Profit factor, ₹ | 0.569 |
| Profit factor, R (net / raw) | 0.489 / 0.957 |
| Expectancy | −₹131.8 per trade; −8.16 bps of session capital; **−0.401 R** (SE 0.014) |
| Expectancy before friction | **−0.023 R** (SE 0.0135): not distinguishable from zero |
| Charges / slippage per trade | 0.255 R / 0.123 R (mean) |
| Median R (risk) as % of session capital | 0.242 % (the 0.25 % rule, sometimes capped by liquidity or exposure) |
| Median position notional, % of session capital | 27.4 % |

**Excursions** (1-minute highs and lows between entry and exit, R from the reconstruction):

| Reached at least | During the trade | Anytime from entry to 15:10 (hindsight) |
|---|---|---|
| +0.5 R | 57.3 % | 77.3 % |
| +1.0 R | 38.3 % | 62.2 % |
| +1.5 R | 26.3 % | 50.4 % |
| +2.0 R | 18.7 % | 40.2 % |

Recorded MAE per share: median −1.07 R. It reaches below −1 R because the bar that triggers the stop often trades through it.

### 3.2 By year (measured)

| Year | Trades | Win % | Net ₹ | Gross ₹ | Charges ₹ | PF (₹) | Expectancy ₹ | Net R/trade | Raw R/trade | Charges R | Slippage R |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 2022 | 2,428 | 30.7 | −7,96,546 | −5,36,007 | 2,60,539 | 0.58 | −328.1 | −0.329 | −0.076 | 0.122 | 0.129 |
| 2023 | 2,767 | 31.3 | −1,83,642 | −61,752 | 1,21,890 | 0.52 | −66.4 | −0.396 | +0.026 | 0.297 | 0.122 |
| 2024 | 2,377 | 28.7 | −17,818 | −5,086 | 12,732 | 0.44 | −7.5 | −0.481 | −0.025 | 0.342 | 0.109 |

Rupee attribution by year (raw move / slippage / charges):
- **2022:** −₹1,99,347 / −₹3,36,660 / −₹2,60,539
- **2023:** +₹1,037 / −₹62,789 / −₹1,21,890
- **2024:** −₹861 / −₹4,225 / −₹12,732

Notes:
- The ₹ figures fall each year because capital compounds down: start of 2023 ₹2,03,454; start of 2024 ₹19,812.
- In R terms the raw result is close to zero in every year. The worsening net result comes from charges rising in R as order values fell below the ₹20 brokerage cap (section 6.3).
- 2023 and 2024 were traded with capital far below the configured ₹10 lakh, and are not representative of it.

### 3.3 By time window (measured)

| Window (decision time) | Trades | Win % | Net ₹ | PF (₹) | Net R | Raw R | Charges R | Target % | Stop % |
|---|---|---|---|---|---|---|---|---|---|
| opening (10:20–10:30) | 1,974 | 32.7 | −2,09,279 | 0.61 | −0.321 | +0.012 | 0.227 | 17.6 | 47.5 |
| mid_morning (10:30–12:00) | 3,216 | 30.2 | −4,07,227 | 0.57 | −0.386 | −0.020 | 0.247 | 18.0 | 51.4 |
| afternoon (12:00–14:00) | 2,079 | 28.0 | −3,23,340 | 0.55 | −0.497 | −0.064 | 0.288 | 19.5 | 59.5 |
| late (14:00–14:30) | 303 | 31.4 | −58,160 | 0.51 | −0.422 | +0.010 | 0.289 | 23.8 | 60.4 |

`earliest_decision_time` 10:20 means the "opening" window only holds 10:20 and 10:25.

**Net R by year × window:**

| Year | opening | mid_morning | afternoon | late |
|---|---|---|---|---|
| 2022 | −0.25 | −0.31 | −0.42 | −0.37 |
| 2023 | −0.30 | −0.36 | −0.53 | −0.49 |
| 2024 | −0.41 | −0.49 | −0.55 | −0.40 |

Every cell is negative. Afternoon entries were the worst window in each year (measured correlation, cause not established).

### 3.4 By indicator value at the signal

Quintiles of the value at the signal, about 1,515 trades each. Every trade already passed the entry thresholds (EMA separation ≥ 0.3 ATR, RVOL ≥ 1.5, ER ≥ 0.3, VWAP crossings ≤ 2), so this only compares trades **within** the accepted set. **These are correlations, not causes.** About ±0.06 R separates quintiles at two standard errors.

| Indicator | Q1 net R | Q2 | Q3 | Q4 | Q5 | Q1 → Q5 raw R | Reading |
|---|---|---|---|---|---|---|---|
| EMA9−EMA21 separation / ATR (0.30–6.71) | −0.449 | −0.461 | −0.400 | −0.343 | −0.351 | −0.015 → +0.009 | Higher separation is somewhat better, almost entirely through charges R (0.29 → 0.25) and fewer stops. Raw edge ~0 in every quintile. |
| ATR as % of price (0.10–2.05) | −0.587 | −0.438 | −0.391 | −0.327 | −0.263 | −0.025 → −0.023 | **Strongest gradient, entirely from friction:** charges R 0.36 (Q1) → 0.17 (Q5); raw R flat. Tight stops make each trade large in notional relative to R. |
| RVOL (1.50–98.7) | −0.458 | −0.439 | −0.414 | −0.372 | −0.322 | −0.050 → +0.008 | Mild improvement with volume, part friction, part raw (difference ≈ 0.06 R ≈ 1.4 SE). |
| Efficiency ratio (0.30–1.00) | −0.402 | −0.408 | −0.369 | −0.401 | −0.425 | −0.002 → −0.041 | No pattern. The highest-ER quintile has the most targets **and** the most stops (21.9 % / 58.5 %). |
| VWAP crossings today (0 / 1 / 2) | −0.400 (n 5,814) | −0.425 (963) | −0.378 (795) | | | | No pattern. |
| Stop distance R as % of entry price (0.13–2.46) | −0.587 | −0.439 | −0.389 | −0.325 | −0.265 | raw flat | Same as ATR %: friction in R falls as the stop widens. |

**Measured:** the only robust gradients run through **friction in R**, not through price behaviour. Raw R stays within about ±0.08 of zero in every bucket of every indicator.
**Hypothesis (untested):** no entry filter on these indicators within the tested ranges would reveal a pre-cost edge.

### 3.5 Late entries after the top-10 gainer ranking

Question: does selecting from the top-10 gainers mean entering after the move is spent?

| Measure at the signal | Q1 | Q2 | Q3 | Q4 | Q5 |
|---|---|---|---|---|---|
| Session change % vs previous close (range 0.04–23.7 %) | −0.494 R | −0.449 | −0.411 | −0.356 | **−0.295** |
| Move from day open to signal close, in ATR (−8.3 to 45.5) | **−0.342** | −0.400 | −0.363 | −0.398 | −0.501 |
| Close above session VWAP, in ATR (0.01–12.0) | **−0.343** | −0.396 | −0.410 | −0.381 | −0.476 |
| Close vs the session high before T, in ATR (Q5 = at the high) | −0.386 | −0.380 | −0.390 | −0.403 | −0.444 |

Session change in fixed bands: < 4 %: −0.53 to −0.57 R (n 1,022); 4–5 %: −0.46; 5–7 %: −0.39; 7–10 %: −0.38; ≥ 10 %: −0.23 (n 957, raw +0.04).

**Measured:**
- The answer is mixed. Larger gains from the **previous close** go with *better* results (the late-entry concern is not supported on that measure).
- Distance travelled **within the session**, measured from the open or from VWAP in ATR units, goes with *worse* results. The most extended quintile has the highest stop rate (59.7 % from the open, 61.5 % from VWAP).
- Entries at or near the session high are slightly worse (−0.44 vs −0.38 to −0.39).
- Differences are 0.1–0.2 R between extreme quintiles (3–6 SE), and the raw-R differences are smaller (≤ 0.06 R).

**Hypothesis (untested):** intraday extension in ATR units marks exhausted moves, while a large overnight gap does not. This would need a pre-registered test on the validation block, not on this in-sample block.

### 3.6 Market regime

NIFTY 50 from the dataset's index bars (`NSE_INDEX|Nifty 50`), relative to its previous session's last 1-minute close.

| NIFTY 50 change at the decision time (**known at entry**) | Trades | Net R | Raw R | Stop % |
|---|---|---|---|---|
| < −1 % | 341 | −0.460 | −0.132 | 56.9 |
| −1 to −0.5 % | 736 | −0.341 | +0.028 | 50.1 |
| −0.5 to 0 % | 2,143 | −0.408 | −0.024 | 53.5 |
| 0 to +0.5 % | 2,776 | −0.421 | −0.030 | 53.8 |
| +0.5 to +1 % | 1,141 | −0.387 | −0.004 | 51.7 |
| > +1 % | 435 | −0.330 | −0.017 | 49.9 |

| NIFTY 50 change from T to the close (**hindsight, not known at entry**) | Trades | Net R | Raw R | Stop % |
|---|---|---|---|---|
| < −0.5 % | 829 | −0.535 | −0.204 | 59.2 |
| −0.5 to −0.2 % | 1,234 | −0.440 | −0.075 | 55.1 |
| −0.2 to 0 % | 1,480 | −0.419 | −0.009 | 53.6 |
| 0 to +0.2 % | 1,578 | −0.368 | +0.031 | 52.1 |
| +0.2 to +0.5 % | 1,573 | −0.377 | +0.001 | 51.0 |
| > +0.5 % | 878 | −0.290 | +0.060 | 47.9 |

**Measured:**
- Long momentum trades did worse when the index **subsequently** fell, as expected for long equity exposure. This is hindsight and cannot be acted on.
- On information **available at entry**, only the small group entered with NIFTY already down more than 1 % (n 341, 4.5 %) stands out (raw −0.13 R). Otherwise the market's level at entry shows no usable relationship.
- Even in the best hindsight bucket (NIFTY up > 0.5 % after entry) the net result is −0.29 R. Regime alone does not explain the loss.

**Not measured:** volatility regime (e.g. India VIX), market breadth, trend of the index over days, sector concentration. None of these are in the dataset or the records (section 9).

### 3.7 By stock

- 428 stocks were traded.
  - 69 were net positive in ₹ (driven by when in the capital path they were traded).
  - 187 had positive *raw* mean R.
- Of the 154 stocks with ≥ 20 trades, **5 had positive mean net R** and 83 positive mean raw R.
  - Best: MAZDOCK 51 trades +0.21 R; ADANIENT 53, +0.14; IIFL 27, +0.12; TATAELXSI 20, +0.06; TATAINVEST 44, +0.05.
  - Worst: IDBI 21, −1.05; TDPOWERSYS 20, −0.83; INDIACEM 24, −0.83; TARIL 22, −0.80; UNOMINDA 20, −0.78.
- Most traded: RVNL 78, BLS 72, MRPL 71, GMDCLTD 65, HSCL 63.
- Worst by rupees: BLS −₹24,446, GMDCLTD −₹21,490, PAYTM −₹21,366. Rupee losses are dominated by 2022 trades, when capital was largest.

**Measured:** the losses are spread across stocks, not concentrated in a few names. With about 20–80 trades per stock (SE ≈ 0.15–0.27 R), per-stock differences are mostly noise. Choosing stocks from these in-sample results would be curve-fitting.

Universe caveat: current Nifty 500 constituents were applied to all history (survivorship bias, section 9).

---

## 4. Investigation 3: exit quality

Exit rules (`momentum_continuation@2`, `execution@2`):
- stop at entry − 1.2 × ATR: a stop-market order; at the stop with 5 bps slippage, or at the open with slippage on a gap;
- target at entry + 2 R: a limit order, filled only when a bar trades through it;
- time exit after 12 five-minute bars (60 min);
- square-off at 15:10;
- if one bar touches both the stop and the target, the stop is assumed first.

Stop and target are planned from the **actual** (slipped) entry price.

### 4.1 By final exit type (measured, per intent)

| Exit | Trades | % | Net ₹ | Gross ₹ | Charges ₹ | Avg net ₹ | Net R | Raw R | Charges R | Slippage ₹ |
|---|---|---|---|---|---|---|---|---|---|---|
| stop | 3,964 | 52.4 | −20,86,359 | −18,76,871 | 2,09,487 | −526 | −1.322 | −0.930 | 0.253 | 2,42,287 |
| stop_gap | 45 | 0.6 | −29,916 | −27,178 | 2,738 | −665 | −1.431 | −1.022 | 0.261 | 3,228 |
| target | 1,403 | 18.5 | +10,49,836 | +11,18,560 | 68,724 | +748 | +1.738 | +2.069 | 0.263 | 39,403 (entry only) |
| time_exit | 2,121 | 28.0 | +64,418 | +1,76,312 | 1,11,894 | +30 | −0.081 | +0.302 | 0.252 | 1,15,700 |
| square_off | 39 | 0.5 | +4,014 | +6,332 | 2,318 | +103 | +0.016 | +0.467 | 0.287 | 3,054 |

Win rate by exit: stop 0 %, target 100 %, time exit 41.2 % (avg win ₹298, avg loss −₹157), square-off 48.7 %. Stop raw R is −0.93, not −1.00, because the stop is placed 1.2 ATR below the *slipped* entry price. Measured from the pre-slippage price, the stop is about 0.07 R closer.

### 4.2 Is the 1.2 ATR stop hit before the move develops? (measured)

- Time from entry to the stop exit: median 13 min; 22.5 % within 5 min, 55.3 % within 15 min.
- Favourable excursion before the stop: median +0.23 R; **51.8 % never reached +0.25 R**, 70.1 % never reached +0.5 R.
- **After** being stopped, 841 of 4,009 stopped trades (21.0 %) traded above their original 2 R target later the same session, before 15:10. This is hindsight: it says the stop was often inside the noise of moves that later went the trade's way. It does **not** show that a wider stop would have been profitable: a wider stop also changes size, R, charges in R and the losers.

**Measured:** most stops come quickly and before any meaningful favourable move. **Hypothesis:** a 1.2 × 5-minute-ATR stop sits inside normal intraday noise for these stocks.

### 4.3 Is the 2 R target realistic? (measured)

- 18.7 % of trades touched +2 R while open; 18.5 % exited at the target.
- Measured to 15:10 regardless of exit (hindsight), 40.2 % touched +2 R at some point. Because of the 60-minute time exit and the stops, many of those touches came after the trade had closed.
- Before friction, the exit mix roughly breaks even: 1,403 targets at +2.07 R and 2,160 time/square-off exits at about +0.30 R against 4,009 stops at about −0.93 R gives −0.023 R per trade. After friction of about 0.38 R per trade, the 18.5 % target rate cannot compensate. The target is reached about as often as a no-edge entry with this stop/target geometry would suggest (hypothesis, not tested against a random-entry baseline).

### 4.4 Time exits (measured)

- 2,121 trades (28 %) were still open after 60 minutes. Their median best excursion while open was **+1.0 R** (quartiles +0.6 / +1.44).
- At the time exit they averaged +0.30 R raw, −0.08 R net (charges and slippage 0.38 R). They give back about two thirds of the median excursion, and what is left does not cover friction.

### 4.5 Stop gaps and slippage (measured)

- 45 stop gaps: −₹29,916 net. Raw loss beyond the stop was only +0.022 R on average. **Gaps are not a material loss driver.**
- Slippage (5 bps per market fill, an UNVERIFIED assumption) cost ₹4,03,673, about 0.123 R per trade:
  - entries ₹2,21,878;
  - stop exits ₹1,20,735;
  - time exits ₹57,923;
  - gaps and square-offs ₹3,138.
- **Slippage is a material loss driver** (section 7). It is an assumed value, not a measured fill quality.

### 4.6 Partial fills and pending exits (measured)

- 519 intents exited in more than one fill (liquidity cap: 10 % of the mean volume of the 5 prior 1-minute bars). The fills were spread over a median of 1 minute (mean 2.3, max 161), and 445 of them were in 2022, when positions were largest.
- In R terms they did **not** do worse on stops: raw −0.917 R multi-fill vs −0.931 R single. The extra raw loss against the single-fill average is about ₹4,053 in total.
- Multi-fill time exits did worse (raw +0.08 R, n 257, vs +0.33 R single). This is a small sample, and it is not established whether that reflects exit timing or the kind of stock.
- 84 entry orders filled across more than one minute. Every pending exit was completed the same session: no unresolved positions, no exploratory liquidity fallback used (`liquidity strict`).

**Measured:** partial fills and pending exits are not a material contributor to the loss.

---

## 5. Investigation 5: the 27 risk-limit breaches and the 562 halted sessions

### 5.1 What the code does (read from source)

| Question | Answer (source) |
|---|---|
| How is the 1 % daily loss calculated? | `book.check_daily_loss`: loss = `day_start_equity` − current equity. The halt fires when loss ≥ 1 % × `day_start_equity`. |
| Start-of-day or changing equity? | **Start-of-day.** `day_start_equity` is set once in `book.start_day` to initial capital + realised net at the start of the session (= the session's `start_capital`). |
| Are unrealised losses included? | **Yes.** Equity = initial + realised net (after every charge paid, including the entry charges of open positions) + unrealised P&L at the latest 1-minute bar close (`book.equity`). |
| When is it checked? | Once per 1-minute bar, in simulator step 8 (`update_portfolio_and_audit`), after that minute's fills and marks. A halt blocks entries from the next scheduled entry onward. |
| Is risk recalculated after every partial fill? | **Yes.** `_post_fill` → `risk.post_fill_check` runs after every entry fill, continued entry fill and exit fill. It checks open risk, gross exposure and capital against the current equity. |
| Checks before and after each entry? | **Before**, twice: `risk.allocate` at the signal (with entries already accepted in the same round counted as open), and `evaluate_entry` / `evaluate_continuation` again at the 1-minute open, both with cost projection. **After:** `post_fill_check`. |
| Can simultaneous positions exceed combined risk? | Combined open risk is capped at 1 % of equity (`max_open_risk_pct`), measured at the stop distance from the actual entry. Gross exposure ≤ 100 % and notional ≤ 1× equity. Up to 3 longs (`max_long_positions`). **Realised losses earlier in the day are not part of open risk**, so the worst case for a day is about 1 % realised before the halt plus up to 1 % open risk still running, plus gaps and costs. |
| Is the daily loss limit respected when a stop gaps? | The halt only **blocks new entries**. Open positions keep their stops, the time exit and the square-off. Nothing is force-closed when the limit is hit, so a day's loss can and does exceed 1 % (5.4). This matches the documented design ("open positions stay protected by their stops and the square-off"). |
| Post-fill breach behaviour | `risk_limit_breach` halt for the rest of the day. No tolerance. Positions are not closed or resized. |

### 5.2 The 27 breaches (measured)

Common facts:
- All 27 come from `risk.post_fill_check` in step `scheduled_entries_at_open`, immediately after an **entry** fill.
- All 27 breach the same pair of limits: `max_gross_exposure_pct` (100 %) and `capital_1x_equity`. These are the same number at the current settings, so each breach is reported twice.
- No breach involved open risk.
- 25 had 3 positions open after the fill; 2 had 2.
- **New entries were blocked:** zero entries in the rest of each breach day.
- **Protective exits continued:** every position open at a breach was later closed by its stop, target, time exit or square-off the same day.
- Excess: ₹1.17 to ₹175.92 (median ₹50.87), at most 0.0262 % of equity.
- All 27 fall between 2022-02-10 and 2023-05-04, while the capital was large enough that 3 positions reached the full 100 % exposure. There were none after that.

**Mechanism.** Sizing caps quantity so that notional ≤ equity at a *pre-trade reference price*: the last completed 1-minute close plus 5 bps, with projected charges deducted. The fill happens at the *next 1-minute open* plus 5 bps. When that open is above the reference, the filled notional exceeds the cap by qty × (open − reference).
- **Shown for breach 1** (2022-02-10): no positions were open before 10:20, so equity changed only by the entry charges, which the projection already includes. The excess can only come from fill prices above the reference prices.
- **The other 26** fit the same mechanism, but other open positions' marks also move between sizing and fill. I did not decompose each one into price and mark effects (section 9).

**Classification of all 27:**
- **Genuine** under the zero-tolerance rule. They are not a calculation or reporting issue.
- Their **cause is timing**: sizing happens before the fill price is known. Economically they are immaterial.
- The halt they trigger blocked 1,482 later signals on those 27 days.
- They are **not** a contributor to the losses.

Code path: `simulator/engine.py` `Simulator._post_fill` → `portfolio/risk.py` `post_fill_check` → `book.halt("risk_limit_breach")`.

<details><summary>All 27 breaches (one row each)</summary>

| # | Date, time (IST) | Entry fill that triggered it | Gross exposure after fill (₹) | Limit = equity after fill (₹) | Excess (₹) | Excess % of equity | Open positions after the fill: symbol qty @ entry (final exit, net ₹) | Realised net before (₹) | Unrealised + open entry costs (₹) | Equity mark before → after (time: equity / notional / positions) | Entries later that day | Exit fills later that day |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 2022-02-10 10:20 | HINDCOPPER | 958,032.78 | 957,963.86 | 68.92 | 0.0072 % | ONGC 2604 @ 164.48 (stop, -2806); HINDCOPPER 2029 @ 144.87 (stop, -2155); AUROPHARMA 344 @ 685.39 (time_exit, -1415) | 0 | -135 | 10:20: 958,099 / 0 / 0 → 10:21: 954,844 / 954,913 / 3 | 0 | 3 |
| 2 | 2022-02-28 14:15 | HINDALCO | 881,848.08 | 881,767.59 | 80.49 | 0.0091 % | HINDALCO 293 @ 577.94 (stop, -1080); UTIAMC 328 @ 768.93 (target, +4245); TATASTEEL 3912 @ 116.81 (target, +4180) | -1,303 | 3,217 | 14:15: 881,803 / 712,512 / 2 → 14:16: 880,810 / 880,890 / 3 | 0 | 3 |
| 3 | 2022-03-25 13:15 | LEMONTREE | 858,715.12 | 858,539.20 | 175.92 | 0.0205 % | HEGAM 952 @ 282.99 (target, +4144); INDHOTEL 1501 @ 233.02 (stop, -2434); LEMONTREE 3913 @ 60.58 (stop, -2393) | 9,709 | 2,370 | 13:15: 858,579 / 621,664 / 2 → 13:16: 857,918 / 858,094 / 3 | 0 | 3 |
| 4 | 2022-04-01 12:35 | MANAPPURAM | 828,528.80 | 828,427.29 | 101.51 | 0.0123 % | MANAPPURAM 3047 @ 121.36 (stop, -2311); JUBLINGREA 96 @ 478.74 (time_exit, +361); BHEL 7790 @ 53.08 (time_exit, +625) | -10 | -809 | 12:35: 828,476 / 458,743 / 2 → 12:36: 828,148 / 828,249 / 3 | 0 | 4 |
| 5 | 2022-05-04 12:15 | ONGC | 710,607.63 | 710,581.75 | 25.88 | 0.0036 % | BRITANNIA 64 @ 3471.73 (stop_gap, -2081); ONGC 3134 @ 156.13 (stop, -2116) | -1,621 | -984 | 12:15: 710,638 / 221,302 / 1 → 12:16: 710,180 / 710,206 / 2 | 0 | 2 |
| 6 | 2022-05-17 11:30 | STLTECH | 673,123.27 | 673,078.19 | 45.08 | 0.0067 % | HINDALCO 727 @ 420.91 (time_exit, +11); INTELLECT 332 @ 622.31 (time_exit, +130); STLTECH 934 @ 171.44 (time_exit, +489) | 2,385 | 277 | 11:30: 673,113 / 513,002 / 2 → 11:31: 672,804 / 672,849 / 3 | 0 | 6 |
| 7 | 2022-05-26 14:10 | TORNTPHARM | 659,473.98 | 659,309.79 | 164.19 | 0.0249 % | INDIGO 144 @ 1787.09 (stop, -1906); TORNTPHARM 224 @ 1450.52 (stop, -1888); MFSL 102 @ 762.78 (stop, -418) | 12,225 | -704 | 14:10: 659,355 / 334,556 / 2 → 14:11: 658,820 / 658,984 / 3 | 0 | 4 |
| 8 | 2022-05-27 12:30 | DEVYANI | 654,910.69 | 654,823.82 | 86.86 | 0.0133 % | EIDPARRY 399 @ 528.86 (time_exit, -917); WHIRLPOOL 153 @ 1600.15 (target, +3111); DEVYANI 1273 @ 156.93 (time_exit, -26) | -164 | -814 | 12:30: 654,861 / 455,141 / 2 → 12:31: 653,846 / 653,933 / 3 | 0 | 10 |
| 9 | 2022-06-09 12:30 | IEX | 624,067.60 | 624,003.36 | 64.24 | 0.0103 % | IEX 1675 @ 184.69 (stop, -1641); TTML 1000 @ 124.46 (time_exit, +983); BIOCON 560 @ 336.02 (stop, -900) | 808 | 1,963 | 12:30: 624,048 / 314,708 / 2 → 12:31: 622,802 / 622,866 / 3 | 0 | 3 |
| 10 | 2022-06-27 10:25 | CUB | 563,614.10 | 563,502.22 | 111.88 | 0.0199 % | CUB 2050 @ 100.05 (target, +2590); PERSISTENT 128 @ 1726.36 (stop, -1638); CCL 364 @ 376.54 (time_exit, -204) | 0 | 369 | 10:25: 563,540 / 358,512 / 2 → 10:26: 563,923 / 564,034 / 3 | 0 | 5 |
| 11 | 2022-07-14 10:20 | LAURUSLABS | 515,601.47 | 515,579.21 | 22.26 | 0.0043 % | LAURUSLABS 337 @ 530.37 (stop, -1086); CIEINDIA 440 @ 243.42 (target, +1341); PAYTM 313 @ 734.07 (time_exit, -515) | 0 | -106 | 10:20: 515,685 / 0 / 0 → 10:21: 515,097 / 515,119 / 3 | 0 | 3 |
| 12 | 2022-08-16 12:30 | HSCL | 423,616.24 | 423,565.38 | 50.87 | 0.0120 % | HSCL 678 @ 101.65 (stop, -549); ESCORTS 127 @ 1772.09 (target, +1976); HDFCAMC 120 @ 1080.54 (time_exit, +497) | -3,430 | -122 | 12:30: 423,594 / 354,697 / 2 → 12:31: 423,570 / 423,621 / 3 | 0 | 3 |
| 13 | 2022-08-17 10:45 | NAVA | 426,391.76 | 426,333.95 | 57.82 | 0.0136 % | SBICARD 135 @ 1015.36 (stop, -1221); NAVA 559 @ 119.96 (target, +1684); ADANIPOWER 2936 @ 75.74 (time_exit, -348) | 928 | -205 | 10:45: 426,362 / 359,334 / 2 → 10:46: 425,832 / 425,890 / 3 | 0 | 3 |
| 14 | 2022-08-25 12:50 | KARURVYSYA | 403,076.16 | 402,995.09 | 81.08 | 0.0201 % | INDIANB 455 @ 189.99 (stop, -583); KARURVYSYA 2128 @ 57.28 (stop, -1115); LTF 2400 @ 81.24 (time_exit, -71) | -1,411 | -336 | 12:50: 403,027 / 281,187 / 2 → 12:51: 402,666 / 402,747 / 3 | 0 | 4 |
| 15 | 2022-09-02 12:20 | ELGIEQUIP | 390,325.55 | 390,233.99 | 91.56 | 0.0235 % | ELGIEQUIP 250 @ 530.67 (stop, -1061); HFCL 1261 @ 78.54 (stop, -1109); ASTRAL 92 @ 1728.81 (time_exit, +64) | -1,419 | -527 | 12:20: 390,267 / 257,659 / 2 → 12:21: 389,606 / 389,698 / 3 | 0 | 3 |
| 16 | 2022-09-08 12:00 | RAILTEL | 372,283.18 | 372,255.00 | 28.18 | 0.0076 % | RAILTEL 739 @ 107.7 (stop, -718); SCHAEFFLER 48 @ 3546.77 (stop, -1206); SHREECEM 5 @ 24611.3 (time_exit, -607) | -2,571 | -707 | 12:00: 372,284 / 292,690 / 2 → 12:01: 372,151 / 372,179 / 3 | 0 | 4 |
| 17 | 2022-09-26 11:50 | NESTLEIND | 339,590.10 | 339,588.93 | 1.17 | 0.0003 % | NESTLEIND 80 @ 941.97 (stop, -354); LALPATHLAB 117 @ 1280.64 (time_exit, -507); IPCALAB 129 @ 890.19 (time_exit, +397) | -1,603 | -531 | 11:50: 339,649 / 149,397 / 1 → 11:51: 339,371 / 339,372 / 3 | 0 | 3 |
| 18 | 2022-10-12 10:20 | MANAPPURAM | 309,886.47 | 309,831.44 | 55.02 | 0.0178 % | CUB 917 @ 137.62 (stop, -929); MANAPPURAM 1175 @ 102.8 (stop, -795); GRSE 140 @ 449.27 (time_exit, -118) | 0 | -92 | 10:20: 309,923 / 0 / 0 → 10:21: 309,933 / 309,988 / 3 | 0 | 3 |
| 19 | 2022-11-02 13:25 | MAZDOCK | 279,858.71 | 279,825.61 | 33.11 | 0.0118 % | CHOLAFIN 197 @ 749.87 (stop, -873); GRSE 17 @ 479.24 (target, +74); MAZDOCK 362 @ 343.62 (time_exit, +598) | 193 | -480 | 13:25: 279,858 / 155,468 / 2 → 13:26: 279,730 / 279,763 / 3 | 0 | 3 |
| 20 | 2022-11-09 12:25 | UNIONBANK | 271,692.51 | 271,636.12 | 56.39 | 0.0208 % | BANKINDIA 981 @ 75.64 (target, +1288); PIIND 27 @ 3676.99 (time_exit, -534); UNIONBANK 1643 @ 60.18 (stop, -790) | -1,245 | -752 | 12:25: 271,666 / 172,817 / 2 → 12:26: 271,594 / 271,650 / 3 | 0 | 3 |
| 21 | 2022-11-17 13:00 | SHRIRAMFIN | 260,476.15 | 260,471.94 | 4.21 | 0.0016 % | KIRLOSENG 246 @ 340.57 (stop, -797); ENGINERSIN 1222 @ 78.74 (time_exit, +6); SHRIRAMFIN 313 @ 256.98 (stop, -419) | 3,037 | -46 | 13:00: 260,501 / 180,042 / 2 → 13:01: 260,545 / 260,549 / 3 | 0 | 4 |
| 22 | 2022-11-23 10:45 | CHAMBLFERT | 257,085.02 | 257,055.82 | 29.20 | 0.0114 % | RHIM 71 @ 750.53 (target, +1219); CHAMBLFERT 380 @ 295.8 (stop, -703); KPITTECH 128 @ 709.35 (target, +1197) | -669 | 509 | 10:45: 257,087 / 144,682 / 2 → 10:46: 257,078 / 257,107 / 3 | 0 | 3 |
| 23 | 2023-01-19 11:40 | SAIL | 180,428.20 | 180,420.33 | 7.87 | 0.0044 % | PERSISTENT 43 @ 2075.44 (target, +817); USHAMART 212 @ 200.8 (time_exit, +319); SAIL 518 @ 93.3 (stop, -278) | 1,140 | 204 | 11:40: 180,447 / 132,101 / 2 → 11:41: 180,420 / 180,428 / 3 | 0 | 3 |
| 24 | 2023-01-23 11:15 | DELHIVERY | 179,235.41 | 179,229.74 | 5.67 | 0.0032 % | TITAGARH 241 @ 231.52 (time_exit, -165); DELHIVERY 171 @ 326.01 (stop, -479); TORNTPOWER 142 @ 476.74 (target, +533) | 137 | -88 | 11:15: 179,257 / 123,487 / 2 → 11:16: 179,158 / 179,163 / 3 | 0 | 19 |
| 25 | 2023-01-24 11:40 | POONAWALLA | 179,409.23 | 179,365.77 | 43.47 | 0.0242 % | NYKAA 424 @ 131.12 (target, +828); TMPV 137 @ 422.71 (stop, -261); POONAWALLA 215 @ 306.05 (time_exit, +250) | 139 | 21 | 11:40: 179,394 / 113,608 / 2 → 11:41: 179,303 / 179,347 / 3 | 0 | 3 |
| 26 | 2023-03-16 10:20 | DABUR | 132,496.21 | 132,477.38 | 18.84 | 0.0142 % | TITAN 32 @ 2471.23 (stop, -436); DABUR 100 @ 534.17 (target, +269) | 0 | -56 | 10:20: 132,534 / 0 / 0 → 10:21: 132,397 / 132,416 / 2 | 0 | 2 |
| 27 | 2023-05-04 11:55 | TTML | 103,040.73 | 103,013.75 | 26.97 | 0.0262 % | USHAMART 172 @ 232.22 (target, +450); TTML 418 @ 66.18 (target, +454); TIMKEN 11 @ 3167.58 (stop, -332) | 336 | 514 | 11:55: 103,039 / 75,376 / 2 → 11:56: 103,289 / 103,316 / 3 | 0 | 3 |

Notes on the columns:
- "Unrealised + open entry costs" = equity at the breach − start capital − realised net of trades closed before the breach minute. It therefore includes the entry charges of positions still open.
- Equity marks are the simulator's per-minute marks (`equity_marks`, stamped at the minute end).
- The "after" mark already reflects the new position marked at its 1-minute close.

</details>

### 5.3 Why trading halted in 562 of 726 sessions (measured)

562 = 537 sessions with a `daily_loss_limit` halt + 27 with a `risk_limit_breach` halt − 2 with both (2022-08-16, 2022-09-08).

| Daily-loss halts (537 sessions) | Value |
|---|---|
| Loss at the moment of the halt, % of day-start equity | min 1.000, median 1.042, mean 1.060, max 1.393 |
| Halt time (hour) | 10h: 80, 11h: 186, 12h: 141, 13h: 91, 14h: 37, 15h: 2 |
| Positions still open at the halt | 0: 26, 1: 124, 2: 213, 3: 174 |
| Trades entered before the halt | median 8, max 25 |
| Entries after the halt | **0** (the halt was always respected) |
| Signals blocked by the halt | 27,534 rejections, median 45 per halt day |
| Final day loss, % of day-start equity | median 1.154, mean 1.129, max 1.991 |
| Days that ended above 1 % loss | 400 (above 1.25 %: 192; above 1.5 %: 50; above 2 %: 0) |
| Days that recovered to under 1 % after the halt | 137 |
| Mean overshoot beyond 1 % on the 400 days | 0.27 percentage points (max 0.99) |

**Across all 726 sessions:**
- Median session result −1.054 %, mean −0.851 % of start capital.
- 62 sessions positive; 35 with no trade.
- Mean charges were 0.546 % of start capital per session. That is about half the daily loss budget before any price move.

| Group | Sessions | Gross (after slippage) | Charges |
|---|---|---|---|
| Halt days | 537 | −₹7,41,736 | ₹2,51,578 |
| Non-halt days | 189 | +₹1,38,890 | ₹1,43,583 |

**Reading (measured):** the halt is the expected consequence of the trade outcomes, not a malfunction. The halt fires from realised stops: on average about 90 % of the limit was already realised loss when it fired. In 400 of 537 cases the open positions then lost more before the end of the day.

### 5.4 Daily-loss behaviour verdict

- No defect found in the calculation.
- The limit works as specified (an entry block, not a stop-out). By design it does not cap the day's loss at 1 %:
  - observed worst day −1.991 %;
  - theoretical bound ≈ 1 % realised + 1 % open risk + gaps and costs.
- Whether the design should also flatten positions at the limit is a policy question for the user. It is not a defect and is not changed here.

---

## 6. Investigation 4: transaction costs

All charge rates come from `execution@2` schedule entry 0. It is **labelled UNVERIFIED and ASSUMED** for these dates, as given by the user on 2026-12-04, and has not been checked against a broker contract note. Slippage is **not** part of the ₹3,95,161: it is already inside the fill prices and therefore inside gross P&L. Below it is derived separately as 5 bps per side on every market fill (entries, stops, stop gaps, time exits, square-offs). Target fills are limit fills with no slippage.

### 6.1 Breakdown (charges recomputed from recorded fills; slippage derived)

| Component | ₹ | % of charges | Basis (execution@2) |
|---|---|---|---|
| Brokerage | 2,01,513.73 | 51.0 % | lower of ₹20 and 0.1 % of order value, per executed order |
| STT | 1,10,843.58 | 28.1 % | 0.025 % of sell value |
| GST | 41,335.70 | 10.5 % | 18 % of brokerage + exchange + SEBI + IPFT |
| Exchange transaction | 26,354.34 | 6.7 % | 0.00297 % of each side |
| Stamp duty | 13,319.32 | 3.4 % | 0.003 % of buy value |
| SEBI fee | 887.35 | 0.2 % | 0.0001 % |
| IPFT | 887.35 | 0.2 % | 0.0001 % |
| **Charges, recomputed** | **3,95,141.37** | | recorded 3,95,161.06 (difference ₹19.69, section 2.3) |
| Slippage, entries | 2,21,877.65 | | 5 bps on 7,572 entries |
| Slippage, stop exits | 1,20,734.95 | | |
| Slippage, time exits | 57,923.06 | | |
| Slippage, stop gaps | 1,608.21 | | |
| Slippage, square-offs | 1,529.54 | | |
| **Slippage total** | **4,03,673.42** | | inside gross P&L |
| **Charges + slippage** | **7,98,814.79** | | |

### 6.2 Ratios (derived)

| Measure | Value |
|---|---|
| Charges per trade (7,572 intents; all completed) | ₹52.19 |
| Charges per trade record (8,564, including partial exits) | ₹46.14 |
| Gross traded turnover (buys + sells) | ₹88,73,51,509 |
| Charges as % of turnover | 0.0445 % |
| Charges + slippage as % of turnover | 0.090 % |
| Charges as % of initial capital | 39.5 % |
| Charges + slippage as % of initial capital | 79.9 % |
| Median charges per trade, bps of position notional (round trip) | 26.9 bps (charges + slippage 32.4 bps) |

### 6.3 By year (charges recomputed; slippage derived)

| Year | Trades | Brokerage | STT | GST | Stamp | Exchange | SEBI + IPFT | Charges (recorded) | Slippage | Charges % of turnover | Charges per trade | Median charges, bps of notional |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2022 | 2,428 | 1,09,746 | 92,292 | 23,970 | 11,091 | 21,945 | 1,478 | 2,60,539 | 3,36,660 | 0.035 % | ₹107.3 | 7.6 |
| 2023 | 2,767 | 82,388 | 17,379 | 15,624 | 2,087 | 4,131 | 278 | 1,21,890 | 62,789 | 0.088 % | ₹44.1 | 27.0 |
| 2024 | 2,377 | 9,380 | 1,172 | 1,742 | 141 | 279 | 18 | 12,732 | 4,225 | 0.136 % | ₹5.4 | 27.1 |

**Cost rate rose as capital shrank (measured).** Brokerage is the lower of ₹20 and 0.1 % of the order value.
- **2022:** most orders were above ₹20,000, so brokerage was a flat ₹20 and small relative to notional.
- **2023 onward:** order values were mostly below ₹20,000, so brokerage became 0.1 % per side, 20 bps round trip.
- **In R terms** (section 4), charges per trade went from 0.12 R (2022) to 0.30 R (2023) and 0.34 R (2024).

The 2023–2024 results are therefore measured at a capital level, and a cost rate, that a ₹10 lakh account would not face. They should not be read as the strategy's behaviour at the configured capital.

### 6.4 By final exit type (charges recomputed; slippage derived)

| Exit | Trades | Charges (recorded) | per trade | Slippage | of which brokerage |
|---|---|---|---|---|---|
| stop | 3,964 | 2,09,487 | ₹52.8 | 2,42,287 | 1,04,842 |
| time_exit | 2,121 | 1,11,894 | ₹52.8 | 1,15,700 | 60,016 |
| target | 1,403 | 68,724 | ₹49.0 | 39,403 (entry only) | 34,258 |
| stop_gap | 45 | 2,738 | ₹60.8 | 3,228 | 1,352 |
| square_off | 39 | 2,318 | ₹59.4 | 3,054 | 1,045 |

### 6.5 Double charging and brokerage minimums

- **No charge is applied twice to the same fill.** Each executed fill is charged once (`order_charges` per fill), and entry charges are allocated pro rata across partial exits. The recomputation agrees within ₹19.69.
- **STT only on sells and stamp duty only on buys** (intraday cash), as the schedule specifies.
- **Brokerage per order:** 3,717 entry and 4,207 exit orders were at the ₹20 cap; 3,855 entry and 4,357 exit orders were charged 0.1 % (order value under ₹20,000). The lower-of rule is applied correctly per order.
- **Partial orders:** the simulator charges brokerage **per fill**. For the 519 multi-fill exits, charging each exit as one order at its average price would have cost ₹16,711.91 less (brokerage + GST), and the 84 continued entry fills add about ₹20. Whether a liquidity-limited exit spread over several minutes is one broker order or several is a **modelling choice**. If it is one order, the model over-charges by about ₹16.7k (4.2 % of charges). This is conservative, not a loss driver, and is listed in 7.A as a modelling question.

---

## 7. Investigation 6: root cause

### 7.1 Top five contributors by measured financial impact

The attribution is additive: net = raw price move − slippage − charges.

| Rank | Contributor | ₹ impact | R impact | Class | Evidence |
|---|---|---|---|---|---|
| 1 | **Slippage**: 5 bps per side on every market fill (assumed `conservative` scenario) | −4,03,673 | −934 R (0.123 R/trade) | C | Derived from recorded fill prices and the fill rule (6.1, 4.5) |
| 2 | **Brokerage**: lower of ₹20 and 0.1 % per order (schedule UNVERIFIED) | −2,01,514 | ≈ −985 R (≈ 51 % of charges R) | C | Recomputed per order (6.1); rose from 7.6 to 27 bps of notional when orders fell under ₹20,000 (6.3) |
| 3 | **No pre-cost edge in the signal plus exit design**: raw price move | −1,99,172 | −171 R (−0.023 R/trade, SE 0.014) | B | Reconstructed R for all trades (3.1). Almost all of the ₹ is 2022 (−₹1,99,347), with ≈ 0 in 2023–2024. |
| 4 | **STT**: 0.025 % of sell value | −1,10,844 | ≈ −540 R | C | Recomputed (6.1) |
| 5 | **GST, exchange, stamp, SEBI, IPFT** | −82,784 | ≈ −405 R | C | Recomputed (6.1) |

The R split of charges by component is approximated from the ₹ shares, because the record stores one total charge per trade.

**Mechanisms behind these figures** (measured; they explain the ranks, they are not separate rupee lines):
1. **Tight stops make friction large in R.** R is a median 0.8 % of price. Risk fixed at 0.25 % of equity therefore needs a position of about 27 % of equity, and every bps of friction on that notional costs about 0.3 % of R. Charges R fall from 0.36 to 0.17 between the tightest and widest stop quintile, while raw R stays flat (3.4).
2. **Capital-shrink feedback.** As equity fell, order values dropped below ₹20,000 and brokerage became 0.1 % per side. Charges per trade rose from 0.12 R (2022) to 0.34 R (2024).
3. **Stops are hit fast and early:** 51.8 % before +0.25 R, median 13 min. Targets are rare: 18.5 %. Time exits give back most of a +1 R median excursion (4.2–4.4).

### 7.2 Classification

**A. Confirmed implementation defects: none found.**
- Accounting, capital chaining, partial-exit allocation, charge computation, sizing gates, the post-fill check and the daily-loss halt all behave as specified and reconcile exactly.
- Modelling observations that are *not* defects, for the user to decide on:
  - **A1.** Brokerage is charged per fill. Liquidity-limited exits spread over several minutes pay brokerage each time: ≈ ₹16.7k (4.2 % of charges) more than one-order-per-exit. Conservative.
  - **A2.** At current settings, `max_gross_exposure_pct` (100 %) and `capital_1x_equity` are the same limit, so each breach is reported twice.
  - **A3.** Sizing uses a pre-trade reference price (last close + slippage), so a fill at a higher open can exceed exposure by a few rupees. This is the source of all 27 breaches. It is a known property of sizing before the fill price is known.
  - **A4.** The daily-loss limit blocks entries but does not close positions, so a day can lose up to about 2 % (observed max 1.991 %). This is by design.

**B. Confirmed strategy weaknesses** (in-sample 2022–2024; long-only in practice; this exact specification):
- **B1.** No measurable pre-cost edge: −0.023 R per trade, PF 0.96. This holds in every year, time window and indicator quintile.
- **B2.** 52.9 % of trades are stopped, half of them before +0.25 R and over half within 15 minutes.
- **B3.** Only 18.7 % reach 2 R while open.
- **B4.** Time exits capture about a third of their median excursion.
- **B5.** Afternoon entries are the weakest window in every year.

**C. Execution and cost effects:**
- **C1.** Slippage ₹4.04 lakh (assumed, unverified).
- **C2.** Charges ₹3.95 lakh (schedule unverified), with brokerage the largest part.
- **C3.** Friction of ≈ 0.38 R per trade driven by small R relative to notional.
- **C4.** Cost rate rising as capital shrank.
- **C5.** Partial and pending exits immaterial (≈ ₹4k extra on stops). Stop gaps immaterial (+0.02 R).

**D. Data limitations:** see section 9. The most consequential:
- **D1.** Shorts could not be tested.
- **D2.** Slippage and charges are not verified against real fills or contract notes.
- **D3.** Survivorship-biased universe.
- **D4.** Tradability and circuit limits ASSUMED for all 7,572 trades.

**E. Hypotheses requiring further testing** (none tested here):
- **E1.** The 1.2 × 5-minute-ATR stop sits inside normal intraday noise (4.2: fast stops; 21 % later trade through the target).
- **E2.** Intraday extension in ATR units marks exhausted moves (3.5).
- **E3.** The signal's forward drift after the decision is zero or slightly negative, independent of the exit design (no forward-return study done).
- **E4.** The loss depends on the cost model's brokerage tier and the slippage assumption more than on the signal (sensitivity runs not done).
- **E5.** Entries with NIFTY already down > 1 % are worse (n 341, needs out-of-sample confirmation).

---

## 8. Recommended next experiments (not implemented, not run)

These are **diagnostics**, not parameter changes. Per the instruction, no parameter change or optimisation is proposed. Each would need explicit approval. Any rule change found later must be pre-registered and judged once on the validation block, with the out-of-sample block untouched.

1. **Verify the cost inputs (user action, no code).** Compare `execution@2` with a real Upstox intraday contract note or the current rate card: brokerage (₹20 vs 0.1 %), STT, exchange, stamp, SEBI, IPFT, GST base. Brokerage alone is ≈ 985 R of the loss.
2. **Measure slippage instead of assuming it.** Use Mode A shadow observation from `docs/PAPER_TRADING_DESIGN.md` (after its own approvals): record bid/ask at the moment a signal would trade, for the same kind of stocks. That gives an evidence-based spread and slippage in place of the flat 5 bps.
3. **Sensitivity runs with existing settings.** Rerun the same in-sample block under the already-defined `base` and `severe` slippage scenarios and cost multipliers 1.25 / 1.5. This changes no strategy setting, but it is a new backtest and needs approval. It shows how much of the result is the friction assumption (E4).
4. **Random-entry control.** Same universe, times, sizing and exits, but entries drawn at random from eligible top-10 stocks. If the strategy's raw R is not better than random, the entry signal has no information (E3).
5. **Signal forward-return study.** For each accepted signal (all 77,827, not only the traded 7,572), measure the raw price change 5, 15, 30 and 60 minutes after the decision, with no stops or targets. This separates entry information from exit design without changing any rule.
6. **Constant-capital view.** Report every result in R and in bps of a fixed ₹10 lakh notional basis (the R columns here already do this for raw P&L). This removes the capital-shrink cost feedback when comparing years.
7. **Shorts.** Short-side results stay unknown until dated short-eligibility evidence exists for the history. Do not infer them from the long side.
8. **Decompose each of the 26 multi-position breaches** into the fill-price effect and the other positions' mark changes. This only confirms A3. It needs the 1-minute opens around each breach.

---

## 9. Missing evidence and limitations

| # | Limitation | Effect on this audit |
|---|---|---|
| L1 | The checkpoint stores no stop, target, ATR, indicators, ranking or per-charge breakdown per trade, and no full event log (only counts and rejections). | R and indicators were **recomputed** (3.0) and charges repriced (2.3). The reconstruction re-accepts all 7,572 signals and matches derived stops in 5,350 of 5,367 cases, but it is a reconstruction, not the original record. |
| L2 | Today's 1-minute bars in the reconstruction were cleaned (sane, complete, deduplicated) but not passed through the simulator's `validate_feed`. | Possible small differences in indicators. None observed in the validation. |
| L3 | Slippage is the UNVERIFIED `conservative` scenario (5 bps per side). The charge schedule is UNVERIFIED and ASSUMED for 2022–2024 dates. | Rank 1, 2, 4 and 5 contributors are only as good as these assumptions (D2). |
| L4 | Tradability ASSUMED (`longs_assumed_shorts_rejected`) and circuit limits under the UNVERIFIED CIRCUIT-LIMIT ASSUMPTION (`exploratory`) for all 7,572 trades. | Some trades may not have been executable in reality. |
| L5 | Shorts were never tradable (no dated borrow or ban evidence): 47,166 short signals rejected. | Results describe long-only momentum only. |
| L6 | Universe = current Nifty 500 applied to all history (survivorship bias). | Unknown direction of bias for a momentum strategy. |
| L7 | 1-minute bars: intrabar order is unknown. Stop-first is assumed when a bar hits both stop and target; excursions use bar highs and lows. | MFE/MAE are bar-level, not tick-level. |
| L8 | No volatility index, breadth, sector or multi-day trend data in the dataset. | Regime analysis is limited to NIFTY 50 intraday change. |
| L9 | Breach decomposition (fill price vs mark changes) was only shown for breach 1. | The other 26 are consistent with the same mechanism but not individually decomposed. |
| L10 | In-sample only (726 sessions). Capital compounding means 2023–2024 were traded at ₹2 lakh and ₹20k. | Year-on-year ₹ comparisons are distorted; use the R columns. |
| L11 | No statistical significance tests beyond standard errors. Many buckets were examined. | Treat any single bucket difference under about 3 SE as noise (multiple comparisons). |
| L12 | Missing artifacts: none of the requested artifacts were missing. The backtest stdout file (`baseline-is-20261212.resume1.out.json`) is empty because the run has not finished (the VWAP chain is still running). | No final run summary from the CLI exists yet for this run. |

---

## 10. Files inspected and calculations performed

### 10.1 Artifacts inspected (read-only)

| Artifact | Use |
|---|---|
| `runtime/backtest/historical/baseline-is-20261212.json` | **Copied** once to the session scratchpad (`ckpt_now.json`, taken while momentum was already complete at 726/726). Every analysis ran on the copy; its checksum verified. The live file was only read for the copy. |
| `runtime/backtest/logs/baseline-is-20261212.progress.log` | Progress lines and the backtest's liveness (tail only) |
| `runtime/backtest/readiness/upstox-v3-1m-v001.json` | Readiness report, read by `HistoricalSource` |
| `config/data_anomalies.json` | Anomaly register, read by `HistoricalSource` |
| `data/history/versions/upstox-v3-1m-v001/` (manifest, journal, 1-minute shards) | Read through `HistoricalSource` / `ShardStore` for the traded instruments and NIFTY 50 |
| `config/strategies/momentum_continuation.v2.json`, `common.v3.json`, `portfolio.v2.json`, `execution.v2.json`, `simulator.v2.json`, `baselines.lock.json` | Configuration snapshots used by the run |
| `nse_trader/strategy/momentum.py`, `strategy/common.py` (parts) | Entry rules, exit plan, indicators |
| `nse_trader/portfolio/risk.py`, `portfolio/book.py` | Sizing, limits, post-fill check, daily loss, accounting |
| `nse_trader/execution/costs.py`, `execution/fills.py` | Charges and fill rules |
| `nse_trader/simulator/engine.py` (core steps), `simulator/signals.py` | Event order, entries, exits, post-fill and daily-loss checks |
| `nse_trader/backtest/engine.py` (session and checkpoint parts), `backtest/data.py` (source and input builder), `marketdata/datasets.py` (write paths checked) | Session records, capital chaining, data access |

### 10.2 Calculations (scripts in the session scratchpad, `forensic/`; none in the repository)

| Script | What it does |
|---|---|
| `a1_accounting.py` | Checksum of the copy; capital chain; per-session and per-trade identities; partial-exit chains; fills count; halts and breaches count |
| `a2_trades.py` | Intent integrity (corrected key parsing); charges recomputed with `order_charges`; slippage derived; per-intent table |
| `a3_risk.py` | All 27 breaches with positions, marks and later entries/exits; all 537 daily-loss halts; rejection reasons |
| `a4_reconstruct.py` | Read-only signal-time indicators, R, price path after entry, NIFTY 50 regime, using the project's pure functions |
| `a5_stats.py`, `a6_recon.py` | Win rate, PF, expectancy (₹, bps of capital, R); buckets by year, window, indicator, extension, regime; excursions |
| `a7_costs.py` | Charges by component, year and exit type; brokerage basis; per-fill brokerage effect |

No test suite was run: no code changed. No backtest command was run.
