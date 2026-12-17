# M8 — Tax estimate and capital gains

Status: **approved** 17 December 2026 (all seven recommendations). Built on the `m8-tax` branch.

## Goal

Know, at any point in the year, **what tax you will owe** and **why**: the capital gains you have
already made (short and long term, per sale, per lot), the gains sitting in what you still hold and when
each lot turns long term, how much tax-free long-term gain you can still take before 31 March, and
whether an advance-tax instalment is due. Every rupee traces back to a buy and a sell you can open.

M8 is the numbers. Filling the ITR (schedules, AIS reconciliation, the JSON) is M9.

## What your data says (17 Dec 2026)

Counted on your PC from your database; only counts went into this document, no amounts, names or
account numbers.

- **Shares**: 21 holdings in your Zerodha demat, all with Kite's average price. The CDSL CAS shows
  holdings every month since Sep 2024 but **no trades**, and Kite Connect only gives today's trades.
  **18 Zerodha contract notes** (Apr 2025 to Dec 2026) are already in the Postbox, filed but unread.
  About 18 holdings left the demat since late 2024, **14 of them in September 2026**: those are sales
  (or a transfer) whose gains count in this tax year.
- **Funds**: 13 holdings across two accounts (equity index and flexi-cap, two gilt funds, a gold fund
  and a gold fund of funds); the CDSL CAS gives cost for 8 of them, but **no fund transactions**, so
  there are no purchase dates or lots yet. Fund units have **never gone down**: no redemptions so far,
  so no fund gains to tax yet, but the harvesting and "turns long term" views need the lots.
- **CAMS and KFintech mails** are in the Postbox: about 46 CAMS statements of account and 65 KFintech SIP
  confirmations. These carry purchase dates, NAVs and units, but they are per folio and partial.
- **Groww SIP debits** are in the ledger (M7: 190 rows, all filed as SIP & mutual funds). They show
  money going out, not which fund or how many units.
- **Income**: salary, savings interest (quarterly) and small dividends are categorised in the ledger
  (M6). Bank credits are take-home pay, after TDS, so gross salary needs Form 16 or your figure.
  One ITR intimation is in the Postbox; no AIS, 26AS or Form 16 yet.
- **Kite** is waiting for its daily login (last good sync 6 Dec). There is no Groww connection.

## The rules M8 applies

Checked 17 Dec 2026 against the Income-tax Act, 2025 (in force from 1 April 2026; "tax year"
replaces "previous year") and Budget 2026. Sections are given with the new number and the old one.

| What | Short term | Long term |
|---|---|---|
| Listed shares, equity funds, equity ETFs (STT paid) | held ≤ 12 months: **20%** (s.196, old 111A) | > 12 months: **12.5%** on gains above **₹1.25 lakh a year** (s.198, old 112A) |
| Debt funds bought on/after 1 Apr 2023 (more than 65% in debt) | **slab rate**, however long held | (always short term) |
| Gold ETFs, other listed non-equity | ≤ 12 months: slab | > 12 months: **12.5%**, no indexation (s.197, old 112) |
| Gold funds of funds, international FoFs, unlisted | ≤ 24 months: slab | > 24 months: **12.5%**, no indexation |
| Share buybacks (from 1 Apr 2026) | taxed as **capital gains** on the sale value, not as dividend | same |

- Sales **before 23 July 2024** used the old rates (15% / 10% above ₹1 lakh). Rules are picked **by
  sale date**, so FY 2024-25 is right on both sides of that date.
- **New regime** (default) slabs for 2026-27: nil to ₹4L, 5% to 8L, 10% to 12L, 15% to 16L, 20% to
  20L, 25% to 24L, 30% above; standard deduction ₹75,000 on salary; rebate up to ₹60,000 makes slab
  income up to ₹12L tax free. Plus 4% cess.
- **The rebate does not cover tax on special-rate gains** (20% STCG, 12.5% LTCG), as amended from
  2025-26; tribunals have allowed it in some earlier-year cases, so hisaab shows it as a note. What a
  resident *can* do is use any unused basic exemption (₹4L in the new regime) against those gains first.
- **Losses**: short-term losses set off against short or long-term gains; long-term losses only
  against long-term gains; the rest carries forward 8 years if the return was filed on time.
- **FIFO**: the first units bought are the first sold, per demat account per share, and per folio per
  fund. This is the rule for demat holdings and what brokers and RTAs report.
- **Charges**: brokerage, exchange charges, stamp duty and GST on them are part of cost or reduce the
  sale value; **STT is not deductible**.
- **Intraday trades and F&O are business income**, not capital gains (ITR-3). Your data shows
  delivery trades only; if one turns up, hisaab flags it and leaves it out.

Every rate, slab, limit and date sits in **one rules file per tax year** (`tax/rules/2026_27.py`),
so next year's budget is one new file, with tests for each.

## Choices

| # | Choice | Recommendation | Why |
|---|---|---|---|
| 1 | **Where share trades come from** | **Once**: drop Zerodha Console's **Tradebook** (CSV, one per financial year since you opened the account) into the Postbox. **After that**, the **contract notes** that already arrive by mail are read automatically (they also give the charges). Kite's average price is used only for holdings with no trades, and is labelled "approximate". | The tradebook is the only complete history; contract notes keep it current without a daily login. Average price can't say when a lot was bought, so it can't decide short vs long term. |
| 2 | **Where fund lots come from** | **Once**: request a **detailed CAMS + KFintech CAS since inception** (CAMS mailback or MF Central, password-protected, by e-mail); hisaab already reads these into fund transactions. **After that**, per-folio statements and the monthly CDSL CAS keep it current. Each Groww SIP debit in the ledger is matched to a purchase in the fund data, and a debit with no units is flagged. | One file gives every purchase with date, NAV and units. The SIP match closes the gap M7 left open ("is every SIP landing in a fund?"). |
| 3 | **How gains are worked out** | **FIFO lots**, per demat account per share and per folio per fund, by sale date's rules. Each sale shows the lots it used, holding days, cost, charges, gain, class and rate. A unit change with no trade (a bonus, split or merger) is **asked about** in Needs you, never guessed. Pre-2018 grandfathering is left out (nothing you own is that old). | Matches how Zerodha, CAMS and the tax department count, and makes every rupee traceable. |
| 4 | **Tax estimate** | For the **current tax year and last year**: salary, interest, dividends and other income from the ledger (gross salary from Form 16 or typed once), capital gains from M8, deductions you add. Compute **both regimes** and show the cheaper, with the difference. TDS, advance tax and self-assessment payments are entries (from the ledger's tax payments where found). | You need the year's number before March, not after the AIS. Both regimes, because the answer can flip once there are deductions or gains. |
| 5 | **Advance tax and harvesting** | Show the **next advance-tax instalment** (15 Jun / Sep / Dec / Mar) only if tax after TDS is ₹10,000 or more, with what's due. A **Harvest** card: "₹X of tax-free long-term equity gain left this year", the lots that would use it, lots turning long term in the next 60 days ("wait N days, save ₹Y"), and losses you could book. **Suggestions only**; hisaab can't place orders. | The ₹1.25 lakh exemption is lost every 31 March if unused; booking and rebuying resets cost upward for free. Waiting a few days to cross 12 months often saves 7.5% of the gain. |
| 6 | **Cross-check with your broker** | Drop Zerodha's **Tax P&L** (and Groww's capital gains report if you sell funds) into the Postbox; hisaab compares it **sale by sale** and shows any difference over ₹1 with its reason. Optional, but the acceptance test uses it. | An independent check catches a missing trade or a corporate action before it reaches a return. |
| 7 | **Where it shows** | A new **Tax** page (year switcher: this year's estimate, both regimes, gains realised and unrealised, harvest, losses carried, payments, missing data). **Investments** gets lots per holding with buy date and "long term on". **Home** shows a tax card from January to March (harvest and the 15 March instalment) and whenever data is missing. Nightly sync gets a **`tax`** step after `recurring`. Export: a CSV of gains per sale, laid out like the ITR's capital-gains schedules. | Same pattern as M7: one place for the detail, a nudge on Home only when it matters, nothing leaves your machine. |

### Smaller decisions (defaults unless you say otherwise)

- **Tax class per instrument** is set automatically (equity / equity fund / debt fund after Apr 2023 /
  gold or other listed / other unlisted) and can be changed by hand, e.g. for a hybrid fund.
- **Resident individual under 60** is assumed; age band and regime can be set in Settings → Tax.
- **Carried-forward losses** from earlier years are typed in once (or read from the ITR later, M9).
- The estimate always says what it is missing ("no Form 16: salary is take-home + TDS you entered").

## How it works

1. **Trades in**: tradebook CSVs and contract notes (new readers, pdfplumber like M5) become `BUY` /
   `SELL` rows in `investment_txns`, de-duplicated by trade id; detailed CAS keeps filling fund rows as
   today. A contract note adds charges to the trade the tradebook already has.
2. **Check**: for each account and instrument, units from trades must equal the units in the latest
   CAS or broker holding. A mismatch goes to Needs you ("Zerodha shows 40, trades add up to 20: a bonus
   or a missing tradebook year?").
3. **Lots**: FIFO over each instrument's rows → open lots (unrealised) and closed lots (realised).
   Re-run in full whenever rows change; it is small (thousands of rows).
4. **Classify and tax**: each closed lot gets short/long term from its holding days and class, then
   the year's rules give the rate. Exemption, set-offs, basic-exemption adjustment, regime comparison,
   rebate, cess, surcharge, then minus TDS and payments.
5. **Explain**: every figure keeps the rows it came from, so the page can show the working.

Plain arithmetic on your own data; no tax service, no model.

## Screens

- **Tax** (new, main menu). Top: "Estimated tax for 2026-27: ₹X (new regime; old would be ₹Y)",
  paid so far, still to pay, next due date. Income by head. Capital gains: realised short/long term by
  class, each sale opening to its lots. Unrealised by holding with "long term on". Harvest card.
  Losses carried. "Missing data" list with what to upload and where to get it.
- **Investments**: a Lots tab per holding (buy date, units, cost, value, gain, term, long-term date).
- **Home**: tax card in Jan–Mar and when data is missing.
- **Settings → Tax**: regime preference, age band, deductions, payments, carried-forward losses.

## Schema (migration 0010)

- `investment_txns` gains `source` (cas | tradebook | contract_note | broker | manual),
  `trade_ref`, `exchange`, `charges_paise`, `stt_paise`; `type` adds BUY, SELL, BONUS, SPLIT, MERGER_IN/OUT.
- `instruments.tax_class` (nullable, auto when empty) and `tax_class_source` (auto | you).
- `capital_gains`: one row per closed lot: sell txn, buy txn, units, buy and sell dates, cost, sale
  value, charges, holding days, term, class, tax year, rules version. Rebuilt on change.
- `tax_entries`: tax year, kind (salary_gross | tds | advance_tax | self_assessment | deduction_80c |
  deduction_80d | other_income | loss_cf_st | loss_cf_lt …), amount, note, source.
- `tax_settings`: regime preference, age band.

## API

- `GET /api/tax/summary?year=2026-27` → income by head, gains, both regimes, payments, next instalment,
  missing data.
- `GET /api/tax/gains?year=&kind=realised|unrealised` and `GET /api/tax/gains/{sale_id}` (its lots).
- `GET /api/tax/harvest?year=` → exemption left, candidate lots, soon-long-term lots, losses.
- `GET|POST|PATCH|DELETE /api/tax/entries`, `GET|PUT /api/tax/settings`.
- `GET /api/holdings/{id}/lots`, `PATCH /api/instruments/{id}` (tax class).
- `GET /api/tax/export?year=` → CSV.

## Tests

All offline, with made-up trades shaped like yours:

- FIFO across several buys and partial sells; charges in cost; STT not deducted.
- A sale 365 days after purchase is short term, 366 long term; a gold FoF at 13 months is short term.
- Sale on 22 vs 23 July 2024 uses old vs new rates; the ₹1.25 lakh exemption is per year in total.
- Short-term loss against long-term gain; long-term loss never against short-term gain; carry-forward.
- New vs old regime; ₹12L slab income with ₹1L STCG pays tax on the STCG only; unused basic
  exemption reduces special-rate tax.
- Advance tax: no instalment under ₹10,000; a gain after 15 Dec moves only the March instalment.
- Tradebook and contract note for the same trade make one row; a bonus with no trade goes to Needs you.
- Fund lots from a detailed CAS; a Groww SIP debit with no matching purchase is flagged.
- Each tax year's rules file has its own tests; migration 0010 on SQLite, Postgres and MySQL in CI.

## Acceptance

- [ ] On your data, every share and fund holding has lots whose units equal the latest CAS or broker
      holding, or a clear Needs you item saying why not.
- [ ] Realised gains for 2025-26 and 2026-27 match Zerodha's Tax P&L sale by sale, within ₹1.
- [ ] The September 2026 sales show as this year's gains with their short/long split.
- [ ] Each Groww SIP debit is matched to fund units, or flagged.
- [ ] The Tax page gives an estimate for 2026-27 under both regimes, says what it is missing, and
      shows the remaining tax-free long-term gain and the 15 March 2027 instalment if one is due.
- [ ] Nothing leaves your machine, and nothing is sold, filed or paid.

## Not in M8

- **ITR**: AIS/26AS import and reconciliation, schedule-by-schedule filling, the JSON (M9).
- **Intraday, F&O and crypto**: business income or a flat 30%; flagged, not computed.
- **Property, unlisted shares, ESOPs, foreign assets**: possible later as manual entries.
- **Grandfathering for shares bought before 1 Feb 2018** (nothing you hold needs it).
- **Groww Trade API** (₹499 a month) stays off; mail and Postbox cover funds.
