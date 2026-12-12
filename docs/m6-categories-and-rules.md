# M6 — Categories and rules

Status: **approved** 11 December 2026 (all seven recommendations below). Being built on the `m6-categories` branch.

## Goal

Every transaction in the ledger ends up in a category (Groceries, Food delivery, Rent, Card bill
payment…) without you sorting them one by one. Money moving between your own accounts and card bill
payments is recognised as a transfer, so it never shows up as spending. When you do correct something,
hisaab learns it, and your own choice is never overwritten.

## What your data says (11 Dec 2026)

Counted on your ledger, on your PC. Only these totals were taken; no names or amounts left your
machine or went into this document.

- **2,026 transactions**, **none categorised yet**. 1,322 are on your Kotak savings account, 604 on
  the four cards, 100 on ICICI savings.
- **UPI is two-thirds of everything**: 1,301 rows on Kotak alone, paid to **228 different payees**.
  121 of those payees appear only once. The top 20 payees cover 60% of the UPI rows, the top 50 cover
  79%. Most are local shops and people no built-in list can know.
- UPI payee names are **cut at about 15 characters** and vary for the same payee ("… Dairy" and
  "… Dair", "Zomato", "Zomato Ltd", "Zomato Limited", "Zomato Media P"). Rules need prefix matching
  on a cleaned name, not exact names.
- **Card rows hide the merchant behind a payment gateway**: the same food-delivery app appears as
  `PYU*`, `Payu*`, `RAZ*`, `Razorpay*`, `RSP*`, `Cashfree*`, `WWW … COM` and plain, with the city
  glued on. These need cleaning before any rule can match.
- **Transfers are easy to spot but currently counted as money in/out**: your own name on incoming UPI
  (≈150 rows), card bill payments through CRED/BBPS/BillDesk on both the bank and the card side (≈90
  rows), salary and bonus credits, quarterly interest, SMS-alert charges, BHIM cashback, refunds
  (`REV-UPI`).
- Rough coverage of the design below on your data: **built-in merchants plus transfer detection sort
  about 66%** with no input from you. Sorting your **top 20 remaining payees** (one click each) brings
  it to **about 90%**.

## Choices

| # | Choice | Recommendation | Why |
|---|---|---|---|
| 1 | **Categories** | Keep the 37 categories you already have, add 4, and put them in **10 groups** for reports (list below). Categories stay editable: rename, add, hide, merge. | Most of the list already fits Indian spending. Groups give M7's reports a short top level without forcing a two-level picker on every row. |
| 2 | **How rules match** | One **ordered list**, first match wins. A rule matches a **cleaned payee or narration** (contains / starts with / exact / pattern), optionally narrowed by account, money in or out, and an amount range. It sets a category and can also rename the payee. | Simple to reason about ("why is this Groceries?" → it names the rule). Ordering beats scoring when you can see and drag the list. |
| 3 | **Learning from you** | When you change a row's category, hisaab asks **once, inline**: "Also sort the other 141 from this payee, and future ones?" Yes makes a rule at the top of your list. It never makes a rule without asking. | Your data is mostly local payees; one click per payee is the fastest way through them, and an unasked rule could quietly mis-sort a person you pay for different things. |
| 4 | **Built-in merchants** | Ship a pack of **about 150 well-known Indian merchants and narration patterns** (food delivery, quick commerce, e-commerce, IRCTC, telecoms, OTT, electricity boards, brokers, insurers, bank charges, interest…), below your own rules. Each can be switched off. Updated with the app. | Sorts half of your rows on day one. Kept below your rules, so you always win. |
| 5 | **Transfers** | Hisaab **pairs** a debit in one of your accounts with an equal credit in another within ±3 days (±5 for cards) and marks both as a transfer. Card bill payments (CRED, BBPS, BillDesk, "payment received") and UPI to or from **your own name** (the name saved for statement passwords) are transfers even when the other side isn't in hisaab. | This is what stops double counting: the ₹30,000 you move from ICICI to Kotak, or pay to a card, is not spending. Pairing also lets the account page show where the money went. |
| 6 | **Your choices are final** | A category you set by hand is **never** changed by any rule, re-run or import. Rule-set categories are re-checked when rules change. Every row shows *why* it has its category (you, a rule by name, a transfer pair). | Trust: nothing you fixed ever comes back wrong. |
| 7 | **When rules run** | On every new row (CSV import, statement posting, manual add), as a **step in the nightly sync** after statements, and on demand with **"Re-run category rules"** which first shows what would change. | New rows arrive sorted; changing a rule never silently rewrites history without a preview. |

## Categories

Kept as they are (from migration 0002), now with a group each. **New** ones are in bold.

| Group | Categories |
|---|---|
| Food | Groceries, Food delivery, Dining out, Snacks & drinks |
| Home | Rent, Electricity & utilities, Household help, **Home & repairs** |
| Bills | Bills & recharges, Subscriptions, Insurance, Loan EMI |
| Transport | Local transport, Fuel, Travel |
| Shopping | Shopping, Clothes, **Gadgets & electronics** |
| Health | Health, Fitness, Personal care |
| Lifestyle | Entertainment, Education |
| Family | Family & gifts, **Donations & religious** |
| Money | Fees & charges, Taxes |
| Other | Other spending |

- **Income**: Salary (bonus included), Interest, Dividends, Refunds & cashback, Other income.
- **Transfers** (never spending, never income): Own transfer, Card bill payment, Cash withdrawal,
  **Lent & borrowed** (money to and from friends you expect back).
- **Investment** (money out of the bank into investments, counted as invested, not spent): SIP & mutual
  funds, Shares & broker, Deposits (FD/RD), Retirement (EPF/PPF/NPS).

Hidden categories stay on old rows but drop out of pickers. Merging two categories moves their rows
and rules.

## Payee cleaning

Before any rule runs, each row gets a **clean payee** (shown in the list; the bank's narration is
kept unchanged):

- UPI/IMPS/NEFT: the payee part, as today (`guess_payee`), plus the UPI remark kept separately so a
  rule can look at "Paid via CRED" or "Subscription".
- Cards: strip gateway prefixes (`PYU*`, `PAYU*`, `RAZ*`, `RAZORPAY*`, `RSP*`, `CASHFREE*`, `IND*`,
  `PTM*`, `PPSL*`, `WWW.`/`.COM`), trailing city, country code and stray digits.
  `Razorpay*Swiggy LimiteBengaluru` → `Swiggy Limite` → rule renames to `Swiggy`.
- A **payee key** (lowercase letters only, first 12) is used for "the other rows from this payee",
  so truncated variants group together.

## Rule engine

Order of decision for each row, first one that applies wins:

1. **Set by you** → left alone.
2. **Transfer pair** found → both rows become transfers (Own transfer, or Card bill payment when one
   side is a card).
3. **Your rules**, top to bottom (rules you made, including ones learned from your corrections).
4. **Built-in rules**, top to bottom.
5. Nothing matched → "Not sorted yet".

A rule:

- **When**: field (clean payee | narration | UPI remark), how (contains | starts with | is | pattern),
  text; optional account, money in/out, amount from–to.
- **Then**: category, and optionally a payee name to show ("Swiggy").
- Shows how many rows it sorts and when it last matched, so dead rules are easy to spot.

Re-running rules recomputes every row whose category came from a rule or from nothing, and shows a
preview first: "Groceries +32, Food delivery −4, 12 rows change rule". Rows set by you are not in the
preview because they can't change.

### Transfer pairing

- Same absolute amount, opposite sign, two different accounts of yours, dated within ±3 days (±5 when
  one side is a card, since card credits post later).
- Exactly one candidate on each side, else nothing is paired (it can be paired by hand).
- A paired row shows "→ HDFC card ··1234" and links to its other half. Unpairing is one click.
- Unpaired but clearly a card payment or own-name UPI: categorised as a transfer by the built-in
  rules, so it still isn't spending.

## How it fits what's there

- **Postbox "Re-run rules"** (M2) re-files documents. It stays, renamed **"Re-run filing rules"** so it
  isn't confused with the new **"Re-run category rules"** on the Transactions page.
- **Statements and CSV (M5/M1)**: rows posted from a statement or a CSV go through the rules as they
  are added. Undoing an import removes its rows and their transfer pairings (the other half becomes
  unpaired, its category re-checked).
- **Nightly sync (M4)**: new step `categories` after `statements`; reports "sorted 23, 4 not sorted".
- **Home dashboard**: already counts spending as expense categories plus uncategorised money out.
  Transfers and investments already drop out. With M6 the "Not sorted yet" slice becomes a link to the
  sorting screen.

## Screens

- **Transactions**: a "why" tag on each category (you / rule name / transfer). Changing a category
  shows the inline "also the other N from this payee?" prompt.
- **Sort** (new, from Home's "Not sorted yet" and Transactions): unsorted rows **grouped by payee**,
  biggest group first, with count, total and a sample narration. Pick a category for a group → its
  rows are sorted and a rule is made. This is where your top 20 payees get done in a few minutes.
- **Settings → Rules**: your rules (drag to reorder, edit, delete, test against your rows), built-in
  rules (switch off), and categories (rename, add, hide, merge, group).

## Schema (migration 0007)

- `rules`: id, `source` (user | learned | builtin), `builtin_key` (stable id for built-ins), `position`,
  `enabled`, `field`, `op`, `pattern`, `account_id`, `direction`, `min_paise`, `max_paise`,
  `category_id`, `set_payee`, `hits`, `last_hit_at`, created/updated.
- `transactions`: `category_source` (manual | rule | transfer, null when unsorted), `rule_id`,
  `transfer_peer_id` (the other half), `payee_key`, `upi_remark`.
- `categories`: `group_name`, `hidden`, and the four new categories. Existing rows that already have a
  category are marked `manual` (on your data there are none).
- Built-in rules are written by the app on start-up from a versioned pack in code; a built-in you
  switched off stays off across updates.

## API

- `GET/POST/PATCH/DELETE /api/rules`, `POST /api/rules/reorder`, `POST /api/rules/test` (which rows a
  draft rule would match)
- `POST /api/rules/apply?dry_run=true|false`
- `GET /api/transactions/unsorted-groups`, `POST /api/transactions/sort-group` (category for every row
  with a payee key, plus a rule)
- `PATCH /api/transactions/{id}` gains `make_rule`; `POST /api/transactions/{id}/pair`, `DELETE …/pair`
- `PATCH /api/categories/{id}` (rename, group, hide), `POST /api/categories/{id}/merge`

## Tests

All offline, made-up narrations shaped like the real ones:

- Payee cleaning for each gateway prefix and the truncated UPI variants.
- Rule order: your rule beats a built-in; first match wins; a disabled rule is skipped.
- A hand-set category survives re-run, a new rule, a CSV re-import and a statement re-post.
- Transfer pairing: bank→bank, bank→card with a 4-day lag, two equal candidates (no pair), undo of one
  side's import.
- Learned rule: correcting one row sorts the same payee's other rows, not other payees.
- Dashboard: a paired transfer and a card bill payment never count as spending or income.
- Migration 0007 on SQLite, Postgres and MySQL in CI.

## Acceptance

- [ ] On your ledger, with no clicks, at least 60% of rows are sorted and every card bill payment and
      own transfer is a transfer.
- [ ] Sorting the top 20 payees on the Sort screen takes under 5 minutes and brings it past 85%.
- [ ] Moving money ICICI → Kotak shows as one paired transfer and doesn't change this month's spending.
- [ ] Changing one row's category never changes another row unless you said yes to "also the others".
- [ ] A category you set by hand is the same after re-running rules, importing again and syncing.
- [ ] "Re-run category rules" shows what will change before it changes anything.
- [ ] Every row can tell you why it has its category.
- [ ] Nothing leaves your machine: no merchant lookup service, no model.

## Not in M6

- **Splitting** one transaction across categories (a supermarket bill that's half groceries, half
  household). Later, if you miss it.
- **Recurring payments and budgets**: M7, built on these categories.
- **Guessing categories with a local model** for payees no rule knows: M11 can add it as a suggestion
  below the rules.
