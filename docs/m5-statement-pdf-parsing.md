# M5 — Bank and card statement parsing

Status: **approved** 6 December 2026 (every recommendation below, with the default first set of
formats) and built on the `m5-statements` branch. This describes what shipped.

### What shipped, and where it differs from the plan

- Templates for all eight formats (`backend/src/hisaab/statements/formats/`) and the generic reader.
  SBI Card's template lives in `sbi.py` next to SBI's savings template. Each is tested against made-up
  look-alike PDFs. ICICI savings, ICICI card, HDFC card and the generic reader (on Kotak savings) have
  since read real statements: see [statement-formats.md](statement-formats.md).
- `statement_imports` also keeps the statement's last 4 digits (`mask`), so the account picker can
  prefill it and the account learns its mask for next month.
- One endpoint more than listed: `POST /api/statements/read` reads one filed statement now, without
  waiting for the nightly sync (the Postbox's "Read it now"). Uploading a statement, or filing one by
  hand, also reads it straight away when `HISAAB_AUTO_IMPORT_STATEMENTS` is on.
- The matcher has one extra guard: a ledger row dated outside the incoming file's own period (within the
  ±3 days) only matches if a reference number or most of the narration is shared, so the edge of one
  month can't swallow a look-alike row from the next.
- CSV import uses the matcher too, but a CSV has no review step, so rows it is unsure about are
  **added** (and counted as "might already be there" in the preview) rather than held back. A statement
  with such rows still waits for you.
- **Added after the first real statements (11 Dec 2026): accounts are found from the statements.**
  The account or card number printed in a statement's header (first page, never the rows) is read and
  kept only as its last 4 digits and a one-way hash in the account's `external_key`. A statement is
  filed under the account with that key, else one with the same bank, kind and last 4 digits (which then
  learns the key), else a new account is made, named like "ICICI Savings ··1234" or "HDFC Card ··5678".
  If the name saved for statement passwords clearly isn't the holder's name on the statement, it isn't
  filed: it waits under Needs you as being in someone else's name. With no number printed it still asks.
  Posting by itself still needs the statement to pass the paisa check. The Postbox lists the accounts
  found (`GET /api/statements/found-accounts`) and has an Ignored filter.
- Remembering the account for next month uses a filing rule when the statement arrived by mail (sender
  domain + last 4 digits). For uploads, which have no sender, the account's last 4 digits do the same job.


## Choices (all taken as recommended)

| # | Choice | Recommendation | Why |
|---|---|---|---|
| 1 | **Which statements first** | The banks and cards **you actually receive**, plus a generic reader for everything else. If you'd rather not say, default to HDFC Bank, ICICI Bank, SBI and Axis Bank (savings + their credit cards) and SBI Card: 8 formats. | A template is only trustworthy once it has read a real statement. Formats nobody here receives would ship untested. |
| 2 | **How to parse** | **One small template per statement format**, on top of `pdfplumber` (MIT), plus a **generic table reader** as fallback. Both must pass the paisa check below. No cloud, no language model. | Templates are exact and cheap to test; the generic reader covers smaller banks. A local model is M11's job and can become a third fallback later. |
| 3 | **When a statement goes into the ledger** | **Automatically** when it adds up to the paisa, its account is known and no row is ambiguous. Otherwise it waits under **Needs you** for one click. | Most months need nothing from you; anything doubtful never reaches the ledger silently. |
| 4 | **PDF vs CSV for the same month** | **Keep whichever arrived first**, link the other to it, never delete. Rows that match on account, amount and date (±3 days) are the same transaction. | You can import CSV and PDF in any order and the ledger comes out the same. |
| 5 | **Getting real layouts without sharing your statements** | A local command, `hisaab statement-check`, run **on your computer**, that prints only layout facts (column positions, header words, row counts, verdict) and never names, numbers or amounts. Tests use made-up look-alike PDFs. | Your statements never leave your machine or enter the repo, and each new format still gets a real-world check. |

## Goal

The bank and card statements that already arrive in the postbox (M2) turn into ledger transactions by
themselves, without a CSV export, and every statement is **checked to the paisa**: opening balance plus
every row must equal the closing balance printed on it. A statement that doesn't add up is never posted
silently.

## What M5 delivers

1. **Statement readers** for savings/current account statements and credit-card statements, one template
   per format plus a generic fallback.
2. **The paisa check** for every statement: running balances (bank) or the summary box (card).
3. **Dedupe against CSV imports and other statements**, so overlapping files never double a transaction.
4. **A statements step in the nightly sync**, after the CAS step.
5. **Card dues** (total due, minimum due, due date) saved per statement, ready for M7's dues view.
6. **`hisaab statement-check`**, a privacy-safe command for checking a real statement's layout.

## Formats

A *format* is one issuer's layout for one kind of statement (HDFC savings and HDFC credit card are two).
M2's classifier already tells us the kind, institution and usually the account (by its last 4 digits);
M5 picks the template from those and from header words on page one.

**Proposed first set** (if you don't name yours — see choice 1):

| Issuer | Account statement | Credit card | Notes |
|---|---|---|---|
| HDFC Bank | ✓ | ✓ | Narrations wrap over 2–3 lines; card rows mark credits with "Cr". |
| ICICI Bank | ✓ | ✓ (incl. Amazon Pay) | Separate Withdrawal/Deposit columns. |
| State Bank of India | ✓ | — | Account statement only; SBI cards are SBI Card. |
| SBI Card | — | ✓ | Own sender domain (`sbicard.com`), already in the classifier. |
| Axis Bank | ✓ | ✓ | |
| Anything else | generic | generic | Accepted only if it passes the paisa check. |

Later, one file each: Kotak, IDFC FIRST, Yes, IndusInd, AU, Federal, American Express, OneCard and
the rest of the classifier's institution list.

**Not in M5**

- **Scanned statements** (no text layer). They're flagged "this is a scan, download the e-statement
  instead". OCR can come later if you need it.
- **Loan, FD and PPF statements.** These are balance-tracked; a balance snapshot from the statement is a
  small follow-up.
- **Broker ledgers and contract notes.** They belong to M8 (capital gains).
- **Reward points and EMI schedules** on card statements are read past, not imported.

## How a statement is read

All local, in memory, from the **original** file in the vault, unlocked with the password M2 already
found. Decrypted copies are never written to disk.

1. **Words with positions.** `pdfplumber` (MIT, built on `pdfminer.six`, which casparser already pulls
   in) gives each word with its x/y position. PyMuPDF is faster but AGPL, which doesn't fit an MIT
   project.
2. **Rows.** Words are grouped into lines; a template says where its columns start (from the header
   words, not fixed coordinates, so small layout shifts don't break it). Lines without a date are
   continuations of the previous narration. Repeated page headers, "Balance b/f", "Page n of m" and
   footers are dropped.
3. **Values.** Indian number grouping (`1,23,456.78`), `Dr`/`Cr` suffixes, `CR` markers, separate
   debit/credit columns, dates like `06/12/2026`, `06-12-26`, `06 Dec 2026`. Amounts are integer paise
   from the start, never floats. Signs follow the ledger: money out of a bank account and spends on a card
   are negative, same as CSV import.
4. **Header facts.** Account mask, period, opening and closing balance (bank); previous balance, payments,
   purchases, fees, total due, minimum due, due date and credit limit (card).
5. **The paisa check.**
   - Bank: opening + Σ rows = closing, **and** every printed running balance equals the computed one.
     The first row that disagrees is named in the result (by row number, not content).
   - Card: previous balance − payments/credits + purchases/debits + fees = total due, using the
     summary box; Σ rows must match the box's purchase and credit totals.
   - If it fails: status **mismatch**, nothing posted, the review screen shows where it broke.
6. **Templates are versioned.** Each has a `VERSION`; a statement records which version read it. A newer
   version never re-posts on its own; "Read again" is a button.

The generic reader finds the header row by vocabulary (Date, Narration/Description/Particulars,
Withdrawal/Debit, Deposit/Credit, Balance), infers columns from x-positions, and must pass the same
paisa check. Without a printed closing balance or running balance it can't be checked, so it always
waits for review.

Card specifics: foreign-currency spends post in rupees (the foreign amount goes in the description);
GST on fees stays a separate row; add-on card rows go to the same card account; EMI conversions appear
as the statement shows them (a credit and the monthly instalments).

## Where the rows go

- **Account.** M2's match (last 4 digits, then institution) picks it. If nothing matches, the statement
  waits with "Pick an account" or "Create one" (prefilled: institution, kind, mask). The choice is
  remembered via a filing rule, so next month is automatic.
- **Opening balance.** On an empty account with opening balance 0, the statement's opening balance
  becomes the account's opening balance, as CSV import already does.
- **Rows.** Posted as transactions with `source = "statement"`, linked to an import batch so the whole
  statement can be undone in one go.
- **After posting**, the ledger's balance at the statement's last day is compared with the statement's
  closing balance (or total due for a card). A difference shows on the account page, e.g. "₹1,240 more
  in hisaab than on your 30 Nov statement", usually a manual entry or a missed import.

## Dedupe

Three kinds of overlap, three answers.

1. **The same file twice** (mail and Drive both deliver it): already handled; the vault keeps one
   document per SHA-256, and a document is read once.
2. **Overlapping statements** (a monthly one and an ad-hoc one for 1–15 Nov): rows from statements of
   the same account are compared by date, amount, reference and normalised narration. Exact matches are
   skipped.
3. **CSV vs PDF.** CSV fingerprints include the narration, which banks shorten differently in CSV and PDF
   exports, and the date can be the transaction date in one and the value date in the other. So M5 adds
   a **matcher** used by both importers:
   - Candidates: existing rows on the same account with the **same amount in paise**, dated within
     **±3 days**, not already matched in this import.
   - One candidate → it's the same transaction. Several → a shared reference number (UTR, cheque no.)
     decides, then narration similarity, then the closest date. Repeats on one day (two ₹20 teas) pair
     up in order.
   - Still unsure → the row is **ambiguous** and the statement waits for review, showing both.
   - Matched rows aren't added; the existing row keeps its category, notes and edits, and records that a
     statement confirmed it.
   - Ledger rows in the statement's period that the statement doesn't have are listed, never deleted.

CSV import learns the same matcher, so importing the PDF first and the CSV later adds nothing either.

## Nightly sync

A new **statements** step runs after **cas**: postbox → cas → **statements** → brokers → prices →
revalue. It reads every filed bank or card statement not read yet. `HISAAB_AUTO_IMPORT_STATEMENTS`
(default on) turns automatic posting off; statements are then read and checked but always wait for
review. `hisaab sync --only statements` and `hisaab statements` (read pending, `--retry-failed`) work
from the command line.

Needs you gets: a statement that doesn't add up, one without an account, one with ambiguous rows, a scan,
and an account whose ledger disagrees with its latest statement.

## Privacy and safety

- Nothing leaves the machine. No cloud OCR, no hosted model, no telemetry.
- Narrations, amounts and account numbers never appear in logs or error messages; errors are fixed
  text ("row 14's balance doesn't match"). Account numbers are kept only as the last 4 digits, as today.
- Parsing has limits per file (pages, rows, seconds) so a malformed PDF can't stall the nightly run.

### `hisaab statement-check`

```bash
uv run hisaab statement-check path/to/statement.pdf   # asks for the password if needed
```

Prints the detected format and version, pages, rows found, and the paisa-check verdict. With `--layout`
it adds header words (from a fixed vocabulary only), column x-positions and line-shape counts. It never
prints names, narrations, numbers or amounts, so the output is safe to paste into an issue. This is how a
new format gets built: the layout comes from `statement-check` on your machine, and the repo gets a
made-up look-alike PDF that reproduces it.

## Schema (migration 0006)

- `statement_imports`: `document_id` (unique), `account_id`, `format`, `format_version`, `kind`
  (bank | card), period, opening/closing (bank), previous balance/total due/minimum due/due date/credit
  limit (card), `status` (posted | waiting | mismatch | needs_account | ambiguous | scan | failed),
  message, counts (found, added, matched, ambiguous), `import_id`, created/updated.
- `imports`: `kind` (csv | statement) and `document_id`, so a statement is an import batch like a CSV and
  "undo import" works for both.
- `transactions`: `confirmed_by` (statement import id, nullable) for rows a statement matched.

## API

- `GET /api/statements` (filter by account, status), `GET /api/statements/{id}` (summary, check result,
  rows with new | matched | ambiguous, unmatched ledger rows)
- `POST /api/statements/{id}/post` (with choices for ambiguous rows), `POST /api/statements/{id}/reread`,
  `POST /api/statements/{id}/account`, `DELETE /api/statements/{id}/import` (undo)
- `GET /api/accounts/{id}/dues` (card: latest total due, minimum due, due date)

## Screens

- **Postbox → a statement**: summary card (period, opening → closing, ✓ adds up / ✗ off by ₹x at row n),
  the rows with a badge each (new, already in ledger, needs you), Post / Read again / Undo.
- **Account page**: "Last statement 30 Nov · matches" or the difference; card accounts show due amount
  and date.
- **Home → Needs you**: the cases listed under Nightly sync.

## Tests

All offline, with made-up data only:

- Look-alike PDFs per format, generated in tests (layout copied, content invented), including wrapped
  narrations, page breaks mid-table, `Dr/Cr` suffixes and a card with a foreign spend.
- The paisa check: passes on good files, fails on a one-paisa change, a missing row, a swapped sign.
- Dedupe: CSV then PDF, PDF then CSV, two overlapping statements, two equal same-day rows, value-date
  shifts, an ambiguous pair. Every order ends with the same ledger.
- Password-protected statements read from the vault with M2's saved passwords.
- A leak test: no narration, amount or account digit appears in logs, errors or `statement-check` output.
- Migration 0006 on SQLite, Postgres and MySQL in CI.
- Before a format is marked supported, one `statement-check` run on a real statement on your machine
  recorded in `docs/statement-formats.md` (date, format, version, verdict only).

## Acceptance

- [ ] A November statement for each supported format arrives through the postbox and, with nobody
      touching anything, its rows are in the ledger the next morning and the account says "matches".
- [ ] Change one amount in a test statement by a paisa: it is not posted and the review screen names
      the row where the balances part ways.
- [ ] Import a month's CSV, then the PDF of the same month: no new rows, every row marked confirmed.
      The other way round gives the same ledger.
- [ ] Two statements covering overlapping dates add each transaction once.
- [ ] A statement for an unknown account asks once; next month's is filed and posted automatically.
- [ ] A card statement shows total due, minimum due and due date on the card's page.
- [ ] Undo removes exactly the rows that statement added.
- [ ] A scanned PDF is flagged as a scan, not as a parsing failure.
- [ ] `statement-check` output on a real statement contains no name, number or amount.
- [ ] Nothing is sent over the network while reading statements.

## Loose ends carried over

These need your real data and don't block M5:

- M3: `hisaab cas-compat` on a real CAS (`docs/cas-compatibility.md`).
- M4: first real Kite and Groww login, to confirm the field mapping.
