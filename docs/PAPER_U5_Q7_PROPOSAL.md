# Proposal: U5 (paper trailing stop) and Q7 (order-book fill quantity)

Status: **APPROVED by the user 2026-12-20 with changes and IMPLEMENTED** (offline, synthetic tests).
The final decisions are in `docs/ARCHITECTURE.md` 3g; where they differ from this proposal they win:
the entry minute is excluded unconditionally, S11 is versioned in `paper_protection@1`, charges are per
parent order (not per fill), the participation cap is cumulative per stock per minute.

Original status: PROPOSAL (2026-12-20). Nothing in
this file changes code, specs, thresholds or risk settings. Each numbered
point is something to approve, change or reject. Points marked **[choice]**
need an explicit decision.

Sources inspected:
- `nse_trader/strategy/lsrr.py`: `trailing_stop`, `update_stop`, the exit
  plan.
- `nse_trader/simulator/engine.py`: step 4b `_step4b_stop_updates`, exit
  capacity and pending exits, and the continuation re-plan.
- `nse_trader/execution/fills.py` (`exit_on_bar`).
- `nse_trader/portfolio/risk.py` (`evaluate_continuation`, `exit_capacity`).
- `config/strategies/lsrr.v2.json`, `execution.v4.json`, `portfolio.v2.json`,
  `simulator.v2.json`.
- `config/paper/paper_thresholds.v1.json` (S1-S10).
- `docs/PAPER_TRADING_DESIGN.md`: 5.6, 5.8, 5.10, D3, D4, D10, D13, D16, Q7,
  Q14.
- `docs/LIVE_PAPER_TRADING_PLAN.md` (F5, section 7: Upstox Full-mode fields).
- `nse_trader/live/journal.py` (event vocabulary).

---

## U5: LSRR trailing stop in live paper

### Existing rule (historical simulator, lsrr@2; unchanged)

- **Level.** The stop is computed by `lsrr.update_stop`, called after each
  completed 1-minute bar s:
  - The input is the maximum favourable excursion (long: highest high) over
    the position's bars from the entry bar through s. Only bars with volume
    > 0 count (audit C1).
  - Each 0.1 % of excursion moves the stop up 0.1 % from −0.5 %. Steps are
    counted in whole basis points.
  - The stop is never moved backwards. It is capped one tick short of the
    target.
- **Validation (step 4b).** A proposed stop is accepted only if it is
  finite, > 0, strictly more protective than the current stop, and on the
  protective side of the target. Otherwise `stop_update_rejected`.
- **Activation.** A new stop is active from bar s+1, so the bar that
  produced it can never trigger it.
- **Freeze.** There are no updates once an exit is pending
  (`key in st["exits"]`).
- **Trigger and fill (historical).** `exit_on_bar` checks, in order:
  - the bar opens beyond the stop: `stop_gap` at the open;
  - the low touches the stop: fill at the stop;
  - the high trades through the target: target fill.
  - The stop is assumed first when both are touched. Slippage comes from the
    scenario.

### Proposed live-paper rule (`lsrr@3` / `execution@4`, Mode C only; Mode B records the same events without fills)

**U5.1 Level: same function, finalised bars only.**
- The stop level is computed by the unchanged `lsrr.update_stop` and
  validated by the unchanged step-4b checks.
- Input: only 1-minute candles the CandleBuilder has made **FINAL**. That
  includes provider I1 bars (VALIDATED or UNCHECKED_NO_TICKS) and
  `tick_reconstructed` bars, which are final by construction.
- An **UNAVAILABLE** minute never contributes, not even if its candle later
  arrives late. Late candles are reconciliation-only (D3).
- Individual ticks (`ltp`) **never** move the stop. Only the trigger uses
  them.

**U5.2 Zero-volume bars.**
- A final bar with volume 0 never updates the stop (audit C1, unchanged).
- It is also not "new information": an update happens only when the
  just-finalised bar s has volume > 0, exactly as in step 4b
  (`held[-1].start != s` means no update).

**U5.3 Entry minute [choice].**
- Historically the entry fills at a bar open, so the whole entry bar lies
  after the entry. Live, the entry fills at a quote at time `t_fill` inside
  minute e, so bar e contains prices from before the position existed.
- (a) **Recommended:** the excursion starts with the first minute that
  starts at or after `t_fill`. Bar e is excluded unless `t_fill` is exactly
  its start. Pre-entry prices can never move the stop.
- (b) Include bar e as the historical code does. Prices traded before entry
  could then raise the stop.

**U5.4 Activation: "next bar", at the earliest causal instant.**
- A stop computed from bar s becomes active at
  `t_active = max(start of bar s+1, t_final(s))`.
- `t_final(s)` is when the CandleBuilder finalised bar s. That is never
  later than s + 1 min + 20 s (S1), so activation is inside bar s+1. This
  keeps the approved rule that the update applies from the next bar. Live,
  the next bar is already running when s becomes final.
- [choice] Ticks received between the start of s+1 and `t_active` were
  checked against the **previous** stop:
  - (a) **Recommended:** no retroactive check. Trades before `t_active` are
    never re-checked against the new stop, as a real resting stop order
    would behave. Mode A parity replay will show these cases as a known
    difference (the historical rule applies the new stop to the whole of
    bar s+1, including its low). They are counted and reported, not hidden.
  - (b) At activation, if any `ltp` with `ltt` in [s+1, t_active) was at or
    beyond the new stop, trigger at once. This is closer to the historical
    bar rule and more conservative, but it triggers on prices from before
    the stop existed.
- The activation is journalled (see U5.8). If bar s is UNAVAILABLE, nothing
  is computed from it. The next final traded bar recomputes over all final
  traded bars since entry, which is the same as step 4b's whole-history
  maximum.
- No update after an exit is pending (freeze, unchanged).

**U5.5 Trigger: live LTP crossing (D10).**
- Long stop: the first trade with `ltp ≤ active stop` triggers.
  - The trade must have `ltt ≥ t_active` of that stop. Otherwise it is
    checked against the stop that was active at its `ltt`.
  - It must be received while the connection is healthy (S2) and pass the
    tick sanity checks (positive price on the tick grid).
- Long target: the first trade with `ltp > target` (trade-through, the same
  rule as history).
- One trade cannot trigger both. A trigger is final: the stop freezes and an
  exit order is created.
- Shorts do not occur (D5 long-only).
- The 15:10 square-off and time exits stay on completed 5-minute bars
  (step 7, unchanged). They are executed the same way as stop exits.
- The trigger is **never** an execution price.

**U5.6 Exit fill: next S3-qualifying quote (`execution@4`).**
- `t_order = t_trigger` + the measured processing delay.
- Sell at the best bid of the first S3-qualifying quote (received after
  `t_order`, valid book, age ≤ 1 s, wait ≤ 5 s), minus 1 bps
  (`additional_slippage`).
- The spread and the additional slippage are recorded separately.
- Quantity follows Q7.
- The **trigger gap** is journalled separately from the spread and the
  slippage: `trigger level − quoted bid`, per share and in bps. This is the
  live equivalent of history's `stop_gap`.

**U5.7 Gaps, stale quotes, missing quotes, rejected fills (fail closed, no invented fills).**
- **Gap** (first trade after entry, after reconnect, or after a jump is
  already beyond the stop): the trade triggers normally. The fill is at the
  next qualifying quote, never at the stop price and never at a candle
  open. The gap loss is journalled.
- **Stale or invalid quote:**
  - Each non-qualifying quote is recorded as a rejected attempt
    (`fill_rejected` with every S3 reason). The exit stays pending.
  - When the 5 s wait (S3-4) expires, that attempt ends (`order_expired`).
    A new attempt starts at once with a new `t_order`. An exit is never
    abandoned (`exit_never_abandoned`).
  - [choice] After N consecutive expired attempts (recommended N = 3,
    about 15 s), raise an urgent `exit_delayed` alert and an entry block.
    This is a new safety value and needs approval.
- **No quotes or no ticks** (silent instrument or connection DOWN):
  - The position is flagged `EXIT_DATA_GAP` (5.8). The outage rule applies
    (5.10): the exit is executed as `OUTAGE_EXIT` at the first qualifying
    quote after recovery, and nothing from the outage is used.
  - While the trigger cannot be evaluated, the position is shown
    UNPROTECTED.
- **Book with no bid** (for example locked lower circuit): no fill. The exit
  retries, valuation follows the D13 ladder, and the alert is raised.
- **Exit processing itself not trusted** (D16): emergency state. Positions
  become UNPROTECTED and in-flight exits become UNKNOWN. There are no
  automatic actions and no assumed exits.
- **Session end with the exit unfilled:** UNRESOLVED (existing behaviour,
  never a fabricated square-off).

**U5.8 Journal (existing event names; no new vocabulary needed).**
- `stop_updated`: the bar s it came from, `t_final(s)`, `t_active`, from and
  to, the excursion price and its bar, and the step count.
- `stop_update_rejected`: the reason.
- `exit_triggered`: kind (stop / target), level, trigger `ltp`, `ltt`,
  `t_recv`, the active stop and its `t_active`.
- `exit_due`: square-off or time exit, from the 5-minute bar.
- `order_created`: exit, `t_order`, delay.
- `exit_attempt`: each quote tried, with the S3 result and reasons.
- `fill_rejected` and `order_expired`: as above.
- `fill` and `fill_partial`: quote, spread, slippage, trigger gap and the
  Q7 depth record.
- `position_closed`: realised P&L split into gross, trigger gap, spread,
  slippage and charges.
- `unresolved`, `feed_state` / `EXIT_DATA_GAP`, `emergency_state`.
- Each event is appended with fsync and read-back (journal rule). If a
  write fails, a fault is raised (D18).

---

## Q7: fill quantity against the order book

### What the feed offers (UNVERIFIED until P7)

- Upstox V3 Full mode carries 5-level depth: per level the bid price and
  quantity and the ask price and quantity. It also carries `tbq` / `tsq`
  (total buy/sell quantity) and `vtt`.
- 30-level depth (`full_d30`) needs Upstox Plus and is not used.
- In our model this is `FeedTick.depth = (DepthLevel(bid_price, bid_qty,
  ask_price, ask_qty), ...)`. Level 1 is the best.
- Whether displayed sizes are reliable, how often depth updates and which
  timestamp dates it (Q14) are all unverified.
- **Displayed quantity is not executable liquidity.** It can be cancelled,
  it can be iceberg or hidden, it is shared with every other participant,
  and in paper our "consumption" never removes it from the real book. The
  rule below is a paper fill model, not evidence of real fills, and every
  fill is labelled that way.

### Proposal

**Q7.1 Available quantity per fill.**
- `fill_qty = min(remaining_qty, participation_cap_remaining, depth_cap)`.
- **Participation cap:** the existing portfolio rule, unchanged. At most
  10 % of the mean volume of the 5 completed 1-minute bars before the
  current minute, for entries (sizing) and exits (`exit_capacity`).
  - It is applied **per minute, cumulatively** across all fills of that
    order in that minute. That stops the same displayed size being
    "consumed" again on every new quote.
- **Depth cap:** `floor(depth_fraction × displayed qty)` over the levels
  used (Q7.3).
  - [choice] `depth_fraction`: recommended **0.5** (a haircut because
    displayed size is not guaranteed). The alternatives are 1.0 (full
    displayed size) or another value. It is configurable and versioned. It
    is a new assumption and needs approval.

**Q7.2 Partial fills: yes.**
- If the caps are below the remaining quantity, the order fills partially.
  The remainder is handled by Q7.5.
- A fill of 0 shares is not a fill. It is recorded as `fill_rejected` with
  reason `depth_or_capacity_zero`.

**Q7.3 Levels.** [choice]
- **Entries: best level only** (recommended). Walking the book to enter
  means paying up on an unverified depth model. The remainder waits for
  later quotes.
- **Exits: walk the displayed levels 1-5** (recommended), because getting
  out matters more.
  - Each level is priced at its own price −1 bps and capped by
    `depth_fraction` of its size.
  - The fill price is the quantity-weighted average of the levels consumed.
- Walking stops at the first level that is invalid:
  - missing or zero quantity;
  - not on the tick grid;
  - not strictly worse than the previous level;
  - crossed with the other side.
- Alternative: best level only for exits too (simpler, slower exits).
- `tbq` / `tsq` are never used for fill size.

**Q7.4 Stale or invalid depth.**
- Depth is part of the quote, so a quote that fails S3 gives no fill at
  all. There is no fallback to an older quote, to `ltp` or to candle
  volume.
- If level 1 is valid but a deeper level is invalid, only the valid levels
  above it are used (Q7.3).
- A quote is used for at most one fill per order. The next fill of the same
  order needs a quote whose exchange timestamp is strictly later.

**Q7.5 Unfilled quantity.**
- **Entry:**
  - The remainder stays working on later qualifying quotes until the
    signal's validity window ends. That window is S5: 60 s from the
    decision time, within the entry cutoff.
  - At the end of the window the remainder is cancelled
    (`order_cancelled`, `unfilled_qty`). That mirrors history's
    `partial_cancelled`.
  - Each further fill is re-checked by the unchanged
    `risk.evaluate_continuation`.
  - An exit starting cancels the entry remainder (existing rule).
- **Exit:** the remainder stays `EXIT_PENDING` and retries on every next
  qualifying quote, subject to the per-minute participation cap. It is
  never abandoned. If unfilled at session end it is UNRESOLVED with its
  remaining quantity.

**Q7.6 Effect on positions, stop, target and risk (existing rules, unchanged).**
- Position quantity is the filled quantity. The average entry is the
  weighted average fill price, including spread and slippage.
- **LSRR continuation fill:** the stop and target are re-planned from the
  new average fill. The working stop is never loosened. If the re-planned
  target would no longer lie beyond the stop, the old target is kept.
  (This is the existing simulator rule, `engine.py` ~655.) The trailing
  excursion still starts per U5.3.
- Open risk = qty × |avg entry − stop| (overstated once the stop passes
  break-even; accepted, decision 7). Gross exposure and capital are
  re-checked after every fill. A breach halts new entries and never closes
  a position.
- **Partial exit:** realised P&L is booked for the filled part. The rest
  keeps the frozen stop and target and stays pending.
- **Charges:**
  - Computed per fill event with `costs.order_charges`, as the simulator
    already does. This is conservative, because the flat brokerage is
    charged per fill.
  - [choice] Alternative: per order with a summed turnover.

**Q7.7 Journal per fill attempt.**
- The record includes:
  - `requested_qty`, `filled_qty`, `remaining_qty`;
  - the binding constraint (remaining / participation / depth);
  - `participation_cap` with its basis and evidence bars, and the minute's
    cumulative fills;
  - `depth_fraction`;
  - `levels_consumed`: a list of {level, price, displayed_qty, taken_qty,
    price_after_slippage};
  - the deeper level that stopped the walk and why;
  - the quote's exchange and receipt times, age and wait;
  - the spread cost, the additional slippage and, for stop exits, the
    trigger gap, each separately;
  - charges;
  - the label `PAPER FILL MODEL: displayed depth is not proof of
    executable liquidity`.
- Events: `fill` / `fill_partial` / `fill_rejected` / `order_cancelled` /
  `order_expired`.

### Spec versioning (needs a decision)

- `execution@4` is locked and immutable. Its `open_items` say no quantity
  rule is defined. Adding Q7 (`depth_fraction`, level policy, per-minute
  cap) therefore needs **`execution@5`**.
- Because `lsrr@3` pins `execution@4`, it also needs **`lsrr@4`**, which
  differs from v3 only in `requires_execution`.
- `execution@4` would stay locked and unused.
- U5 needs no spec change if U5.3(a) and U5.4(a) are accepted as the live
  meaning of the existing rule. The rule can be written into `execution@5`'s
  description at the same time.
- An alternative would be to replace the uncommitted, never-used
  `execution@4`. That contradicts the immutability rule of the baseline
  lock, so it is not recommended.

### Decisions requested

| id | question | recommendation |
| --- | --- | --- |
| U5.3 | Is the entry minute in the trailing excursion? | exclude bars that started before the fill |
| U5.4 | Retroactive check of the new stop against ticks before activation? | no (a) |
| U5.7 | Consecutive expired exit attempts before an urgent alert and entry block | 3 |
| Q7.1 | `depth_fraction` | 0.5 |
| Q7.3 | Levels used | entries best level only; exits levels 1-5 |
| Q7.6 | Charges per fill or per order | per fill (as simulator) |
| — | Versioning | `execution@5` + `lsrr@4` |
