# Dataset verification report: upstox-v3-1m-v001

Date: 2026-12-04 (IST). Verification only: no data, journal, manifest, strategy
or configuration was modified, no review file was created, no backtest,
experiment or study was run. Paper/live unchanged.

## Verdict

**NOT READY for historical backtesting.** 10 of 12 readiness checks passed;
2 failed (`ohlc`, `corporate_action_review`). Both need a human decision; no
automatic repair was attempted.

Dataset fingerprint (readiness): `58a133ac63f0b652fdc6be127046209df2d1f13ab01076ab3da220a4c276ae45`
Dataset checksum (acquire verify): `667ac880de1bd0ad8c34785d641be3f4e3684502aaaa8004a5ba2f17d44140eb`
Full report: `runtime/backtest/readiness/upstox-v3-1m-v001.json` (gate version 1, evaluated 2026-12-04 16:16:56 IST, 72 min).

## Pre-checks

- Acquisition process (PID 8728) had exited; no acquisition process running; no second one.
- Run 5 ended 2026-12-04 15:08:03 IST. Runs 1-3 are recorded as "running or interrupted" (historical crashed/killed sessions; superseded).

## Step 1: `acquire status`

| Item | Value |
|---|---|
| Instruments | 504 (501 equity, 3 index), all `complete`, 0 pending |
| Units | 27,433 validated / 27,433 downloaded; 0 failed; 0 validation failures |
| Candles | 206,812,434 of 207,522,485 expected; 681,836 missing minutes |
| Sessions | 555,479 downloaded; 549,761 backtest-eligible; 9,542 closing-window |
| Requests | 27,934; 0 failed; 0 unreadable journal lines |
| Storage / time | 15.26 GB; 9.61 h |

Warnings: example settings file in use; 2026 holiday calendar not cross-checked with the NSE circular.

## Step 2: `acquire verify`

82,299 files (27,433 units x 3 intervals) hashed against the journal: **0 mismatches, 0 missing**.
`verify` does not check duplicates, OHLC or coverage; the readiness gate covers those.

## Step 3: readiness, all 12 checks

| # | Check | Result | Detail |
|---|---|---|---|
| 1 | acquisition_complete | PASSED | 501 equity instruments complete; latest run ended 15:08:03 |
| 2 | manifest | PASSED | manifest checksum valid |
| 3 | checksums | PASSED | 27,433 units: shard and raw checksums verified |
| 4 | files_readable | PASSED | every shard re-read with its session checksums |
| 5 | instrument_coverage | PASSED | 501 instruments; 0 without data |
| 6 | date_coverage | PASSED (with findings) | 1,219 reference sessions 2022-01-03..2026-12-02; 2 instruments with sessions missing inside their own range |
| 7 | duplicate_timestamps | PASSED | no duplicate or unordered 1-minute timestamp; 0 unaudited sessions |
| 8 | ohlc | **FAILED** | 86 sessions with invalid OHLC, all on 2024-06-25 |
| 9 | aggregation_1m_5m | PASSED | stored 5-minute bars equal re-derived bars; volume conserved |
| 10 | corporate_action_review | **FAILED** | no human review file for 29 exceptions |
| 11 | provenance | PASSED | Upstox V3 historical-candle; price and volume basis UPSTOX_SPLIT_BONUS_ADJUSTED_AS_OF_DOWNLOAD |
| 12 | survivorship_warning | PASSED | attached to every report |

Report warnings: SURVIVORSHIP BIAS (current Nifty 500 applied to all history);
HISTORICAL ELIGIBILITY UNCERTAINTY (no dated MIS, surveillance, short-selling or circuit records).

### Failure 1: `ohlc` (2024-06-25)

86 instruments have one invalid bar on 2024-06-25: the 09:15 bar's open is
outside its high-low range. Examples:

- INE040A01034: O 835.60, H 839.80, L 837.40, C 839.60
- INE010V01017: O 4827.75, H 4853.45, L 4830.05, C 4848.50

This is a provider data defect in the opening bar. These 86 sessions are
**already marked invalid by the acquisition validation and are in the excluded
list**, so a backtest would never use them. The gate still fails because its
OHLC check covers every stored session, including excluded ones.

**Decision needed:** either accept that sessions already excluded may contain
invalid OHLC (a gate rule change, which needs your approval), or keep the gate
strict and record a human decision for these sessions.

### Failure 2: `corporate_action_review` (29 exceptions)

The review file `runtime/backtest/dataset_review/upstox-v3-1m-v001.json` does
not exist and was not created. Each exception needs `exclude` or
`accept_as_is` from you.

- **Unexplained gaps (20):** ASTERDM 2024-04-23 -22.9%; AVANTIFEED 2026-02-03 +20.2%; FORCEMOT 2024-02-14 +31.3%;
  GRAVITA 2025-04-07 -20.1%; HEGAM 2026-09-07 -64.2%; IIFL 2024-03-05 -20.1%; KIRLOSENG 2025-04-07 -20.1%;
  NAVA 2025-04-07 -20.1%; NMDC 2022-10-27 +70.8%; PAYTM 2024-02-02 -20.0%; SANSERA 2026-02-03 +20.1%;
  SARDAEN 2025-08-04 +20.3%; SCI 2023-03-31 +27.6%; SIEMENS 2025-04-07 -49.0%; STLTECH 2025-04-24 -29.2%;
  TARIL 2025-11-10 -20.9%; TECHNOE 2025-04-07 -20.2%; TEJASNET 2024-10-21 +20.8%; TMPV 2025-10-14 -39.9%;
  VEDL 2026-04-30 -62.6%.
- **Unresolved corporate actions (5):** RELIANCE 2023-07-20 demerger; ITC 2025-01-06 demerger;
  VEDL 2026-04-30 demerger/restructuring; RELIANCE 2025-08-14 dividend; VEDL 2025-08-26 dividend.
- **Quarantines (2):** VEDL daily bars exactly Rs 20.00 above 1-minute bars in 2022-01 and 2023-07;
  DRREDDY 2024-10-17 5m/15m volume exactly twice the 1m volume.
- **Basis unverified (1):** GODREJIND, units retrieved on two days (2026-12-03 and 2026-12-04).
- **Identity change (1):** HEGRAPHITE new ISIN INE0Y9J01020 from 2026-11-27; old ISIN INE545A01024 now belongs to HEGAM.

(`acquire status` lists 24; the gate adds the 5 unresolved corporate actions from the anomaly register.)

## Excluded sessions (4,292)

| Reason | Sessions |
|---|---|
| Session invalid (acquisition validation) | 4,190 |
| Missing session | 77 (FORCEMOT 74, SHRIPISTON 3) |
| Exception dates above (gaps, corporate actions, quarantine) | 25 |

The invalid sessions fall on 10 dates. Nine are special non-regular sessions:
muhurat trading 2022-10-24, 2023-11-12, 2024-11-01 and 2026-11-08; Saturday
sessions 2024-01-20, 2024-03-02 and 2024-05-18; and the budget-day sessions
2025-02-01 and 2026-02-01. The tenth date is the 86 sessions on 2024-06-25
described above.

## Other findings for review

- **FORCEMOT:** 76 sessions are missing from 2023-10-26 to 2024-02-13 inside its own range, followed by the +31.3% gap on 2024-02-14. The cause is unknown (possibly a suspension or a provider gap). These sessions are reported, not filled.
- **SHRIPISTON:** 3 missing sessions from 2022-05-27; the largest missing-minutes count (102,233).
- **Later listings:** 90 instruments start after 2022-01-03 (later listings).

## Code fix made during verification (approved by the user)

The first readiness run was stopped after 41 minutes at 23 GB of memory (the
machine has 15.7 GB). The gate kept every audited shard in memory. Fix:
`HistoryCache.forget()` is now called per unit in `backtest/readiness.py`.
The re-run peaked at 0.6 GB. One test was added; 691 tests pass.
`HistoricalSource` (used by backtests) has not been tested at full-dataset scale.
