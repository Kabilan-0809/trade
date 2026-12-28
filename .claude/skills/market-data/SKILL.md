---
name: market-data
description: >-
  Read-only NSE market data through the Upstox adapter: provider health
  (token valid, NSE status, token expiry), latest quotes with staleness
  checks, today's or historical 1-300 minute candles with gap and staleness
  detection, and instrument-key lookup for NSE symbols. Use when the user asks
  "is the data feed working", "check Upstox", "price of RELIANCE", "get 5-minute
  candles", "what is the instrument key for X", or before any analysis that
  needs prices. Never places orders.
---

# market-data

Run from the project root. Needs `UPSTOX_ACCESS_TOKEN` in the environment
(the user sets it; never ask for it in chat, never print it). For a one-year
Analytics Token the user also sets `UPSTOX_TOKEN_TYPE=ANALYTICS`.

```
python -m nse_trader md-health                                   # token + NSE status, exit 1 if unhealthy
python -m nse_trader instruments refresh                         # download NSE instrument master (public file)
python -m nse_trader instruments find --symbols RELIANCE,M&M      # indices by exchange symbol: NIFTY
python -m nse_trader universe refresh                            # official Nifty 500 list (needs instrument file)
python -m nse_trader universe import --file <ind_nifty500list.csv>  # if NSE download fails
python -m nse_trader universe show --symbols RELIANCE,M&M        # exit 1 if the list is stale
python -m nse_trader calendar show --days 7                      # day_status; exit 1 if a year is unusable
python -m nse_trader calendar refresh                            # Upstox public holiday API (status "provider")
python -m nse_trader daily --symbols RELIANCE --from 2026-11-01  # daily bars + previous close status
python -m nse_trader history prepare --universe                  # fixed 10-session window into data/history
python -m nse_trader indicators --symbols RELIANCE               # indicators over the fixed window
python -m nse_trader indicators --symbols RELIANCE --series      # + EMA 9/21 and VWAP as of each bar (charts)
python -m nse_trader synthetic generate --name demo --seed 7 --end 2026-11-27
python -m nse_trader indicators --symbols SYN-TREND-UP --replay data/synthetic/demo --now "2026-11-27 12:00"
python -m nse_trader quality --symbols RELIANCE --brief         # data quality + trading eligibility (audit file)
python -m nse_trader quality --universe --replay data/synthetic/demo --now "2026-11-27 12:00" --brief
python -m nse_trader quote --symbols RELIANCE,TCS                # or --keys "NSE_EQ|INE002A01018"
python -m nse_trader candles --symbols RELIANCE --interval 5     # today, with freshness
python -m nse_trader candles --symbols RELIANCE --interval 5 --from 2026-11-01 --to 2026-11-28 --last 0
```

Quote the `--keys` value in PowerShell (it contains `|`).

## How to read it

- `md-health` exit 1 or `healthy: false`: stop, report the failing check. A
  token error with `token_type` STANDARD usually means the daily 03:30 IST
  expiry: the user must generate a new token. `token_expiry: UNKNOWN` is normal
  for ANALYTICS without a declared date; never guess one.
- `quote` → `freshness.status`: `fresh`, `stale`, `no_timestamp`,
  `market_not_open`. Exit 1 if any quote is stale or missing. Stale = no data.
- `candles` → only `complete: true` candles count. `freshness.missing_starts`
  lists gaps; `stale` means the newest expected bar has not arrived.
- `universe` → `age.status` must be `fresh`. Membership is not a trade signal.
  `BE` / `RR` series warnings are expected; those members are not intraday stocks.
- `indicators` → use a value only if its `status` is `valid`. Exit 1 means the
  window is incomplete; report `window.problems`. They are measurements, not signals.
- `--series` points are per-bar history for display, not signals. A `missing_bar` point has no values
  and is not a holiday; never fill or interpolate between points.
- `quality` → two separate verdicts per stock. `data_quality.status` `ok` means
  the data can be trusted; `trading_eligibility.status` `eligible` means the
  stock passes the liquidity/series/circuit filters. Only `candidate_ready: true`
  stocks may go further. Report each exclusion with its `failed` checks and
  their `detail`; the full record is in `audit_file`. `unknown` intervals mean
  the evidence was insufficient, not that the stock is fine. `--universe`
  works only with `--replay`. Eligibility is not a trade signal.
- `--replay` output is historical as of `--now`. "SYNTHETIC DATA" means it is
  not NSE data: never present it as market prices.
- A replay dataset needs valid provenance in its `manifest.json`; a refusal
  (exit 2) names the problem. Report it; never edit or recreate a manifest by
  hand. `history prepare` refusing a provenance mismatch means a new dataset
  folder is needed, which is the user's decision.
- Live output carries "live upstox market-data read path last verified 2026-12-03 ... (9.2); that is a
  past result, not a current health check". Never report it as current health: run `md-health`
  for that. `status` shows the record as `market_data.live_verification` (null = unverified).
- `reference permissions` lists the user's data-permission records (read only).
  `reference sources` shows each universe source as `permitted` or `paused`.
  `universe refresh` failing with "paused" is expected until the user records a
  permission: report it and offer `universe import --file` with a file the user
  obtained. Never try another URL or route around the pause.
- `--reference DIR` (replay only) supplies point-in-time series and circuit
  limits. Read `trading_eligibility` circuit `basis` and `reason`: an F&O
  `dynamic_start_only` range is **not** a circuit limit; `circuit_unknown_*`
  means the stock is excluded by design. Synthetic reference data is labelled;
  never present it as NSE data.
- Live `quality`: the circuit check is unverified for F&O stocks (blocker B1).
  Say so whenever you report a live circuit result.
- Report every warning. Data is broker REST polling, not tick-by-tick.

## Never

- Never place, modify or cancel orders (no such command exists).
- Never compute indicators or prices yourself from the JSON; ask for a Python capability.
- Never treat stale or missing data as usable.
- Never create, edit, delete or infer a record in `config/data_permissions.json`,
  and never describe a permission as granted unless `reference permissions` shows
  it valid. Records come only from the user, with the user's evidence.
- Never download NSE or NSE Indices data, or any reference data, outside a
  command that checked a recorded permission. Never send email or contact data
  providers on the user's behalf.
- Never derive or estimate a circuit limit (from a previous close, a band % or
  an F&O starting range).

## Historical dataset (Stage 1.5)

- `python -m nse_trader acquire status` reads the versioned 1-minute dataset's
  progress, coverage and backtest eligibility (no network). `acquire verify`
  re-hashes every validated file. `mis show` reports the MIS file's freshness.
- Read the price basis from the manifest (`UPSTOX_SPLIT_BONUS_ADJUSTED_AS_OF_DOWNLOAD`):
  prices are not raw exchange prices; dividends and demergers are not adjusted.
- Only "backtest-eligible" sessions may feed research; downloaded is not validated,
  and validated is not eligible. The universe is current constituents (survivorship bias).
- Never run `acquire init` or `acquire run` (bulk download) unless the user asks;
  never edit files under `data/history/versions/` or `config/data_anomalies.json`
  without evidence; never use NSE MCP for bulk or stored data.
- Never treat MIS membership as short-selling permission or guaranteed leverage,
  or apply today's MIS file to a past session.
