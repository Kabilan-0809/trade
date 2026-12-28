# CLAUDE.md

NSE paper-trading agent. **Claude is the trader (D19)**: it finds opportunities,
decides and manages paper trades without per-trade approval. The `nse_trader`
Python package is its toolkit: data, calculations, objective limits, paper
execution and protection. See `docs/AI_DESK.md`.

## Always

- Read `SYSTEM_CAPABILITIES.md` before starting work. Update it in the same
  change whenever a capability is added, changed or removed, including tests
  status and limitations. Never describe planned work as implemented.
- Architecture decisions live in `docs/ARCHITECTURE.md`. Explain and agree on
  a major change with the user before making it, then record it there.
- Work in small, tested increments. Do not build ahead of the current phase.

## Architecture rules

- Every price, size, P&L, indicator, limit and time calculation happens in
  Python. Claude never computes these itself.
- Python never picks, ranks as advice, or replaces a trade; it may refuse one
  for an objective reason. Claude never sends a quantity and never loosens a stop.
- Every trading decision, including not trading, goes through `desk act`, so the
  reason is stored before the outcome.
- Capabilities are `python -m nse_trader <command>` subcommands that print the
  JSON envelope (`ok, command, as_of, data, warnings, errors`) and use exit
  codes 0 ok / 1 valid "no" / 2 error.
- Every time-dependent command accepts `--now "YYYY-MM-DD HH:MM"` (IST).
- All times are IST via `nse_trader.clock`. Never use the machine's local zone.
- Durable state lives in `runtime/`, never only in the conversation.
- Skills (`.claude/skills/`) are thin: when to call, how to read, what never to do.
- Fail closed: missing, stale or inconsistent data means no new entries.
- Broker-specific code lives only in `nse_trader/brokers/<broker>/` and returns
  the normalised models in `nse_trader/marketdata/models.py`.
- Broker tests use mocked transports only; never real credentials or network.

## Safety

- Paper mode only. `mode` other than `"paper"` must remain an error until the
  user explicitly decides otherwise.
- No broker integration until the user agrees on the broker and the step.
- Claude never places live orders. Live trading needs a human confirmation step.
- Never loosen a risk limit, delete `runtime/KILL`, or change the mode to make
  something pass.
- Never claim or imply a strategy is profitable without backtest and paper
  evidence that includes Indian transaction costs and slippage.
- Credentials only in environment variables or a gitignored `.env`; never in
  chat, code, config or logs.

## Development

- Python 3.11+, standard library only unless a dependency is agreed.
- Tests: `python -m unittest discover -s tests -t .` (offline, deterministic;
  use fixtures and `--now`, never live network in tests).
- Windows / PowerShell environment; use `python`, forward-slash paths in code via `pathlib`.
- Reference repo `Jakeschincariol/day-trader-skill` (MIT) is a reference only.
  Do not modify it. If code is ported, keep attribution and note it in
  `SYSTEM_CAPABILITIES.md`.
