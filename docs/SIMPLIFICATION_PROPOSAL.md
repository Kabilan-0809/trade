# Paper-trading simplification proposal (2026-12-22)

**Status (2026-12-22, user decisions):** Part A done. B1, B2 and B3 approved and implemented (`paper_safety@3`).
B4 approved in reduced form: reconciliation kept; the after-close report now shares the D17 / CARRY_OVER journal
reconciliation and the stop-model comparison is a separate function. B5 deferred (config files stay separate).
B6 option (a) approved and implemented as `paper_safety@4` (deadline 09:25 IST; the carried protective stop stays
active from 09:15 and takes priority).

Scope: `nse_trader/live/` (about 4,400 lines, 1,428 of them in `session.py`), `config/paper/` and their
tests. Historical backtesting, strategy and execution specifications are out of scope and unchanged.

## Why entries are impossible today

With the real config, no paper entry can ever happen, and three things cause it:

1. **Q17.** The 8 fault thresholds are null. These are the heartbeats and freshness limits of the
   engine / watchdog / supervisor chain. Result: `FAULT_THRESHOLDS_UNRESOLVED` blocks entries, CARRY_OVER can
   never clear, and D17 recovery can never restore protection. No watchdog or supervisor exists to use these
   thresholds.
2. **Q15.** 5 valuation values are null. Result: `VALUATION_POLICY_INCOMPLETE` blocks entries, and Fallbacks A
   and B never apply.
3. **Carry exit vs S11.** A carried position's exit attempts start at 09:15 but cannot fill before about 09:20,
   because the participation rule needs five final bars of the new day. Three attempts expire, so S11 is raised
   and blocks the rest of that day.

Items B1 and B2 below remove causes 1 and 2. Cause 3 needs a separate decision (B6).

## Part A: done in this pass (no trading rule, risk limit or approved guarantee changed)

| # | What existed | Why it was unnecessary | Replacement | Guarantees kept | Tests |
|---|---|---|---|---|---|
| A1 | `faults.watchdog_check`, `faults.protection_status`, the session's `heartbeat()` / `heartbeat.json` writer and its `activity` bookkeeping | No watchdog or supervisor process exists. Nothing in the session called these functions, and nothing read the heartbeat file. | Protection status stays an explicit input (`monitor`, `resume["monitoring"]`) and is not verified unless it says PROTECTED (or DEGRADED where D17 allows). | Emergency state, fault records, the marker, and D17 checks on integrity and the operator's action. | Removed `test_watchdog_verdicts` and `test_protection_status_never_protected_with_a_stale_layer`. |
| A2 | `validate_safety` hashed the "approved structure" per version (`SAFETY_FIXED_SHA`) | Duplicated `paper.lock.json`, which already fixes each file's SHA-256. The flags it guarded (for example `same_session_reset`) are not read by code; the behaviour is hard-coded. | The validator checks required sections and open values (null or positive). The lock check rejects any edit. | Config integrity (lock) and fail-closed open values. | Replaced the structure-flip test with a shape/open-value test plus "an edited file fails the lock". |
| A3 | `config/paper/paper_safety.v1.json` and its lock entry | Superseded by v2 and never used by any run. Only tests loaded it. | `paper_safety@2` is the only safety policy. | None affected. | The config test asserts v1 is gone. |
| A4 | `test_unverifiable_carry_fails_closed` | Duplicated by the truncated-checkpoint case and the day-2 F3 session in `test_paper_carry_faults.test_inconsistent_variants_and_their_session`. | (none) | Same coverage. | Removed. |
| A5 | Capability doc claims | Some described watchdog, recovery and report scope as operational. | Corrected in `SYSTEM_CAPABILITIES.md` (2026-12-22 entries). | n/a | n/a |

## Part B: needs approval (each changes something previously approved)

| # | What exists | Why it is disproportionate | Proposed replacement | What stays | Tests that change |
|---|---|---|---|---|---|
| B1 | A three-layer monitoring design (D15–D18): 8 Q17 thresholds, PROTECTED / DEGRADED / UNVERIFIED as external inputs, F5/F6 "contained" with an external verifier (`verifier`, `contained_requires`), and a `monitor` input for CARRY_OVER | Its processes do not exist. Without them, every fault is already an emergency, and protection can never be verified, so entries, CARRY_OVER and recovery stay blocked forever. A single-user local paper app needs the engine's own state, not distributed fault tolerance. | One in-process health state: HEALTHY, DEGRADED (named entry blocks active) or EMERGENCY (any F1–F5 fault).<br>Remove the Q17 thresholds, the containment path and the `monitor` / `monitoring` inputs.<br>CARRY_OVER clears when flat and reconciled.<br>D17 recovery needs the operator plus clean integrity checks. | Fault classes as labels; durable fault records and the marker; the emergency state (no automated action, no flatten); D17 (entries blocked for the rest of the session); S11; daily loss. | Remove `test_contained_and_uncontained_storage_faults` (the contained half) and the monitor-status cases in `CarryOverClearTests`; simplify the restart and recovery tests. |
| B2 | The D13 four-stage valuation ladder with 5 null Q15 values and an F4 escalation | Fallbacks A and B and the escalation exist only to value stale positions. UNVALUED already blocks entries and makes daily loss UNKNOWN. The F4 escalation freezes exits, which is worse than letting exits keep working on live quotes. | Two states: VALUED (fresh S3-valid best bid) or UNVALUED (entries blocked, daily loss UNKNOWN, exits continue). Drop Fallbacks A and B and the escalation. | Valuations are never fill prices; entries fail closed on stale data; daily-loss limit. | Drop the level-2/3 and escalation cases in `ValuationLadderTests`. |
| B3 | Fault acknowledgement with three manual steps: `paper review`, then `paper acknowledge`, then the user deletes `CRITICAL_FAULT` by hand | Three steps and two signed files for one decision: "I have seen these faults". | One interactive `paper acknowledge`. It verifies every fault record, shows them, writes one signed acknowledgement that embeds the review, and removes the marker only after typed confirmation (a user action, never automatic). Carry acceptance stays in `paper review --accept`. | Faults must be reviewed before later entries; tamper detection; never automatic. | Merge the report and acknowledgement tests; marker cases unchanged. |
| B4 | `live/session_report.py` and `live/reconcile.py` (stop-model comparison) | Position and order reconciliation is already done by `_integrity_problems` / `carry.compare_state` against journal-only replay. The report repeats it, recomputes charges, and compares stop models: useful only once recorded real sessions exist. | Remove both now. Rebuild the dashboard's decision / order / fill view from the journal when the dashboard is built. | Position, order, charge and P&L reconciliation (journal replay); duplicate-fill and depth checks. | Remove `AfterCloseReportTests`; reconcile unit tests go too. |
| B5 | Four paper config files (`paper_thresholds`, `paper_subscriptions`, `paper_protection`, `paper_safety`) plus the lock | Overlapping (S11 lives in protection and in safety); four validators. | Do this after B1–B3: one `config/paper/paper.v1.json` with only the values code reads, plus the lock. | Locking; the U1–U6, Q7 and S1–S11 values unchanged. | Tests load one file; values identical. |
| B6 | Carry exit attempts start at 09:15 | They cannot fill before the five-bar participation evidence exists, so S11 fires on every carry day. | Option (a): start the carry exit's attempt window at the first minute with participation evidence.<br>Option (b): do not count attempts that were impossible for lack of participation evidence. | S11 itself unchanged for real expiries. | `test_unresolved_position_exits_next_session_at_first_qualifying_quote` |

## Kept on purpose (not overengineering)

- **The checkpoint + journal + replay trio.** These are not duplicates. The journal is the truth. The checkpoint
  holds state that the journal does not contain, such as candle decisions and the shadow rebuild. Replay
  validates the checkpoint at restart and at carry time.
- **The four carry states and inheritance.** Approved 2026-12-22. They stop a bad carry from being laundered
  into a reconciled one.
- **Depth and participation ledgers, partial fills, U5 stops, S11, daily loss, KILL / FLATTEN, and no broker
  route.**

## B6: carry-over exit vs S11 (designs only, not implemented)

**Mechanics today.** A CARRIED_RECONCILED position gets a CARRY_OVER_EXIT at 09:15 (`t_order = max(start,
first grid minute)`). Each attempt window lasts S11's attempt length. A fill needs a participation cap, which
`PO.participation_cap` computes strictly from the new day's final 1-minute bars; with fewer than five it is None,
so nothing can fill. Final bars exist only from about 09:20. Meanwhile the 5-second windows expire;
`paper_protection@1.S11.consecutive_expired_exit_attempts` = 3 raises S11 by about 09:15:15. S11 never clears
in-session, so a perfectly reconciled carry costs the whole day's entries. The next preparation clears it.

| Option | Exact change | Safety consequence | Needs |
|---|---|---|---|
| **(a) Start the carry exit when evidence exists** | Do not create the CARRY_OVER_EXIT at 09:15. Each minute, create it at the first minute where `participation_cap(...)` is not None. Until then, journal `carry_exit_waiting` once per minute with the bars counted. Attempts and S11 are then counted exactly as for any exit. | Exposure is the same as today, because nothing could fill before evidence exists. CARRY_OVER still blocks entries, so no new risk is taken. **Risk:** if evidence never arrives (an illiquid stock, or candles unavailable), the exit is never created and S11 never fires, so a stuck position would only be visible through CARRY_OVER and the journal. To close that hole: if no evidence exists by a deadline, create the exit anyway, so S11 fires. That deadline is a new number to approve. | New behaviour in `session._start_carry` / `_cycle`; a new `paper_protection` version for the deadline. |
| **(b) Don't count impossible attempts** | Keep the 09:15 order. An attempt window that expires while the cap is None is journalled as `order_expired` with `counted: false, reason: no participation evidence` and does not add to `consecutive_expired`. This applies to every exit, not only carries. | The same S11 rule for real failures (a quote but no fill). It also stops S11 firing at the open for any exit opened before 09:20. **Risk:** the same blind spot as (a) for a stock that never gets evidence, so it needs the same deadline. Changes U5 / S11 counting for all exits. | A new `paper_protection` version (S11 counting rule plus a deadline); tests for normal exits too. |
| **(c) Use the previous session's bars as evidence for the carry exit only** | Seed the participation cap at the open from the last five final bars of the previous session. | Fills can start at 09:15. **Risk:** yesterday's closing volume is not today's opening liquidity, so fills could be over-sized versus real opening depth. It changes the Q7 participation model, which is part of execution@5, so it means a new execution version. Least faithful. | New execution spec version; a Q7 decision. |
| **(d) Keep as is** | No change. | The most conservative: every carry day loses its entries; preparation the next morning clears S11. No deadlock. | Nothing. |

**Recommendation:** (a) with a deadline. It changes only the carry exit, keeps the S11 rule untouched for every
real exit, and closes the blind spot with an explicit, reviewable number. (b) is broader than the problem.
(c) changes the execution model.
