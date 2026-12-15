# Momentum continuation: forensic audit of the in-sample historical baseline

**Status: READ-ONLY investigation, drafted 2026-12-15. Awaiting user review.**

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

<!--EXEC-->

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

<!--RECON-VALIDATION-->

### 3.1 Headline statistics (per intent, net of all charges and slippage)

<!--HEADLINE-->

### 3.2 By year (measured)

<!--BYYEAR-->

### 3.3 By time window (measured)

<!--BYWINDOW-->

### 3.4 By indicator value at the signal

<!--INDICATORS-->

### 3.5 Late entries after the top-10 gainer ranking

<!--LATE-->

### 3.6 Market regime

<!--REGIME-->

### 3.7 By stock

<!--STOCK-->

---

## 4. Investigation 3: exit quality

<!--EXITS-->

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

<!--COSTS-->

---

## 7. Investigation 6: root cause

<!--ROOT-->

---

## 8. Recommended next experiments (not implemented, not run)

<!--NEXT-->

---

## 9. Missing evidence and limitations

<!--LIMITS-->

---

## 10. Files inspected and calculations performed

<!--FILES-->
