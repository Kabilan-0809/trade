# Independent audit of the momentum forward-return study

Status: **final draft for the user's review — not committed, not pushed.** Date: 2026-12-16. All verification steps are complete; no unexplained discrepancy remains.
This audit checks `docs/MOMENTUM_FORWARD_RETURN_STUDY.md` using separate code:

- The audit scripts (`x1`–`x3`) do not import the study scripts.
- `x1` does not import `nse_trader` at all.
- It reads the raw 1-minute shards with its own parser and its own 5-minute bucketing and ATR.

Nothing in the trading system was changed (code, configuration, strategy, risk, data, checkpoints, backtest results). No new strategy is proposed.

Scripts and outputs are in `C:\Users\kabil\AppData\Local\Temp\claude\130e3389c6709137\11c855f2-7955-40c4-bdef-0c94b879ef01\scratchpad\audit\`:

- `x1_rawcheck.py` (raw-data recomputation, 1,500 sampled signals): output `x1.json`.
- `x2_stats.py` (statistics): output `x2.json`.
- `x3_days.py` (day structure).
- `x4_atr_all.py` (ATR for all signals plus diagnostic variants): output `x4.json`.
- `x5_repro.py` (rerun comparison).
- `x6_mc.py` (bootstrap Monte Carlo error).

Reproducibility rerun: `scratchpad\fwd\repro\`. `study_rerun.json` is the statistics-stage rerun.

## 1. Signal reconciliation

| Check | Method | Result |
|---|---|---|
| Per-session counts | reconstructed `days_*.jsonl` vs `decisions.signals` of every momentum session in the final checkpoint | 726 / 726 equal |
| Signal identities | an independent identity list from the backtest's own records (`r1_expected_ids.py`): each trade intent (key and T in its id), each `signal_rejected` / `entry_rejected` event (stamped T), each later event (`entry_rejected_at_open`, expiry) mapped from minute s to floor-5(s) | 77,827 identities, unique per (session, T, key), with counts matching the backtest in all 726 sessions; the reconstruction matches them **set-for-set in 726 / 726 sessions: 0 missing, 0 extra** |
| Rejection reasons | per session, the five rejection categories vs `strategy_rejections` | 0 mismatches (726 × 5) |
| Total | | 77,827 = 77,827 (equals the CLI summary's `signals.by_side.long`, 78,666, minus `vwap_reversal`'s 839) |
| Duplicates | (session, T, key) | 0 duplicates |

**The 3-day validation was not meaningful for signal generation.** 2022-01-03 to 01-05 had 0 signals because the 20-session turnover history was not yet available. It only showed that the rejection logic and the 1,000 "indicators not valid" counts matched. A coincidental match is ruled out by the full identity match:

- the first day with signals, 2022-02-01: 140 / 140;
- then 77,827 identities over 691 signal days.

**Mismatches: none.** There is no date, symbol or rejection reason to report.

## 2. Forward-return integrity

### 2.1 Independent raw-data recomputation (x1)

- **Sample.** 1,500 signals drawn with seed `independent-audit-20261216` from all 77,827.
- **Method.** Read directly from `months/<YYYY-MM>/1m/<key>.json`, without `nse_trader`.

| Quantity recomputed | Matches |
|---|---|
| Signal-bar close = close of the 1-minute bar at T−1 (end of the 5-min bucket [T−5, T)) | 1,500 / 1,500 exact |
| Entry minute = first 1-minute bar with volume > 0 in [T, T+5) | 1,500 / 1,500 |
| Entry price = that bar's open | 1,500 / 1,500 exact |
| Forward returns at 5, 15, 30, 60 min (close of bar entry+h−1 / entry open) | 1,500 / 1,500 at every horizon (difference < 1e−12) |
| Wilder ATR(14) on 5-min bars of the previous 10 sessions + today up to T−5 (signal time) | 1,500 / 1,500, relative error 0 |

Section 2.4 extends the ATR check to all 77,827 signals and explains the "16 %" figure from the first draft. That figure was a deliberate lookahead control, not a discrepancy.

### 2.2 Whole-population checks (x2)

| Check | Result |
|---|---|
| Entry before T | 0 of 77,827 |
| Entry delay | 0 min: 77,788; 1: 30; 2: 6; 3: 3 |
| Decision times | 10:20–14:25 only |
| Latest horizon bar | 15:24 (60-min horizon from a 14:25 entry), inside the session; no bar from another session is used |
| Incomplete horizons | 13 / 8 / 6 / 5 at 5 / 15 / 30 / 60 min; returned as null and excluded, nothing fabricated |
| Repeated stock observations | 8,688 stock-days carry the 77,827 signals (mean 9.0); handled by day clustering and the first-per-stock-day and non-overlap sensitivities |

### 2.3 Lookahead review (code)

- **Signal construction.** It uses only 5-minute bars starting at or before T−5:
  - `bars5 = history + [b for s, b in five[k].items() if s <= want]`;
  - `indicators.compute` / `prepare` drop any bar ending after T as a second guard.
- **Ranking.** It uses each instrument's signal-bar close at T−5.
- **Eligibility.** Turnover, previous close and evidence come from `InputBuilder.build`, which reads only prior sessions.
- **One whole-day input, with no effect here.** `validate_feed(data, "15:29")` checks the whole session for feed faults before trading. This is how the backtest itself works, so the reconstruction must do it too. It found 0 faults in all 726 sessions, so no instrument was removed on the basis of later bars.
- **Pool membership.** A stock needs an executable bar in [T, T+5). This is at or after the decision and is applied equally to signals and controls (0 signals failed it).
- **NIFTY context.**
  - The change at T uses bars that start before T.
  - The NIFTY forward return is used only for the descriptive market adjustment.
- **The 5-, 15-, 30- and 60-minute forward returns appear in no selection step.**

### 2.4 ATR: there is no discrepancy; the "16 %" figure was a deliberate lookahead control

The first draft reported two ATR numbers on adjacent rows:

- **ATR at signal time.** Independent code; matched exactly.
- **ATR recomputed with bars up to T+55** (55 minutes *after* the decision). This was built on purpose as a negative control, to show the test could detect a lookahead ATR if the study had used one. It differs from the stored value by a median of 16 %.

That 16 % is the expected gap between a valid and a future-contaminated ATR. It is **not** a difference between the strategy's ATR and the independent ATR.

To settle it, the check was extended to **all 77,827 signals** (`x4_atr_all.py`, no `nse_trader` import, raw 1-minute shards). Each diagnostic variant changes exactly one implementation choice, so any real difference would have shown up as a mismatch:

| Variant (one change from the primary) | Tests | Exact (< 1e−9) | Median rel. diff | p95 | Max |
|---|---|---|---|---|---|
| **Primary**: Wilder ATR(14); 5-min buckets from 09:15 (OHLC = first open, max high, min low, last close), complete buckets only; previous 10 sessions + today up to the bucket starting T−5; TR uses the previous bar's close, including across sessions; seed = mean of the first 14 TRs | all | **77,827 / 77,827** | **0** | **0** | **0** |
| Bars up to T+55 (lookahead) | timestamp alignment | 0 | 15.9 % | 42.0 % | 438 % |
| Bars up to T−10 (one bar stale) | timestamp alignment | 0 | 2.6 % | 9.3 % | 83 % |
| Today's bars only (no 10-session warm-up), n 69,805 | initialisation / warm-up | 0 | 3.3 % | 21.7 % | 72 % |
| TR = high − low (gaps ignored) | True Range | 203 | 0.42 % | 4.5 % | 39 % |
| Simple mean of the last 14 TRs | Wilder smoothing | 0 | 11.5 % | 38.6 % | 156 % |
| Partial (incomplete) buckets kept | missing-bar treatment / candle construction | 75,229 | 0 | 2e−12 | 5e−5 |

**Conclusions on ATR:**

1. **Identical implementation.** The strategy's ATR (`indicators.wilder_atr` through `momentum.evaluate`) and the independent ATR are identical in inputs, missing-bar treatment, True Range, smoothing, warm-up and timestamp alignment.
2. **Partial buckets almost never matter.** Keeping partial buckets changes the value in only 2,598 cases, all below 0.006 %. Every signal requires a clean indicator window, so partial buckets can only appear in old history, where Wilder's decay makes their weight negligible.
3. **The study uses the strategy's own signal-time ATR.** `f1_signals.py` stores `d["indicators"]["atr"]["value"]` from `momentum.evaluate`, which was evaluated on bars starting at or before T−5. That is the strategy's primary reference, and nothing was substituted.
4. **Effect on conclusions.**
   - The primary and stored ATR are identical, so mean ATR-unit returns are identical too: +0.0007, +0.0056, +0.0148 and +0.0325 ATR.
   - With the lookahead ATR, they would be −0.028, −0.064, −0.091 and −0.108 ATR. This shows why signal-time ATR matters.
   - All percentage-return results, every control comparison and every bootstrap interval are in % and do not involve ATR. No headline conclusion depends on the ATR choice.

## 3. Random benchmark integrity

| Requirement | Finding |
|---|---|
| Same eligible universe per timestamp | "All eligible" pool = instruments with a complete signal bar, previous-close status ok/unchecked, ADTV ≥ ₹5 crore, close ≥ ₹50 and an executable entry; 306–444 stocks (median 389) at the 29,123 timestamps with signals. 27,086 / 27,086 spot checks agree with the project's `common.eligibility`. Never drawn from outside that timestamp's pool. |
| Same dates, windows, counts | Draws are made per (session, T) with k = number of momentum signals at that T. The pool file's signal count equals the reconstructed count at every timestamp (0 mismatches). k never exceeds the gainer pool (0 cases). Long only. |
| No momentum criteria | The "all eligible" pool uses only eligibility and executability. The second control, "eligible top-10 gainers", deliberately uses gainer membership (one momentum ingredient) to isolate what the remaining rules add. It is reported separately. |
| Identical observation dates and return definitions | Control returns use the same `fwd()` function: same entry rule, same horizons, same exclusion of incomplete horizons. The analytic control (pool mean) and the 200 repetitions agree: mean of rep means −0.00952 % vs analytic −0.00961 % at 60 min; Monte Carlo SE 0.00015. |
| Reproducibility | Seeds are strings: `random.Random("momentum-fwd-20261215|<day>")` (Python's string seeding is deterministic and independent of `PYTHONHASHSEED`). 200 / 200 repetitions are distinct on a sampled day. Rerun of 2023-03-01..03: see section 3.1. |
| Are 200 repetitions enough? | For the **mean**, yes. The control mean is known exactly from the pool (the repetitions only confirm it to ±0.0003 %, against effects of 0.0002–0.0165 %). For the tail statement "0 of 200 repetitions reached the momentum mean", the resolution is about 1/200: the one-sided 95 % bound is about 1.5 % (3/200). That is enough to state, but it measures **only stock-selection noise with the days held fixed**. At 60 min the SD of rep means (0.0021 %) is about one-sixth of the day-clustered SE (0.0137 %). More repetitions would not fix this, so none were added. Inference rests on the day bootstrap (section 4). |

### 3.1 Reproducibility rerun

**Setup.**

- **Run:** `f1_signals.py` was rerun for 2023-03-01..2023-03-03 into a separate folder (`fwd\repro\`).
- **Inputs:** the same script, dataset fingerprint (`e766e9b4…`, logged at start), configuration, specs, repetition count (200) and seeds.
- **Process:** a separate process whose run starts at 2023-03-01 instead of 2022-01-03. This also tests that inputs do not depend on where a run starts.

**Comparison method (`x5_repro.py`).** Output lines were compared byte for byte. They carry no execution timestamps; the only nondeterministic output, the progress lines with elapsed seconds, goes to the log and was excluded.

| Output | Full run | Rerun | Result |
|---|---|---|---|
| Signal records (identity, indicators, entry, forward returns, pool flag) | 358 lines | 358 lines | 358 / 358 byte-identical |
| Signal identities (day, T, key), in order | 98 / 89 / 171 | 98 / 89 / 171 | identical |
| Forward-return observations | | | identical |
| Pool records (sizes, control sums per horizon, NIFTY) | 150 lines | 150 lines | 150 / 150 byte-identical |
| Day records (counts, rejection categories, faults, eligibility checks, all 200 × 2 random-repetition sums) | 3 lines | 3 lines | 3 / 3 byte-identical |
| Momentum − all-eligible mean over the 3 days (5 / 15 / 30 / 60 min) | +0.01720 / +0.05777 / +0.13522 / +0.24213 % | same | identical to full precision |

**Statistics stage.** `f2_analyze.py` was rerun on the full outputs. Its result file `study.json` is byte-identical to the original (fixed seed `random.Random(20261215)`).

**Discrepancies found: none.**

## 4. Statistical analysis

### 4.1 Implementation review (`f2_analyze.py`)

- **Resampling unit.** Trading day, 691 days with signals. Each draw resamples days with replacement and recomputes Σ day sums / Σ day counts. Signals of the same day, and their same-timestamp controls, therefore move together. This preserves within-day cross-sectional dependence and dependence from overlapping and repeated observations of the same stock on the same day.
- **Dependence across days.** Not modelled by the i.i.d. day bootstrap. A 5-day moving-block variant gives the same intervals (60 min: −0.0105, +0.0425 vs −0.0105, +0.0435).
- **Intervals.** Percentile 95 % CI; the multiple-horizon correction is a Bonferroni-4 percentile CI (0.625 %, 99.375 %). P(>0) is the share of draws above 0, a descriptive posterior-like quantity, not a p-value.
- **Draws.** B = 2,000 for the headline (1,000 for subgroups). The Monte Carlo error on P(>0) is about ±0.01 and does not change any conclusion.
- **A defect found and corrected during the study, not in the results.** The first version of `f2` used NumPy, which `python -I` cannot import. It was ported to the standard library before any results were produced. The independent `x2` reproduces every number (section 5).

### 4.1a Statistical implementation summary

| Item | Implementation |
|---|---|
| Bootstrap sampling unit | **Trading day** with at least one signal (691 days). Each day contributes (Σ differences, n signals). A draw resamples 691 days with replacement, and the estimate is Σ sums / Σ counts (ratio of sums = pooled per-signal mean). |
| Block construction | Headline: i.i.d. days (block = 1). Check: moving blocks of 5 consecutive signal days, random starts, concatenated and truncated to 691. Blocks follow the order of signal days, not calendar days. |
| Overlapping signals | Signals of the same stock on the same day overlap in time (a 60-min window spans 12 decision times). All of them stay inside one day cluster, so their correlation is carried into the intervals. Sensitivities: non-overlapping per stock-day at each horizon (60 min: n 15,089) and first signal per stock-day (n 8,688). |
| Repeated stocks and dates | Dates: handled by day clustering. The same stock on different days is not clustered. Stock-level persistence across days is covered only by the concentration test (dropping the top 10 stocks), not by a two-way bootstrap. This is a remaining limitation. |
| Confidence intervals | Percentile intervals of the bootstrap distribution (2.5 %, 97.5 %); not bias-corrected or studentised. Audit cross-check: analytic day-clustered linearised SE, and the normal-theory interval agrees (60 min: −0.0103, +0.0433). |
| Multiple-horizon correction | Bonferroni over 4 horizons as a percentile interval (0.625 %, 99.375 %). Audit: Holm and Bonferroni on cluster-normal p-values. Not corrected: years, windows, controls, ranks and sensitivities. |
| Random control | Analytic: the pool mean per (day, T), the exact expected value of a uniform draw. Simulated: 200 repetitions, seed `"momentum-fwd-20261215|<day>"`, k = momentum count per timestamp, without replacement, long only. |
| Bootstrap seeds and draws | `f2`: `random.Random(20261215)`, B = 2,000 (headline) and 1,000 (subgroups). `x2`: seed `"audit-bootstrap-x2"`, B = 4,000. |

### 4.1b Monte Carlo uncertainty from B = 2,000

`x6_mc.py` repeated the 2,000-draw day bootstrap with **40 independent seeds**. The table gives the mean across seeds with the seed-to-seed SD in brackets.

| Quantity | 15 min (est +0.0024 %) | 60 min (est +0.0165 %) |
|---|---|---|
| 95 % CI lower | −0.0073 (SD 0.0003) | −0.0102 (SD 0.0006; range −0.0119 to −0.0087) |
| 95 % CI upper | +0.0119 (SD 0.0003) | +0.0436 (SD 0.0010) |
| Bonferroni-4 lower | −0.0099 (SD 0.0004) | −0.0174 (SD 0.0014) |
| P(>0) | 0.681 (SD 0.008) | 0.885 (SD 0.007; range 0.867–0.896) |
| Seeds with 95 % lower bound > 0 | 0 / 40 | 0 / 40 |

**How large is the Monte Carlo error?**

- Interval endpoints move in the 4th decimal place. P(>0) moves by about ±0.01–0.02. That matches √(p(1−p)/B) ≈ 0.007.
- Subgroup results with B = 1,000 have about 1.4 times that error.
- For the headline, the gap to zero is about 0.010 % at the lower bound. That is more than 15 seed-SDs, so Monte Carlo error cannot change any conclusion.
- Subgroup intervals close to zero may cross zero differently under another seed. Examples: 2022 at 5 minutes, 2024 at 15 minutes against gainers, the late window at 60 minutes. They are not used for any conclusion.

### 4.2 Independent inference (x2)

`x2` uses two separate inference methods:

- a separate day-cluster bootstrap, B = 4,000, with its own seed;
- an analytic cluster-robust (by day) linearised SE of the ratio estimator.

Multiple-horizon correction: Holm and Bonferroni over 4 horizons.

| h | momentum − all-eligible control | cluster SE | z | p (two-sided) | Holm-4 | bootstrap 95 % CI | Bonferroni-4 CI |
|---|---|---|---|---|---|---|---|
| 5 | +0.0002 % | 0.0019 | +0.13 | 0.90 | 1.00 | −0.0035, +0.0039 | −0.0042, +0.0051 |
| 15 | +0.0024 % | 0.0049 | +0.48 | 0.63 | 1.00 | −0.0076, +0.0119 | −0.0106, +0.0146 |
| 30 | +0.0078 % | 0.0083 | +0.93 | 0.35 | 1.00 | −0.0086, +0.0242 | −0.0129, +0.0288 |
| 60 | +0.0165 % | 0.0137 | +1.20 | 0.23 | 0.92 | −0.0103, +0.0422 | −0.0186, +0.0497 |

Against eligible top-10 gainers, p = 0.77, 0.94, 0.93 and 0.61 at 5, 15, 30 and 60 minutes. Momentum alone (raw mean vs 0): p = 0.81, 0.99, 0.70 and 0.62.

**Why naive standard errors mislead here.** The ratio of cluster SE to naive independent-signal SE is:

- 1.1 at 5 minutes;
- 1.8 at 15 minutes;
- 2.2 at 30 minutes;
- 2.8 at 60 minutes.

Two naive figures look strong:

- the naive SE at 60 minutes (0.005 %) would give z ≈ 3.3;
- the random-repetition spread gives "0 of 200".

Neither survives day-level dependence.

### 4.3 Effect sizes

| h | mean difference vs all eligible | per-signal standardized (mean / SD) | momentum mean before costs |
|---|---|---|---|
| 5 | 0.02 bp | 0.0005 | −0.05 bp |
| 15 | 0.24 bp | 0.003 | −0.01 bp |
| 30 | 0.78 bp | 0.007 | +0.32 bp |
| 60 | 1.65 bp | 0.012 | +0.69 bp |

The study assumes 5 bp of slippage per side (10 bp per round trip) before statutory charges. That is at least 6 times the largest point estimate.

### 4.4 Remaining statistical limitations

1. **The day bootstrap treats days as exchangeable.** Regime persistence over weeks to months is only checked with 5-day blocks, so year-scale regime shifts (2023 vs 2022 and 2024) are not captured by the CIs.
2. **Correction covers 4 horizons only.** Years, windows, controls, gainer ranks and sensitivity cuts add roughly 60–80 further tests, which are uncorrected.
   - **Over the 12 year-by-horizon tests**, Holm gives 0.036 (2023, 15 min), 0.044 (2023, 5 min) and ≥ 0.08 for the rest. Two cells are borderline.
   - **Over the full set of subgroup tests actually run**, none would survive.
   - **2023 alone is not evidence of an edge.** It is one year among three, and the other two lean negative.
3. **The weighting choice changes the sign.** Pooled (per-signal) weighting gives small positives. Day-equal weighting gives significant *negatives* at 5, 15 and 30 minutes (60 min: −0.020 %, CI −0.047, +0.004). By day signal count (x3): fewest-signal tercile −0.086 % at 60 min, most-signal tercile +0.086 %. The estimand matters, and neither weighting shows a robust positive.
4. **Percentile CIs of a ratio of sums.** Bias-corrected intervals were not computed. With 691 clusters and near-symmetric bootstrap distributions, this is not material here.
5. **Survivorship-biased universe; in-sample period; zero-latency, cost-free entry.** These come from the study design and are listed in the study's section 7.

## 5. Independent recalculation of headline results (x2 vs study)

| Quantity | Study (f2) | Audit (x2) | Agreement |
|---|---|---|---|
| n per horizon | 77,814 / 77,819 / 77,821 / 77,822 | same | exact |
| Mean % (5 / 15 / 30 / 60) | −0.0005 / −0.0001 / +0.0032 / +0.0069 | same | exact |
| Median % | −0.0135 / −0.0376 / −0.0571 / −0.0725 | same | exact |
| % positive | 43.94 / 43.86 / 43.95 / 44.43 | same | exact |
| Mean in ATR units | +0.0007 / +0.0056 / +0.0148 / +0.0325 | +0.073 / +0.565 / +1.478 / +3.248 (% of ATR) | exact (×100 unit) |
| Diff vs all eligible | +0.0002 / +0.0024 / +0.0078 / +0.0165 | same | exact |
| Diff vs gainers | +0.0004 / −0.0002 / −0.0004 / −0.0042 | same | exact |
| 60-min diff 95 % CI | −0.0105, +0.0435 | −0.0103, +0.0422 (bootstrap); ±1.96 × 0.0137 = −0.0103, +0.0433 (analytic) | within Monte Carlo error |
| 60-min P(>0) | 0.885 | 0.885 | equal |
| Year 60-min diff (2022 / 2023 / 2024) | +0.0164 / +0.0557 / −0.0193 | same; CIs −0.023..+0.056 / +0.014..+0.101 / −0.067..+0.031 | exact estimates, CIs within Monte Carlo error |
| Window 60-min diff (opening / mid / afternoon / late) | +0.0226 / −0.0098 / +0.0334 / +0.0731 | same | exact |
| Random reps mean (all, 60 min) | −0.0095 | −0.00952 (analytic −0.00961) | equal |

No discrepancy was found between the study's numbers and the independent recomputation.

## 6. Conclusions

No material discrepancy remains unexplained.

**A. Signal reconstruction integrity: verified.**

- All 77,827 signals match the backtest's own records by session, decision time and instrument, with 0 missing and 0 extra. Rejection categories match in all 726 sessions.
- A rerun of 2023-03-01..03 in a separate process is byte-identical.

**B. Forward-return calculation integrity: verified.**

- Independent raw-data recomputation of 1,500 sampled signals: signal close, entry minute, entry price and all four horizons match exactly.
- Signal-time ATR matches exactly for **all 77,827** signals. The "16 %" figure from the first draft is the deliberate lookahead control (section 2.4), not a discrepancy.
- No entry precedes T, no horizon is fabricated or crosses the session, and no lookahead was found.

**C. Random-control validity: verified, with one interpretation caveat.**

- The pools use the same eligibility, timestamps and counts as the signals. The "all eligible" pool uses no momentum criterion.
- Seeded draws are reproducible byte for byte, and their mean equals the analytic expectation.
- **Caveat:** the 200 repetitions measure stock-selection noise only. "0 of 200 repetitions reached the momentum mean" is not evidence of significance.

**D. Statistical reliability: adequate for the conclusions drawn, with stated limits.**

- Day-cluster bootstrap, a 5-day block variant and analytic cluster-robust SEs agree.
- Monte Carlo error from B = 2,000 is about 15 times smaller than the distance of the headline intervals from zero.
- **Limits:** no cross-day stock clustering; percentile intervals; correction over 4 horizons only; in-sample, survivorship-biased universe; zero-latency, cost-free entry.

**E. Does the signal demonstrate predictive information? No.**

- **Against random eligible stocks at the same timestamps**, the difference is +0.02 to +1.65 bp before costs. No 95 % interval excludes zero (60 min: p = 0.23, Holm-4 = 0.92).
- **Against random eligible top-10 gainers**, the difference is −0.42 to +0.04 bp. The momentum rules add nothing measurable beyond gainer membership.
- **The result is not consistent:**
  - 2023 is positive, 2022 and 2024 flat or negative;
  - no time window differs from zero;
  - the pooled estimate depends on about ten stocks and on the weighting (day-equal weighting is negative at 5, 15 and 30 minutes).
- **Costs:** the largest point estimate is under one-sixth of the assumed 10 bp round-trip slippage, before charges.
- **On further validation:** these results give no basis for spending the validation or out-of-sample blocks on this signal. Any future test would need a new hypothesis, pre-registered before those blocks are read. That decision is the user's; this audit recommends no new strategy.
