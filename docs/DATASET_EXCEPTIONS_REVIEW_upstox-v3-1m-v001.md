# Exception investigation: upstox-v3-1m-v001 (29 exceptions)

Date: 2026-12-04 (IST). Read-only investigation for the human reviewer. **Nothing has been accepted or
excluded**: no review file exists, none was created, and every decision below is a suggestion only. The
evidence comes from the stored dataset (1-minute and daily bars, journal) and the anomaly register. Where
an explanation relies on general knowledge of Indian market events, it is marked **unverified** and must
be checked against the NSE corporate-action and circular records by a person. No automated NSE download
was made.

Evidence file (scratchpad, regenerable): `evidence.json` produced by a read-only script. Every figure below
is from the stored data. "Gap" = first 1-minute open vs the previous session's last 1-minute close (the gate
rule, limit 20 %); "daily gap" = Upstox daily open vs the previous daily close.

## Summary by pattern

| Pattern | Exceptions | Suggested decision (yours to make) |
|---|---|---|
| A. Demerger / scheme ex-date (special pre-open, first trade 09:39-10:00, new price level persists) | SIEMENS 2025-04-07, STLTECH 2025-04-24, TMPV 2025-10-14, VEDL 2026-04-30 (gap and register entry), HEGAM 2026-09-07, RELIANCE 2023-07-20, ITC 2025-01-06 | exclude; plus a decision on the sessions after the event (see "Limits of the review file") |
| B. Price-band (circuit) move on news, market normal, volume spike, daily bars agree | PAYTM 2024-02-02, IIFL 2024-03-05, TARIL 2025-11-10, AVANTIFEED 2026-02-03, SARDAEN 2025-08-04, TEJASNET 2024-10-21 | likely genuine: accept_as_is after confirming no corporate action that day |
| C. Opening print at the band on a market-wide gap day, recovered within minutes | GRAVITA, KIRLOSENG, NAVA, TECHNOE (2025-04-07); SANSERA 2026-02-03 | likely genuine opening-auction prints: accept_as_is, or exclude if the opening print should not be tradable |
| D. Rise on a likely demerger date, zero-volume first bar (price basis suspect) | NMDC 2022-10-27, SCI 2023-03-31 | exclude; investigate the price basis of the history before the date |
| E. Unadjusted special dividend (gap size matches a dividend) | ASTERDM 2024-04-23 | exclude |
| F. Provider data hole (no 1-minute and no daily data for 3.5 months) | FORCEMOT 2024-02-14 | exclude |
| G. Ordinary dividend from the register (small gap) | RELIANCE 2025-08-14, VEDL 2025-08-26 | accept_as_is (gap within normal range) or exclude; low impact |
| H. Instrument-level items | VEDL 1d quarantine, DRREDDY 2024-10-17 quarantine, GODREJIND basis, HEGRAPHITE identity | see section H |

## Evidence per exception

### A. Demerger / scheme ex-dates

NSE runs a special pre-open session for a stock on the ex-date of a demerger or scheme, so regular
trading starts late. The stored first 1-minute bar shows exactly that: no bars before 09:39-10:00. In each
case the new level persists over the following sessions, and the index was flat.

| Symbol, date | First bar | Gap | Close vs prev | Next closes | Nifty 50 open / close | Possible event (unverified) |
|---|---|---|---|---|---|---|
| SIEMENS 2025-04-07 | 10:00 | -49.0 % | -42.3 % | 2771.95, 2711.0, 2726.0 | -5.0 % / -2.9 % (crash day) | Siemens Energy India demerger |
| STLTECH 2025-04-24 | 10:00 | -29.2 % | -25.7 % | 68.30, 68.31, 64.88 | -0.1 % / -0.2 % | STL Networks demerger |
| TMPV 2025-10-14 | 10:00 | -39.9 % | -40.5 % | 391.9, 396.4, 396.5 | +0.2 % / -0.5 % | Tata Motors CV / PV demerger |
| VEDL 2026-04-30 | 10:00 | -62.6 % | -64.8 % | 294.5, 305.25, 317.5 | -0.7 % / -0.5 % | Vedanta demerger (register: "terms not verified") |
| HEGAM 2026-09-07 | 09:43 | -64.2 % | -62.4 % | 258.6, 263.1, 249.65 | -0.1 % / -0.5 % | HEG demerger (see HEGRAPHITE in H) |
| RELIANCE 2023-07-20 | 10:00 | -4.4 % | -3.5 % | 1277.0, 1243.9, 1242.0 | -0.1 % / +0.6 % | Jio Financial Services demerger (register) |
| ITC 2025-01-06 | 09:39 | -5.9 % | -8.0 % | 441.1, 449.65, 450.45 | +0.2 % / -1.5 % | ITC Hotels demerger (register) |

Upstox adjusts for splits and bonuses only, so these drops are raw. Excluding the ex-date alone does
**not** remove the effect: every later session whose lookback crosses the ex-date (previous close,
RVOL baseline, any multi-session price window) sees prices on two bases.

### B. Price-band moves (likely genuine)

The daily open-to-previous-official-close gap is exactly 20.0 % in every case (the price band). The gate
rule reports 20.0-20.9 % because it uses the last 1-minute close, not the official close.

| Symbol, date | Gap | Session | Volume vs 20-day average | Nifty 50 open | Possible cause (unverified) |
|---|---|---|---|---|---|
| PAYTM 2024-02-02 | -20.0 % | locked at the lower band all day (O=H=L=C 487.2) | x1.7 | +0.6 % | RBI restrictions on Paytm Payments Bank |
| IIFL 2024-03-05 | -20.1 % | locked at the lower band all day (464.05) | x0.75 (locked) | -0.1 % | RBI restriction on gold-loan business |
| TARIL 2025-11-10 | -20.9 % | opened and closed at the lower band | x4.1 | 0.0 % | unknown (results?) |
| AVANTIFEED 2026-02-03 | +20.2 % | opened and closed at the upper band (960.0) | x9.9 | +4.9 % (market-wide gap-up) | unknown |
| SARDAEN 2025-08-04 | +20.3 % | opened and closed at the upper band | x42 | +0.1 % | unknown (results?) |
| TEJASNET 2024-10-21 | +20.8 % | opened at the upper band, closed +12.0 % | x29 | +0.4 % | unknown (results?) |

The locked sessions (PAYTM, IIFL) could not have been traded at those prices. The simulator's circuit
handling governs fills there.

### C. Opening prints at the band on market-wide gap days

On 2025-04-07 the Nifty 50 opened -5.0 % (Nifty 500 -6.2 %). These four stocks printed their first minute
exactly at the -20 % band, were back to about -9 % to -10 % by 09:20, and closed between -1.5 % and -7.2 %.
The daily bars show the same -20.0 % open, so this is the provider's genuine opening print, not a
1-minute artefact. SANSERA did the mirror image on 2026-02-03 (Nifty 50 open +4.9 %): it opened +20.1 % and
was +4.3 % by 09:20.

| Symbol | First bar O / H / L / C (volume) | 09:20 open vs prev | Close vs prev |
|---|---|---|---|
| GRAVITA | 1379.65 / 1588.95 / 1379.65 / 1572.4 (15,750) | -8.3 % | -7.2 % |
| KIRLOSENG | 578.5 / 667.7 / 578.5 / 625.0 (39,862) | -9.4 % | -1.5 % |
| NAVA | 396.3 / 435.95 / 396.3 / 432.7 (132,776) | -10.1 % | -5.9 % |
| TECHNOE | 785.15 / 908.9 / 785.15 / 898.45 (16,564) | -9.1 % | -5.0 % |
| SANSERA 2026-02-03 | 2092.6 / 2092.6 / 1863.9 / 1875.8 (31,255) | +4.3 % | +6.0 % |

No corporate action is suggested by the data. The question for you is whether a strategy should be
allowed to see or trade such opening-auction prints.

### D. Rises on likely demerger dates: price basis suspect

| Symbol, date | Prev close | First bar | Gap | Daily gap | Next closes |
|---|---|---|---|---|---|
| NMDC 2022-10-27 | 16.32 (2022-10-25) | 27.88, **volume 0**, then 27.88-33.48 | +70.8 % | +71.0 % | 30.86, 30.30, 32.03 |
| SCI 2023-03-31 | 72.75 (2023-03-29) | 92.80, **volume 0** | +27.6 % | +30.0 % | 88.95, 84.50, 81.00 |

A demerger lowers the parent's price. A large **rise** on the date, with a zero-volume first bar,
suggests the history before the date is on a different price basis. A likely cause is an adjustment factor
that Upstox applied to the earlier history: possible events are the NMDC Steel demerger (2022) and the SCI
Land & Assets demerger (2023), both **unverified**. If so, the whole pre-event history of NMDC and SCI is
level-shifted. Excluding one session does not fix that.

### E. Unadjusted special dividend

ASTERDM 2024-04-23: previous close 514.90, open 397.00. The gap of 117.90 points (-22.9 %) persists, the
first trade was at 09:15 (no special pre-open) and the market was flat (Nifty 50 +0.3 %). The size matches
a special dividend of about Rs 118 per share (**unverified**: Aster DM's distribution after separating its
GCC business).

### F. Provider data hole

FORCEMOT 2024-02-14 (+31.3 % gap): Upstox returned **no rows** for 2023-11, 2023-12 and 2024-01 and only
part of 2023-10 and 2024-02 (1-minute raw rows 0). The daily series has the same hole: no daily bar
between 2023-10-25 and 2024-02-14. The "gap" spans 3.5 months, not one session. Its first bar on 2024-02-14
traded 168 shares. The cause is unknown (a suspension or a provider gap): verify. The 76 missing sessions
are already excluded as MISSING_SESSION.

### G. Ordinary dividends (anomaly register)

- RELIANCE 2025-08-14: gap -0.48 %, close -0.8 % (small dividend; within normal noise).
- VEDL 2025-08-26: gap -3.59 % (the register notes the gap is about equal to the dividend).

### H. Instrument-level exceptions

- **VEDL 1d quarantine** (daily bars Rs 20.00 above the 1-minute bars in 2022-01 and 2023-07). The 1-minute
  sessions are not excluded by it. **Finding:** `HistoricalSource.daily_close` does not apply a 1d
  quarantine. The previous-close rule cross-checks the daily close against the previous session's 1-minute
  bars and quarantines a disagreement. But when those bars are missing it returns the daily close
  "unchecked", so a wrong VEDL daily close could be used. Suggested fix (not made): refuse quarantined
  daily bars in the source.
- **DRREDDY 2024-10-17 quarantine** (5m/15m volume = 2 x 1m volume). The session is already excluded with
  QUARANTINED.
- **GODREJIND basis unverified:** 13 monthly units were retrieved on 2026-12-03 and 47 on 2026-12-04. The
  only boundary between units retrieved on different days (2023-01 to 2023-02) is continuous: last close
  432.30, next open 431.75 (-0.13 %). No sign of a basis change. Confirm that no corporate action took
  effect on 2026-12-03/04 before accepting.
- **HEGRAPHITE identity change:** new ISIN from 2026-11-27, only 4 sessions, no history attributed (too
  short for any lookback, so effectively untradeable in backtests). The old ISIN's series (HEGAM) is the
  pre-event company before 2026-09-07 (pattern A).

## Limits of the current review file (for your decision)

1. The review file holds one decision per exception (`exclude` / `accept_as_is`). For patterns A and D
   the problem is a price-basis break, not one bad session. Lookbacks that cross the event remain mixed
   even after the ex-date is excluded. Options: exclude a cool-off window after each event, end the
   instrument's usable history at the event, or adjust prices with verified ratios. Each option is a design
   change that needs your approval.
2. The gap rule uses the last 1-minute close. Measured against the official close, every band move is
   exactly 20.0 %, so the 20 % limit flags every band-hit open (patterns B and C). Changing the rule is
   your decision; nothing was changed.
3. Under the current rules, an `accept_as_is` decision does not re-include sessions the gate excludes; it
   only clears the review check.

## Decisions of 2026-12-04 and the resulting rules (implemented; human review file still NOT created)

The user classified the exceptions on 2026-12-04. The decisions are recorded in
`config/data_anomalies.json` v2 (`classified_events`, `post_event_warmup`, `gap_rule`), and the rules
they produce are implemented in `nse_trader/marketdata/session_rules.py`. The same rules apply in
`acquire status`, the readiness gate (v3) and `HistoricalSource`. Nothing adjusts or repairs a price.
The human review file was **not** created; the review check still fails until a person writes it.

Each session is in one of three states:

- **excluded**: data withheld everywhere;
- **not tradeable**: valid data, served as history to later sessions, but the instrument may not be
  traded in that session;
- **eligible**: neither of the above.

| Pattern | Class (register) | Rule |
|---|---|---|
| A demerger ex-dates (SIEMENS, STLTECH, TMPV, VEDL, HEGAM, RELIANCE, ITC) | `DEMERGER_EX_DATE` | Event date excluded. The next 20 **complete** sessions are `POST_EVENT_WARMUP` (history only). Pre-event history is kept. No adjustment. |
| B price-band moves (PAYTM, IIFL, TARIL, AVANTIFEED, SARDAEN, TEJASNET) | `PRICE_BAND_MOVE` | Data kept (genuine). The session is `PRICE_BAND_SESSION`, not tradeable, so no fill is assumed for a locked stock. The next session is eligible. |
| C opening-band prints (GRAVITA, KIRLOSENG, NAVA, TECHNOE 2025-04-07; SANSERA 2026-02-03) | `OPENING_BAND_PRINT` (`market_wide_gap`) | Kept and eligible, with an annotation. Prices and volume are unchanged. Entries fill at the earliest at the 1-minute open of 09:20 (end of the first completed 5-minute bar in the earliest window), so the 09:15 print is never an entry fill; a test checks this. |
| D NMDC 2022-10-27, SCI 2023-03-31 | `PRICE_BASIS_BREAK` | All earlier sessions are `PRICE_BASIS_QUARANTINE` (excluded). The event date is excluded, then the 20-session warm-up applies. No adjustment. |
| E ASTERDM 2024-04-23 | `SPECIAL_DIVIDEND_EX_DATE` | Event date excluded, then the 20-session warm-up. No estimated dividend adjustment. |
| F FORCEMOT 2024-02-14 | `DATA_RESUMPTION` | Missing sessions stay `MISSING_SESSION`. The resumption session is excluded, then the 20-session warm-up. |
| G RELIANCE 2025-08-14, VEDL 2025-08-26 | `ORDINARY_DIVIDEND` | Kept as-is, with an annotation. |
| H VEDL 1d quarantine | (quarantine) | `HistoricalSource.daily_close` never returns a quarantined daily bar, including through the old "unchecked" fallback. The previous close is then `missing` and the observation is rejected. A 1-minute close is never substituted. |
| H DRREDDY 2024-10-17 | (quarantine) | Unchanged: excluded `QUARANTINED`. |
| H GODREJIND | `BASIS_UNVERIFIED` | Unresolved: every session is excluded (now also in the readiness gate, not only in `acquire status`). |
| H HEGRAPHITE | (identity) | Not joined to HEGAM. History before the new identity is excluded (`BEFORE_IDENTITY_VALIDITY`), so it needs 20 sessions of its own before any lookback is complete. |

**Warm-up length.** The longest cross-session lookback in the engine is 20 sessions:

| Lookback | Sessions |
|---|---|
| Average daily traded value (common v1–v3) | 20 |
| RVOL baseline (all baselines and experiments) | 10 |
| Previous close | 1 |

The register's warm-up is therefore 20 complete sessions. A historical run whose longest lookback
exceeds the register's warm-up is refused (`BacktestError`).

**Gap rule.** The opening gap is measured against the **validated official previous close**: the
Upstox daily close, cross-checked against the previous session's 1-minute bars from 15:00
(±0.1 %, as in common@3). The last 1-minute close is used only when the official close is missing,
quarantined or fails that cross-check. Special and non-trading sessions are never the previous
session. A gap beyond 20 % that no classified event covers is `UNEXPLAINED_GAP` (excluded). A
classified event's gap is annotated, never removed. Execution restrictions remain separate (circuit
scenarios).

## Gate v3 result (2026-12-04, 75.7 min, read-only): 4 new unexplained gaps for review

Gate v3 fingerprint `37358af8e67922ab27f465074144ad3fbe2458539bded32759cc6311c2db7968`. 12 of 13
checks pass; `corporate_action_review` fails because no review file exists. It lists 32 exceptions:

- 24 classified events (decided, awaiting the review file);
- 4 instrument-level items (VEDL, DRREDDY, GODREJIND, HEGRAPHITE);
- 4 **new** unexplained gaps under the official-close rule, listed below. None of them is decided yet.

| Symbol, date | Gap vs validated official close | Last-1m gap | Previous regular session | Note |
|---|---|---|---|---|
| IFCI 2024-01-23 | +29.0 % | +29.0 % | 2024-01-19 | Spans the 2024-01-20 Saturday special session (no longer a previous session) and the 2024-01-22 holiday: two trading days of movement |
| IRCON 2024-01-23 | +20.7 % | +20.8 % | 2024-01-19 | Same span as IFCI |
| KFINTECH 2025-04-07 | -20.0 % (just beyond the limit) | -19.5 % | 2025-04-04 | Market-wide crash day, like pattern C |
| FINCABLES 2026-11-09 | +21.3 % | +20.5 % | 2026-11-06 | Beyond a 20 % band; cause unknown |

These sessions are excluded as `UNEXPLAINED_GAP` until the user classifies them. Nothing was changed.

## Decisions of 2026-12-06 (implemented; human review file still NOT created; gate not yet re-run)

### 1. Previous-session reference: special sessions

The gate v3 rule "a special session is never the previous close" was wrong (user decision 2026-12-06).
Two kinds of session are now kept apart:

- **reference session**: a valid exchange session whose official close is the next session's previous
  close. These are the regular sessions plus the special live sessions.
- **strategy session**: a regular session of the ordinary strategy schedule.

There are 9 special reference sessions:

| Date | Session |
|---|---|
| 2022-10-24 | Muhurat |
| 2023-11-12 | Muhurat |
| 2024-01-20 | Saturday live |
| 2024-03-02 | DR live |
| 2024-05-18 | DR live |
| 2024-11-01 | Muhurat |
| 2025-02-01 | Budget Saturday |
| 2026-02-01 | Budget Sunday |
| 2026-11-08 | Special |

The reference index decides: a day is special when the index traded but the day is flagged special or
non-trading, or when every bar is outside 09:15–15:29. That last case covers the weekday Muhurat days
2022-10-24 and 2024-11-01, which gate v3 had **wrongly counted as regular strategy sessions**. Regular
strategy sessions are now 1,210 (gate v3 counted 1,212).

How special sessions are handled:

- A special session is always excluded from strategy signals, indicator windows, warm-up counts and
  execution.
- Its official close is validated against the session's **own** last 30 minutes. The window ends at the
  reference index's last bar for that day: 15:29, 12:29 or 19:14 / 18:59. The tolerance is ±0.1 %, and
  every stored row must be a sane bar in time order.
- A validated close is the previous close for the next session, both for the gap rule and in the
  backtest input builder.
- When a special close is missing, invalid, quarantined or fails the check, the next session is
  excluded as `PREVIOUS_SESSION_UNVERIFIED` (fail closed).

Internal-data verification (read-only):

| Case | Special session | Official (daily) close | Last-30-min 1m range | Next open | Gap vs special close | Result |
|---|---|---|---|---|---|---|
| IFCI 2024-01-20 → 2024-01-23 | 375 bars, 09:15–15:29 | 38.50 | 38.50–38.50 (15:00–15:29) | 41.40 | +7.5 % | verified; no longer an exception |
| IRCON 2024-01-20 → 2024-01-23 | 375 bars | 267.10 | 264.00–271.00 | 275.05 | +3.0 % | verified; no longer an exception |
| FINCABLES 2026-11-08 → 2026-11-09 | 70 bars, 14:20–15:29 | 1309.00 | 1307.00–1309.20 | 1323.00 | +1.1 % | verified; no longer an exception |

**New finding.** For 13 stocks the special-session daily close fails its cross-check on the five
special days up to 2024-05-18:

> BANKBARODA, BPCL, CANBK, HINDPETRO, IOC, M&MFIN, MPHASIS, SOBHA, TATACONSUM, TATASTEEL, TECHM,
> UNIONBANK, UTIAMC

The cause is not special-session-specific. On **regular** days too, the Upstox daily close sits a nearly
constant amount above the 1-minute close until about mid-2024 (for example IOC about +₹7, BPCL about
+₹10.5, TATASTEEL about +₹3.7, MPHASIS about +₹55). From about 2024-07 the two agree. This is a
daily/intraday basis difference of the same kind as VEDL's. Nothing was changed. These stocks' sessions
after those special days are excluded as `PREVIOUS_SESSION_UNVERIFIED`. On regular days the strategy's
own previous-close cross-check (common@3) will quarantine such disagreeing daily closes. Whether to
record a 1d quarantine for these stocks is a user decision.

### 2. KFINTECH 2025-04-07: provisional OPENING_BAND_PRINT

The user's label `OPENING_PRICE_BAND_PRINT` maps to the existing class `OPENING_BAND_PRINT`, with
`provisional: true` in the register.

Internal evidence:

- Validated official previous close 1036.00 (2025-04-04; the last 1-minute close was 1030.00).
- The 09:15 bar opened at 828.80, exactly −20.00 % of that close. It had O/H/L/C
  828.80/937.40/828.80/930.70 and volume 99,988.
- From 09:16 to 09:19 the stock traded 920.60–999.00. No bar after 09:15 reaches 828.80.
- Daily O/H/L/C 828.80/1030.00/828.80/996.20, volume 1,231,243 (the 1-minute bars sum to 1,230,537).
- Nifty 50 opened −5.0 %.

The applicable price band is **not verifiable from internal data**: no exchange band record is held, and
the band is inferred from the arithmetic only.

**Rule, applied to every OPENING_BAND_PRINT** (strengthened, so the five earlier prints are re-checked):

- The session is tradeable only if the minute data shows trading away from the opening print before the
  earliest entry (09:20). For a downward print a bar must trade above it; for an upward print, below it.
  The previous close used must be the validated official one.
- Otherwise the session is `PRICE_BAND_SESSION` (data kept, no fill assumed).
- The opening print itself is never a fill.

All six prints pass: GRAVITA, KIRLOSENG, NAVA, TECHNOE, KFINTECH and SANSERA each traded away within the
09:15 minute. Final classification: KFINTECH 2025-04-07 is OPENING_BAND_PRINT (provisional), eligible,
with an annotation.

### 3. Counts after these decisions (read-only re-derivation of the gate's exclusion step, 2026-12-06)

| Category | Count |
|---|---|
| Sessions | 555,558 |
| Eligible | 548,952 |
| Excluded | 6,367 |
| Not tradeable | 239 (233 warm-up, 6 price-band) |
| Defects | 0 |
| Unexplained gaps | **0** (gate v3: 4) |
| `PREVIOUS_SESSION_UNVERIFIED` | 86 |
| `SPECIAL_SESSION` | 1,880 (now includes the two weekday Muhurat days) |
| Special-session closes | 4,017 validated, 87 unverified |

The 87 unverified special-session closes:

| Stocks | Special days | Cause |
|---|---|---|
| The 13 stocks above | 5 each | daily/1m offset |
| VEDL | 9 | 1d quarantine |
| GODREJIND | 9 | basis unverified |
| FORCEMOT | 2 | no data (inside its data hole) |
| NMDC, SCI | 1 each | price-basis quarantine |

Review exceptions are now the 25 classified events plus the 4 instrument-level items: 29 in all,
assuming the re-run gate reproduces this re-derivation.

Fingerprint: the dataset files (manifest, journal, shards, checksums) are unchanged. Recomputing the old
fingerprint with register v2 gives gate v3's `37358af8…7968`. Register v3 (KFINTECH) changes the
fingerprint to `58d71fbf99256ce88699a9bef9db702a0e0d2221ea642f2c19dc9e71d84e96ce`. The gate version is now
4 (new report field `special_reference_closes`). The gate v3 report no longer unlocks anything, and the
readiness gate **must be re-run**.


## Gate v4 result (2026-12-09, read-only)

Run with register v3 and the 2026-12-06 rules. No code, data, manifest, journal, checksum or register change; no human
review file; no backtest.

- 12 of 13 checks passed. `corporate_action_review` failed: no human review file for 29 exceptions. `passed` is false;
  historical replay stays refused.
- Fingerprint `58d71fbf99256ce88699a9bef9db702a0e0d2221ea642f2c19dc9e71d84e96ce`.
- 555,558 sessions: 548,952 eligible, 6,367 excluded, 239 not tradeable (233 warm-up, 6 price-band). 0 unexplained gaps.
- 86 PREVIOUS_SESSION_UNVERIFIED: 13 offset stocks x 5 (sessions after 2022-10-24, 2023-11-12, 2024-01-20, 2024-03-02,
  2024-05-18; the special close is outside the session's own last-30-minute range), VEDL 9 (1d quarantine), GODREJIND 9
  (basis unverified), FORCEMOT 1 (2024-02-14; no stored data on 2024-01-20), NMDC 1 and SCI 1 (2022-10-25; price-basis
  quarantine). 87 special closes unverified (FORCEMOT 2023-11-12 is not followed by a stored session before the next
  special day).
- 13-stock daily/1-minute offset on regular sessions: the daily close fails the 1-minute cross-check on 8,058 regular
  sessions from 2022-01-03 until 2024-06-13 .. 2024-08-08 (by stock). The gate leaves 7,990 following sessions eligible
  (their gap is checked against the last 1-minute close and none exceeds the limit); `common@3` eligibility rejects an
  entry whose previous close is quarantined (code reading, not exercised on real data). Open user decision.
- All 110,278 dataset and config files byte-identical before and after the run.

## Decisions of 2026-12-09, review file and gate v5 (2026-12-10/11)

**Decision 1 (13 stocks: BANKBARODA, BPCL, CANBK, HINDPETRO, IOC, M&MFIN, MPHASIS, SOBHA, TATACONSUM,
TATASTEEL, TECHM, UNIONBANK, UTIAMC):** daily bars quarantined only over each verified mismatch period
(2022-01-03 to BANKBARODA 2024-06-27, BPCL 2024-08-08, CANBK 2024-06-13, HINDPETRO 2024-08-08, IOC
2024-07-11, M&MFIN 2024-07-15, MPHASIS 2024-07-09, SOBHA 2024-06-18, TATACONSUM 2024-07-25, TATASTEEL
2024-06-20, TECHM 2024-07-18, UNIONBANK 2024-07-18, UTIAMC 2024-07-16). The stocks and their 1-minute
histories stay in. In those periods the previous close is the previous regular session's validated final
1-minute close (LAST_1M_CLOSE). One rule (`session_rules.previous_close_reference`) is used by the gate,
`InputBuilder` / strategy and special-session closes; a session without a usable reference is NOT
TRADEABLE (`PREVIOUS_CLOSE_UNVERIFIED`). Discrepancy found and fixed: the gate fell back to the last
1-minute close where the strategy rejected the session, and the two used different "previous session"
definitions (stored vs calendar). Regression tests: `PreviousCloseConsistencyTests` (6).

**Decision 2 (VEDL):** daily-bar quarantine narrowed to 2022-01 and 2023-07. Finding: the offset (about
Rs 20) actually spans 2022-01-03..2024-09-09 (661 sessions); outside the two months VEDL's daily close
disagrees with the 1-minute range and those sessions fail closed (610 not tradeable). Extending the
quarantine to the full span would make them tradeable through LAST_1M_CLOSE; that is a user decision.

**Review file:** `runtime/backtest/dataset_review/upstox-v3-1m-v001.json`, 42 decisions (27 exclude,
15 accept_as_is), each with classification, treatment, periods, decided_by / decided_at and evidence.

**Gate v5 (read-only): PASSED, 13/13.** Fingerprint
`e766e9b439ebd101db8a2e00a47c81928a56891f5e52ce5cccbb6e7ac946b361`. 555,558 sessions: 547,770 eligible,
6,298 excluded, 1,490 not tradeable (1,262 PREVIOUS_CLOSE_UNVERIFIED, 233 POST_EVENT_WARMUP, 6
PRICE_BAND_SESSION). Remaining PREVIOUS_SESSION_UNVERIFIED exclusions: 17 (GODREJIND 9, VEDL 5,
FORCEMOT 2024-02-14, NMDC and SCI 2022-10-25). Previous-close references: 531,958 validated daily, 8,112
LAST_1M_CLOSE, 4,087 special close, 480 unchecked, 660 quarantined (rejected), 602 missing. Dataset
files byte-identical before and after.
