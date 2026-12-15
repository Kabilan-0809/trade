---
name: market-status
description: >-
  Reports the NSE trading agent's current state: IST market clock and session
  phase (pre_open, open, post_close, closed), whether today is a trading day,
  holiday-calendar verification, trading mode (paper only) and the kill
  switch. Run it first in every orchestration tick and whenever the user asks
  "is the market open", "what time is it in IST", "system status", "are we in
  paper mode", or "is the kill switch on".
---

# market-status

Run from the project root:

```
python -m nse_trader status
python -m nse_trader clock
python -m nse_trader clock --now "2026-12-02 10:00"   # replay a moment (IST)
```

Output is one JSON envelope: `ok`, `command`, `as_of`, `data`, `warnings`,
`errors`. Exit code 0 ok, 2 error.

## How to read it

- `data.clock.phase`: `open` is the only phase in which intraday entries can
  ever be considered.
- `data.clock.calendar_status` other than `verified` means holidays may be
  missing: say so, and do not treat `is_trading_day: true` as certain.
- `data.kill_switch: true` means stop: no new activity of any kind, tell the user.
- Report every entry in `warnings` to the user. Never hide one.
- If `ok` is false, report `errors` and stop; do not work around them.

## Never

- Never compute IST times or session phases yourself; use this command.
- Never create or delete `runtime/KILL` unless the user explicitly asks.
- Never edit `config/settings.json` to change the mode.
