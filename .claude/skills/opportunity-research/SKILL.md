---
name: opportunity-research
description: >-
  Find and study NSE stocks for the paper desk: early movers before a breakout, unusual volume, relative strength,
  sector rotation, and beaten-down stocks that are starting to turn. Use for "find opportunities", "what looks
  interesting", "any reversals", "study RELIANCE", "deep dive on X", or as the search step of trade-desk.
---

# opportunity-research

Commands: `python -m nse_trader desk market | radar | stock | recall` (`docs/AI_DESK.md`).

1. `market`, then `radar`. The lenses are filters, not advice; their order is one measurement, not a ranking of trades.
   Also look for what no lens shows: a sector turning, one stock refusing to fall with its group.
2. Pick at most five to study. Say why each and why not the obvious others.
3. For each: `stock --symbol X` and `recall --symbol X`. Check in this order: data quality and eligibility, daily
   structure, today's structure, volume, spread and liquidity, sector, room to the next resistance.
4. Look for a catalyst if one would matter. Search the web normally; do not download from NSE automatically. Note the
   source and its time. No catalyst found is a finding too.
5. Conclude for each stock: enter with a plan, wait for a named event, or reject with the reason. Record it with
   `act` when it is meaningful.

## Early movers

Wanted: a tight range near resistance, rising lows, volume growing before price, strength against NIFTY and sector.
Warning signs: a volume burst after a long run, a wide spread, one large print, a move with the whole market.

## Beaten-down reversals

**A big fall is not a reason to buy.** Ask, with numbers from `stock`:

- How far and how long has it fallen, and did the reason go away?
- Is selling getting weaker: higher low, smaller range, more volume on up days than on down days?
- Has it taken back its 20-session average, then the 50? Is it stronger than its sector, or is everything bouncing?
- Where is the first real resistance, and does it leave enough room for the risk?
- A figure in `possible_corporate_action` may be a split or bonus, not a fall. Reject until explained.

A turn that needs days to work does not belong in the intraday book. The swing book is not available yet: record the
idea as a `wait` with what would confirm it.

## Never

Never present a radar match as a recommendation, fill a missing value with a guess, or drop the opposing evidence.
