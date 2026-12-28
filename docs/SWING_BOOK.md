# The swing book (stage 1: offline foundation)

Status 2026-12-29: **disabled**. The ledger, delivery costs, corporate-action rules and overnight-risk sizing exist and are
tested offline. Nothing can open a swing position: no command, engine or skill uses this package, `swing_book@1` may not
be enabled, and its capital and limits are empty, which makes every size zero.

## Why it is separate

The intraday desk ends every day flat; its session, checkpoint and protection are built on that. Holding for days needs a
different truth, so `nse_trader/swing/` shares no state with it: own capital, own file, own costs, own results. Every
closed trade carries `book: "swing"`. Performance of the two books is never added together.

| Part | File | What it does |
| --- | --- | --- |
| Ledger | `swing/ledger.py` | append-only, hash-chained SQLite; the state is rebuilt from the events at every start, so a restart cannot lose or invent a position; refuses before writing |
| Delivery costs | `swing/costs.py` | STT on both sides, delivery stamp duty, depository charge once per stock per day sold; no schedule for a date means an error, never a guess |
| Corporate actions | `swing/corporate.py`, `brokers/upstox/corporate.py` | see below |
| Overnight risk | `swing/risk.py` | see below |
| Settings | `config/paper/swing_book.v1.json` | locked; null limits are the user's decisions |

## The daily cycle

1. **Open the session**: for every holding compare the provider's previous close with the close stored yesterday and read
   the corporate actions of the day. Nothing may trade before this.
2. Trade (not built).
3. **Close the session**: store a close for every holding. If this did not happen on the previous trading day, every
   position is frozen the next time, because it is unknown what was missed.

## Corporate actions

Source: Upstox `GET /v2/fundamentals/{isin}/corporate-actions` (dividend, bonus, split, rights). Checked once with the
provider on 2026-12-29 for 40 stocks: it answered for all, with 40 dividends, 1 bonus and 1 split. **No future event was
listed**, so whether an event appears before or on its ex-date is unknown. Upstox does not document how a ratio is
oriented; the split was shown as `1:10`.

So Python changes a share count only if the ratio, read in exactly one direction, explains today's change in the previous
close. Then quantity, entry, stop, target and stored close change together, and a fraction of a share is paid in cash.
Dividends are credited gross on the ex-date and count in the result. **Everything else freezes the position for the user**:
rights, demergers, several actions at once, a missing answer, or a price gap no action explains. A frozen position has no
working stop or target, because its levels may belong to another share count.

## Overnight risk

A stop does not limit an overnight loss: the price can open far below it, or be locked at a lower circuit with no buyer.
Size is therefore the smallest of the usual stop risk, open risk, exposure, cash, and a **stress loss**: every holding
opening `gap_pct` lower on the same morning. With a tight stop the stress loss decides, not the stop.

Nothing protects a position while the market is closed or the PC is off. No text may claim otherwise.

## The user's decisions before stage 2

Proposals only; they are not configured and rest on no result.

| Limit | Proposal | Reason |
| --- | --- | --- |
| capital | 500,000, separate from intraday | large enough that the fixed charges (about 64 rupees a round trip) stay small |
| max_positions | 5 | enough to spread single-stock gaps, few enough to review each day |
| risk_per_trade_pct / max_open_risk_pct | 0.5 / 2.5 | loss at the stop, as for intraday but fewer trades |
| gap_pct | 10 | a common daily price band; a stock without a band can gap further |
| max_gap_loss_per_stock_pct / total | 2 / 6 | one bad morning costs at most about 2 % on one stock and 6 % on all, if the 10 % assumption holds |
| max_exposure_pct | 60 | follows from 6 % at a 10 % gap |

## Still missing

Execution and its fill rule, the morning and closing run, how Claude decides for this book (the decision contract still
refuses `book: "swing"`), market-level overnight risk, dashboard, and proof of when Upstox publishes corporate actions.
The same surveillance evidence as for intraday is needed. Charges come from Upstox's public page and have not been checked
against a contract note. Two simplifications: dividends are credited early and before tax, and sale money at once.
