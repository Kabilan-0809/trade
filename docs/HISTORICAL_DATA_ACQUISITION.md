# Historical data acquisition and versioned storage (Stage 1.5)

Date: 2026-12-03 (IST). Dataset version: `upstox-v3-1m-v001`
(`data/history/versions/upstox-v3-1m-v001/`). Private local research only
(Upstox API usage policy): no redistribution or public display. Paper mode,
no orders, live scanning blocked, no backtester.

All numbers in the generated sections come from `python -m nse_trader acquire
status` and `tools/acquisition_report.py` (Python); none are typed by hand.

---

## 0. What was built

| piece | where |
| --- | --- |
| Versioned dataset folders on the existing `HistoryCache` (monthly shards, immutable manifest, append-only journal, raw responses, derived 5m/15m) | `nse_trader/marketdata/datasets.py`, `nse_trader/marketdata/history.py` |
| Acquisition: plan, volume-basis test, init, resumable run, status, verify | `nse_trader/acquisition.py`, `python -m nse_trader acquire …` |
| Anomaly register (quarantine, identity validity, unresolved corporate actions, gap rule) | `config/data_anomalies.json` |
| Upstox MIS / suspended files as restriction facts | `nse_trader/brokers/upstox/mis.py`, `scanner/restrictions.py` (`mis_from_file`), `python -m nse_trader mis …` |
| UI: acquisition and MIS panels on System Health | `ui/web/src/components/Acquisition.tsx`, `/api/system/acquisition`, `/api/system/mis` |
| Live end-to-end and resume test | `tools/acquisition_e2e.py` → `runtime/acquisition/e2e-report-20261203-2021.json` |
| Report generator | `tools/acquisition_report.py` → `runtime/acquisition/report-*.json` and the generated sections below |

### 0.1 Storage layout and rules

```
data/history/versions/upstox-v3-1m-v001/
  manifest.json                    immutable, checksummed (manifest_sha256)
  journal.jsonl                    append-only: run_start, probe, unit, run_end
  months/<YYYY-MM>/1m/<key>.json   HistoryCache shard, one instrument-month
  months/<YYYY-MM>/5m|15m/...      derived from the stored 1m bars
  1d/<key>.json                    daily bars of the listing probe
  raw/<YYYY-MM>/<key>.<sha12>.json.gz   rows exactly as returned (write-once)
```

- **Never silently overwritten.** Each shard uses the HistoryCache merge rules. Re-downloading identical data is "unchanged". Different data for a complete session is a "conflict": the stored data is kept and the unit becomes `validation_failed`. A new download or a changed adjustment basis gets a new version folder (`acquire init` → `-v002`); a folder is never reused.
- **Complete means validated.** A unit (instrument, month) is done only when its latest journal record is `validated` and its files still have the recorded sizes. `validated` requires all of:
  - the shard is re-read with its per-session and file checksums;
  - 5m and 15m are derived from the re-read 1m bars;
  - every session passes the alignment and volume-conservation checks;
  - there are no conflicts and no unparseable or conflicting duplicate rows.
- **A failed request is never complete.** It writes a `failed` record (code, HTTP status, error) and no shard, and the next run retries it.
- **Resume.** Each run replays the journal and skips done units. A torn last journal line is ignored, and the unit it described is redone; this was tested.
- **Checksums.** Every unit record holds the sha256 of each shard file and of the raw response. `acquire verify` re-hashes every validated file and prints a dataset checksum: sha256 over the sorted `file:sha256` lines.

### 0.2 Manifest fields

Each manifest records:
- provider and API version, and the API path;
- the canonical interval and the derived intervals with their derivation rule;
- the requested range;
- `price_basis` and its detail;
- `volume_basis`, with its evidence file and sha256;
- the corporate-action adjustment status;
- the universe source, sha256, basis (`CURRENT_CONSTITUENTS_AS_OF_2026-12-03`) and survivorship statement, plus a `point_in_time_membership` slot (null) for a future dated source;
- every instrument's symbol, kind, ISIN, instrument key, series and identity validity;
- the reference instrument;
- the client limits and backoff;
- the anomaly file's sha256;
- the permitted use.

Per unit, the journal records:
- requested from/to dates and retrieval (basis) date;
- request count, raw response sha256 and row statistics: duplicates, conflicting duplicates, non-IST offsets, rows outside the requested range;
- merge actions;
- received and expected candles, missing minutes and missing sessions;
- for each session: status, bars on the grid, bars in total, expected, missing, first open and last close, problems, and the closing-window flag;
- the derived checks and the file checksums.

---

## 1. Acquisition plan (shown before downloading)

`python -m nse_trader acquire plan` (2026-12-03 20:13 IST):

| item | value |
| --- | --- |
| disk free | 159.7 GB of 510.7 GB |
| instruments | 504 (501 current Nifty 500 constituents + Nifty 50, Nifty Bank, Nifty 500) |
| range | 2022-01-01 → 2026-12-02 (60 months; the last complete session before the download day) |
| requests, upper bound | 30,741 (one per instrument-month + one listing probe per stock; months before a stock's first daily bar are skipped) |
| client limits | 10/s, 250/min, 1,600/30 min (80 % of Upstox's binding 2,000/30 min; well inside 50/s and 500/min) |
| time at the limits | 9.6 h of requests |
| storage estimate | 19.7 GB (1m shards + derived 5m/15m + gzip raw), measured 52.8 bytes per stored bar |
| retries | bounded exponential backoff 2, 4, 8, 16 s, 5 attempts, on 429 / 5xx / network errors; no retry on 4xx |
| stops | token invalid (UDAPI100050 / 401) or static-IP error (UDAPI1221); 5 consecutive failures; 10 minutes before a STANDARD token's 03:30 IST expiry (ANALYTICS: only if its expiry date is declared) |

Order:
1. The Nifty 50 reference, month by month. Its sessions define each stock's expected sessions and candles: 375 on a regular session (including one with extra out-of-session index bars), the index's own count on a weekend or Muhurat session.
2. The other two indices.
3. Each stock in turn: a daily "listing probe" from 2021-12-01 gives its first available date, then one request per month from that date.

A finished stock is usable while the others are pending.

### 1.1 Small end-to-end and resume test (live, before the full download)

`tools/acquisition_e2e.py` used a separate scratch version (`runtime/acquisition/e2e/e2e-v001`, not the canonical dataset). It covered RELIANCE, HEGRAPHITE, GLAXO and the 3 indices, 2026-09-01..2026-12-02:

| run | result |
| --- | --- |
| first | stopped by the request budget after 14 requests, with 13 units validated (a simulated interruption) |
| resume | 11 requests; skipped the 13 done units and validated 9 more; no repeated request |
| third | 0 requests (nothing left) |

All file checksums matched. HEGRAPHITE started at 2026-11-27, its first daily bar and its identity validity start. RELIANCE showed 33 closing-window sessions; GLAXO showed none. Result: **passed**.

The full run was also restarted once deliberately (to deploy a faster store path). The process was killed mid-run. The restart skipped every validated unit and left no partial files.

---

## 2. Price and volume adjustment findings

**Price basis: `UPSTOX_SPLIT_BONUS_ADJUSTED_AS_OF_DOWNLOAD`**, recorded in the manifest. The pilot established it: 4 of 4 split/bonus events were back-adjusted in daily, 1m, 5m and 15m data, and dividends and demergers were not adjusted. The prices are therefore not raw exchange prices, and the adjustment is tied to the retrieval date. Each unit records its retrieval date. A stock whose units come from more than one retrieval date is not backtest-eligible until checked, because a split between the two dates would mix bases.

**Volume basis, investigated separately before downloading** (`acquire volume-basis`, live, `runtime/acquisition/volume-basis-20261203-2018.json`). Method:
- Take the median volume and median traded value (close × volume) of the 20 sessions before and the 20 sessions from each ex-date.
- If volume were not adjusted while prices are, the before/after ratio would be near the price factor. If both are adjusted, it is near 1.
- Run the test on daily bars and on 1-minute volume summed per session.

| event | factor | daily traded-value ratio | daily volume ratio | 1m volume ratio | 1m ÷ daily volume (median) | verdict |
| --- | --- | --- | --- | --- | --- | --- |
| RELIANCE bonus 1:1, 2024-10-28 | 0.5 | 1.465 | 1.365 | 1.387 | 0.992 | adjusted |
| HDFCBANK bonus 1:1, 2025-08-26 | 0.5 | 0.867 | 0.843 | 0.843 | 1.000 | adjusted |
| DRREDDY split 5:1, 2024-10-28 | 0.2 | 1.179 | 1.118 | 1.118 | 0.997 | adjusted |
| BAJFINANCE split 1:2 + bonus 4:1, 2025-06-16 | 0.1 | 1.183 | 1.195 | 1.195 | 1.000 | adjusted |

**Result: volume is split/bonus-adjusted on the same basis as OHLC**: 12 of 12 tests agree. The 1-minute volume sums to 96-100 % of the daily volume, so the two intervals share one basis. This is recorded separately in the manifest (`volume_basis.classification`), with the evidence file's hash. The rule is that all tests on all events must agree; otherwise the classification would be `UNKNOWN`. The strongest evidence is the BAJFINANCE and DRREDDY events: unadjusted volume would give ratios near 0.1 and 0.2, not 1.2 and 1.1. The 0.5-factor events are weaker evidence on their own, because liquidity varies by ±40 %.

---

## 3. Results

### 3.1 Totals (items 1, 3 and 4 of the brief)

<!-- generated:totals:start -->
Generated 2026-12-03T20:37:27+05:30 from `upstox-v3-1m-v001` by `tools/acquisition_report.py` (JSON: `runtime/acquisition/report-20261203-2037.json`).

| measure | value |
| --- | --- |
| instruments in the version | 504 (501 stocks + 3 indices) |
| complete / in progress / pending | 29 / 1 / 474 |
| probe failed / no data in range | 0 / 0 |
| units (instrument-months) downloaded / validated / validation failed | 1,542 / 1,542 / 0 |
| units whose latest request failed | 0 |
| API requests (candle + listing probe) | 1,569 in 2 run(s) |
| download time (sum of runs) | 0.24 h |
| failed requests (all records) | 0 |
| 1m candles received / expected | 11,652,286 / 11,668,640 |
| missing minutes (in sessions with data) | 17,014 |
| sessions downloaded / backtest-eligible | 31,235 / 30,736 |
| sessions with the closing-window pattern | 363 |
| storage (version folder, incl. raw responses and derived 5m/15m) | 0.88 GB |
<!-- generated:totals:end -->

### 3.2 Listing and availability dates

The data is not assumed to start in January 2022 for every symbol. Each stock's first daily bar comes from its listing probe, and requests start there.

<!-- generated:listing:start -->
7 instruments have a first daily bar after 2022-01-03 (listed or re-identified later): AADHARHFC 2024-05-15, ABDL 2024-07-02, ACMESOLAR 2024-11-13, AEGISVOPAK 2025-06-02, AETHER 2022-06-03, AFCONS 2024-11-04, AIIL 2024-04-23.
<!-- generated:listing:end -->

### 3.3 Missing data, validation failures and exclusions (item 5)

Missing minutes are preserved, never filled. A 5m or 15m bucket built from fewer minutes than its length is listed as partial in the session's derivation record. A bucket with no 1-minute bar has no derived bar.

<!-- generated:exclusions:start -->
| reason a session is not backtest-eligible | sessions |
| --- | --- |
| session invalid | 499 |
| validation problems | 499 |

Index sessions marked invalid, by first problem:

- NIFTY 50: 15 ×89, bars on a weekend ×5, special session (not a regular session) ×2, 19 ×1, 18 ×1
- NIFTY 500: 15 ×90, bars on a weekend ×5, special session (not a regular session) ×2, 19 ×1, 18 ×1
- NIFTY BANK: 15 ×89, bars on a weekend ×5, special session (not a regular session) ×2, 09 ×1, 19 ×1, 18 ×1

Stock sessions marked invalid (date, first problem: stock count):

- 2022-10-24 19:14: off grid or outside session: 20
- 2023-11-12 bars on a weekend: 20
- 2024-01-20 bars on a weekend: 20
- 2024-03-02 bars on a weekend: 20
- 2024-05-18 bars on a weekend: 22
- 2024-06-25 09:15: invalid OHLC/volume: 1
- 2024-11-01 18:59: off grid or outside session: 23
- 2025-02-01 bars on a weekend: 25
- 2026-02-01 special session (not a regular session): 26
- 2026-11-08 special session (not a regular session): 26

Unexplained gaps > 20 % (first 40 of 0):


Failed requests (latest 20):

- none
<!-- generated:exclusions:end -->

Notes:
- **Index sessions with out-of-session bars.** On many 2022-2023 sessions the Upstox index series contains extra bars outside 09:15-15:29 (09:07, 15:30, 15:31; 15:59 on a few days). The validator keeps its rule (off-grid bars make the session invalid), so those index sessions are stored unchanged and are not backtest-eligible. Their on-grid bars are complete. Stocks do not show this.
- **Weekend and Muhurat sessions.**
  - Weekend sessions (e.g. special Saturday sessions) are stored and marked invalid: the 2022-2025 holiday calendar is not verified, and they are not regular sessions.
  - Muhurat sessions before 2025 fall in the evening, outside the 09:15 grid, and are also stored and invalid.
  - The 2026-11-08 Muhurat session is a calendar special session.

### 3.4 Coverage per symbol (item 2)

<!-- generated:coverage:start -->
| symbol | state | first daily bar | first · last 1m session | sessions | eligible | candles received / expected | missing min | missing sessions | closing-window | pending months |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| NIFTY 50 (index) | complete | — | 2022-01-03 · 2026-12-02 | 1,219 | 1,121 | 455,237 / 455,335 | 322 | 0 | 0 | — |
| NIFTY 500 (index) | complete | — | 2022-01-03 · 2026-12-02 | 1,219 | 1,120 | 455,185 / 455,335 | 369 | 0 | 0 | — |
| NIFTY BANK (index) | complete | — | 2022-01-03 · 2026-12-02 | 1,219 | 1,120 | 455,183 / 455,335 | 369 | 0 | 0 | — |
| 360ONE | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 452,197 / 455,335 | 3,138 | 0 | 45 | — |
| AADHARHFC | complete | 2024-05-15 | 2024-05-15 · 2026-12-02 | 634 | 629 | 236,511 / 236,860 | 349 | 0 | 0 | — |
| AARTIIND | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,966 / 455,335 | 369 | 0 | 0 | — |
| AAVAS | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,981 / 455,335 | 354 | 0 | 0 | — |
| ABB | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,998 / 455,335 | 337 | 0 | 45 | — |
| ABBOTINDIA | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,991 / 455,335 | 344 | 0 | 0 | — |
| ABCAPITAL | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,209 | 454,999 / 455,335 | 336 | 0 | 45 | — |
| ABDL | complete | 2024-07-02 | 2024-07-02 · 2026-12-02 | 601 | 597 | 224,405 / 224,755 | 350 | 0 | 0 | — |
| ABREL | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,781 / 455,335 | 554 | 0 | 0 | — |
| ABSLAMC | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,423 / 455,335 | 912 | 0 | 0 | — |
| ACC | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,999 / 455,335 | 336 | 0 | 0 | — |
| ACE | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,768 / 455,335 | 567 | 0 | 0 | — |
| ACMESOLAR | complete | 2024-11-13 | 2024-11-13 · 2026-12-02 | 508 | 505 | 189,858 / 190,195 | 337 | 0 | 0 | — |
| ACUTAAS | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,391 / 455,335 | 944 | 0 | 3 | — |
| ADANIENSOL | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,972 / 455,335 | 363 | 0 | 45 | — |
| ADANIENT | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,999 / 455,335 | 336 | 0 | 45 | — |
| ADANIGREEN | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,993 / 455,335 | 342 | 0 | 45 | — |
| ADANIPORTS | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,999 / 455,335 | 336 | 0 | 45 | — |
| ADANIPOWER | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,993 / 455,335 | 342 | 0 | 45 | — |
| AEGISLOG | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,959 / 455,335 | 376 | 0 | 0 | — |
| AEGISVOPAK | complete | 2025-06-02 | 2025-06-02 · 2026-12-02 | 374 | 372 | 139,585 / 139,945 | 360 | 0 | 0 | — |
| AETHER | complete | 2022-06-03 | 2022-06-03 · 2026-12-02 | 1,116 | 1,107 | 415,692 / 416,710 | 1,018 | 0 | 0 | — |
| AFCONS | complete | 2024-11-04 | 2024-11-04 · 2026-12-02 | 515 | 512 | 192,479 / 192,820 | 341 | 0 | 0 | — |
| AFFLE | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,992 / 455,335 | 343 | 0 | 0 | — |
| AIAENG | complete | 2022-01-03 | 2022-01-03 · 2026-12-02 | 1,219 | 1,210 | 454,037 / 455,335 | 1,298 | 0 | 0 | — |
| AIIL | complete | 2024-04-23 | 2024-04-23 · 2026-12-02 | 649 | 644 | 241,214 / 242,485 | 1,271 | 0 | 0 | — |
| AJANTPHARM | in_progress | 2022-01-03 | 2022-01-03 · 2022-01-31 | 20 | 20 | 7,499 / 7,500 | 1 | 0 | 0 | 2022-02…2026-12 |
| ALKEM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| AMBER | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| AMBUJACEM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ANANDRATHI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ANANTRAJ | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ANGELONE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ANTHEM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ANURAS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| APARINDS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| APLAPOLLO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| APOLLOHOSP | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| APOLLOTYRE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| APTUS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ARE&M | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ASAHIINDIA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ASHOKLEY | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ASIANPAINT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ASTERDM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ASTRAL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ATGL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ATHERENERG | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ATUL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| AUBANK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| AUROPHARMA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| AVANTIFEED | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| AWL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| AXISBANK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| AZAD | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BAGMANE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BAJAJ-AUTO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BAJAJFINSV | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BAJAJHFL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BAJAJHLDNG | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BAJFINANCE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BALKRISIND | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BALRAMCHIN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BANDHANBNK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BANKBARODA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BANKINDIA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BATAINDIA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BBOX | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BDL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BEL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BELRISE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BEML | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BERGEPAINT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BHARATCOAL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BHARATFORG | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BHARTIARTL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BHARTIHEXA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BHEL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BIOCON | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BIRET | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BLS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BLUESTARCO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BOSCHLTD | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BPCL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BRIGADE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BRITANNIA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BSE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| BSOFT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CAMS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CANBK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CANFINHOME | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CANHLIFE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CAPLIPOINT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CARBORUNIV | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CARTRADE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CASTROLIND | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CCL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CDSL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CEATLTD | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CEMPRO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CENTRALBK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CESC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CGCL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CGPOWER | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CHAMBLFERT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CHENNPETRO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CHOICEIN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CHOLAFIN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CHOLAHLDNG | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CIEINDIA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CIPLA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CLEAN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CLEANMAX | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CMPDI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| COALINDIA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| COCHINSHIP | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| COFORGE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| COHANCE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| COLPAL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CONCOR | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CONCORDBIO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| COROMANDEL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CPPLUS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CRAFTSMAN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CREDITACC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CRISIL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CROMPTON | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CUB | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CUMMINSIND | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CUPID | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| CYIENT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| DABUR | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| DALBHARAT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| DATAPATTNS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| DEEPAKFERT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| DEEPAKNTR | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| DELHIVERY | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| DEVYANI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| DIVISLAB | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| DIXON | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| DLF | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| DMART | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| DOMS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| DRREDDY | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ECLERX | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| EICHERMOT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| EIDPARRY | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| EIHOTEL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ELECON | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ELGIEQUIP | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| EMAMILTD | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| EMBASSY | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| EMCURE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| EMMVEE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ENDURANCE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ENGINERSIN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ENRIN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ESCORTS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ETERNAL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| EXIDEIND | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| FACT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| FEDERALBNK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| FINCABLES | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| FIRSTCRY | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| FIVESTAR | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| FLUOROCHEM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| FORCEMOT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| FORTIS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| FRACTAL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| FSL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GABRIEL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GAIL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GALLANTT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GESHIP | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GICRE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GILLETTE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GLAND | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GLAXO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GLENMARK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GMDCLTD | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GMRAIRPORT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GODFRYPHLP | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GODREJCP | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GODREJIND | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GODREJPROP | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GPIL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GRANULES | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GRAPHITE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GRASIM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GRAVITA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GROWW | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GRSE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| GVT&D | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HAL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HAVELLS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HBLENGINE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HCLTECH | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HDBFS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HDFCAMC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HDFCBANK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HDFCLIFE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HEGAM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HEGRAPHITE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HEROMOTOCO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HEXT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HFCL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HINDALCO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HINDCOPPER | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HINDPETRO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HINDUNILVR | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HINDZINC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HOMEFIRST | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HONASA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HONAUT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HSCL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HUDCO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| HYUNDAI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ICICIAMC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ICICIBANK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ICICIGI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ICICILIFE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IDBI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IDEA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IDFCFIRSTB | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IEX | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IFCI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IGIL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IGL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IIFL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IKS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| INDHOTEL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| INDIACEM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| INDIAMART | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| INDIANB | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| INDIGO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| INDUSINDBK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| INDUSTOWER | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| INFY | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| INOXINDIA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| INOXWIND | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| INTELLECT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IOB | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IOC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IPCALAB | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IRB | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IRCON | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IRCTC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IREDA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| IRFC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ITC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ITCHOTELS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ITI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| J&KBANK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JAINREC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JBMA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JINDALSAW | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JINDALSTEL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JIOFIN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JKCEMENT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JKTYRE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JMFINANCIL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JPPOWER | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JSL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JSWCEMENT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JSWENERGY | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JSWINFRA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JSWSTEEL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JUBLFOOD | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JUBLINGREA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JWL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| JYOTICNC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KAJARIACER | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KALYANKJIL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KARURVYSYA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KAYNES | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KEC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KEI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KFINTECH | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KIMS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KIRLOSBROS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KIRLOSENG | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KOTAKBANK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KPIL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KPITTECH | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KPRMILL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| KSB | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LALPATHLAB | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LAURUSLABS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LEMONTREE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LENSKART | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LGEINDIA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LICHSGFIN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LICI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LINDEINDIA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LLOYDSME | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LODHA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LTF | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LTFOODS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LTM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LTTS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| LUPIN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| M&M | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| M&MFIN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MAHABANK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MANAPPURAM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MANKIND | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MARICO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MARUTI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MAXHEALTH | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MAZDOCK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MCX | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MEDANTA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MEESHO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MFSL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MGL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MINDACORP | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MMTC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MOTHERSON | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MOTILALOFS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MPHASIS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MRF | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MRPL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MSUMI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MTARTECH | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| MUTHOOTFIN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NAM-INDIA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NATCOPHARM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NATIONALUM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NAUKRI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NAVA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NAVINFLUOR | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NBCC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NCC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NESTLEIND | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NETWEB | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NEULANDLAB | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NH | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NHPC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NIACL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NLCINDIA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NMDC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NSLNISP | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NTPC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NTPCGREEN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NUVAMA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NUVOCO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| NYKAA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| OBEROIRLTY | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| OFSS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| OIL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| OLAELEC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| OLECTRA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ONESOURCE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ONGC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PAGEIND | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PARADEEP | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PATANJALI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PAYTM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PCBL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PERSISTENT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PETRONET | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PFC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PFOCUS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PGEL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PHOENIXLTD | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PIDILITIND | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PIIND | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PINELABS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PIRAMALFIN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PNB | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PNBHOUSING | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| POLICYBZR | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| POLYCAB | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| POLYMED | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| POONAWALLA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| POWERGRID | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| POWERINDIA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PPLPHARMA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PREMIERENE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PRESTIGE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PRIVISCL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PTCIL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PVRINOX | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| PWL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| RADICO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| RAILTEL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| RAINBOW | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| RAMCOCEM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| RBLBANK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| RECLTD | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| REDINGTON | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| RELIANCE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| RHIM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| RITES | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| RKFORGE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| RPOWER | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| RRKABEL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| RUBICON | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| RVNL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SAGILITY | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SAIL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SAILIFE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SAMMAANCAP | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SANSERA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SARDAEN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SBICARD | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SBILIFE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SBIN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SCHAEFFLER | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SCHNEIDER | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SCI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SHREECEM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SHRIPISTON | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SHRIRAMFIN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SHYAMMETL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SIEMENS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SIGNATURE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SJVN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SOBHA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SOLARINDS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SONACOMS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SRF | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| STARHEALTH | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| STLTECH | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SUMICHEM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SUNDARMFIN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SUNPHARMA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SUNTV | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SUPREMEIND | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SUZLON | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SWANCORP | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SWIGGY | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SYNGENE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| SYRMA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TARIL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TATACAP | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TATACHEM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TATACOMM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TATACONSUM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TATAELXSI | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TATAINVEST | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TATAPOWER | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TATASTEEL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TATATECH | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TBOTEK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TCS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TDPOWERSYS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TECHM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TECHNOE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TEGA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TEJASNET | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TENNIND | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| THANGAMAYL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| THERMAX | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TIINDIA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TIMKEN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TITAGARH | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TITAN | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TMCV | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TMPV | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TORNTPHARM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TORNTPOWER | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TRENT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TRIDENT | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TRITURBINE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TTML | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| TVSMOTOR | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| UBL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| UCOBANK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ULTRACEMCO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| UNIONBANK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| UNITDSPR | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| UNOMINDA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| UPL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| URBANCO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| USHAMART | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| UTIAMC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| VAML | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| VBL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| VEDL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| VEDPOWER | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| VIJAYA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| VISL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| VMM | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| VOGL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| VOLTAS | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| VTL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| WAAREEENER | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| WELCORP | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| WELSPUNLIV | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| WHIRLPOOL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| WIPRO | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| WOCKPHARMA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| YESBANK | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ZEEL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ZENSARTECH | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ZENTEC | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ZFCVINDIA | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ZYDUSLIFE | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
| ZYDUSWELL | pending | — | — · — | 0 | 0 | 0 / 0 | 0 | 0 | 0 | — |
<!-- generated:coverage:end -->

---

## 4. Corporate-action and anomaly handling

From `config/data_anomalies.json`. These entries are data; adding or removing one needs evidence.

| item | treatment |
| --- | --- |
| VEDL daily bars ₹20 above 1m bars (2022-01, 2023-07) | **quarantined** (1d, whole range): daily VEDL bars are stored but never eligible; 1m bars unaffected |
| DRREDDY 2024-10-17 (Upstox 5m/15m volume = 2 × 1m) | **quarantined** in 1m, 5m, 15m and 1d. Our 5m/15m are derived from 1m, so they cannot reproduce the provider's doubling, but which volume is right is unknown |
| HEGRAPHITE new ISIN INE0Y9J01020 from 2026-11-27 | identity validity recorded in the manifest (`identity_valid_from`). Requests start there. The old ISIN INE545A01024 (now HEGAM) is not merged, and HEGAM is downloaded under its own identity |
| RELIANCE demerger 2023-07-20, ITC demerger 2025-01-06, VEDL restructuring 2026-04-30, RELIANCE dividend 2025-08-14, VEDL dividend 2025-08-26 | ex-date sessions marked **unresolved corporate action**, not eligible |
| any session whose first 1m open is more than 20 % from the previous session's last close | **unexplained gap**, not eligible, listed as an exception |
| dividends and demergers in general | **not adjusted**, and their ex-dates are unknown for most stocks (no permitted bulk corporate-action source). Gaps below 20 % are not detected. This is a remaining limitation (section 7) |

Instrument identity: the manifest takes each stock's ISIN and key from the current universe mapping. Validity periods are unknown except where recorded (HEGRAPHITE). A later identity change gives a different key and ISIN, so it can never be merged silently into an existing shard. `manifest_body` refuses an identity record that disagrees with the universe mapping.

---

## 5. Closing-auction investigation (item 7)

**Official documentation.** A SEBI circular titled "Review of certain aspects of the Closing Auction Session, market timings and settlement methodology for derivatives contracts" exists (15 October 2026, HO/47/11/11(3)2025-MRD-POD2/I/23843/2026, sebi.gov.in listing). Neither its text nor any NSE circular could be read:
- the SEBI page returned only its title and number;
- nseindia.com timed out.

Secondary sources describe a Closing Auction Session for F&O stocks from 2026-08-03: continuous trading ends at 15:15, then an auction runs to about 15:35. They cite an NSE circular NSE/CMTR/73362 of 18 March 2026 and a SEBI circular of 16 January 2026, but they disagree on details and the citations are not verified. **The session rules are therefore not verified against official documentation.**

**What the data shows:**

<!-- generated:closing:start -->
- Sessions flagged: 363, in 9 stocks; first flagged session 2026-08-03.
- Completed stocks: 26; of these `cas_eligible` in the current BOD file: 9, flagged at least once: 9.
- Flagged but not `cas_eligible`: none.
- `cas_eligible` but never flagged: none.

| month | flagged stock-sessions | stock-sessions with data |
| --- | --- | --- |
| 2026-08 | 96 | 546 |
| 2026-09 | 88 | 546 |
| 2026-10 | 80 | 520 |
| 2026-11 | 99 | 520 |
<!-- generated:closing:end -->

The flag rule (`datasets.closing_window`) requires all four of:
- all 14 one-minute bars from 15:15 to 15:28 present, flat and with zero volume;
- a traded 15:29 bar;
- at most 5 zero-volume bars between 14:45 and 15:14, so an illiquid stock's idle minutes are not mistaken for the pattern.

**Treatment until verified:**
- Flagged sessions carry `closing_window` in their 1m annotations and their 5m/15m derivation records, and are counted in the status.
- Those bars are not ordinary continuous-market data. The 15:29 bar is not a continuous-trading bar, and the 15:15-15:28 bars are not tradable prices.
- The session's earlier bars remain eligible. Any later strategy work must treat 15:15-15:29 on flagged sessions as non-continuous.

---

## 6. MIS integration findings (item 8)

**Official schema and meaning**, from the Upstox instruments documentation, read 2026-12-03:
- The file is "the list of instruments that are available for Margin Intraday Square-off (MIS) on Upstox", and the announcement calls it "every instrument approved for MIS trading".
- Fields:
  - `intraday_margin`: "Percentage of LTP at which you can buy the stock for intraday trades";
  - `intraday_leverage`: "Factor by which your trading capacity is increased for intraday trades".
- Instrument files "undergo daily refresh at around 6 AM". The MIS file's own timing is not documented; it was observed at 08:30 IST on 2026-12-03.
- There is no short-selling field. `cas_eligible` is documented in the equity (BOD) schema as Closing Auction Session participation, not as MIS.
- Same-day validity is not stated explicitly.

**Integration.** `mis refresh` stores the file with a fetch record: sha256, Last-Modified, ETag, fetched_at and row count. `mis_from_file` gives the `mis` restriction control:

| situation | state |
| --- | --- |
| live, file published and fetched today (IST), stock present with the same key, exchange token and ISIN as the BOD file | VERIFIED: "current day only"; margin and leverage reported as broker terms, not a guarantee; short selling not inferred |
| stock not in the file | UNKNOWN (absence is not proof of ineligibility) |
| file published or fetched on another day | UNVERIFIED (stale) |
| key present but token or ISIN differs | UNVERIFIED |
| replay or any past session | UNKNOWN: today's file is never applied retrospectively |
| file missing or not matching its fetch record | UNKNOWN (unavailable) |

Live on 2026-12-03 at 20:24 IST: the file was published at 08:30 IST, so it was FRESH. 481 members were VERIFIED and 20 were UNKNOWN (not in the file): ABDL, AEGISVOPAK, BAGMANE, BAJAJHFL, BIRET, CEMPRO, CPPLUS, EMBASSY, EMCURE, EMMVEE, HEGAM, HEGRAPHITE, HFCL, ICICIAMC, IGIL, LGEINDIA, STLTECH, TATACAP, THANGAMAYL, VISL. Every member's margin is 20 and leverage 5.

**Suspended instruments** are matched by segment + exchange token from the BOD file, never by instrument key alone; several suspended rows of other series share an equity's key. Result: no member is suspended.

**Not changed:**
- The scan does not consume `mis_from_file`; live-scan restrictions are unchanged, and live scanning stays blocked.
- MIS presence is not short-selling permission.
- The MIS file has no history, so no MIS state exists for any past session in the dataset.

---

## 7. Remaining limitations (item 9)

- **Survivorship bias.** The universe is the current Nifty 500 (as of 2026-12-03) applied to all history:
  - stocks that left the index or were delisted are absent;
  - current members appear before they joined the index;
  - recently listed stocks have short histories.
  The manifest records `CURRENT_CONSTITUENTS_AS_OF_2026-12-03`; `point_in_time_membership` is null until a reliable dated membership source is agreed.
- **History is per ISIN, not per company.** Old ISINs (pre-split, pre-restructuring) are not reachable as separate series. HEGRAPHITE has only 4 sessions.
- **Adjustment basis tied to retrieval date.**
  - A split or bonus after the download makes every earlier price in this version stale relative to a new download, which would be a new version.
  - Units of one stock retrieved on different dates are not eligible until checked.
- **Dividends and demergers are not adjusted.** Their ex-dates are known only for the few events in the anomaly register, and gaps below 20 % are not detected.
- **Closing-window sessions** are flagged but the auction rules are unverified.
- **2022-2025 holiday calendar unverified.** Expected sessions come from the Nifty 50 index's own Upstox bars, not from an NSE calendar.
- **Index series** contain out-of-session bars on many 2022-2023 sessions; those index sessions are not eligible as stored.
- **Missing minutes** are real gaps in the Upstox data. Upstox emits zero-volume bars for no-trade minutes, so a missing minute is not "no trade". They are preserved, not filled.
- **No transaction costs, slippage, MIS history, surveillance history or short-selling history** exist in the dataset.

---

## 8. Is the dataset suitable for a restricted research backtest? (item 10)

<!-- conclusion -->
See the final section, written after the download stopped.
