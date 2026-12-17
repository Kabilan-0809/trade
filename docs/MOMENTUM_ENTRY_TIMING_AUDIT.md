# Momentum entry-timing validity audit (in-sample, read-only)

Status: **draft for the user's review — not committed, not pushed.** Date: 2026-12-17.

**Scope and what was not changed**

- **Scope.** The 77,827 accepted `momentum_continuation@2` signals of `baseline-is-20261212`, in the in-sample block 2022-01-03 to 2024-12-13 only.
- **Untouched.**
  - `docs/MOMENTUM_FORWARD_RETURN_STUDY.md` and `docs/MOMENTUM_FORWARD_RETURN_AUDIT.md`;
  - every original output (the study's `fwd\full\` folder);
  - code, configuration, strategy, risk, data, checkpoints and backtest results.
- **Not done.**
  - No backtest was rerun.
  - No broker connection was made.
  - No validation or out-of-sample data was read.

**This is a mathematical sensitivity analysis on 1-minute OHLC bars, not an execution simulation.** It changes *which* 1-minute open is used as the reference price. It cannot represent:

- the bid/ask spread;
- queue position;
- partial fills;
- market impact;
- intra-minute latency.

## 1. Event ordering

### 1.1 Backtest (`simulator@2` / `execution@2`)

The order of events is taken from `nse_trader/simulator/engine.py` (module docstring and `_minute`) and `nse_trader/execution/fills.py`.

| # | Event | When, in the backtest | Source |
|---|---|---|---|
| 1 | Final 1-minute bar of the signal candle (minute T−1, covering [T−1, T)) becomes available | after the simulator has processed minute s = T−1 | `_minute(s)`, steps 1–4 for s |
| 2 | Its finality is confirmed | implicitly at the same instant: historical bars are complete by construction | `validate_feed` on the full recorded session |
| 3 | Indicators and ranking are computed | at "b = s + 1 = T", still inside the loop iteration for minute T−1 | `_view(b)` builds bars ending ≤ T; `_step5_6_signals(b)` |
| 4 | Signal becomes actionable | T, with zero processing time | the same call schedules the order (`entry_at: b`) |
| 5 | Order submitted | T, with zero latency | an order record with `decision_time = T` |
| 6 | Fill | **at the open of the first complete 1-minute bar starting in [T, T+5)**, plus 5 bp adverse slippage | `_step3_entries(s = T)` → `fills.entry_fill`: `if b.start < t: continue` … `return {"raw_price": b.open …}` |

The backtest uses the same rule as convention A. For 77,788 of 77,827 signals, entry is at the open of the minute starting exactly at T.

**That open is the first trade at or after T:00:00.** In the replay it is "available" only because the loop processes the decision and the next minute's open back to back, with no elapsed time between them.

### 1.2 Live / paper design (`docs/PAPER_TRADING_DESIGN.md`, approved 2026-12-15)

| # | Event | When, in the approved design | Design reference |
|---|---|---|---|
| 1 | Minute T−1 candle available | when the feed shows an `I1` candle with `ts > T−1`, i.e. **after minute T has started** | 5.2, finalisation rule 1 |
| 2 | Finality confirmed | as above; deadline T + 20 s, after which a missing candle is unavailable | 5.2, rule 2 |
| 3 | Indicators and ranking computed | when **every** universe instrument's minutes [T−5, T) are final or past the deadline (`t_ready(T)`); "the runner never evaluates T earlier" | 5.3 |
| 4 | Signal actionable | `t_signal`, after `t_ready(T)` plus computation time | section 8 timestamps |
| 5 | Order submitted | `t_order = t_signal + measured processing delay` | 5.6, D4 |
| 6 | Fill | first fresh quote at or after `t_order`, at the best ask plus slippage; **"An already-passed candle open is never used as a fill price."** | 5.6, D4 (approved, Option 1, `execution@3`) |

- **The O2 target puts finalisation after T.** O2 is candle finalisation at p95 ≤ 5 s after the minute ends. So the signal candle is final at about T + (0 to 20) s.
- **The T open has already happened by then.** The minute-T open is the first trade after T:00:00, so it occurs *before* the signal candle can be known to be final.
- **The project's own design already treats this as a known gap.** That is why D4 replaced next-open fills with post-signal quote fills for paper trading.

### 1.3 Answer to question 1

**No.** The open of the minute starting at T is not genuinely executable after the signal decision:

- it is the first trade of minute T;
- the decision cannot exist until the T−1 candle is final, which happens after minute T has started.

It is a zero-latency idealisation shared by the backtest (`execution@2`) and the forward-return study. The earliest 1-minute *open* that can plausibly be reached after a decision ready within 20 s is the open of minute T+1, which is convention B.

Even B is only a proxy. A live order fills against a quote at some moment inside minute T or T+1, not at a bar's open.

## 2. Conventions and method

| Convention | Entry | Meaning |
|---|---|---|
| **A** (original) | open of the first 1-minute bar with volume > 0 starting in **[T, T+5)** | backtest / study rule |
| **B** | first such bar starting in **[T+1, T+6)** | strictly after T |
| **C** | first such bar starting in **[T+2, T+7)** | one further minute of delay |

**How the conventions were applied:**

- **Same rule for everyone.** Each convention applies to the momentum signals and to both control pools alike: all eligible stocks, and eligible top-10 gainers.
- **Forward returns.** Close of the bar starting at entry + h − 1, divided by the entry open. A missing bar removes the observation for that horizon; no price is fabricated.
- **Pool membership.** Identical to the study, except that executability is judged under each convention's own entry window.
- **Inference.** Day-cluster bootstrap, B = 2,000, percentile 95 % CI and Bonferroni-4 CI. The analytic day-clustered SE gives the two-sided p and Holm-4.
- **Paired timing effect.** B − A and C − A were computed on the common sample of signals that are executable, with every horizon available, under all three conventions.

**Validation: convention A reproduces the original study exactly.**

- 77,827 / 77,827 signals have identical entry prices and forward returns.
- 36,300 / 36,300 timestamps have identical "all eligible" and "top-10 gainer" pool sums and pool sizes.

**Files.** Scripts and outputs are in `C:\Users\kabil\AppData\Local\Temp\claude\130e3389c6709137\11c855f2-7955-40c4-bdef-0c94b879ef01\scratchpad\timing\` (a reboot or cleanup may remove them):

- `g1_timing.py` (read-only replay through the gated dataset; fingerprint e766e9b4… logged at start): writes `out\tsig_*.jsonl` and `out\tpool_*.jsonl`.
- `g2_stats.py`: writes `timing.json`.

The run was interrupted by machine sleep and resumed without error; both processes exited 0.

## 3. Entry-delay distributions (minutes after T)

| | 0 | 1 | 2 | 3 | 4 | 5 | 6 | no entry |
|---|---|---|---|---|---|---|---|---|
| Signals, A | 77,788 | 30 | 6 | 3 | | | | 0 |
| Signals, B | | 77,796 | 26 | 5 | | | | 0 |
| Signals, C | | | 77,799 | 18 | 5 | | | 5 |
| Pool entries, A | 13,222,978 | 262,217 | 63,125 | 22,373 | 10,075 | | | 13,453 |
| Pool entries, B | | 13,213,775 | 268,743 | 64,129 | 23,394 | 10,706 | | 13,474 |
| Pool entries, C | | | 13,213,217 | 267,616 | 65,086 | 24,121 | 10,228 | 13,953 |

Delays are almost identical in shape across the three conventions: more than 99.9 % of signals and 98 % of pool entries take the first minute of their window. The observation sets are therefore nearly the same.

## 4. Results by convention (% before costs)

### 4.1 Momentum raw forward returns

| h | A: n / mean / median / % > 0 | B: n / mean / median / % > 0 | C: n / mean / median / % > 0 |
|---|---|---|---|
| 5 | 77,814 / −0.0005 / −0.0135 / 43.9 | 77,814 / +0.0003 / −0.0079 / 44.3 | 77,814 / +0.0005 / −0.0039 / 44.6 |
| 15 | 77,819 / −0.0001 / −0.0376 / 43.9 | 77,819 / +0.0027 / −0.0307 / 44.4 | 77,814 / +0.0039 / −0.0280 / 44.6 |
| 30 | 77,821 / +0.0032 / −0.0571 / 44.0 | 77,819 / +0.0064 / −0.0471 / 44.3 | 77,816 / +0.0059 / −0.0452 / 44.5 |
| 60 | 77,822 / +0.0069 / −0.0725 / 44.4 | 77,821 / +0.0101 / −0.0674 / 44.6 | 77,818 / +0.0103 / −0.0657 / 44.8 |

No raw mean differs from zero under any convention. The smallest Holm-adjusted p is 1.0 for every convention.

### 4.2 Momentum minus all-eligible control (day-cluster bootstrap)

| h | A: diff [95 % CI], p, Holm | B: diff [95 % CI], p, Holm | C: diff [95 % CI], p, Holm |
|---|---|---|---|
| 5 | +0.0002 [−0.0033, +0.0039], 0.90, 1.00 | +0.0008 [−0.0030, +0.0045], 0.69, 0.69 | +0.0009 [−0.0026, +0.0045], 0.62, 0.67 |
| 15 | +0.0024 [−0.0074, +0.0119], 0.63, 1.00 | +0.0046 [−0.0048, +0.0141], 0.35, 0.69 | +0.0058 [−0.0039, +0.0156], 0.22, 0.67 |
| 30 | +0.0078 [−0.0083, +0.0247], 0.35, 1.00 | +0.0101 [−0.0059, +0.0267], 0.22, 0.65 | +0.0099 [−0.0059, +0.0262], 0.22, 0.67 |
| 60 | +0.0165 [−0.0113, +0.0429], 0.23, 0.92 | +0.0191 [−0.0078, +0.0469], 0.16, 0.65 | +0.0193 [−0.0076, +0.0456], 0.16, 0.63 |

All the Bonferroni-4 intervals include zero.

### 4.3 Momentum minus eligible top-10-gainer control

| h | A | B | C |
|---|---|---|---|
| 5 | +0.0004 [−0.0021, +0.0029], p 0.77 | +0.0002 [−0.0023, +0.0028], p 0.87 | +0.0001 [−0.0025, +0.0025], p 0.94 |
| 15 | −0.0002 [−0.0061, +0.0060], p 0.94 | +0.0007 [−0.0056, +0.0065], p 0.82 | +0.0013 [−0.0045, +0.0075], p 0.66 |
| 30 | −0.0004 [−0.0106, +0.0093], p 0.93 | +0.0005 [−0.0094, +0.0102], p 0.92 | +0.0002 [−0.0101, +0.0097], p 0.97 |
| 60 | −0.0042 [−0.0206, +0.0125], p 0.61 | −0.0031 [−0.0187, +0.0128], p 0.71 | −0.0036 [−0.0198, +0.0126], p 0.66 |

### 4.4 Paired timing effect (common sample, about 77,811–77,814 signals)

| h | momentum B − A | momentum C − A | diff vs all-eligible, B − A | diff vs all-eligible, C − A | diff vs gainers, B − A | diff vs gainers, C − A |
|---|---|---|---|---|---|---|
| 5 | +0.0008 [−0.0004, +0.0020] | +0.0010 [−0.0006, +0.0025] | +0.0005 [−0.0007, +0.0017] | +0.0007 [−0.0009, +0.0023] | −0.0002 [−0.0012, +0.0009] | −0.0003 [−0.0016, +0.0010] |
| 15 | **+0.0027 [+0.0010, +0.0045]** | **+0.0040 [+0.0019, +0.0062]** | **+0.0022 [+0.0005, +0.0038]** | **+0.0035 [+0.0014, +0.0055]** | +0.0009 [−0.0003, +0.0021] | +0.0016 [−0.0001, +0.0032] |
| 30 | **+0.0032 [+0.0014, +0.0050]** | **+0.0028 [+0.0004, +0.0053]** | **+0.0024 [+0.0006, +0.0041]** | +0.0022 [−0.0002, +0.0046] | +0.0009 [−0.0004, +0.0023] | +0.0006 [−0.0012, +0.0027] |
| 60 | **+0.0032 [+0.0012, +0.0051]** | **+0.0035 [+0.0007, +0.0061]** | **+0.0026 [+0.0006, +0.0045]** | **+0.0028 [+0.0003, +0.0053]** | +0.0011 [−0.0003, +0.0025] | +0.0006 [−0.0013, +0.0025] |

**Measured finding: moving entry later raises momentum's forward returns slightly.**

- **Size.** About +0.3 bp at 15–60 minutes, with day-clustered CIs that exclude zero.
- **Against controls.** It raises the momentum-minus-control difference by about +0.2–0.35 bp against the all-eligible control, and leaves the difference against gainers unchanged.
- **What that means.** The minute immediately after T is, on average, slightly *adverse* for momentum signals relative to later entry. So the boundary entry (A) is a slightly conservative proxy for this signal, not a flattering one.
- **Scale.** These shifts are an order of magnitude smaller than the 10 bp round-trip slippage assumption.

### 4.5 Year and window breakdowns (diff vs all-eligible)

| | A, 15 min | A, 60 min | B, 15 min | B, 60 min | C, 15 min | C, 60 min |
|---|---|---|---|---|---|---|
| 2022 | −0.0025 | +0.0164 | +0.0004 | +0.0199 | +0.0018 | +0.0209 |
| 2023 | **+0.0243** | **+0.0557** | **+0.0239** | **+0.0563** | **+0.0267** | **+0.0546** |
| 2024 | −0.0147 | −0.0193 | −0.0105 | −0.0154 | −0.0107 | −0.0141 |
| opening | −0.0001 | +0.0226 | +0.0011 | +0.0221 | +0.0002 | +0.0207 |
| mid_morning | +0.0049 | −0.0098 | +0.0055 | −0.0087 | +0.0066 | −0.0088 |
| afternoon | −0.0013 | +0.0334 | +0.0027 | +0.0378 (p 0.07) | +0.0049 | +0.0401 (bootstrap CI +0.0019, +0.0819; analytic p 0.055) |
| late | +0.0082 | +0.0731 (p 0.08) | +0.0112 | +0.0778 (p 0.06) | +0.0105 | +0.0714 (p 0.08) |

Bold marks a 95 % interval that excludes zero, uncorrected.

- **Years.** The pattern is unchanged by timing: 2023 is positive, 2022 is flat or positive but not significant, 2024 is negative.
- **The afternoon window under C.** It is the only window cell whose bootstrap interval only just excludes zero, and its analytic p is 0.055. It is one of roughly 24 uncorrected window-by-horizon-by-convention cells, so it is not evidence.

## 5. Answers

1. **Is the original T-minute open genuinely executable after the signal decision?**
   - **No.** Under the backtest's own event order and the approved live design, the signal candle is final only after minute T has begun (up to T + 20 s), so the minute-T open has already traded.
   - Convention A is a zero-latency idealisation. The project already recognised this in design decision D4 ("an already-passed candle open is never used").
2. **Does the apparent advantage survive when entry must occur strictly after T?**
   - The *point estimates* are slightly larger under B: +0.0191 % at 60 minutes against all eligible stocks, versus +0.0165 % under A.
   - Still, no horizon is distinguishable from zero: 60-minute p = 0.16, Holm-4 = 0.65, and every Bonferroni-4 interval includes zero.
   - There was no significant advantage to lose. The non-significant positive tilt does not shrink.
3. **Does the conclusion change with one more minute of delay?**
   - **No.** Under C, the 60-minute difference is +0.0193 % (p 0.16, Holm 0.63). No horizon or raw mean differs from zero.
4. **Does momentum outperform the top-10-gainer control under realistic timing?**
   - **No.** The differences are −0.36 bp to +0.13 bp, with p from 0.66 to 0.94 under both B and C.
   - Under every timing convention, the momentum rules add nothing measurable beyond top-10-gainer membership.
5. **How much of the original result depends on the exact-boundary assumption?**
   - **None of the conclusion, and in direction the reverse.** Moving entry to T+1 *raises* the momentum-minus-control difference by +0.26 bp at 60 minutes (CI +0.06, +0.45) and by +0.22 bp at 15 minutes.
   - The original measured result is therefore not an artefact of the boundary entry. If anything, the boundary entry understates the point estimate slightly.
   - The original conclusion holds under all three conventions: no demonstrated predictive information before costs.

## 6. Limitations

1. **A sensitivity, not an execution simulation.** One-minute OHLC data cannot show:
   - where inside minute T or T+1 a real order would fill;
   - the bid/ask spread (a buy fills at the ask, above the traded open);
   - queue position, partial fills or market impact.
   - The approved paper-trading design (`execution@3`, quote-based fills after measured delay) is the instrument for that; it cannot be backtested on this dataset, which has no bid/ask.
2. **A bar's open is an approximation of the first trade in the minute.** The provider's candle-start alignment has not been verified against exchange time for this dataset (O11 is a planned live check).
3. **Same-day horizons are shifted, not trimmed.** Under B and C the horizon windows end one or two minutes later.
   - For a typical 14:25 decision, the last 60-minute bar starts at 15:25 (B) or 15:26 (C).
   - A window that would need a bar after 15:29 has no bar. It is excluded, never filled from the next session.
4. **Costs excluded.** Everything is before costs and slippage, as in the original study.
5. **Statistical limitations are inherited from the study.**
   - In-sample only;
   - survivorship-biased universe;
   - day clustering without stock-level clustering across days;
   - percentile intervals;
   - correction over 4 horizons only (years and windows are uncorrected);
   - Monte Carlo error about ±0.01 on P(>0) and the fourth decimal on interval ends at B = 2,000.
6. **The paired timing effect is in-sample and descriptive.** It is not a proposal to change the entry rule; no parameter change is suggested.

## 7. Final conclusion

**Event ordering.** The original entry price (the open of the minute starting at T) is **not executable** after the signal decision under the backtest's own event order or the approved live design. It is a zero-latency idealisation.

**Effect on the study's conclusions: none.**

- Requiring a strictly later entry (B), or one more minute (C), leaves every conclusion of `MOMENTUM_FORWARD_RETURN_STUDY.md` unchanged:
  - no horizon shows predictive information before costs, against either control;
  - the year and window instability is the same.
- The measured direction of the timing effect is *against* the idealisation flattering momentum: the T+1 and T+2 entries give slightly higher point estimates.

**As a measurement convention, the original assumption is therefore defensible** for the narrow purpose of the study's negative finding: correcting it does not rescue the signal.

**It is not defensible as a model of achievable execution.** Paper trading should use the approved D4 quote-based rule, as already decided.
