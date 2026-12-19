# LSRR v1 — proposed design and file changes (for review; nothing implemented)

Status: **approved 2026-12-18 with decisions 1–8 as proposed and corrections A–D (section 7); implemented 2026-12-18 (synthetic tests only; not backtested, paper-traded or scanned live).** Where the implementation differs from the sections below, section 8 records how and why.
Proposal drafted 2026-12-17.

The user approved Option A (additive extension) in principle. This document lists the exact changes for review before any code is written.

## 0. Findings that shape the design

| Finding | Where | Consequence |
|---|---|---|
| Stops and targets are fixed at entry by `plan_exits`, and only a partial *entry* fill (`book.add_fill`) changes them | `simulator/engine.py:287, 519–545`; `portfolio/book.py:222` | A stop-update hook is needed (section 2) |
| The simulator reads `pos["stop"]` and `pos["target"]` every minute: opening gaps in step 2, intrabar hits in step 4 | `engine.py:457–461, 568` | A stop written after step 4 of minute s is first used by step 2 of minute s+1, which gives next-bar activation for free |
| The entry fill uses the first bar starting **at or after** T | `execution/fills.py:47` (`entry_fill`) | A new entry rule is needed, selected only by `execution@3` |
| The entry window is [T, T+5) and the entry order expires at T+5 | `fills.ENTRY_WINDOW`, `engine.py:475` | `execution@3` window: [T+1, T+6) |
| Strategy registration is closed in 4 places | `simulator/signals.py:20`, `strategy/spec.py:27, 32–35, 213ff`, `backtest/engine.py:64–67, 92`, `engine.py:667` | Additive registration (section 3) |
| One execution spec per run, taken from `refs["execution"]` | `simulator/engine.py:172`, `backtest/engine.py:134–158` | LSRR runs on its own, with `execution@3`; mixed runs are refused |
| `portfolio.open_risk` uses `abs(entry − stop)` | `portfolio/book.py:97` | Once a trailing stop passes break-even, the locked-in profit is counted as "risk". This is conservative: it *overstates* risk and reduces capacity for new LSRR entries. It is not changed (shared risk is locked); it is documented. |
| Strategy ids must match `[a-z_]+` | `spec.py` `FILE_RE` | The name `lsrr_v1` cannot be an id. Proposed: **id `lsrr`, version 1** (`config/strategies/lsrr.v1.json`, ref `lsrr@1`, i.e. "LSRR v1") |
| Tick size: `execution@2` holds one value, 0.05, labelled unverified; strategies receive no per-instrument tick | `execution.v2.json` | LSRR rounds with `execution@3`'s `tick_size.value`, keeping the same "unverified" label. Per-instrument historical tick bands are out of scope (limitation). |
| The UI and CLI list strategies explicitly | `ui/web/src/components/Backtest.tsx:226, 300, 383`; `__main__.py:1117`; `backtest/experiments.py:42` | UI chips get `lsrr` added. The CLI default and the experiment runner stay momentum + reversal. |

## 1. Event order with the extension (per 1-minute bar s)

Unchanged steps are as in `simulator/engine.py`'s docstring. **New** marks additive behaviour, and it only applies to strategies that opt in.

1. `validate_bar` — unchanged.
2. `opening_gaps_and_pending_exits`: pending exits; opening gaps beyond `pos["stop"]` (stop_gap) or the target. Unchanged code. Because the stop may have been updated at the end of s−1, **a trailing stop is first tested here, at the open of s.** A gap through it fills at the open (worse), exactly like today's stop_gap.
3. `scheduled_entries_at_open`. **New:** when the run's execution spec is `execution@3`, the entry rule is "first complete 1-minute bar with volume > 0 starting in **[T+1, T+6)**", with the order window ending at T+6. Under `execution@2` the code path is byte-for-byte unchanged.
4. `intrabar_stop_target` — unchanged. It uses the stop that was active at the **start** of bar s.
5. **New `trailing_stop_update`**, after step 4 and before the decision block. For each open position whose strategy module defines `update_stop`, with no exit pending or started:
   - **Proposal from the strategy.** Call `mod.update_stop(position=…, bars_1m=<completed 1-minute bars of that instrument from the entry bar through s>, spec=…)`. It returns a proposed stop or `None`.
   - **Checks in the simulator, not the strategy.** The simulator accepts a proposal only if all of these hold:
     - it is strictly more protective (long: higher; short: lower);
     - it is finite and above 0;
     - it is on the protective side of the target (long: `stop < target`; short: `stop > target`).
   - **What happens on acceptance.** It sets `pos["stop"]` and logs `stop_updated` with the old value, new value, `basis_bar = s` and `active_from = s + 1`. Anything else is ignored, and a rejected proposal is logged as `stop_update_rejected`.
   - **No early activation.** The new stop is not used until step 2 of s+1. The bar whose high or low moved the stop can never trigger that stop.
6.–9. Decision steps 5–7 and the step 8 update are unchanged. Momentum and reversal define no `update_stop`, so step 5 does nothing for them, and their event streams are unchanged.

**Partial entry fills (`add_fill`).** Today a continuation fill re-plans the stop and target from the new average price. For strategies with `update_stop` only:
- the target is re-planned from the new average entry (+2.0 %);
- the stop is set to the **more protective** of the re-planned initial stop and the current stop, so it never moves backwards.

Momentum and reversal keep today's behaviour.

**Exits, fills, slippage, stop-extra bps, liquidity scenarios, partial exits, circuits and the 15:10 square-off** all stay in the existing simulator code. LSRR adds no execution logic.

## 2. The stop-update interface (strategy side)

The new optional module function is:

`update_stop(*, side, entry_price, current_stop, target, bars_1m, spec, tick) -> float | None`

- It is pure and deterministic, and holds no state. It recomputes everything from `bars_1m`, the completed bars from the entry bar through s.
- Modules without this function are untouched by step 5.

### LSRR's `update_stop`

- **Inputs.**
  - Entry price: the book's `entry_price`. This is the actual fill price including adverse slippage, the same basis `plan_exits` uses today.
  - Maximum favourable excursion:
    - long: MFE = (max high over `bars_1m`) / entry − 1;
    - short: MFE = 1 − (min low) / entry.
- **Steps.** steps = floor(MFE / 0.1 %), computed in integer basis points (`floor(MFE * 10000 + 1e-9) // 10`) so float noise never adds or drops a step.
- **Stop.**
  - Stop % = −0.5 % + 0.1 % × steps, capped so the stop never reaches the target.
  - Long stop = entry × (1 + stop %), rounded **down** to tick.
  - Short stop = entry × (1 − stop %), rounded **up** to tick.
  - Rounding is never tighter than the rule.
- **Returns** the price if it is more protective than `current_stop`, else `None`.

Worked check (long, entry 1000, tick 0.05):

| Max high | MFE | Steps | Stop % | Stop |
|---|---|---|---|---|
| 1000.00 | 0 | 0 | −0.5 | 995.00 |
| 1001.00 | 0.1 % | 1 | −0.4 | 996.00 |
| 1004.99 | 0.499 % | 4 | −0.1 | 999.00 |
| 1005.00 | 0.5 % | 5 | 0.0 | 1000.00 |
| 1010.00 | 1.0 % | 10 | +0.5 | 1005.00 |
| 1015.00 | 1.5 % | 15 | +1.0 | 1010.00 |

At 1020 the target (+2.0 %, 1020.00) trades, and the existing target logic exits.

### `plan_exits(signal, entry_price)`

- Long: stop = entry × 0.995 (rounded down to tick); target = entry × 1.02 (rounded **up** to tick, so it is never easier to hit than the rule).
- Short: mirrored.
- It is called at the signal reference price (pre-trade check) and at the fill, as for the other strategies.

### `bar_exit(*, entry_time, t, spec, common)`

- Returns the existing `C.common_exit` square-off at 15:10 only. No time exit is added.
- It uses the existing non-momentum call signature at `engine.py:671`, so no engine branch is needed.

## 3. LSRR signal rules (`nse_trader/strategy/lsrr.py`, pure)

The contract is the same as `momentum.evaluate(...)`: the same keyword arguments and the same output record (`signal`, `side`, `rules`, `rejections`, `eligibility`, `labels`, `signal_bar_close`, `ranking_values`, `exit_plan`, `decision_time`). `membership` is accepted but not used, because LSRR has no top-10 requirement.

### Levels (known at T, never revised)

- **PDH and PDL.** The high and low of the **previous regular session's** complete 5-minute bars in `bars_5m` history.
  - The history only contains strategy sessions; special or Muhurat sessions are not strategy sessions.
  - Missing previous session: those levels are unavailable and the decision is rejected for them.
- **ORH and ORL.** The high and low of today's 09:15, 09:20 and 09:25 bars. They are available only when all three are complete and T ≥ 09:30. Otherwise the opening-range levels are absent; an incomplete opening range is never replaced by partial data.
- **Zone half-width.**
  - w = max(k × ATR14₅ₘ(T), m × tick), with **k = 0.10 ATR and m = 2 ticks** (initial values, documented in the spec).
  - ATR is taken at T from completed bars and is frozen for that decision; levels themselves do not move.
- **Zones.**
  - Support zone for a level L ∈ {PDL, ORL}: [L − w, L + w].
  - Resistance zone for L ∈ {PDH, ORH}: [L − w, L + w].

### Long rules (signal bar = the completed 5-minute bar [T−5, T))

1. **Approach.** The previous completed 5-minute bar closed above L − w. Price came into the zone from above or inside it; the level was not already lost.
2. **Sweep.** The signal bar's low < L − w.
3. **Reclaim.** The signal bar's close > L.
4. **Rejection geometry.** (close − low) / (high − low) ≥ 0.70. A bar with high = low is rejected.
5. **Relative volume.** The existing `relative_volume` indicator (same time of day over `rvol_lookback_sessions` = 10) must be ≥ 1.5.
6. **Eligibility and data.**
   - `C.eligibility("long", …)`;
   - indicators valid (ATR and RVOL warm-up per `indicators.py`);
   - signal bar complete;
   - the decision is inside a common window and at or after `earliest_decision_time`;
   - plus all existing simulator gates (stale data, faults, cutoff, working order, risk).

### Short rules (exact mirror)

PDH and ORH; approach from below; high > L + w; close < L; (high − close) / (high − low) ≥ 0.70; RVOL ≥ 1.5; `C.eligibility("short", …)`. In historical mode, the existing `longs_assumed_shorts_rejected` policy rejects every short without dated evidence. Nothing is bypassed.

### Other rules

- **Duplicate prevention (stateless).** Each (session, level, side) can signal once. The function recomputes the rule set on today's earlier completed bars. If the same level and side already met all of rules 1–4, a later sweep is rejected as `level already traded this session`. Earlier bars are available in `bars_5m`, so this needs no state.
- **Several levels at once.** If more than one level qualifies on the same bar and side, the signal uses the level **nearest the close**; the others are recorded in the decision. That gives one signal per instrument per decision time.
- **Session VWAP.** Recorded in the decision record as context only. No rule uses it.
- **Decision times.** Every 5-minute decision time from `earliest_decision_time` = **09:20** to the common entry cutoff.
  - From 09:20 only PDH and PDL can signal; opening-range levels need T ≥ 09:30.
  - The spec makes this configurable for review.
- **Ranking keys (new registry entry).** `relative_volume` (descending), then `reclaim_depth_atr` (descending): (close − L) / ATR for long, (L − close) / ATR for short.

**Indicators used:** ATR(14) on 5 minutes, relative volume, session VWAP. All are existing implementations in `indicators.py` with their warm-up gates. Nothing new is added.

## 4. Exact file changes

### New files

| File | Content |
|---|---|
| `nse_trader/strategy/lsrr.py` | `STRATEGY_ID = "lsrr"`, `evaluate`, `plan_exits`, `update_stop`, `bar_exit`, plus pure level helpers |
| `config/strategies/lsrr.v1.json` | Strategy spec: sides, windows, indicators (`atr_period` 14, `rvol_lookback_sessions` 10), entry (`zone_atr_mult` 0.10, `zone_min_ticks` 2, `min_close_location` 0.70, `min_relative_volume` 1.5, `earliest_decision_time` 09:20, levels list), exits (`initial_stop_pct` 0.5, `target_pct` 2.0, `trail_step_pct` 0.1, `time_exit`: null), ranking, and `"requires_execution": "execution@3"` |
| `config/strategies/execution.v3.json` | A copy of `execution@2` with **one** change: `"entry_fill": "next_1m_open_after_decision"` and an explicit `"entry_window_minutes": [1, 6]`. Costs, slippage, tick and gap rules are identical |
| `tests/test_lsrr_strategy.py` | Strategy unit tests (section 5) |
| `tests/test_lsrr_simulator.py` | Synthetic simulator scenarios: stop updates, next-bar activation, gaps, stop/target conflict, `execution@3` entry |
| `tests/test_legacy_regression.py` | Golden regression for momentum and reversal (section 5) |
| `tests/fixtures/legacy_golden/*.json` | Golden outputs **captured before any code change** from the existing synthetic scenarios |

### Modified files (additive only)

| File | Change | Effect on momentum and reversal |
|---|---|---|
| `nse_trader/simulator/signals.py` | `STRATEGY_MODULES` gains `LSRR.STRATEGY_ID: LSRR` (one import, one dict entry) | none |
| `nse_trader/simulator/engine.py` | (a) new step 5 `trailing_stop_update`, called only for modules with `update_stop`; (b) `_step3_entries` picks the entry rule from `self.ex["entry_fill"]`, with `execution@2` on the existing call path; (c) entry `window_end` from the spec (`execution@2` stays T+5); (d) the never-backwards clamp on `add_fill` stop, only for hook strategies; (e) docstring event order updated | none: no hook and `execution@2` means the same code path |
| `nse_trader/execution/fills.py` | New function `entry_fill_after(bars_1m, t, side, bps, cutoff, window=(1, 6))`. `entry_fill` is unchanged | none |
| `nse_trader/strategy/spec.py` | `STRATEGY_IDS` += `"lsrr"`; `RANKING_KEYS["lsrr"]`; a `validate_strategy` branch for lsrr; `validate_execution` accepts `entry_fill` `"next_1m_open_after_decision"` only for version ≥ 3, while `execution@1` and `@2` are still validated exactly as now | none |
| `config/strategies/baselines.lock.json` | Adds `lsrr@1` and `execution@3` hashes; `current` gains `"lsrr": 1`. **`current.execution` stays 2** | none: momentum and reversal resolve the same refs, so their config hashes are unchanged |
| `nse_trader/backtest/engine.py` | (a) `CODE_MODULES` += `strategy/lsrr.py`; (b) `resolve()`: if every strategy in a run declares the same `requires_execution`, use that ref; a run mixing it with strategies that don't is refused | none for momentum- or reversal-only runs. The code fingerprint changes, as it would for any code edit. |
| `ui/web/src/components/Backtest.tsx` | Adds `'lsrr'` to the two strategy chip lists and the prefix map | display only |
| `docs/ARCHITECTURE.md` | New section: the stop-update hook, next-bar activation, `execution@3`, per-strategy execution, the registration rule | — |
| `SYSTEM_CAPABILITIES.md` | Capability rows plus change-log entry; LSRR marked *implemented, synthetic tests only, no backtest run* | — |

### Not touched

- `portfolio/risk.py`, `portfolio/book.py`, `execution/costs.py`, `indicators.py`, `backtest/data.py`, the readiness gate, `marketdata/`, `brokers/`;
- `strategy/common.py`, `momentum.py`, `reversal.py`;
- `execution.v2.json` and every other locked baseline;
- every runtime result.

## 5. Tests

### Legacy regression (written first)

Before any edit, record the full simulator and backtest output of the existing synthetic worlds and scripted scenarios for momentum and reversal:
- events;
- fills;
- book;
- metrics;
- config hash with the code fingerprint excluded.

After the change, the test asserts byte-equality. It also asserts that `momentum_continuation@2`, `vwap_reversal@2` and `execution@2` resolve to the same refs and sha256, and that the config hash of `baseline-is-20261212`'s configuration is unchanged.

No historical backtest is run. The completed historical results are not touched or re-run; with identical code paths, their reproducibility is preserved.

### LSRR strategy tests

- previous-day high and low;
- opening-range availability before and after 09:30 and with a missing opening bar;
- no lookahead: future bars appended → same levels and same decision;
- bullish and bearish sweep-and-reclaim;
- close-location geometry, including a zero range;
- relative volume at 1.49 and 1.50;
- missing or incomplete bar rejection;
- ATR and RVOL warm-up rejection;
- duplicate prevention;
- long/short mirror symmetry on mirrored price series;
- historical short rejection under `longs_assumed_shorts_rejected`;
- tick rounding of the stop and target.

### Trailing-stop tests

- exact progression (the table above, plus the short mirror);
- never backwards;
- cap below the target;
- fixed 2 % target;
- integer-basis-point step boundaries (0.0999 % → 0 steps, 0.1 % → 1).

### Simulator scenarios (synthetic)

- a stop update is logged at s and first used at s+1;
- the same bar's extreme cannot trigger the newly moved stop;
- a gap through a trailing stop fills at the open (stop_gap);
- the stop and target touched in one bar → `stop_first` (existing policy);
- an entry under `execution@3` fills at the T+1 open, never the T open;
- the entry expires when there is no bar in [T+1, T+6);
- a partial entry fill never moves the stop backwards;
- a mixed-execution run is refused.

### Required runs before reporting

- the new tests;
- the full `python -m unittest discover -s tests -t .`;
- UI tests (`ui/web`, since `Backtest.tsx` changes);
- an architecture-integrity check: the git diff touches only the files listed above, and locked baseline hashes are unchanged;
- git diff inspection.

No commit or push without approval.

## 6. Decisions needed from the user

1. **Id `lsrr` version 1** instead of `lsrr_v1` (the naming rule forbids digits in ids).
2. **Zone width.** k = 0.10 × ATR and a minimum of 2 ticks; the approach rule as defined in section 3.
3. **Earliest decision 09:20** (PDH and PDL only until 09:30), or 09:30 so every level is available.
4. **Rounding.** Stop rounded away from the price, target rounded up for a long (never easier than the rule); tick = `execution@3`'s 0.05, unverified.
5. **Trailing reference = actual fill price including slippage**, which matches `plan_exits` today. Alternative: the raw open before slippage.
6. **Partial entry fill.** Target re-planned from the average entry; stop = the more protective of the re-planned and current stop.
7. **Conservative `open_risk` overstatement** once the trailing stop passes break-even: accept and document (the risk code is locked), or treat it as a separate future change.
8. **LSRR runs only with `execution@3`**, and mixed runs with momentum or reversal are refused.

## 7. Corrections required by the user before implementation (2026-12-18)

### A. Tick size: validated reference data where available; otherwise a labelled, configurable assumption

**Finding.** No validated, point-in-time tick-size data exists in this repository:
- `data/reference/` (the dated reference store, `reference/store.py`, which has a `tick_size` field) has never been populated.
- The Upstox instrument master (`data/instruments/NSE.json.gz`) is a *current* file, not historical, and its `tick_size_raw` unit is documented as unverified.

**Design.**
- `StrategySignals` gains an optional, additive `tick_by_key` mapping, `{key: {"value", "source"}}`, defaulting to none. It is passed only to strategy modules that declare a `tick` parameter (LSRR), so momentum and reversal calls are unchanged.
- **Per-decision resolution** (`lsrr.resolve_tick`):
  - A validated reference value for the instrument is used, labelled with its source.
  - Otherwise the spec's `tick_size.assumed_value` is used. Initially that is 0.05, the same value as `execution@2`/`@3`. The decision then carries the label `TICK SIZE ASSUMED 0.05 (no validated point-in-time reference)` and `tick_source: "assumed"`.
  - The spec's `tick_size.on_missing` can be `"assume_labelled"` (initial) or `"reject"`. With `"reject"`, decisions without validated tick data are refused, so the limitation is configurable.
- **Downstream.** The resolved tick and its source are stored in the decision record. `plan_exits` and `update_stop` use that record, so every rounding in one trade uses one documented tick.
- **Not done here.** The point-in-time reference store is not wired into historical runs: no reference dataset exists and acquiring one is outside this task. This is recorded in `SYSTEM_CAPABILITIES.md` as a limitation.

### B. `execution@3` is a historical convention, not verified live execution

`execution@3`'s description, its validator and `SYSTEM_CAPABILITIES.md` state:

- The convention is the open of the first 1-minute bar with volume > 0 starting in [T+1, T+6). It is a **historical replay convention**: entry is strictly after the decision time, and no already-passed open is used.
- Whether a bar has positive volume is only known after the bar has traded. Selecting "the first bar with volume > 0" therefore uses information that is not available at the instant the bar opens. The convention is accepted for historical simulation only and **does not demonstrate live executability**.
- Live and paper execution remain governed by the approved D4 rule (quote-based fill after the measured processing delay), which is not implemented here.
- Run metadata records `execution@3` with the label `HISTORICAL ENTRY CONVENTION: delayed next-minute open; NOT verified live execution`.

### C. Duplicate prevention requires an earlier *complete* qualifying signal

An earlier bar suppresses a later signal for the same (session, level, side) only if, at that earlier decision time, **every** LSRR rule passed:
- approach, sweep, reclaim and close-location geometry;
- relative volume ≥ 1.5 with valid indicators;
- eligibility;
- inside the decision window.

It is recomputed by calling the same pure rule function on the bars available at that earlier time. An earlier bar that only met the geometry (for example, with RVOL below 1.5, or an ineligible stock) does **not** suppress a later signal.

Simulator-side events (risk rejection, no fill) are not visible to the strategy, so they do not affect suppression. A complete qualifying signal suppresses repeats whether or not it was traded. This is documented.

### D. Legacy regression compares complete outputs

`tests/legacy_golden.py` runs the existing synthetic modules:
- `test_strategy_phase3`, `test_simulator`, `test_simulator_corrections`, `test_backtest`, `test_backtest_checkpoint`.

While they run, it records the complete return value of:
- every `Simulator.run` (events, orders, fills, book, positions, risk decisions);
- every `Backtest.run` (sessions, trades, metrics);
- every momentum and reversal `evaluate`, `plan_exits` and `bar_exit` call.

**Normalisation.** Only two kinds of value are normalised: the code fingerprint (a source-file hash that changes with any edit) and temporary-directory paths.

**The golden digest.**
- It was captured on the unmodified code (183 tests, 53,004 records, about 190 MB of canonical JSON). Two independent runs were confirmed identical before any edit.
- It holds the SHA-256 of every complete canonical output, by record id and order. It is written once and never overwritten.
- `test_legacy_regression.py` re-runs the capture and requires identical record ids, counts and hashes.

Configuration-hash equality is checked as well, but is not relied on.

The historical results under `runtime/` are immutable records: they are not read, rerun or rewritten.

## 8. Implementation differences from sections 1–6 (2026-12-18)

The behaviour is as approved. These are interface and naming details only.

1. **Hook signature.** `update_stop(*, side, entry_price, current_stop, target, bars_1m, decision, spec)`. The tick comes from the decision record (correction A), not from an argument.
2. **Step name.** The hook runs as sub-step **4b**, `strategy_stop_update`. It is not a renumbered step 5: `simulator@2` validates the event-order list, and that locked spec is not changed.
3. **Entry window.** It lives in code (`fills.ENTRY_AFTER_WINDOW` = [T+1, T+6)), not as a spec field. `execution.v3.json` is `execution@2` with only `version`, `entry_fill` and `description` changed. The description carries the correction-B disclaimer, which the validator requires.
4. **`current` refs.** `current_refs()` leaves `lsrr` out by default (`ISOLATED_STRATEGIES`). `run_refs()` resolves an LSRR-only run to `execution@3`. This guarantees identical refs, and hence config hashes, for momentum and reversal runs.
5. **Tick rounding.** Rounding uses the decision's resolved tick (correction A), not `execution@3`'s `tick_size.value`, which is never read by LSRR.
6. **Prefilter.** Close location is a rule, not part of the prefilter, so a bar that fails only the close-location rule is reported with that rule failed.
7. **Approach at 09:20.** For the 09:15 signal bar, the approach bar is the previous session's last bar.
8. **Trailing-stop cap.** With these parameters the target always trades through before the cap one tick short of it can bind. The cap remains as a guard.
9. **Legacy regression.** The digest was built from two byte-identical capture runs on the untouched commit 0376b81. A third capture ran while source files were being edited and reported 1 error and 5 failures. It was refused by the capture's own fail-safe and wrote nothing. The most likely cause: the checkpoint-resume tests fingerprint the source files and refuse to resume when they change mid-run. This was not investigated further, because the comparison on the final code passes with no errors and identical outputs.
10. **UI.** No UI change. The Backtesting Lab builds commands from `mom_`/`rev_` experiment ids, and LSRR has no results or experiments yet.

## 9. Pre-backtest audit fixes C1 and C2 (2026-12-18)

- **C1.** Zero-volume bars no longer contribute their high or low to the trailing-stop excursion, anywhere in the post-entry history. A zero-volume bar at s causes no stop update. Steps 2 and 4 already treated these bars as non-executable.
- **C2.** PDH/PDL use only the immediately preceding session named by the session context (`prev["day"]`, from the session calendar in the input builder). If the stock's latest earlier session in the bars is a different day, the levels are unavailable; no older session is ever used instead. The 75-complete-bar requirement is unchanged.

No parameter or rule changed. Audit items M1 (tick provenance), M2 (duplicate-level fallback) and M3 (meaning of relative volume) remain open decisions.

## 10. Audit items M1, M2 and M3 as LSRR v2 (2026-12-19)

The user approved all three decisions. They are a new locked baseline, `lsrr@2`, because locked baselines are immutable. `lsrr@1` is unchanged and still loadable; `current` now names `lsrr@2`.

- **M1, tick-size provenance (both versions).** A reference is used only if all of these hold:
  - `verified` is true;
  - the source is a recognised point-in-time source (`NSE_SECURITY_MASTER_POINT_IN_TIME` or `NSE_TICK_SIZE_CIRCULAR`; the current Upstox instrument master is not one);
  - units are exactly `INR` (rupees or paise are never inferred or converted);
  - `effective_from` is on or before the session (and `effective_to`, if given, is not before it);
  - the value is 0.01 to 1.00 in whole paise.

  Otherwise the labelled 0.05 assumption applies, and the rejection reason is recorded. No such reference data exists yet.
- **M2, per-level duplicates.** Every swept level (PDH, PDL, ORH, ORL) is evaluated against every rule, including RVOL and eligibility. Levels already consumed this session are excluded, and the nearest remaining qualifying level is selected (ties broken by level name). A level is consumed only by an emitted signal that selected it. Each candidate's status and reason are recorded.
- **M3, signal-candle RVOL.** `signal_candle_rvol` is the signal candle's volume divided by the mean volume of the same 5-minute slot over the previous 10 valid sessions.
  - Only sessions before today count, taken newest first.
  - A session without exactly one complete, sane bar at that slot is skipped and recorded.
  - With fewer than 10 valid observations, or a zero mean, the value is unavailable and no signal is given.
  - The threshold stays 1.5.
  - `cumulative_session_rvol` is reported only as a diagnostic.

Unchanged: levels, zone, sweep, reclaim, close location, approach, exits, `execution@3`, C1 and C2.
