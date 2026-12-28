# Data permission and vendor enquiries (drafts, not sent)

Prepared 2026-12-03. **Nothing here has been sent.** The user reviews, edits
and sends each message personally. Replace every `[placeholder]`. When a
reply grants something, the user records it in `config/data_permissions.json`
with the reply as evidence (format: `docs/ARCHITECTURE.md` 3c).

## What we need, per security and trading session

| need | why |
| --- | --- |
| ISIN, symbol, series (EQ, BE, RR, ...) as of each session | series eligibility on that date |
| Normal-market eligibility / security status as of each session | context (recorded, not yet a rule) |
| Price-band type: fixed band or F&O dynamic range | fixed and dynamic limits are treated differently |
| Fixed band % and **exchange-published absolute** lower/upper limits | circuit eligibility |
| F&O starting operating range | context only, never a limit |
| **Every intraday widening of the F&O range, with its time and new range, and confirmation that the record is complete** | the only way to know the actual F&O limit historically |
| Surveillance stage (ASM/GSM) as of each session | context |
| Publication time, file name, corrections and their times | point-in-time replay |

Date range of interest: [e.g. 2020-01-01 to today]; at minimum from
2024-07-08. Equity cash market, Nifty 500 constituents (or all NSE equities).

## Questions for every provider

1. Do you provide each item in the table above, and from which date?
2. Are absolute fixed-band limits available for dates before 2024-07-08?
3. Do you have a historical record of intraday F&O range widenings (time,
   new range)? Is it complete for every day?
4. How are corrections published, and do files carry a publication time?
5. Delivery method and format (file, API, SFTP); how far back on day one?
6. Licence terms: does it allow (a) automated retrieval, (b) local storage,
   (c) personal, non-commercial backtesting, (d) any redistribution (we need
   none)? What happens to stored data when the licence ends?
7. Price for an individual, non-commercial user; is there a retail tier?

---

## Draft 1: NSE / NSE Data & Analytics (marketdata@nse.co.in)

Subject: Permission request: personal, non-commercial use of NSE historical equity reference files

Dear NSE Data & Analytics team,

I am an individual building a personal, non-commercial research tool to
backtest intraday equity strategies on my own computer. I do not intend to
redistribute any data or offer any service to others.

I would like to use the following NSE files for past trading dates:
- the CM security master (`NSE_CM_security_<DDMMYYYY>.csv.gz`),
- the security list with price bands (`sec_list_<DDMMYYYY>.csv`),
- price band changes (`eq_band_changes_<DDMMYYYY>.csv`),
- the full bhavcopy (`sec_bhavdata_full_<DDMMYYYY>.csv`).

Your website terms of use prohibit automated collection and storage without
NSE's prior written permission, so I am asking before doing either.

1. May I download these files automatically (at a low rate, e.g. one file
   every few seconds, outside market hours) and store them locally for
   personal backtesting? If yes, on what conditions and for how long?
2. If that is not possible, which licensed NSE DAL product covers historical
   series, fixed price bands (absolute limits) and the security master, from
   what date, and at what price for an individual non-commercial user?
3. Does any NSE product record the intraday widening of F&O stocks' dynamic
   price ranges (time and new range) for past days?
4. Are absolute price-band limits available for dates before 08-07-2024?
5. Would the NSE Data Sharing Policy (SEBI circular of 20-12-2024) cover
   personal, non-commercial backtesting?

Thank you. I am happy to sign any terms required.

Regards,
[Your name]
[Contact details]

## Draft 2: NSE Indices Ltd (niftyindices.com)

Subject: Permission request: automated download of the Nifty 500 constituent list for personal use

Dear NSE Indices team,

For a personal, non-commercial research tool, I would like to download the
Nifty 500 constituent file (`ind_nifty500list.csv`) from niftyindices.com
automatically, about once a week, and keep a local copy.

Your terms of use require express written consent for automated collection
and prior written permission for storage. May I have that permission, and on
what conditions? I would also like to know whether a dated history of
Nifty 500 constituents (additions and deletions with effective dates) is
available, and under what licence.

Regards,
[Your name]
[Contact details]

## Draft 4: NSE MCP servers (marketdata@nse.co.in, or the contact NSE names for the MCP)

Background (investigated 2026-12-03, SYSTEM_CAPABILITIES 5.6): NSE offers two
public MCP servers, `https://mcp.nseindia.in/bhavcopy/cm/mcp` (end-of-day
bhavcopy history, about 5 years) and `https://mcp.nseindia.in/cmmkt/mcp`
(delayed capital-market data). The MCP page says access is "for informational
purpose only and not using it for any commercial purposes", that it grants no
licence, and that NSE's Terms of Use apply. Those terms forbid automated
collection, storage without written permission and use "for any gaming,
virtual trading or simulation activities under any circumstances whatsoever".

Questions:
1. **Automated access.** May a personal, non-commercial program (not only an
   AI chat assistant) call the two NSE MCP servers directly? If yes, at what
   rate and volume, at what times, and with what identification? For
   example: about 20 calls per stock to read 5 years of daily history for
   500 stocks once, then one update call per stock per day.
2. **Local storage and retention.** May the responses (daily OHLCV, index
   history, corporate actions) be stored locally and kept as a historical
   record? For how long, and what happens to stored data if access is
   withdrawn or the terms change?
3. **Personal algorithmic backtesting.** May this data be used for personal,
   non-commercial backtesting of intraday cash-equity strategies on one's own
   computer, with no redistribution and no service to others?
4. **Paper trading and simulation.** Does the clause on "gaming, virtual
   trading or simulation activities" prohibit (a) backtesting and (b) paper
   trading for one's own learning and evaluation, with no money and no other
   users? If it does, is there any route (written permission or a licensed
   product) that allows it?
5. **Corporate-action data.** May the corporate-action records
   (`get_corporate_actions`: ex-date, purpose, type, adjustment factor) be
   stored and used to adjust historical prices for splits and bonuses in a
   personal backtest? Is the adjustment factor an official NSE value? Are
   demergers and rights issues available with adjustment factors?
6. **Data questions.** Is the `close` field the official closing price or the
   last traded price? Why is the 08-11-2026 special (Muhurat) session missing
   from `get_stock_history`? Will price bands (circuit limits) or historical
   index constituents be added?

Draft message:

Subject: Permitted use of the NSE MCP servers for personal, non-commercial research

Dear NSE team,

I have connected an AI assistant to your NSE MCP servers (nse-bhavcopy and
cm-market) and find them very useful. Before going any further I want to make
sure my intended use is permitted. I am an individual; my use is personal and
non-commercial, and I will not redistribute any data or offer a service.

[paste questions 1-6 above]

I will not do any of this unless you confirm it is allowed. Thank you.

Regards,
[Your name]
[Contact details]

## Draft 3: data vendors (TrueData, Global Datafeeds, Accelpix, Tick Data)

Send separately to each vendor's sales or support address (from their own
website).

Subject: Historical NSE equity reference data (price bands, series): availability and licence

Hello,

I am an individual looking for historical NSE equity reference data for
personal, non-commercial backtesting (no redistribution). Before considering
a subscription, could you tell me:

1. Do you provide, per security and trading day: series, fixed price band %
   and the exchange-published absolute upper/lower limits, and from which date?
2. For F&O stocks, do you record the intraday widening of the dynamic price
   range (time and new range)? Is that record complete?
3. Do you provide security-master history (series and status changes by date)
   and dated index constituents (Nifty 500)?
4. How do you handle corrections, and do records carry publication times?
5. Is your redistribution of this data authorised by NSE, and does your
   licence allow automated download, local storage and personal backtesting?
   What happens to downloaded data when a subscription ends?
6. Price and delivery format (API or files).

Thank you,
[Your name]

## Draft 5: NSE Data & Analytics, surveillance indicators (prepared 2026-12-29, not sent)

Send to marketdata@nse.co.in after checking the address on NSE's own site.

Subject: Permission or licence for the daily surveillance indicator file, private paper trading

Dear NSE Data & Analytics team,

I am an individual running a private paper-trading program on my own computer: virtual money only, no other users, no
service, no redistribution. Before the program considers a stock, I want it to check whether the stock is under long-term
ASM, short-term ASM, GSM or ESM, so that it leaves such stocks out.

NSE publishes this once a day in the consolidated surveillance indicator file (REG1_INDddmmyy.csv), and I understand that
your Masters Data product also carries a surveillance indicator. Your website terms restrict automated collection,
storage and use for virtual trading, so I am asking first.

1. May I retrieve this one file automatically once per trading day, store it locally, and use it for private paper
   trading? If yes, by which method, on what conditions and until when?
2. If not, which licensed product contains all four measures, is it open to an individual, and what does it cost?
3. At what time is the file published, and does a file dated T apply to trading on T or on the next trading day?
4. Could you send the file's specification: exact column names, codes and the meaning of 100?
5. If a stock is missing from the file, does that mean it is under no measure?
6. May files already stored be kept after the permission ends?

Regards,
[Your name]
[Contact details]

## Draft 6: Upstox, surveillance indicator in the instrument file (prepared 2026-12-29, not sent)

Send through Upstox's developer support or community.

Subject: Request: ASM / GSM / ESM indicator in the instrument JSON

Hello,

I use the Upstox API with virtual money only. The instrument files contain series, security type and the MIS list, but I
found no field for exchange surveillance measures.

1. Is the stage of long-term ASM, short-term ASM, GSM and ESM available anywhere in the API today?
2. If not, could it be added to the daily NSE instrument file, one field per measure?
3. Does `security_type` ever reflect a surveillance measure?
4. Does the corporate-actions endpoint list events before their ex-date, and how is `ratio` to be read for a bonus and for
   a split?

Thank you,
[Your name]

---

## After a reply

- Keep the reply (email or PDF) yourself; record its SHA-256 and, if you wish,
  its path in the permission record.
- Record exactly what it allows, per use, plus coverage dates, expiry and
  what it says about continued use after expiry (or `null` if it says nothing).
- For surveillance data the record needs the use `paper_trading: true` (added 2026-12-29; absent means not allowed).
- Then we choose the source and build its importer or fetcher.
