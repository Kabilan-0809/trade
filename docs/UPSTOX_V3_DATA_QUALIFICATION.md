# Upstox V3 historical data qualification (Stage 1.4)

Date: 2026-12-03, 19:43-19:52 IST (after the close). Engine v0.10.0.
**This is a 20-stock pilot. It is not evidence of Nifty 500 readiness.**

## Evidence files

- **Pilot report:** `runtime/qualification/upstox-v3-pilot-20261203-1943.json`.
  - It contains every statistic, every probe answer and the full request log.
  - Raw candles were analysed in memory and **not stored**.
- **Follow-up diagnostics:**
  - `runtime/qualification/diagnostics-20261203-1949.json`
  - `runtime/qualification/diagnostics-20261203-1951.json`
  - The script is `tools/qualification_diagnostics.py`.
- **Commands:**
  - `python -m nse_trader qualify plan` estimates the requests, with no network.
  - `qualify run` runs the pilot.
  - `qualify show` shows the latest report and the full-download estimate.
  - The pilot is defined in `config/qualification_pilot.json`.
- **UI:** System Health → "Historical data coverage · Upstox V3 pilot". Screenshot: `ui/docs/screenshots/health-historical-coverage.png`.

Scope:
- NSE cash equities and NSE indices.
- Intraday long and short.
- F&O out of scope.
- No live scanning and no orders.
- NSE MCP was not used in this stage. The raw NSE values used below were recorded in SYSTEM_CAPABILITIES 5.6 on 2026-12-03.

---

## 0. Existing implementation and documentation (inspected first)

### 0.1 The adapter

- V3 historical candles were already implemented in `nse_trader/brokers/upstox/marketdata.py`, using `/v3/historical-candle/...` for minutes and for days.
- The only code change here: `candle_rows()` makes exactly one request and returns the raw rows.
  - The existing parsers now use it.
  - The existing parsers silently sort and de-duplicate, so the pilot needs the raw rows to see duplicates, order and offsets.
- No parallel system was built.
  - Requests go through the existing client: rate limiter, retry with backoff, and the token never logged.
  - The pilot ran with a stricter client limit of 5/s, 200/min and 1,500/30 min.

### 0.2 Official documentation (read 2026-12-03)

**V3 historical-candle page** (`/v3/historical-candle/:key/:unit/:interval/:to/:from`):

| Unit | Intervals | Available from | Max per request |
| --- | --- | --- | --- |
| minutes | 1-300 | January 2022 | 1 month (1-15 min), 1 quarter (> 15 min) |
| hours | 1-5 | January 2022 | 1 quarter |
| days | 1 | January 2000 | 1 decade |
| weeks, months | 1 | January 2000 | no limit |

- Rows are `[timestamp, open, high, low, close, volume, oi]`.
- **The page says nothing about corporate-action adjustment.**
- Error codes listed: UDAPI1021, UDAPI1022, UDAPI100011, UDAPI1015, UDAPI1146, UDAPI1147, UDAPI1148.

**Rate limits page:**
- "Standard APIs" (historical candles included): 50/s, 500/min, 2,000/30 min, per API and per user.
- Exceeding them gives HTTP 429 / UDAPI10005. Repeated breaches can lead to a temporary suspension.

### 0.3 History cache

- `marketdata/history.py` stores 5-minute and daily bars per instrument, with per-session provenance, checksums, a no-downgrade merge and atomic writes.
- It holds one instrument today (RELIANCE: 10 sessions of 5-minute bars, 31 daily bars).

---

## 1. Actual API tests performed

**Request counts**
- 433 V3 candle requests: 426 ok, 7 errors, 0 retries, 163 s.
- 2 quote requests (the selection snapshot).
- 3 public instrument files: NSE_MIS and suspended were downloaded into memory; the BOD file was checked with a HEAD request only.
- Diagnostics: 15 + 38 further requests, with no errors.

**All 7 errors were deliberate probes**
- 3 × UDAPI1148 "Invalid date range":
  - 61 days at 1 minute;
  - 92 days at 15 minutes;
  - 12 years of daily bars.
- 4 × UDAPI100011 "Invalid Instrument key": the pre-split ISINs of BAJFINANCE and DRREDDY.

**Sample**
- 20 stocks from the current Nifty 500, plus NIFTY 50 and NIFTY BANK as indices. Selection categories:
  - liquid stocks with derivatives;
  - split and bonus events;
  - demergers;
  - large dividends;
  - listings in 2022-2025;
  - one series-BE stock;
  - three of the lowest and one median traded-value stock without derivatives.
- The rule-based picks were computed in Python from a 501-stock quote snapshot of 2026-12-03 (traded value = volume × last price):
  - lowest: AIIL ₹2.57 cr, ZYDUSWELL ₹3.12 cr, NUVOCO ₹3.19 cr;
  - median: GLAXO ₹28.69 cr;
  - pool: 276 EQ stocks without derivatives.
  - This is one session's snapshot, used for selection only.

**Intervals and periods**
- 1, 5 and 15 minutes in five calendar months: 2022-01, 2023-07, 2024-10, 2025-06, 2026-11.
- Event months 2025-01 (ITC) and 2025-08 (HDFCBANK, RELIANCE, VEDL).
- Daily bars from 2000-01-01 to 2026-12-03, in three windows of up to 3,650 days.

**Session reference**
- The NIFTY 50 index daily and minute bars from Upstox: an index has a value every session.
- There is no verified NSE calendar for 2022-2025.
- For 2026 the reference matches the project calendar exactly. Its two extra sessions are the recorded special sessions 2026-02-01 and 2026-11-08.

---

## 2. Symbol-by-symbol coverage

Columns:
- **Daily missing:** sessions in the NIFTY 50 reference after the stock's first daily bar that have no bar.
- **1/5/15m:** received / expected candles, in %, over the sampled months after listing.
- **Zero-vol 1m:** zero-volume 1-minute bars.
- **F&O:** whether the stock has futures in the current BOD file.

| symbol | selection | F&O | first daily bar | daily sessions | daily missing | first 1m bar (sampled) | 1m % | 5m % | 15m % | zero-vol 1m |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| RELIANCE | liquid; bonus; demerger; dividends | yes | 2000-01-03 | 6693 | 0 | 2022-01-03 | 99.893 | 99.902 | 99.902 | 281 |
| HDFCBANK | liquid; bonus | yes | 2003-01-01 | 5898 | 46 | 2022-01-03 | 99.991 | 100.0 | 100.0 | 280 |
| ICICIBANK | liquid | yes | 2003-01-01 | 5898 | 46 | 2022-01-03 | 99.99 | 100.0 | 100.0 | 280 |
| INFY | liquid | yes | 2003-01-01 | 5898 | 46 | 2022-01-03 | 99.99 | 100.0 | 100.0 | 280 |
| SBIN | liquid | yes | 2003-01-01 | 5898 | 46 | 2022-01-03 | 99.99 | 100.0 | 100.0 | 281 |
| BAJFINANCE | split + bonus (ISIN changed) | yes | 2003-01-27 | 5880 | 46 | 2022-01-03 | 99.99 | 100.0 | 100.0 | 281 |
| DRREDDY | split (ISIN changed) | yes | 2010-01-04 | 4184 | 13 | 2022-01-03 | 99.99 | 100.0 | 100.0 | 280 |
| ITC | demerger | yes | 2003-01-01 | 5898 | 46 | 2022-01-03 | 99.941 | 99.958 | 99.968 | 300 |
| VEDL | large dividends | yes | 2003-01-01 | 5898 | 46 | 2022-01-03 | 99.991 | 100.0 | 100.0 | 281 |
| LICI | listed 2022-05 | yes | 2022-05-17 | 1129 | 0 | 2023-07-03 | 99.987 | 100.0 | 100.0 | 280 |
| JIOFIN | listed 2023-08 (demerged) | yes | 2023-08-21 | 815 | 0 | 2024-10-01 | 100.0 | 100.0 | 100.0 | 280 |
| BAJAJHFL | listed 2024-09 | no | 2024-09-16 | 549 | 0 | 2024-10-01 | 100.0 | 100.0 | 100.0 | 1 |
| HYUNDAI | listed 2024-10 | yes | 2024-10-22 | 524 | 0 | 2024-10-22 | 99.84 | 99.862 | 99.917 | 295 |
| SWIGGY | listed 2024-11 | yes | 2024-11-13 | 508 | 0 | 2025-06-02 | 100.0 | 100.0 | 100.0 | 280 |
| ITCHOTELS | listed 2025-01 (demerged) | no | 2025-01-29 | 456 | 0 | 2025-06-02 | 100.0 | 100.0 | 100.0 | 0 |
| HEGRAPHITE | series BE | no | **2026-11-27** | **4** | 0 | 2026-11-27 | 97.067 | 97.333 | 98.0 | 190 |
| AIIL | lowest traded value | no | 2024-04-23 | 649 | 0 | 2024-10-01 | 100.0 | 100.0 | 100.0 | 1666 |
| ZYDUSWELL | lowest traded value | no | 2009-11-13 | 4217 | 13 | 2022-01-03 | 99.868 | 100.0 | 100.0 | 5881 |
| NUVOCO | lowest traded value | no | 2021-08-23 | 1310 | 0 | 2022-01-03 | 99.92 | 100.0 | 100.0 | 4627 |
| GLAXO | median traded value | no | 2003-01-27 | 5880 | 46 | 2022-01-03 | 99.928 | 100.0 | 100.0 | 1983 |

### Indices

- NIFTY 50: daily from 2000-01-03 (6,693 sessions); minutes from 2022-01-03.
- NIFTY BANK: daily from 2000-01-01 (6,680 sessions).
- Index volume is always 0.

### Coverage limits observed

- **Minute data starts in January 2022**, as documented. A request for December 2021 returns `success` with **0 rows**, not an error, so an empty answer is not proof of absence.
- **Daily history starts later than documented for most stocks.**
  - The docs say January 2000.
  - RELIANCE starts 2000-01-03; most others 2003-01-01; DRREDDY 2010-01-04.
- **Missing old daily sessions.** The 46 sessions for the 2003 stocks (13 for DRREDDY and ZYDUSWELL) are:
  - a block from 2004-05-24 to 2004-06-22 (confirmed by a direct request);
  - Saturday and special sessions (for example 2010-02-06, 2011-10-26 Muhurat, 2012-03-03) that exist for the index but not for the stocks.
  - RELIANCE has none missing.
- **Listings.** A stock listed after 2022 has data from its listing day, for example HYUNDAI from 2024-10-22 09:44 and LICI from 2022-05-17. Nothing is back-filled.

---

## 3. Data-quality results

### Clean across the sample

| Check | Result |
| --- | --- |
| Timezone | every row carries `+05:30` (0 wrong offsets) |
| Duplicate timestamps | none in any response |
| Order | minute responses are newest-first in every response |
| Invalid OHLC, minute data | 0 bars |
| 5m and 15m vs 1m aggregates | identical for every compared bar except one session (DRREDDY 2024-10-17, below) |
| Re-download stability | RELIANCE's 31 cached daily bars (downloaded 2026-12-03 11:42) are identical when downloaded again |
| Raw NSE values | 3 of 5 equal exactly; the other 2 are explained by adjustment (section 4) |
| Daily vs 1-minute | open equal on almost every session; daily volume ≈ sum of 1-minute volumes (median ratio 0.995-0.9999) |

On the last row: **daily close differs from the last 1-minute close on most sessions**, with a median difference of 0.04-0.21 %. This is consistent with the daily close being NSE's official closing price (a weighted average) rather than the last trade. That is not confirmed by documentation.

### Defects and anomalies

1. **Daily timestamps not at midnight.**
   - 717 daily rows from 2015-12-31 to 2018-11-30 are stamped `09:15:00+05:30`, plus one at 09:51 and one at 09:56.
   - Same date, different time of day. All other daily rows are midnight IST.
   - The existing `parse_daily` refuses non-midnight rows (fail closed), so a daily download covering 2016-2018 through it fails. Accepting this form needs a recorded, explicit rule.
2. **Corrupt old daily data.**
   - VEDL 2004-2005: 472 invalid bars (prices 0.0, high < close).
   - ICICIBANK 2004-11-29: close 61.6 above high 61.45.
3. **Old back-adjusted prices lose precision.**
   - BAJFINANCE 2003-2009 daily prices are ₹0.50-2.50 in 0.50 steps, after the later split and bonuses.
   - This produces 49 artificial ±25-100 % "gaps".
   - Back-adjusted history far before large adjustments is unusable for intraday-scale analysis.
4. **Daily and intraday on different price bases.**
   - VEDL daily bars in 2022-01 and 2023-07 are exactly **₹20.00 higher** than the 1-minute bars (open, close).
   - In 2024-10 and 2025-06 they agree.
   - The cause is not documented and was not determined; which series is raw is not assumed.
5. **Volume inconsistency.** DRREDDY 2024-10-17: every 5-minute and 15-minute bar has **twice** the volume of the 1-minute bars it covers. Prices are identical. It is the only such session in the sample.
6. **Closing window with zero-volume minutes.**
   - From **2026-08-03**, for stocks with `cas_eligible: true`, the 1-minute bars 15:15-15:28 are flat with zero volume. The 15:29 bar then carries a large share of the day's volume: 5-10 % for RELIANCE, 1-5 % for JIOFIN.
   - Frequency: 12 of 21 sessions in 2026-08, 11 of 21 in 2026-09, 10 of 20 in 2026-10, and every session in 2026-11.
   - It does not happen for stocks without the flag (ITCHOTELS, GLAXO).
   - In the BOD file the 218 `cas_eligible` stocks are exactly the 218 stocks with futures.
   - This is consistent with a **closing auction session** for F&O stocks. It is **not verified** against an NSE circular.
   - Effect on strategy rules: no continuous trading in the last 15 minutes on those days.
7. **Short or special sessions.** These are real exchange events, not data defects, and are handled by the index-derived session slots:
   - 2026-11-08 Muhurat: 14:20-15:30, 70 one-minute bars. Its 15-minute bars align to 14:20, which accounts for the 5 "off-grid" 15m bars per stock.
   - 2023-07-20 (RELIANCE demerger special pre-open): trading from 10:00, 45 minutes absent.
8. **Abnormal price gaps.**
   - Over 20 % between sessions: none in the sampled minute data.
   - Daily: VEDL 2026-04-30 −62.6 % (773.60 → 289.50), visible in daily and 1-minute alike, so not adjusted. Plus the artefacts in items 2 and 3.
9. **Zero-volume bars.**
   - Liquid stocks: only the closing-window minutes (280 per 20 sessions).
   - Illiquid stocks: thousands of flat zero-volume minutes (ZYDUSWELL 5,881, NUVOCO 4,627, GLAXO 1,983, AIIL 1,666).
   - At 5 and 15 minutes almost none. Upstox does emit zero-volume bars for no-trade minutes, as already declared.
10. **Missing minutes:** at most 0.16 % (HYUNDAI's listing day and the RELIANCE demerger day). Real gaps were 1-4 minutes on a handful of sessions.

---

## 4. Corporate-action adjustment findings

Method:
- Ex-date open compared with the previous close in daily, 1m, 5m and 15m data.
- Compared with the published price factor.
- Plus exact comparison with raw NSE closes recorded earlier.

| stock | event | ex-date | factor | result (daily, 1m, 5m, 15m) | evidence |
| --- | --- | --- | --- | --- | --- |
| RELIANCE | bonus 1:1 | 2024-10-28 | 0.5 | **adjusted** in all four | pre-ex close 1327.85 = raw NSE 2655.70 × 0.5 exactly; ex-date close 1334.35 = raw |
| HDFCBANK | bonus 1:1 | 2025-08-26 | 0.5 | **adjusted** in all four | pre-ex close 982.00 vs raw 1964.10 × 0.5 = 982.05 (0.05, one tick, unexplained); ex-date close 973.40 = raw |
| DRREDDY | split 5:1 | 2024-10-28 | 0.2 | **adjusted** in all four | ex-date move +1.3 % |
| BAJFINANCE | split 1:2 + bonus 4:1 | 2025-06-16 | 0.1 | **adjusted** in all four | ex-date move +2.5 % |
| RELIANCE | demerger (JIOFIN) | 2023-07-20 | none | **not adjusted** (raw drop) | −4.75 % daily, −4.43 % 1m |
| ITC | demerger (ITC Hotels) | 2025-01-06 | none | **not adjusted** | −5.4 % daily (NSE price discovery ≈ −5.6 %) |
| VEDL | demerger / restructuring | 2026-04-30 | none | **not adjusted** | −62.6 % in daily and 1m. Found by the gap check; the event was not in the plan and its terms are not verified |
| RELIANCE | dividend ₹5.50 | 2025-08-14 | none | **not adjusted** | 2024-10-25 close equals raw × 0.5 exactly despite this and the 2026-06-05 dividend |
| VEDL | dividend ₹16 | 2025-08-26 | none | **not adjusted** (gap ≈ dividend) | open 435.00 vs close 450.30 (−3.4 %, dividend 3.6 %). The planned date 2025-08-27 was a market holiday |

**Conclusions**

1. Splits and bonuses are back-adjusted in daily **and** intraday data, consistently: 4 of 4 events, 4 intervals each. The ISIN change does not break the series: the current key returns the pre-split history, adjusted.
2. Dividends and demergers are **not** adjusted.
3. The adjustment is applied **as of the download date**.
   - A session cached before a split will differ from the same session downloaded after it.
   - The existing cache would report that as a `conflict` and keep the old data.
   - Stored data must therefore record the download date as its price basis.
4. Upstox does not document any of this. It must be re-checked periodically and on every new event; one pilot is not permanent proof.
5. **Consequence for Stage 1.3.**
   - The corporate-action guard calls cached prices "unadjusted".
   - Upstox data is in fact split- and bonus-adjusted up to the download date.
   - The guard must not apply a split or bonus factor to Upstox data a second time.
   - Its price-basis wording needs a decision before real data is used (see 8).

---

## 5. MIS and suspended-instrument findings

### Common to all three files

- Documented refresh: "daily at around 6 AM", and occasionally during the day.
- Observed `Last-Modified` on 2026-12-03:

| File | Last-Modified (GMT) | IST |
| --- | --- | --- |
| BOD `NSE.json.gz` | Wed, 02 Dec 2026 23:51:37 | 05:21 |
| suspended file | Wed, 02 Dec 2026 23:51:39 | 05:21 |
| `NSE_MIS.json.gz` | Thu, 03 Dec 2026 03:00:03 | **08:30** |

- One observation only.
- The local BOD copy has no fetch record. It was not re-downloaded in this stage.

### MIS file (`NSE_MIS.json.gz`)

- 1,373 rows, all NSE_EQ, all instrument_type EQ.
- Fields:
  - the BOD equity fields;
  - `intraday_margin` (float, % of price);
  - `intraday_leverage` (float);
  - `cas_eligible` (bool, not in the documented MIS schema).
- No short-selling field.
- Nifty 500 coverage: 481 of 501 members are in the file; keys, ISINs, symbols and series all agree with the universe.
- All 481 have margin 20 % and leverage 5×.
- **Not in the file (20):** ABDL, AEGISVOPAK, BAGMANE, BAJAJHFL, BIRET, CEMPRO, CPPLUS, EMBASSY, EMCURE, EMMVEE, HEGAM, HEGRAPHITE, HFCL, ICICIAMC, IGIL, LGEINDIA, STLTECH, TATACAP, THANGAMAYL, VISL.
  - These include the BE and RR series and several recent listings.
- One duplicate key.
- Meaning per the docs: "available for Margin Intraday Square-off (MIS) on Upstox".
  - Absence means MIS is not available on Upstox.
  - The file says nothing about intraday **short** selling.

### Suspended file (`suspended-instrument.json.gz`)

- 36,135 rows: 27,980 NSE_EQ and 8,155 BSE_EQ.
- No status, reason or date field.
- **Instrument keys are not unique.**
  - The same `NSE_EQ|ISIN` appears for several non-tradable series rows: BL (block window), BE, IQ, RL, AF, TL and others, each with its own exchange token.
  - For example, all six RELIANCE rows are non-EQ series.
  - Matched by instrument key alone, **all 501 members** look suspended.
- Matched by segment and exchange token against the BOD equity row: **no member is suspended**.
- Matched by key and series: one (HSCL). Its BOD equity token differs, so this needs checking.

### Can they be integrated into the restrictions module?

**MIS — technically yes, as a current-session source for the existing `mis` control, under these conditions:**
- record a fetch with a SHA-256 hash, as for the BOD file;
- the fetch must be fresh for the session, after the ~08:30 IST update observed today;
- match by instrument key, with ISIN and symbol agreement;
- absent = not available;
- unknown freshness = UNKNOWN.

It would never be applied to past sessions. It says nothing about short selling, so `short_selling` stays UNKNOWN.

**Suspended — only if matched by segment and exchange token, never by key alone.** Its value is limited:
- the BOD file already omits instruments that are not tradable;
- the file has no dates, so it gives no history.

**Not integrated in this stage.** Changing an eligibility source is your decision (section 9).

### Symbol and key mapping findings

- **The instrument key follows the ISIN, not the company.**
  - HEGRAPHITE (HEG Ltd) has had a new ISIN since 2026-11-27, with only 4 sessions of history under it.
  - Its old ISIN INE545A01024 now belongs to **HEGAM** (HEG Advanced Material, also in the Nifty 500).
  - In contrast, the pre-split ISINs of BAJFINANCE and DRREDDY are invalid keys (UDAPI100011), while the current key returns their full history.
  - So continuity depends on the event, and corporate restructurings break symbol history.
- Historical eligibility (series, MIS, suspension) cannot be inferred from these files; they describe today only.

---

## 6. Estimated effort for a full Nifty 500 download

Computed by `qualify show` (`full_download_estimate`) from:
- the pilot's measured 20.8 sessions per month;
- the documented limits;
- 52.8 bytes per stored bar, measured on the existing cache file.

Assumptions:
- 501 stocks and 60 months of minute data (2022-01 to 2026-12).
- One request per calendar month per interval. A full month was accepted for 1-15 minutes; 61 and 92 days were rejected.
- 3 daily requests per stock.
- The binding limit is **2,000 requests per 30 minutes**, about 66.7 per minute sustained.

| option | requests | duration at documented limits | intraday bars | cache size (uncompressed JSON) |
| --- | --- | --- | --- | --- |
| 1-minute only | 31,563 | 7.9 h | 234.5 M | 12.4 GB |
| 5 + 15 minutes | 61,623 | 15.4 h | 62.5 M | 3.3 GB |
| 1 + 5 + 15 minutes | 91,683 | 22.9 h | 297.0 M | 15.7 GB |

These are upper bounds: stocks listed after 2022 need fewer months. Running at the pilot's own client limit (200/min, 1,500/30 min) would take about a third longer.

Because 5- and 15-minute bars equalled the 1-minute aggregates on every session but one, a **1-minute-only** store could derive 5m and 15m bars. That would be a new calculation path and needs your agreement. The DRREDDY volume session shows the aggregation is not guaranteed.

### Proposed architecture (not built; for agreement)

- **Store.** Extend the existing `HistoryCache` (kind `real`) to 1-minute bars, one file per instrument per month.
  - Per-session provenance as today: status, `retrieved_at`, validation, SHA-256.
  - A new **price-basis** field: `"upstox V3, split/bonus adjusted as of <download date>"`.
  - The existing manifest and provenance stay the single source of truth. No second store.
- **Downloader.** `history prepare` extended with `--from/--to/--interval`.
  - One request per stock, month and interval.
  - The existing client limiter, set below the 2,000/30-min limit.
  - Retry with backoff on 429/5xx/network errors (existing); no retry on 4xx.
  - A failed month is recorded and isolated.
- **Resume.** A month already cached as `complete` with a valid checksum is skipped (existing behaviour). An interrupted run resumes from the first missing month. A plan file lists the work, so progress is checkable.
- **Validation per month:** the pilot's checks. Failures are recorded, never repaired:
  - timezone;
  - duplicates;
  - invalid OHLC;
  - grid and session slots from the index;
  - completeness;
  - gaps;
  - closing-window pattern.
- **Corporate actions.** Record the download date as the adjustment basis.
  - A later split or bonus means re-downloading the affected stock's history as a **new version**, not overwriting.
  - Demergers and dividends stay unadjusted and remain unresolved for the Stage 1.3 guard.
- **Delisted or unavailable symbols.** Upstox returns history only for current keys.
  - Delisted stocks and pre-change ISINs (BAJFINANCE, DRREDDY old keys) give UDAPI100011.
  - Record them as "unavailable from Upstox", never as zero data.
  - This is a survivorship-bias limitation: there is still no point-in-time universe.
- **Daily bars.** The 2016-2018 `09:15` timestamps need an explicit, recorded rule. Older daily data (before about 2010) should not be used for analysis: corrupt bars, coarse back-adjustment.

---

## 7. Can we begin a restricted research backtest?

**Not yet; the data side is close, the rest is not.**

The minute data from 2022:
- is complete (≥ 99.84 % in every sampled month for every stock with history);
- is internally consistent across intervals;
- is correctly timezoned and stable on re-download;
- is permitted for private storage and backtesting by Upstox's policy (section 8).

Before a *restricted research* backtest can produce anything meaningful:
1. **Your agreement** on the storage and download design above, and a restricted download (for example 20-50 stocks, 1-minute, 2022 onwards), not the full universe.
2. **A price-basis decision.**
   - Upstox adjusts splits and bonuses but not dividends or demergers.
   - The Stage 1.3 guard treats cached data as unadjusted.
   - The two must be reconciled first.
3. **The closing-window change since 2026-08-03** must be verified and modelled for F&O stocks.
4. **Still missing (unchanged):**
   - a point-in-time universe (survivorship bias);
   - historical series, MIS and surveillance (cannot come from today's files);
   - historical circuit limits;
   - a cost and slippage model;
   - the backtester itself.

A restricted research backtest would therefore be a study of 2022-2026 for stocks in today's Nifty 500. It could not support any claim of profitability.

---

## 8. Permissions: Upstox API Usage Policy

Source: `upstox.com/developer/api-documentation/api-usage-policy/`, read 2026-12-03. No version or date is shown. A separate full terms-and-conditions page was not found (404).

| use | policy says | condition |
| --- | --- | --- |
| Personal historical-data retrieval | Allowed: "Fetch historical, intraday and live market data for your own analysis" | "Within the rate limits"; "no separate NSE, BSE or exchange market data licence for private use through Upstox APIs" |
| Local storage | Allowed: store locally; keep raw and normalised data long term | "For your own private use only"; no retention limit |
| Private backtesting | Allowed: "Use stored data for backtesting, ML research, microstructure research and slippage analysis" | private use only |
| Paper trading | Allowed: "Paper trade with virtual capital" | private use only; paper-trading *platforms* may not show the data to their users |
| Redistribution or public display | **Not allowed**: showing data to other users of a website, app or platform (free or paid); redistributing raw data to third parties "under any arrangement" | Upstox offers no arrangement that permits it |

Implications:
- This project's read-only UI binds to 127.0.0.1 for the user only. That is private display; it must never be exposed to others.
- Requests must stay inside the rate limits; repeated breaches can suspend API access.
- Order APIs need a registered static IP (not relevant now).
- **Upstox permissions are not NSE permissions.**
  - The NSE MCP terms (SYSTEM_CAPABILITIES 5.6) forbid storage, automated collection and simulation without written NSE permission.
  - Nothing here changes that, and NSE MCP data must not be stored or used for backtesting on the strength of the Upstox policy.
- The policy text is a web page with no version. Changes must be watched. This is a summary, not legal advice.
- `config/data_permissions.json` was **not** changed. Recording an Upstox permission there is your decision, from your own evidence.

---

## 9. Remaining limitations and recommended next milestone

### Limitations

**Sample and scope**
- 20 stocks and five or seven sampled months per interval; not the full history.
- One BE stock, with only 4 sessions under its current key.

**Price basis and data defects**
- Corporate-action behaviour is undocumented and was observed on 9 events. The VEDL ₹20 daily/intraday offset and the DRREDDY volume doubling are unexplained.
- The closing-window pattern is interpreted from data only; the NSE circular has not been checked.
- Daily data before about 2010 has gaps, corrupt bars and coarse back-adjustment. 2016-2018 daily rows use a different timestamp form.
- The HDFCBANK pre-bonus close differs from raw × 0.5 by 0.05.
- The adjustment state changes with the download date.

**Symbols and universe**
- History is per ISIN, not per company. Restructured or delisted stocks are unavailable or truncated: HEGRAPHITE, old ISINs.
- No point-in-time universe, series, MIS, surveillance or circuit-limit history.

**Reference files**
- The MIS file has no short-selling information.
- The suspended file cannot be matched by key.
- Refresh times are one observation each.

**Unchanged in this stage**
- Eligibility rules, the readiness audit statuses, live scanning (blocked) and permissions.

### Recommended next milestone (for your decision; not started)

**"Stage 1.5: price-basis decision and restricted historical download."** It would:
1. decide the price basis: Upstox split/bonus-adjusted as of download, with dividends and demergers unresolved; and revise the Stage 1.3 guard wording and logic to match;
2. extend the existing history cache to 1-minute bars with the provenance and price-basis fields;
3. download a restricted set, for example the 20 pilot stocks, 2022 onwards, resumable;
4. optionally wire `NSE_MIS.json.gz` into the `mis` control as a current-session source with a fetch record. That is an eligibility-source change needing your approval.

The full 501-stock download, the backtester and the cost model would follow only after that.
