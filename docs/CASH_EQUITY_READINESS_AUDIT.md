# Cash-equity readiness audit

Audit date: 2026-12-03 (engine v0.10.0, scanner config 0.6.0; updated for Stage 1.3, config 0.7.0).
Scope: NSE cash equities (Nifty 500) and NSE indices; intraday long and short
cash-equity trading. F&O is out of scope. This milestone added no scanning,
no paper orders and no real orders. It did not loosen any rule.

The machine-readable version of this audit is `python -m nse_trader readiness`
(`nse_trader/readiness.py`). Its control registry holds the facts below. It
also probes the local files for the numbers in section 2, so it does not
recompute them from memory. The UI shows that output on **System Health** and
**Risk Control**.

**Decision: NOT READY, for both live intraday trading and backtesting.**
- Live intraday: 11 of 15 critical controls are unresolved.
- Backtesting: 16 of 20 critical controls are unresolved.

Status values:

| status | meaning |
| --- | --- |
| IMPLEMENTED AND VERIFIED | Code exists and was checked against real data. The scope of that check is stated. |
| IMPLEMENTED BUT UNVERIFIED | Code exists, but it was not checked with real data, or the check is incomplete. |
| MISSING | No code exists, whatever the state of the data source. |
| BLOCKED BY PERMISSION | Code exists, but its only data source needs written permission or a licence that is not recorded. |
| NOT APPLICABLE | Outside the agreed scope. |

The overall status is READY only when every critical control is IMPLEMENTED
AND VERIFIED or NOT APPLICABLE. Even then, the user still has to record a
decision. The UI also shows NOT READY when the engine's answer is
inconsistent or missing.

---

## 1. Cash-equity eligibility controls

How to read the columns:
- **Current/hist.** says whether the data is current or historical.
- **Real data?** says whether the control was tested with real data.
- **Fails closed?** says whether missing data blocks the stock.

| control | current implementation | data source | current/hist. | real data? | fails closed? | remaining | status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Series EQ (BE, RR and others fail), current | `series` check from a verified source (Stage 1.3): live = Upstox instrument file with a fetch record fetched today ≥ 06:30 IST, key/ISIN/symbol/series agreeing with the universe; synthetic = manifest; real replay = UNKNOWN without `--reference` | Upstox `NSE.json.gz` + `NSE.meta.json` | current, checked every session | instrument_type matched all 501 members on 2026-12-03 (one day; not proof of permanent correctness); the existing file has no fetch record | **yes** (Stage 1.3): missing, stale, conflicting or unrecorded series fail | refresh the file daily with a fetch record; verify over many days | IMPLEMENTED BUT UNVERIFIED |
| Series, point in time | reference store, `--reference` | none (NSE files need permission) | historical | synthetic fixtures only | yes (unknown fails) | permitted source and importer | BLOCKED BY PERMISSION |
| ASM / GSM / ESM | `surveillance` control per side (Stage 1.3): unknown = UNKNOWN; listed = per-classification rule with separate restriction and long/short effect, applied only when the rule is verified (all four rules unverified, so listed = UNVERIFIED) | synthetic manifest only (NSE lists and `sec_list` Remarks need permission; Upstox has no field) | none for real data | no | **yes** (Stage 1.3): unknown and unverified reject | permitted source; verify each rule from the current NSE circular | BLOCKED BY PERMISSION |
| Circuit limits, fixed-band stocks, current | `circuit` check on the quote's `lower/upper_circuit_limit`; `require_circuit_data: true` | Upstox full quote | current | **yes, one session**: matched NSE `PricRg` for the stocks compared | yes | more sessions and a band-change day | IMPLEMENTED AND VERIFIED |
| Circuit limits, cash stocks with derivatives, current (B1) | same fields | Upstox full quote | current | partly: equals NSE's *starting* range; intraday widening not observed | **no** (a stale starting range would pass); live scanning stays blocked instead | verify on a widening day, or fail closed live (needs a list of stocks with derivatives) | IMPLEMENTED BUT UNVERIFIED |
| Circuit limits, historical | reference store with point-in-time bands; derivative stocks fail without a widening record | none (NSE CM security master from 2024-07-08 and `sec_list` need permission; NSE DAL licensed; Upstox has no history) | historical | synthetic fixtures only | yes: every real-replay stock fails `circuit` | permission, importer | BLOCKED BY PERMISSION |
| Short-selling restrictions | `short_selling` control on the short side only (Stage 1.3) | synthetic manifest only; none identified for real data | none for real data | no | **yes, for shorts** (Stage 1.3); longs unaffected | read the current SEBI/NSE/Upstox rules; per-stock source | IMPLEMENTED BUT UNVERIFIED |
| Upstox MIS availability | `mis` control in the common decision (Stage 1.3): unknown or not allowed blocks long and short intraday | synthetic manifest only; none verified for real data (see 1.1) | none for real data | no | **yes** (Stage 1.3) | find and verify a documented Upstox source | IMPLEMENTED BUT UNVERIFIED |
| Corporate actions | guard (Stage 1.3, `corporate_actions.py`): `no_event` / `adjusted` (split, bonus with verified factor; in memory only) pass; demerger, rights, dividend, merger, unverified factor, unexplained gap > 20 % = unresolved (BLOCKED, not ranked); no declaration = UNKNOWN | synthetic manifest only; candidate real source NSE MCP `get_corporate_actions` (permission needed; demergers and rights have factor 1.0) | historical | no | **yes** (Stage 1.3) | permitted source; decide dividend treatment; decide demerger handling | BLOCKED BY PERMISSION |
| Price, liquidity and turnover | `min_price`, `avg_daily_traded_value`, `avg_daily_volume`, `current_traded_value`, `no_trade_fraction` | Upstox candles | current and cached | one stock live; hand-calculated tests | yes | whole-universe run | IMPLEMENTED AND VERIFIED |
| Data quality (zero-volume rule) | `quality.classify_intervals` | Upstox | current and cached | yes (9.2) | yes | none | IMPLEMENTED AND VERIFIED |
| Index eligibility | indices are context only | none | none | n/a | n/a | none | NOT APPLICABLE |
| F&O contracts and widening history | out of scope | none | none | n/a | n/a | none | NOT APPLICABLE |

### 1.1 Verified facts and assumptions behind the table

Verified facts (from files on disk, 2026-12-03):
- **Index list.** The universe snapshot has 501 members: 495 EQ, 3 BE and 3 RR.
  - BE: HEGRAPHITE, HFCL, STLTECH.
  - RR: BAGMANE, BIRET, EMBASSY.
- **Instrument master.** This is the Upstox file `data/instruments/NSE.json.gz`, modified 2026-12-03 00:02 IST.
  - Its `instrument_type` equals the index list's series for **all 501** members.
  - Its fields are `cas_eligible`, `exchange`, `exchange_token`, `freeze_quantity`, `instrument_key`, `instrument_type`, `isin`, `lot_size`, `name`, `qty_multiplier`, `security_type`, `segment`, `short_name`, `tick_size` and `trading_symbol`.
  - **None of these says anything about MIS, shorting, margins or surveillance.** `readiness` re-checks this every run.
- **Restrictions now fail closed (Stage 1.3).** Before Stage 1.3, MIS, ASM/GSM and short selling were attached to candidates after acceptance and did not fail closed. Now MIS and corporate actions are part of the common eligibility decision, surveillance is part of each side's decision, and short selling part of the short side's; a candidate needs its side to be eligible. See section 10.
- **Surveillance fields have no rule.** `normal_market_eligible`, `security_status` and `surveillance_remark` are passed through from the reference store, but no rule uses them (`reference/limits.py:133-135`).

Assumptions (not verified in this project):
- **Series source.** The instrument master's `instrument_type` may be the series the stock trades in that day. This was observed on one day only, and Upstox does not document it.
- **Shorting rules.** Retail intraday short selling of EQ-series stocks may generally be allowed if squared off the same day, and BE (trade-for-trade) stocks cannot be shorted intraday. This has not been checked against a current SEBI/NSE circular or Upstox's product terms.
- **MIS endpoint.** Upstox may have a margin or charges endpoint that reflects MIS availability. It has **not** been researched, and this audit does not treat it as supported.

## 2. Historical data readiness (Nifty 500)

| question | answer | basis |
| --- | --- | --- |
| Coverage per symbol | **1 of 501** members cached: RELIANCE, with 10 × 5-minute sessions (2026-11-18 to 2026-12-02) and 31 daily bars (2026-10-19 to 2026-12-02). **500 members have nothing.** | verified on disk (`readiness` → `probes.coverage`) |
| Missing sessions and candles | none for RELIANCE within its range (every session `complete`); unknown for the other 500 | verified on disk, against the 2026 calendar |
| Daily and intraday data sufficient? | **No.** No universe-wide download has been made. Upstox documents minute data from January 2022 and daily data from January 2000, but neither has been tested at depth. | documented, not verified |
| Calendar | 2026: `provider` (Upstox API, not cross-checked). 2022–2025: `missing`. 2027: empty. Every pre-2026 weekday is `calendar_unverified`. | verified on disk |
| Corporate actions adjusted? | **Unknown.** Upstox does not document it. The cached window has no corporate action, so it cannot tell. NSE MCP prices are raw and unadjusted. | assumption / unknown |
| Historical constituents | **Not available.** Only one current snapshot exists. No source found: niftyindices publishes the current list; NSE MCP has none. | verified (search, 5.5/5.6) |
| Historical circuit limits | **Not reliably reconstructable now.** See the list below. | documented (5.5); policy decisions 2026-12-03 |
| Provenance | adequate for the cache (`data/history/manifest.json`: provider upstox, `emits_zero_volume_bars: true`, retrieval times) | verified on disk |
| Permissions | **inadequate**: no permission registry, no licensed reference dataset, every NSE source `paused` | verified on disk |

Why historical circuit limits cannot be reconstructed reliably now:
- **From 2024-07-08:** NSE's CM security master has absolute ranges, but it needs written permission.
- **Before 2024-07-08:** only band percentages exist (`sec_list`). The base price and rounding rules are unverified, so the policy is "unknown".
- **Stocks with derivatives:** no source records intraday widening.

Also unknown: whether Upstox returns every minute bar for older years. This is verified for recent sessions only.

## 3. Backtesting prerequisites checklist

| prerequisite | status | what exists | what is needed |
| --- | --- | --- | --- |
| Point-in-time universe | MISSING | current snapshot only | dated constituents (licensed), or an accepted, documented survivorship bias |
| Adjusted prices | MISSING | conflict detection only | a permitted corporate-action source; a decision to adjust or exclude |
| Intraday completeness | IMPLEMENTED BUT UNVERIFIED | per-session validation in the cache (complete, incomplete, invalid, empty) | a universe-wide `history prepare` (the user's go-ahead) and verified calendars 2022–2026 |
| Entry and exit execution assumptions | MISSING | none (the scanner only lists candidates) | an agreed fill model: decision at bar close, fill at the next bar or worse, no fill at a circuit, square-off time |
| Brokerage, STT, exchange, SEBI, stamp duty, GST | MISSING | none | a versioned cost model with sourced rates and effective dates; tests against contract notes |
| Slippage and spread | MISSING | none; no bid/ask history | an agreed conservative model (for example by liquidity bucket) |
| Short-selling feasibility | MISSING | none | point-in-time short eligibility, or a long-only first backtest |
| Position sizing and risk limits | MISSING | paper mode enforced; kill switch reported, not enforced | sizing rule and limits agreed with the user, enforced in Python |
| Lookahead prevention | IMPLEMENTED AND VERIFIED (synthetic) | replay serves only complete bars; mutation tests at seven decision points | repeat on a real replay; series and bands must be point in time (blocked) |
| Survivorship-bias prevention | MISSING | none | see point-in-time universe |

## 4. Complete blocker table

**Critical** means a control in the "critical for" scope of that column.

| # | blocker | live | backtest | status | kind |
| --- | --- | --- | --- | --- | --- |
| 1 | ASM/GSM restrictions | critical | critical | MISSING | code and data (permission) |
| 2 | Short-selling restrictions | critical | critical | MISSING | rules research, then code |
| 3 | MIS availability | critical | – | MISSING | data source unknown |
| 4 | Live circuit for stocks with derivatives (B1) | critical | – | IMPLEMENTED BUT UNVERIFIED | live verification |
| 5 | Current series from a daily source | critical | – | IMPLEMENTED BUT UNVERIFIED | code (source exists on disk) |
| 6 | Corporate actions | critical | critical | MISSING | code and data (permission) |
| 7 | Costs model | critical | critical | MISSING | code and sourced rates |
| 8 | Kill-switch enforcement, sizing, risk limits, square-off | critical | critical (except kill switch) | MISSING | code and user decisions |
| 9 | Point-in-time series | – | critical | BLOCKED BY PERMISSION | data |
| 10 | Historical circuit bands | – | critical | BLOCKED BY PERMISSION | data |
| 11 | Point-in-time universe / survivorship | – | critical | MISSING | data (no source found) |
| 12 | Adjusted prices | – | critical | MISSING | data and decision |
| 13 | Intraday completeness (universe download, calendars 2022–2025) | – | critical | IMPLEMENTED BUT UNVERIFIED | data download (user's go-ahead) |
| 14 | Execution model, slippage, short feasibility | – | critical | MISSING | design decisions |

Live scanning also stays blocked by the existing rule (9.2 open points and B1). This milestone did not change it.

## 5. Reusable existing code

- `nse_trader/scanner/eligibility.py`: the check framework. Each check has a value, threshold, detail, and unknown counts as fail. New checks (surveillance, MIS, short, corporate action) fit here as ordinary checks.
- `nse_trader/reference/` (store, limits, permissions): a point-in-time store with versioning, correction handling and a permission gate. It is ready for series, bands and surveillance remarks once a permitted source exists.
- `nse_trader/brokers/upstox/instruments.py` and `data/instruments/NSE.json.gz`: a daily-refreshed `instrument_type`, the candidate current-series source.
- `nse_trader/marketdata/history.py` and `window.prepare`: a provenance-tracked cache with per-session validation and conflict detection. Conflict detection is the hook for corporate-action events.
- `nse_trader/session_replay.py` and the Stage 6 mutation tests: the lookahead harness, reusable for a real replay.
- `nse_trader/clock.Calendar` and `calendar_sync`: year status and provider import, ready for verified years.
- `nse_trader/readiness.py`: the audit itself. It stays current because it probes the files.

## 6. Missing data sources

| need | candidates | state |
| --- | --- | --- |
| Point-in-time series, bands, surveillance remarks | NSE CM security master, `sec_list`, NSE DAL EOD product | permission or licence requests drafted (`docs/DATA_PERMISSION_REQUESTS.md`), **not sent** |
| ASM/GSM lists | NSE website lists | same permission question |
| MIS availability per stock | Upstox (no documented source found) | to research; ask Upstox |
| Short-selling rules | SEBI/NSE circulars, Upstox product terms | to read; no data feed needed for the rule itself |
| Corporate actions | NSE MCP `get_corporate_actions` (interactive), NSE corporate filings, licensed vendors | permission (Draft 4) |
| Dated Nifty 500 constituents | NSE Indices (licensed) | no source found |
| Verified calendars 2022–2025 | NSE holiday circulars | manual entry from circulars the user obtains |
| Cost rates | Upstox tariff page, statutory rates | to read and record with effective dates |

## 7. Exact next implementation steps (in order; each needs the user's agreement)

1. **Fail closed on unknown restrictions** (no new data needed).
   - Make MIS, ASM/GSM and short-selling "unknown" exclude candidates, or have `entries_allowed` refuse entries.
   - This is a rule change, so the user must decide it first. No live-scan restriction changes.
2. **Current series from the instrument master.**
   - Use the master's `instrument_type` for the `series` check.
   - Fail closed when the master file is older than the session.
   - Report disagreements with the index snapshot.
3. **Cost model** (`nse_trader/costs.py`).
   - Use sourced, dated rates for brokerage, STT, exchange, SEBI, stamp duty and GST.
   - Test against hand-calculated contract notes. Python only.
4. **Short-selling and MIS research.**
   - Read the current circulars and Upstox terms, and record the facts in SYSTEM_CAPABILITIES.
   - Ask Upstox whether per-stock MIS availability is exposed.
5. **Corporate-action guard.**
   - Detect a large unexplained daily discontinuity in the cache and mark the affected sessions as `unknown` for indicators.
   - This is fail-closed detection, not adjustment. It needs no external data.
6. **Verified calendars for 2022–2025.** The user supplies the NSE circulars; `calendar_sync` records them as `verified`.
7. **Universe-wide `history prepare`.** Only after the user's go-ahead (Upstox rate limits; read only). Then rerun `readiness` for real coverage numbers.
8. **Risk controls design.** Sizing, limits, square-off and kill-switch enforcement, agreed with the user and recorded in `docs/ARCHITECTURE.md`.
9. **Point-in-time data.** Only after the permission answers, and only if the user records the permission.

## 8. Test results (2026-12-03)

- **Python:** `python -m unittest discover -s tests -t .`: **349 tests, all passing**, 63 s. 19 of them are new in `tests/test_readiness.py`. They cover:
  - the decision rule (no READY while any critical control is unresolved);
  - the five labels;
  - complete control records;
  - the audited blockers and their fail-closed answers;
  - agreement with the scanner's restriction constants;
  - the facts and assumptions split;
  - the probes: empty project, coverage counts, a cached member, missing sessions from the calendar, restriction-field detection that ignores `short_name`, series agreement, stale universe, calendar years;
  - that the audit writes nothing;
  - the CLI envelope and exit code 1.
- **API:** `ui/api`: **34 tests passing**. The new endpoint `/api/system/readiness` runs `readiness` only, takes no arguments and is in the route inventory. Checked live: SYSTEM label, exit 1, NOT READY; POST returns 405.
- **Frontend:** **54 tests passing**, 9 of them new in `src/test/readiness.test.tsx`. They cover:
  - NOT READY in both scopes;
  - the five labels;
  - the control tables and expanded details;
  - the historical panel;
  - API offline;
  - engine error;
  - an inconsistent READY still shown as NOT READY;
  - Risk Control restrictions and risk controls;
  - no bare READY anywhere.

  `tsc -b && vite build` is clean.
- **Unchanged:** live scan without `--replay` exits 2; scanner config 0.6.0; the engine changes are `nse_trader/readiness.py` (new) and the `readiness` command only.

## 9. Recommended backtesting-readiness decision

**Do not start a real-data backtest yet.** It would be:
- **survivorship-biased** (current constituents only);
- **unable to apply circuit bands** (every real-replay stock fails `circuit`);
- **blind to surveillance and shorting restrictions**;
- **unadjusted** for corporate actions;
- **without costs or slippage**.

Its results could not support any claim about a strategy.

**Recommended path:** do steps 1–5 of section 7 first. They need no new external data, and they make the existing scanner fail closed on what it cannot know. Then choose one of the two below, as a recorded decision:

- **(a) Wait for permissions** (point-in-time series and bands, corporate actions).
- **(b) A clearly labelled "research-grade" backtest** with all of these:
  - long only;
  - 2024-07-08 onwards;
  - the documented survivorship bias accepted;
  - stocks with derivatives excluded;
  - conservative costs and slippage.

  Its results would be exploratory only and must not be described as evidence of profitability.

## 10. Stage 1.3 update: eligibility and fail-closed safety (2026-12-03)

What changed (no rule was loosened, no threshold or indicator changed, live
scanning stays blocked, nothing was fetched):

| control | before | after (blocks?) |
| --- | --- | --- |
| Series, current | universe snapshot, age unchecked | live: instrument file with a fresh fetch record and key/ISIN/symbol/series agreement; real replay UNKNOWN without `--reference` (**blocks**) |
| MIS | `unknown` tag on accepted candidates | common control; unknown or not allowed **blocks both sides** |
| Surveillance | `unknown` tag | per-side control; unknown **blocks**; listed stocks follow a per-classification rule (restriction and per-side effect kept separate); an unverified rule **blocks** |
| Short selling | `unverified` tag on shorts | short-side control; unknown **blocks shorts only** |
| Corporate actions | none | guard: unresolved or unknown **blocks both sides**; unresolved is not ranked |

Readiness statuses after Stage 1.3: series (current) IMPLEMENTED BUT
UNVERIFIED, surveillance BLOCKED BY PERMISSION, short selling and MIS
IMPLEMENTED BUT UNVERIFIED, corporate actions BLOCKED BY PERMISSION; all five
fail closed.

Evidence sources and freshness:
- Synthetic datasets (generator v4): MIS, short selling, surveillance and
  corporate actions declared per instrument in the manifest; data time =
  `generated_as_of`.
- Live: series from `data/instruments/NSE.json.gz` (modified 2026-12-03 00:02
  IST, before fetch records existed, so it has none and live series are
  UNKNOWN); MIS, surveillance, short selling and corporate actions: no source,
  UNKNOWN.
- Real replay (`data/history`): no source for any of them; UNKNOWN. A scan of
  2026-12-02 12:00 rejects all 501 stocks, each with the failed controls,
  sources and reasons in the audit.

Surveillance rules recorded in `scanner/restrictions.py` (`SURVEILLANCE_RULES`).
**None is verified** against a current NSE circular, so none is applied:

| classification | restriction (as recorded) | long | short |
| --- | --- | --- | --- |
| GSM | graded surveillance: trade-for-trade; higher stages add deposits and limit trading frequency | blocked | blocked |
| ESM | enhanced surveillance: trade-for-trade | blocked | blocked |
| ASM-ST | short-term ASM: higher margins by stage | unknown | unknown |
| ASM-LT | long-term ASM: higher margins by stage; trade-for-trade at some stages | unknown | unknown |

Open questions for the user:
1. **Dividends** are treated as unresolved (no adjustment is applied). This is
   the fail-closed default until you decide how to treat them.
2. **Demergers** stay unresolved: their published factor (1.0 on NSE MCP)
   does not describe the price change.
3. **Surveillance rules** need verification from current NSE circulars before
   any of them can mark a stock RESTRICTED instead of rejecting it.
4. **Daily instrument-file refresh** with a fetch record is required for any
   live series pass; today it is a manual `instruments refresh`.

Readiness after Stage 1.3: still **NOT READY** (live 11 of 15, backtest 16 of
20 critical controls unresolved). The controls now fail closed, but none has a
verified real-data source.
