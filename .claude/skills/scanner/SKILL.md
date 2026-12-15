---
name: scanner
description: >-
  Nifty 500 scanner over replay or synthetic data: top 10 gainers and losers,
  trending-up / trending-down / sideways lists, long and short candidates with
  every indicator, check and reason, and excluded stocks with reasons. Use when
  the user asks "run the scanner", "scan the replay", "which stocks are
  trending", "show long/short candidates", "why was X excluded". Live scanning
  is blocked until live market-data verification passes. Never places orders.
---

# scanner

Run from the project root (replay only; a live run is refused with exit 2):

```
python -m nse_trader synthetic generate --name demo --seed 7 --end 2026-11-27
python -m nse_trader scan --replay data/synthetic/demo --now "2026-11-27 12:00"
python -m nse_trader scan --replay data/synthetic/demo --now "2026-11-27 12:00" --symbols SYN-TREND-UP
python -m nse_trader scan --replay <dir> --now "<time>" --full       # include every per-stock record
python -m nse_trader replay-session --replay data/synthetic/demo    # every 5-min point 09:15-15:30, resumable
python -m nse_trader replay-session --replay <dir> --date 2026-11-27 --points --fresh
```

`replay-session` writes one file per decision point under `runtime/replays/`
and resumes after an interruption; rerunning gives the same `session_sha256`.
Exit 1 means some points were invalid scans (e.g. snapshot unavailable).

## How to read it

- `status` / exit code: `ok` (exit 0) or `degraded` (exit 1, `entries_allowed:
  false`, see `problems`). Never act on a degraded scan; report why. Outside
  the open session, on a non-verified trading day, or with too much bad data
  the scan is always degraded. Exit 2 with "invalid scan" means no usable
  snapshot at all. Candidates in a degraded scan are diagnostics only.
- `data_label` says what the data is. "SYNTHETIC DATA - not NSE market data"
  must be repeated whenever you report such a scan.
- `audit_status: identical_existing` means the same scan was already saved
  (duplicate run); nothing new was written.
- `top_gainers` / `top_losers`: ranking only. A rank is **not** a candidate;
  report `not_a_candidate_reason` for top movers that are not candidates.
- `trending_up` / `trending_down` / `sideways`: classifications of stocks with
  trusted data. Sideways means "no confirmed trend".
- `long_candidates` / `short_candidates`: stocks that matched every rule. Quote
  their `reasons`; the values are in `indicators`, `classification.rules_*`,
  `momentum.rules`, `trading_eligibility.checks`. Zero candidates is a normal,
  valid result: say so plainly, never loosen thresholds to find some.
- Long and short are decided separately (`side_eligibility`, and
  `long_eligibility` / `short_eligibility` on excluded stocks). MIS,
  surveillance, short selling (shorts only), series and corporate actions fail
  closed: UNKNOWN, UNVERIFIED and BLOCKED reject; VERIFIED and RESTRICTED pass.
  Real data has no source for them, so every real stock is rejected; say that
  plainly and quote the failed control, its source and data time. Never treat
  a candidate as permission to trade or short sell.
- `excluded`: every non-candidate with its `stages` and `reasons`. Answer "why
  was X excluded" from these reasons only.
- `audit_file` holds the full scan, the exact config and its hash, and the
  dataset identity. Cite it when reporting a scan.
- "SYNTHETIC DATA" warnings: not NSE prices; never present them as market data.
- With `--reference DIR`: each stock has a `reference` block, and the circuit
  check has `basis` / `reason`. `fixed_published` and `dynamic_flex_complete`
  are known limits. Everything else, including an F&O `dynamic_start_only`
  starting range and any session before 2024-07-08, is unknown and excluded by
  design. "SYNTHETIC REFERENCE DATA" must be repeated when reported.

## Never

- Never call a candidate a trade, a buy/sell signal or a recommendation, and
  never claim or imply the rules are profitable.
- Never say a short candidate can be shorted.
- Never compute or re-rank anything yourself; never change `config/scanner*.json`
  thresholds to produce candidates.
- Never try to bypass the live-scanning block (it also waits on blocker B1,
  live F&O circuit limits).
- Never treat an F&O starting range as a circuit limit, and never estimate a
  missing limit.
