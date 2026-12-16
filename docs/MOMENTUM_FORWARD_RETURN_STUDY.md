# Momentum signal forward-return study (in-sample, read-only)

Status: **final draft for the user's review — not committed, not pushed.** Independently verified with no unexplained discrepancy. The verification covered identity reconciliation, raw-data recomputation, ATR for all signals, a byte-identical rerun and bootstrap Monte Carlo error.
Date: 2026-12-16. Analysis only. Nothing in the trading system was changed. That includes code, configuration, strategy, risk, data, checkpoints and backtest results.
Independent verification of this study: `docs/MOMENTUM_FORWARD_RETURN_AUDIT.md`.

## 1. Executive summary

**Measured results:**

- **Reconstruction.** All 77,827 accepted `momentum_continuation@2` signals of run `baseline-is-20261212` were reconstructed.
  - Coverage: in-sample block 2022-01-03 to 2024-12-13, 726 sessions.
  - Matching: every signal matches the backtest by session, decision time and instrument. There are 0 missing, 0 extra and 0 rejection-category mismatches.
- **Raw forward returns are close to zero at every horizon.** Before costs, from the first executable 1-minute open after the decision, the mean is:
  - −0.0005 % at 5 minutes;
  - −0.0001 % at 15 minutes;
  - +0.0032 % at 30 minutes;
  - +0.0069 % at 60 minutes.
  - Medians are negative at every horizon (−0.014 % to −0.073 %). Only 44 % of signals are positive at any horizon.
- **Against a matched random control, the point estimates are small and positive.** The control draws from the same eligible stocks at the same timestamp. Momentum minus control (day-cluster bootstrap 95 % CI):
  - 5 min: +0.0002 %;
  - 15 min: +0.0024 %;
  - 30 min: +0.0078 %;
  - 60 min: +0.0165 %, CI −0.011 % to +0.043 %.
  - **No horizon's interval excludes zero**, before or after a 4-horizon correction.
- **Against a control drawn only from that timestamp's eligible top-10 gainers, the difference is about zero or negative** (−0.0042 % at 60 min). The momentum rules add nothing measurable over simply being a top-10 gainer.
- **The result is not stable:**
  - The sign flips across years: 2023 positive; 2022 and 2024 negative or flat.
  - Weighting each day equally, momentum *under*-performs the control at 5, 15 and 30 minutes.
  - Removing the 10 most influential stocks turns the pooled difference negative.
- **The largest point estimate is very small next to costs.** It is 1.65 basis points before costs. The backtest's slippage assumption alone is 10 bp per round trip.

**Conclusion:** on in-sample data, before costs, the momentum entry signal does **not** show forward-return predictive power that survives dependence-aware testing. This is consistent with the forensic audit's pre-cost edge of −0.023 R per trade.

## 2. Reconstruction method and count reconciliation

### 2.1 Run and data verified (Phase 0)

| Item | Value |
|---|---|
| Run | `baseline-is-20261212`, status `completed` (2026-12-15 21:32), checkpoint checksum verified |
| Dataset | `upstox-v3-1m-v001`, gate fingerprint `e766e9b4…b361` (logged by both reconstruction processes at start) |
| Strategy / specs | `momentum_continuation@2` (b6a41ac7…), `common@3` (54419438…), config hash 72b55b55…, code bcbdb052… |
| Range | 2022-01-03 .. 2024-12-13 (in-sample only; validation and out-of-sample blocks not read) |
| VWAP-reversal process | finished before the reconstruction started; not touched |

### 2.2 Method

For every session, `f1_signals.py` rebuilt each decision exactly as the backtest does. It imports the project's own pure functions and modifies nothing:

1. **Inputs.** `HistoricalSource` and `InputBuilder.build(day)` supply the history, previous close and turnover. `validate_feed(…, "15:29")` supplies the clean instrument set.
2. **Bars.** 5-minute bars come from `derive` plus `_with_incomplete`.
3. **Decision times.** At every T from 10:20 to 14:25 (5-minute steps), the signal bar is the complete 5-minute bar starting at T−5.
4. **Ranking and rules.**
   - `rank_universe` ranks all instruments into the top-10 gainers and losers.
   - `momentum.evaluate` runs on each ranked instrument, using only 5-minute bars starting at or before T−5.
   - `rank_candidates` orders the accepted signals.

### 2.3 Reconciliation

| Check | Result |
|---|---|
| Sessions compared | 726 / 726 |
| Signal count per session | 726 / 726 identical |
| Signal identity (session, T, instrument) vs the backtest's own records (trades + rejection/expiry events) | **726 / 726 sessions identical; 77,827 = 77,827; missing 0; extra 0** |
| Rejection categories per session (rules failed, indicators not valid, ineligible, no session change, signal bar) | 0 mismatches |
| Traded intents (7,572) contained in reconstruction | 7,572 / 7,572 |
| Data-fault sessions | 0 |
| Pool eligibility shortcut vs `common.eligibility` (0.2 % random spot checks) | 27,086 / 27,086 agree |

The backtest's per-session records give one identity for each of the 77,827 signals:

- a trade intent, whose identifier contains the instrument and T; or
- a rejection or expiry event stamped with the instrument and a time.

Events at execution minutes in [T, T+5) were mapped back to T. The earlier 3-day test (2022-01-03 to 01-05) had 0 signals, so it validated only the rejection logic. The first real test of signal generation was 2022-02-01: 140 / 140 identical.

### 2.4 Population

| | n |
|---|---|
| Accepted signals | 77,827 (all long; shorts are rejected under `longs_assumed_shorts_rejected`) |
| Signal days | 691 of 726 (the first 20 sessions have no 20-session turnover history) |
| Without an executable entry in [T, T+5) | 0 |
| Entry delay after T | 0 min: 77,788; 1 min: 30; 2 min: 6; 3 min: 3 |
| Incomplete horizon (excluded, no bars fabricated) | 5 min: 13; 15 min: 8; 30 min: 6; 60 min: 5 |
| Distinct stock-days | 8,688 (mean 9.0 signals per stock-day; 1,174 stock-days with exactly one) |
| Traded by the backtest | 7,572 (9.7 %); the rest were blocked by position, capital, risk or halt limits |

## 3. Forward-return definitions and statistics

### 3.1 Definitions

- **Reference price p0.** The open of the first 1-minute bar with volume > 0 starting in [T, T+5). The signal is decided at T using the bar that closed at T. This is the backtest's fill rule without slippage.
- **Return at horizon h.** close(bar starting at entry + h − 1) / p0 − 1, which covers exactly h minutes. If that bar is missing, the observation is excluded for that horizon.
- **ATR units.** Return × p0 / ATR(14). The ATR is the strategy's own value from `momentum.evaluate`, computed on 5-minute bars starting at or before T−5.
  - Independent code reproduces it exactly for all 77,827 signals (audit section 2.4).
  - With a lookahead ATR (bars up to T+55), the ATR-unit means would turn negative. No percentage-return result uses ATR.
- **Market-adjusted.** Return minus the NIFTY 50 return over the same minutes.

### 3.2 All signals, before costs

| h | n | mean % | median % | SD % | % > 0 | q05 % | q25 % | q75 % | q95 % | mean ATR |
|---|---|---|---|---|---|---|---|---|---|---|
| 5 | 77,814 | −0.0005 | −0.0135 | 0.479 | 43.9 | −0.688 | −0.237 | 0.193 | 0.784 | +0.0007 |
| 15 | 77,819 | −0.0001 | −0.0376 | 0.791 | 43.9 | −1.115 | −0.392 | 0.306 | 1.330 | +0.0056 |
| 30 | 77,821 | +0.0032 | −0.0571 | 1.061 | 44.0 | −1.488 | −0.534 | 0.418 | 1.802 | +0.0148 |
| 60 | 77,822 | +0.0069 | −0.0725 | 1.404 | 44.4 | −1.967 | −0.717 | 0.566 | 2.389 | +0.0325 |

- **Market-adjusted means:** −0.0012 %, −0.0018 %, −0.0005 % and +0.0017 % at 5, 15, 30 and 60 minutes.
- **Drift between the signal close and the entry open:** mean −0.001 %, median 0.
- **Skew:** the distribution is right-skewed. The median is negative and fewer than half the returns are positive, while the mean sits near zero.

## 4. Random-entry control

### 4.1 Method

At each (session, T) with k momentum signals, two control pools are built, using the same data constraints as the signals:

- **"all eligible".** Every instrument with:
  - a complete signal bar;
  - previous-close status ok or unchecked;
  - 20-session average traded value ≥ ₹5 crore;
  - signal close ≥ ₹50;
  - an executable entry in [T, T+5).
  - Pool size per timestamp: 306–444, median 389.
  - No momentum criterion is used.
- **"eligible top-10 gainers".** The eligible instruments among that timestamp's top-10 gainers. This control isolates what the momentum rules add beyond gainer membership.

The control return is the equal-weight mean forward return of the pool at that timestamp. This is the exact expected value of a uniform random long entry, and it is used in the bootstrap.

Seeded random draws were also made, 200 repetitions:

- **Matching:** the same k as momentum at every timestamp, so the same dates, windows and per-timestamp counts.
- **Draws:** without replacement, long only.
- **Seeding:** `random.Random("momentum-fwd-20261215|<day>")`.
- **Cost:** about 15.6 million draws per pool type.

### 4.2 Comparison (pooled; differences are momentum minus control, % before costs)

| h | momentum | control: all eligible (expected) | random reps: mean (2.5–97.5 % of 200) | diff vs all eligible | control: eligible gainers | diff vs gainers |
|---|---|---|---|---|---|---|
| 5 | −0.0005 | −0.0007 | −0.0007 (−0.0023, +0.0008) | +0.0002 | −0.0008 | +0.0004 |
| 15 | −0.0001 | −0.0024 | −0.0024 (−0.0046, −0.0004) | +0.0024 | +0.0000 | −0.0002 |
| 30 | +0.0032 | −0.0045 | −0.0045 (−0.0072, −0.0017) | +0.0078 | +0.0036 | −0.0004 |
| 60 | +0.0069 | −0.0096 | −0.0095 (−0.0138, −0.0048) | +0.0165 | +0.0108 | −0.0042 |

- **What the repetitions show:** at 30 and 60 minutes, 0 of 200 repetitions reached the momentum mean.
- **Why that is not significance:** the repetitions hold the sampled days fixed and vary only *which* stocks are drawn. They do not measure uncertainty from which days happened to be in the sample, which dominates (section 5).
- **Gainer control:** against eligible top-10 gainers, 86 % of repetitions reached or beat the momentum mean at 60 minutes.

## 5. Dependence-aware analysis

### 5.1 Method

- **Bootstrap.** Trading days are the resampling unit (691 signal days), resampled with replacement, 2,000 draws. Each draw recomputes the ratio-of-sums mean, so every signal and its control on a day stay together.
- **Reported quantities.** A percentile 95 % CI; a 4-horizon Bonferroni CI (0.625–99.375 %); and P(estimate > 0) across draws.
- **Robustness of the resampling unit.** Moving blocks of 5 consecutive signal days give the same intervals.

| h | diff vs all eligible | 95 % CI | Bonferroni-4 CI | P(>0) | diff vs gainers | 95 % CI | P(>0) |
|---|---|---|---|---|---|---|---|
| 5 | +0.0002 | −0.0033, +0.0039 | −0.0043, +0.0051 | 0.56 | +0.0004 | −0.0021, +0.0028 | 0.62 |
| 15 | +0.0024 | −0.0078, +0.0118 | −0.0101, +0.0141 | 0.67 | −0.0002 | −0.0063, +0.0060 | 0.48 |
| 30 | +0.0078 | −0.0078, +0.0236 | −0.0122, +0.0277 | 0.83 | −0.0004 | −0.0101, +0.0095 | 0.47 |
| 60 | +0.0165 | −0.0105, +0.0435 | −0.0185, +0.0495 | 0.89 | −0.0042 | −0.0202, +0.0113 | 0.32 |

At 60 minutes, the day-clustered standard error is 2.8 times the naive independent-signal standard error.

### 5.2 Sensitivity to overlapping and repeated signals (diff vs all eligible)

| h | first signal per stock-day (n 8,688) | non-overlapping per stock-day | day-equal weighting |
|---|---|---|---|
| 5 | −0.0003 (−0.012, +0.011) | +0.0003 (n 77,808) | **−0.0066 (−0.0105, −0.0029)** |
| 15 | −0.0032 (−0.022, +0.016) | +0.0042 (n 34,265) | **−0.0135 (−0.0224, −0.0039)** |
| 30 | +0.0073 (−0.022, +0.035) | +0.0097 (n 22,055) | **−0.0179 (−0.0338, −0.0021)** |
| 60 | +0.0085 (−0.027, +0.045) | +0.0209 (−0.005, +0.047; n 15,089) | −0.0204 (−0.0474, +0.0042) |

- **The pooled positive comes from days with many signals.** Split days into terciles by their signal count:
  - days with the most signals: +0.086 % at 60 min (49 % of signals);
  - middle tercile: −0.028 %;
  - days with the fewest signals: −0.086 %.
- **This split cannot be used as a rule.** The day's signal count is known only at the end of the day.

## 6. Year and window breakdowns (diff vs all eligible, % before costs, day bootstrap 95 % CI)

| | n | days | 5 min | 15 min | 30 min | 60 min | 60 min vs gainers |
|---|---|---|---|---|---|---|---|
| 2022 | 19,173 | 216 | −0.0050 (−0.011, +0.001) | −0.0025 | +0.0020 | +0.0164 (−0.022, +0.058) | −0.0175 |
| 2023 | 27,986 | 242 | **+0.0092 (+0.003, +0.016)** | **+0.0243** | **+0.0368** | **+0.0557 (+0.013, +0.099)** | +0.0210 |
| 2024 | 30,663 | 233 | −0.0046 | −0.0147 | −0.0152 | −0.0193 (−0.065, +0.029) | −0.0188 |
| opening (10:20–10:25) | 5,481 | 682 | +0.0006 | −0.0001 | +0.0032 | +0.0226 (−0.037, +0.085) | +0.0212 |
| mid_morning | 35,120 | 691 | +0.0026 | +0.0049 | +0.0033 | −0.0098 (−0.044, +0.026) | −0.0101 |
| afternoon | 30,702 | 680 | −0.0026 | −0.0013 | +0.0123 | +0.0334 (−0.006, +0.078) | +0.0044 |
| late | 6,519 | 624 | +0.0007 | +0.0082 | +0.0142 | +0.0731 (−0.007, +0.157) | −0.0340 |

- **Years:** 2023 is the only subset whose intervals exclude zero. 2022 and 2024 lean negative.
- **Windows:** no window's interval excludes zero.
- **Raw momentum mean at 60 minutes:**
  - by year: −0.0049 % (2022), +0.0420 % (2023), −0.0178 % (2024);
  - by window: +0.0245 % (opening), −0.0247 % (mid_morning), +0.0252 % (afternoon), +0.0758 % (late).

### 6.1 Decay and concentration

- **Decay, on the common sample with all four horizons available (n 77,795):**
  - cumulative difference by horizon: +0.0003, +0.0023, +0.0077, +0.0164 %;
  - increments 5→15, 15→30 and 30→60: none excludes zero.
  - There is no early edge that decays. If anything, the point estimate builds slowly, but it is not distinguishable from zero.
- **Concentration at 60 minutes:**
  - Of 444 stocks, 202 contribute positively.
  - The 10 largest absolute contributors are mainly MAZDOCK, FACT, ATGL, JKTYRE, TATAELXSI, ADANIENT, GRAVITA, RVNL, TATAINVEST and BSE. Their sum (1,972 percentage points) exceeds the total (1,281).
  - Removing those 10 stocks: −0.0094 % (−0.035, +0.015).
  - Removing the top 5 % of days by absolute contribution: −0.0145 % (−0.035, +0.008).
- **Traded and not-traded signals, 60 minutes:**
  - the 7,572 traded signals: −0.0067 % (−0.048, +0.032);
  - the 70,251 not traded: +0.0190 % (−0.008, +0.048).
  - The trade subset does not differ from the rest.

## 7. Limitations

1. **In-sample only.** The data overlap the period in which the strategy was specified. Nothing here was tuned, and no threshold is suggested.
2. **Survivorship bias.** The universe is the *current* Nifty 500 applied to 2022–2024, so delisted and removed stocks are absent. This probably flatters long returns for both momentum and control.
3. **Zero-latency, cost-free reference.** Entry is at the open of the minute that starts at T: no queueing, no spread, no slippage, no charges. Real execution would subtract roughly 10 bp of assumed slippage plus statutory charges per round trip.
4. **Eligibility rests on assumptions.** Historical tradability is the labelled assumption for longs. Circuit limits are unverified (`exploratory`). Pool eligibility used a shortcut, confirmed on 27,086 spot checks.
5. **Repeated and overlapping signals.** A stock appears on average nine times per stock-day. The bootstrap handles same-day dependence. Dependence across days (persistent regimes) is only partly addressed by 5-day blocks.
6. **Control interpretation.** The control is an equal-weight expected value per timestamp, not a tradable portfolio. The 200 random repetitions only quantify stock-selection noise.
7. **Multiple comparisons.** Correction covers only 4 horizons. Subgroups (years, windows, ranks, two controls) add many more tests. Some significant subgroup (here 2023) is likely by chance among this many.
8. **Day-level signal-count split.** This is descriptive only: the grouping variable is known only at the end of the day.

## 8. Conclusion — answers to the eight questions

| # | Question | Measured answer |
|---|---|---|
| 1 | Beats random before costs? | Point estimates are positive against all eligible stocks (+0.0002 % to +0.0165 %), but no 95 % day-bootstrap interval excludes zero. Against eligible top-10 gainers, the difference is about zero. **Not demonstrated.** |
| 2 | Strongest horizon? | 60 minutes has the largest point estimate (+0.0165 %, P>0 0.89). It is not significant. |
| 3 | Positive drift or only stocks that already moved? | The mean drift after the signal is about 0 (market-adjusted about 0), and the median is negative. The selected stocks had already moved (top-10 gainers); on average the move does not continue. |
| 4 | Persists across years? | No. 2023 is positive, 2022 and 2024 negative or flat. |
| 5 | Persists across windows? | No window is distinguishable from zero. Signs vary by window and horizon. |
| 6 | Driven by a few stocks or dates? | Yes. Removing 10 stocks or the top 5 % of days makes the pooled difference negative. Weighting days equally makes it negative. |
| 7 | Decay between 5 and 60 minutes? | No early edge to decay. Point estimates rise slowly with horizon, and no increment is significant. |
| 8 | Justifies a separately pre-registered validation experiment? | **Not on this evidence.** No horizon shows an edge that survives day-level dependence. The momentum rules add nothing beyond gainer membership. The largest effect (1.65 bp) is a small fraction of assumed costs. |

**Hypotheses (not measured findings):** the pattern by year and by day signal count suggests:

- forward returns of top gainers depend on the market regime (broad trend days versus other days);
- the rule set does not select within the gainers.

Testing either would need a new pre-registered design on data not used here.

No claim of profitability, or of its absence in other periods, is made.

## Appendix — files

**Inspected (read-only).** `runtime/backtest/historical/baseline-is-20261212.json` (via the scratchpad copy `ckpt_final.json`), `runtime/backtest/logs/baseline-is-20261212.resume1.out.json`, the dataset `data/history/versions/upstox-v3-1m-v001/` (through `HistoricalSource` and direct 1-minute shard reads), `config/strategies/momentum_continuation.v2.json`, `common.v3.json`, `baselines.lock.json`, `config/data_anomalies.json`, and the readiness report. Source read: `nse_trader/strategy/{common,momentum}.py`, `simulator/{engine,signals}.py`, `backtest/{data,engine}.py`, `marketdata/datasets.py`, `indicators.py`.

**Scripts and outputs.** All in the session scratchpad `C:\Users\kabil\AppData\Local\Temp\claude\130e3389c6709137\11c855f2-7955-40c4-bdef-0c94b879ef01\scratchpad\fwd\`; a reboot or cleanup may remove them.

- `f1_signals.py`: reconstruction, forward returns, pools, random draws. Output in `full\`: `signals_*.jsonl`, `pools_*.jsonl`, `days_*.jsonl` (about 123 MB).
- `f2_analyze.py`: statistics and bootstrap. Output: `study.json`. It was rewritten to the standard library because NumPy is not visible under `python -I`.
- `r1_expected_ids.py` and `r2_reconcile.py`: identity reconciliation. Output: `expected_ids.json`.
- `repro\`: rerun of 2023-03-01..03, byte-identical to the full run. `study_rerun.json` is byte-identical to `study.json`.
