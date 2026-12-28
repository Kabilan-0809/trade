---
name: trade-review
description: >-
  Review closed paper trades honestly, close the trading day and learn from results. Use after a trade closes, for
  "review the trades", "end of day", "how did we do", "what did we learn", "performance", or a weekly learning review.
---

# trade-review

Commands: `python -m nse_trader desk trades | result | review | performance | note | notes | decisions`.

## Each closed trade

1. `trades --unreviewed`, then `result --id <trade id>`: read the original decision before looking at the outcome.
2. Judge the decision, not the profit. A good trade can lose and a bad one can win. Compare what you expected with
   the path: `max_favourable`, `max_adverse`, `holding_minutes`, `exit_reasons`, spread and slippage cost.
3. `review --id <id> --file F` with text for `thesis_correct`, `entry_timing`, `stop_placement`,
   `expected_behaviour_occurred`, `exit_justified`, `execution_effect`, `repeat`, `avoid`, and `cause`: one of
   `good_trade`, `bad_reasoning`, `bad_timing`, `bad_execution`, `normal_uncertainty`. A review is stored once.

## End of day

Review every trade; check `status` and `portfolio` for open positions, faults and refusals; look at two or three
rejected or expired ideas and what the stock did next; store one `note --kind observation` for tomorrow. Report
gross, costs and net from the tools, trades taken and refused, and anything that did not work.

## Learning

- `performance --book intraday`. Under 20 trades it says the sample is too small. Repeat that; draw no conclusion.
- A `lesson` needs reviewed trades (`--trades`) and should say how many cases support it and how many do not.
- A change to a limit, filter or setup is a `proposal` for the user, with evidence for and against. Never apply it.

## Never

Never rewrite a reason after the outcome, mix books or synthetic runs, hide a loss, or claim the desk is profitable.
