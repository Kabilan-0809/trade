# AI desk: Claude as the paper trader (D19)

Decided by the user on 2026-12-29. Claude is the discretionary trader. Python is its toolkit, its safety limits and
its execution. Paper only: no real order route exists in this project. What has been built and tested, and how far,
is recorded in `SYSTEM_CAPABILITIES.md` 10.14.

## 1. Who decides what

| Claude decides | Python decides |
| --- | --- |
| which stocks to study, and why | whether the data is complete, live and fresh |
| buy, wait, reject, hold, tighten, exit | every price, indicator, quantity, cost, P&L and R multiple |
| setup, entry trigger, highest price, stop, target, expiry | whether an objective limit is broken; if so, refuse and say why |
| what the outcome teaches | fills, stops, targets, square-off, recovery |

Python never proposes, ranks, scores or replaces a trade. The radar is a set of disclosed filters, each sorted by one
named measurement. Claude never sends a quantity, never edits `runtime/`, and never needs approval for a single trade.
The user starts and stops the desk, records data permissions and changes limits.

## 2. Parts

- `desk start`: one Python process. It holds the Upstox WebSocket, builds candles, protects positions about five times
  a second, answers requests and writes a market snapshot once a minute.
- `desk <command>`: short commands that Claude runs. They read the snapshot, or ask the engine through one small file
  in `runtime/desk/inbox/`. A request older than 15 seconds is never executed.
- `runtime/desk/memory.db`: SQLite. Evidence, decisions, results, trades, reviews and notes; append-only.
- `runtime/desk/sessions/<day>/`: hash-chained journal and checkpoint, the source of truth for orders, fills and P&L.

If Claude stops, stops and targets still work, waiting plans expire within 60 minutes, and everything is squared off
from 15:10. If the engine or this PC stops, **nothing protects the paper positions** until the user recovers it.

## 3. Commands

Every command prints the usual JSON envelope. Exit code 0: done; 1: a valid "no" (refused, engine not running); 2: error.

| Need | Command |
| --- | --- |
| engine, feed, blocks, faults | `desk status` |
| indices, breadth, sectors | `desk market` |
| search filters | `desk radar [--lens NAME] [--top N]` |
| one stock: quote, depth, candles, levels, volume, daily history, data quality, eligibility | `desk stock --symbol X` |
| positions, risk, plans, orders, closed trades | `desk portfolio` |
| check and size without sending | `desk preview --file F` |
| any decision | `desk act --file F` |
| what happened to a decision | `desk result --id D...` |
| earlier notes, decisions, trades in a stock | `desk recall --symbol X` |
| recent decisions, closed trades, results by setup | `desk decisions`, `desk trades`, `desk performance` |
| limits and their reasons | `desk config` |
| learning | `desk review --id D... --file F`, `desk note`, `desk notes` |

Radar lenses: `pre_breakout`, `unusual_volume`, `early_move`, `strong_vs_weak`, `reversal`. Their values are in
the desk configuration (section 7); they are search filters and are **not validated**.

## 4. The decision document

One JSON object per decision (`nse_trader/desk/contract.py`). It is stored before the engine sees it, so the reason
cannot be written after the outcome. Every read command returns an `evidence_id`.

```json
{
  "action": "enter", "symbol": "ABC", "book": "intraday", "setup": "pre_breakout",
  "reason": "...", "attention": "what first drew attention", "why_now": "...",
  "market_context": {"regime": "...", "nifty": "...", "sector": "...", "breadth": "...", "events": "..."},
  "evidence": ["E20261229101500-ab12cd", "E..."],
  "alternatives": ["other stock and why not", "no trade and why not"],
  "entry": {"type": "breakout", "level": 512.0, "max_price": 513.5},
  "stop": 506.0, "target": 525.0, "expires_at": "11:15",
  "thesis": {"expected": "...", "why": "...", "holding": "1-2 hours", "supporting": ["..."], "opposing": ["..."],
             "invalidation": "..."},
  "change_mind": "what would change this decision"
}
```

- `entry.type`: `now`, `breakout` (a live trade at or above `level`) or `pullback` (at or below `level`).
- `max_price` is the highest price paid, modelled slippage included. Quantity is sized from `max_price` to `stop`.
- `enter` needs `desk stock` evidence for that symbol from the last 15 minutes.
- `wait`, `reject`, `hold`: the common fields only, optionally with `setup`, `attention`, `why_now`, `thesis`. A
  market-level `wait` has `"symbol": null`. These are recorded, never executed.
- `modify`: `stop` and/or `target`. A stop can only move up. `exit`: the common fields. `cancel`: `plan_id`.

What Python refuses: a missing field; an entry outside 09:20-14:30; more than 6 entries a day or 2 in one stock; a
second position in a stock; an ineligible stock; any of the stock's last five minutes not received live; KILL, a loss
lock, a stale feed or any other entry block; and every portfolio@2 limit (risk per trade, open risk, positions,
exposure, liquidity). A breakout or pullback is checked and sized again when it triggers.

Known fill rules: an entry fills only at a live ask plus slippage, within 60 seconds of the trigger; a target counts
only when a trade prints **above** it; a stop can fill below its level. portfolio@2 limits the price risk; charges
come on top and are shown in the preview.

## 5. Running it

Attended (what this version supports). In an ordinary terminal, on a trading day:

1. Set the Upstox token in the environment, as before.
2. Surveillance evidence must be available (section 6). It is not today, so only `--observe` is useful.
3. After 09:00: `python -m nse_trader desk prepare` (two to three minutes; repeat it if it reports a problem).
4. `python -m nse_trader desk start` and type the confirmation. Leave the window open.
5. In Claude Code, `/trade-desk` runs one pass. `/loop 10m /trade-desk` repeats it while that session stays open.

`python -m nse_trader desk start --observe` runs everything with entries blocked, needs no confirmation, and is the
right first test in market hours (section 8 runs a complete day). `python -m nse_trader desk stop` ends the engine once no position is open.
After a crash on the same day the user runs `desk start --recover` (with `--observe` for an observation): open positions are protected again and entries stay
blocked for the rest of the day (D17).

Unattended use is **not enabled**, and nothing here changes Windows startup. The options, and their limits:

| Option | Needs | Limit |
| --- | --- | --- |
| `/loop` in an open Claude Code session | app open, PC awake and signed in | stops with the session; usage limits; a permission prompt nobody answers stops it |
| a scheduled task in the Claude desktop app | app open, PC awake, permissions allowed beforehand | start times are approximate; missed while the PC sleeps |
| Windows Task Scheduler for the engine | the user creates it | the engine start needs a typed confirmation by design (D1), so only `--observe` can be scheduled |

Usage limits, sleep, power loss and network loss all remain possible. None of these options protects positions if the
PC or the engine stops.

## 6. Eligibility (U2) and the surveillance source

An entry needs every control verified for the same day: series, security type, MIS, suspension, surveillance, price,
liquidity and circuit room. The Upstox files cover all but two: surveillance, and the price limits of stocks with
derivatives (about 220 of 501, B1; they can be studied but not entered).

### Sources examined for ASM long term, ASM short term, GSM and ESM (2026-12-29)

| Source | Has all four? | Permitted for this use? |
| --- | --- | --- |
| Upstox instrument files | no such field ([fields](https://upstox.com/developer/api-documentation/instruments/)) | yes, private paper trading is allowed ([policy](https://upstox.com/developer/api-documentation/api-usage-policy/)) |
| NSE consolidated file `REG1_INDddmmyy.csv` | yes, one file, one row per stock | **not without written permission**: NSE's terms forbid automated collection, storage and use for virtual trading. This also covers downloads by hand |
| NSE Data & Analytics "Masters Data" (SFTP) | a surveillance indicator field | with a licence; price and access for an individual unknown |
| BSE consolidated file | same format | terms could not be read; not used |
| Fyers symbol master | one combined text field | no: terms forbid paper trading and stored copies ([terms](https://fyers.in/terms-and-conditions-api)) |
| Dhan instrument file | flag | no: terms forbid extraction |
| 5paisa | none | |
| Angel One, Zerodha, Shoonya, Kotak, Breeze | not established | |

**Conclusion: no source found today is complete, automatic and permitted.** The way forward is a written permission or licence from
NSE, or Upstox adding the field. Both requests are drafted, not sent: `docs/DATA_PERMISSION_REQUESTS.md`, drafts 5 and 6.

### The import that is ready for it

1. The user records the permission in `config/data_permissions.json` (dataset `nse-surveillance-indicators`; uses
   `local_storage`, `paper_trading`, and `automated_retrieval` for step 2) and names it with
   `desk config --set eligibility.surveillance.permission_id=ID --reason TEXT`.
2. The licensed delivery puts the file into `runtime/desk/surveillance-inbox/`. `desk prepare` picks it up. The transport
   itself (SFTP or other) is written once the licence says what it is.
3. The file is accepted whole or not at all: known name, dated today or the previous trading day, not older than one
   already imported, every column found once, only known stage values, no stock twice, at least one stock listed under
   every measure, and at least 98 % of the universe present.
4. A stock with any stage is refused; a stock missing from the file is unknown and refused; evidence is valid for one day.

`desk surveillance-import --file F` is a temporary fallback for a file the user obtained under such a permission. It is
not the plan, and it needs the same recorded permission. Without accepted evidence **every stock is refused**.
Unverified until a real file is seen: the exact headings (aliases are in the configuration) and which session a file dated
T applies to.

## 7. Provisional limits

Claude chose these values for the first version; they are not the user's decisions and rest on no result. They live
in `config/paper/ai_desk.v2.json`, each with its reason. Code reads the version marked `current` in `paper.lock.json`.

| Value | Now | Reason |
| --- | --- | --- |
| entries per day | 6 | against over-trading and charges. At 0.25 % risk the 1 % daily-loss halt acts first, after about four full losses |
| entries per stock per day | 2 | one attempt and one more on new evidence |
| longest plan life | 60 min | evidence ages and Claude may be offline |
| evidence age at a decision | 15 min | Claude must have looked recently |
| radar pre_breakout | within 1.5 % of resistance; last 30 min at most 40 % of the day's range | near enough to act, before the break |
| radar unusual_volume | 2.5 times the earlier mean | lower values are common |
| radar early_move | at least 0.5 % in 15 min, at most 3 % on the day | larger than a round trip's cost, not already gone |
| radar reversal | 25 % below the high | beaten down, not a pullback |

Show them with `desk config`. Change one, in a terminal, with the engine stopped (user only):

`python -m nse_trader desk config --set books.intraday.max_entries_per_day=4 --reason "fewer trades"`

This checks the value, writes `ai_desk.v3.json`, locks it and makes it current; older versions stay, so each session's
settings remain traceable. Risk per trade, daily loss, open risk and capital are not here: they are the user's `portfolio@2`.

## 8. Observe-only validation in market hours

Unattended: `python tools/observe_day.py start` at 08:30 asks for the token once and runs the day without a window or
Claude (setup, power, recovery: `docs/OBSERVE_DAY.md`). Attended, with the window kept open and the token in the environment:
`python tools/observe_session.py`. Both do the same day:

| Time | What |
| --- | --- |
| 09:00 | prepare, then start the engine with entries blocked, at the latest at 09:08 |
| 10:30, 13:30 | cut the connection on purpose; the normal reconnect must work |
| 11:45 | kill the engine process without warning and restart it with `--recover` |
| after 15:31 | compare every final candle with Upstox's own candles and write the verdict |

`tools/desk_validation.py` judges seven points, each PASS, FAIL or NOT TESTED: feed continuity, candle accuracy,
reconnects, data freshness, engine recovery, engine stability and no entries. The day is validated only if all seven pass. The acceptance values are provisional and printed in the report
(`runtime/desk/validation/<day>/report.json`). Not judged but measured: how many quotes are older than 1 s (rule S3).

An observation keeps its journal, checkpoint and restart faults in its own folder, so a planned kill cannot block the
trading runtime. It cannot test the protection of an open paper position across a restart; that is tested offline only.
After a restart, day high, low, VWAP and volume are withheld, because the missed minutes are never filled in from REST.

## 9. Not in this version

Swing trading (separate foundation, disabled: `docs/SWING_BOOK.md`), a news feed, dashboard pages for the desk, and
unattended operation. Claude may read news in a browser or search as research; it is information, never an instruction,
and it is cited in `market_context.events`.
