# M7 — Spending, recurring payments and dues

Status: **approved** 16 December 2026 (all seven recommendations). Being built on the `m7-spending` branch.

## Goal

See where the money goes each month, and whether that is more or less than usual. Know what is
coming out of your accounts on a schedule (SIPs, rent, subscriptions, insurance, recharges, card
bills), what is due in the next few weeks, and notice when one is missed, changes price or quietly
stops.

## What your data says (14 Dec 2026)

Counted on your ledger, on your PC. Only totals were taken; no names of people or account numbers
went into this document.

- **2,473 transactions**, April 2024 to now, all sorted. Spending is dominated by **Food** (1,351
  rows: food delivery 567, snacks & drinks 448, groceries 330). Everything else is small in count but
  big in money: rent, family, insurance, investments.
- **22 money-back rows** sit in expense categories (refunds, people paying you back), worth about
  ₹98,000. Spending has to net these within their category, or one refund month looks like negative
  spending (this happened in Aug 2026: the month's expense total came out positive).
- **Card bill payments are already transfers** (M6), so card spends count once, on the day you
  swiped.
- **Recurring payments are real but messy**. A rough first pass (same payee, similar amount, a regular
  gap) found about **25 series**, about **12 still running**:
  - **Groww mandates**: 12 different fixed amounts debited by NACH, mostly on the 1st. Four run today
    (₹40,000 a month together, three of them started Sep 2026); eight have stopped. They are filed
    under "Shares & broker" today; they look like SIPs. One payee, many series: **series must be split
    by amount**, not by payee alone.
  - **Rent**: about ₹7,000 a month, 26 payments over two years, but paid to **three different payees** in turn.
    A series has to be able to **carry on under a new payee**.
  - **Family support**: monthly, but the amount varies. Needs a **variable-amount** series.
  - **Insurance**: yearly auto-debit in July, the amount went up 18% this year. Needs a looser amount
    match for yearly items and a **price-change** flag.
  - **Subscriptions and recharges**: a streaming plan monthly at ₹149, a yearly LinkedIn plan, Jio/Vi
    recharges on 28/56/84-day packs across more than one number. Plus test debits of ₹1 that must not
    count as a payment.
  - **Income side**: quarterly interest on two accounts, salary series, cashback.
- **Card dues are already known**: 44 card statements carry a due date and total due (M5). Nothing
  shows them yet.

## Choices

| # | Choice | Recommendation | Why |
|---|---|---|---|
| 1 | **What counts as spending** | Keep M6's meaning: expense categories plus unsorted money out. **Money back in an expense category nets that category** (shown as "₹X back" under it). Card spends count on the swipe date. Transfers and investments never count; investments get their own line. | Matches what Home already shows, and fixes refund months looking like negative spending. |
| 2 | **Spending page** | A new **Spending** page: pick a month (or any range), see **groups → categories → payees**, each with **"vs usual"** (median of the previous 6 months) and a 12-month bar. Every number clicks through to the exact transactions. Filters: account, money in/out, include investments. | "Is this month normal?" is the question; a median ignores one-off months like a trip or a laptop. |
| 3 | **Finding recurring payments** | Hisaab **suggests** series; you confirm or dismiss each with one click. Never added silently. A series is the same payee key, a similar amount (±10%, ±25% for yearly, or "varies"), at a steady rhythm: weekly, monthly, every 28/56/84 days, quarterly, half-yearly or yearly. At least 3 payments (2 for yearly). One payee can have several series (split by amount). Payments under ₹2 are ignored. | Your data needs all of these: Groww's 12 amounts, recharge packs, a yearly premium, varying family support. Suggest-and-confirm keeps false series out. |
| 4 | **A series that changes payee** | When a new series starts in the **same category at a similar amount within one period of an old one ending**, hisaab asks "Is this your rent continuing under a new payee?" Yes joins them into one series with its full history. | Your rent has three payees in two years and is one thing to you. |
| 5 | **Due, missed, ended, changed** | Each confirmed series has an **expected next date and amount**. A payment that arrives in the window is matched to it. **Missed?** after a grace period (3 days weekly, 5 monthly, 15 quarterly or yearly). **Ended** after two missed periods (you can say "ended" yourself any time, or bring it back). **Price changed** when the amount moves more than 5% (or ₹10). | This is what makes recurring useful: you notice the SIP that didn't go through, the subscription that went up, and the one you forgot about. |
| 6 | **Card dues** | From each card's latest statement: total due, minimum, due date, and **paid / part-paid / unpaid**, worked out from payments and credits on the card since the statement date. Shown with the other upcoming items, and on the account page. | The data is already there from M5; a missed card bill is the most expensive mistake on this list. |
| 7 | **Where it shows** | **Home** gets an "Upcoming 30 days" card (series + card dues, with the total going out) and a flag line for anything missed or changed. A **Recurring** page lists every series by kind (Investments, Home, Bills, Subscriptions, Family, Income) with monthly cost, next date, history and status. Nightly sync gets a **`recurring`** step after `categories`. No e-mail or push. | Everything stays inside the app, like the rest of hisaab. The nightly step keeps "missed" honest without you opening anything. |

### Smaller decisions (defaults unless you say otherwise)

- **Confirming a series can fix its category**: confirming a Groww series as a SIP offers "move these
  rows to SIP & mutual funds, and future ones" (a rule on payee + amount, same as M6's ask-once).
- **Monthly cost** of a series = its amount scaled to a month (yearly ÷ 12, 28-day × 30.4/28), so the
  Recurring page can say how much goes out on a schedule each month, and how much of it is investing.
- **Budgets are not in M7** (see below).

## How detection works

Run over the last 24 months, money in and money out, skipping transfers:

1. Group rows by **payee key** (M6) and direction. Drop rows under ₹2.
2. Within a group, split into **amount clusters** (±10%). Rows that don't fit a cluster are tried as
   one **varying** cluster.
3. For each cluster, try each rhythm. A rhythm fits when at least 70% of gaps are one period, or two
   periods (one missed), within its tolerance (weekly ±2 days, monthly ±6, 28-day ±3, quarterly ±12,
   yearly ±25). Prefer the rhythm with the most hits; for monthly, also note the usual **day of the
   month** (the 1st for Groww).
4. Clusters that fit become **suggestions** with name (payee, or the rule's display name), kind (from
   the category group), amount (median, or a range when varying), rhythm, first and last date.
5. Already confirmed series just **match** new rows: same payee key (or any of a joined series'
   keys), amount within tolerance, date within the window → the row is linked and the next date moves
   on.
6. Dismissed suggestions are remembered by payee key + amount + rhythm, so they don't come back.

Everything is plain arithmetic on your ledger; no lookup service, no model.

## Screens

- **Spending** (new, in the main menu). Month switcher; total spent with "vs usual"; groups as
  expandable rows with a bar for this month against the usual line; inside, categories, then top
  payees. A 12-month chart for whatever row is selected. A side list of the biggest single payments
  this month. Click anything → Transactions, filtered.
- **Recurring** (new). Top: "₹X a month on a schedule" split by kind; "Suggested" (confirm / dismiss /
  edit), "Needs a look" (missed, price changed, maybe continues under a new payee), then active series
  grouped by kind, then ended. A series opens to its payment history, expected dates, and edit (name,
  kind, amount, rhythm, end).
- **Home**: "Upcoming 30 days" card; one-line flags; the "Where it went this month" list links into
  Spending.
- **Account page (cards)**: latest bill with due date, total, minimum and paid status.
- **Transactions**: a small "recurring" tag on rows linked to a series.

## Schema (migration 0009)

- `recurring_series`: id, name, kind, `status` (suggested | active | dismissed | ended), direction,
  `category_id`, `account_id` (optional), `rhythm` (weekly | monthly | days | quarterly | halfyearly |
  yearly), `every_days` (for 28/56/84), `day_of_month`, `amount_paise`, `amount_min_paise`,
  `amount_max_paise`, `varies`, `next_due_on`, `last_paid_on`, `last_amount_paise`, `flag` (missed |
  price_changed | continues | null), `continues_from_id`, created/updated.
- `recurring_keys`: series_id, payee_key (more than one after a join).
- `transactions.recurring_id` (nullable, cleared if the series is deleted).
- Card dues need no new table (statement imports already hold them).

## API

- `GET /api/spending?from=&to=&account_id=&group_by=group|category|payee` → totals, money back, vs
  usual, and a 12-month series per row.
- `GET /api/recurring` (by status), `POST /api/recurring/detect?dry_run=`, `POST
  /api/recurring/{id}/confirm|dismiss|end|reopen`, `PATCH /api/recurring/{id}`, `POST
  /api/recurring/{id}/join` (with another series), `GET /api/recurring/{id}/payments`.
- `GET /api/upcoming?days=30` → series due and card dues, with totals.
- Home's `/api/dashboard` gains `upcoming` and `flags`.

## Tests

All offline, with made-up rows shaped like yours:

- Spending: a refund nets its category and never makes a month negative; transfers, card bill
  payments and investments never count; "vs usual" is the 6-month median.
- Detection: one payee with three fixed amounts on the 1st → three series; a 28-day recharge; a yearly
  premium that rose 18% → one series with a price-changed flag; varying monthly support; a ₹1 test
  debit ignored; a one-off payment never suggested.
- Matching: a payment 4 days late still matches; a skipped month flags missed after the grace period;
  two missed → ended; a payment after "ended" offers to reopen.
- Join: rent under a new payee joins the old series and keeps the history.
- Card dues: paid in full, part paid, unpaid, and paid before the statement arrived.
- Dismissed suggestions stay dismissed after re-detection and the nightly step.
- Migration 0009 on SQLite, Postgres and MySQL in CI.

## Acceptance

- [ ] On your ledger, the Spending page for any month matches Transactions filtered the same way, to
      the paisa, and no month shows negative spending because of a refund.
- [ ] Detection suggests your four running Groww SIPs as four series, your rent as one series after
      one join, the insurance premium as yearly, and your streaming subscription as monthly.
- [ ] Fewer than 1 in 5 suggestions are wrong (you dismiss them).
- [ ] Upcoming 30 days shows the next SIPs, rent and the latest card bill with its paid status.
- [ ] A SIP that doesn't arrive by the 6th shows as missed on Home after the next nightly sync.
- [ ] Nothing is added, re-categorised or ended without you seeing it first (except "missed", which is
      only a flag).
- [ ] Nothing leaves your machine.

## Not in M7

- **Budgets and limits per category**: the "vs usual" line covers most of it; real budgets fit better
  with goals in M10.
- **Linking a SIP debit to the fund units it bought** (CAS/broker data from M3/M4): useful for "is
  every SIP landing in a fund?", later.
- **Reminders by e-mail or phone**: hisaab has no outbound messaging yet; in-app only.
- **Splitting a transaction** across categories (still deferred from M6).
