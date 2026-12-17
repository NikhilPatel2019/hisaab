# hisaab

**A personal finance dashboard for India that runs on your own machine.**
Bank and card statements, mutual funds, shares, tax and goals in one place, and nobody but you ever sees them.

hisaab is a template, not a service. There is no hisaab cloud, no sign-up and no telemetry.
You clone it, run it on your laptop or your own server, and point it at a database you control.

> **Status: M8 — tax estimate and capital gains.** Accounts, transactions, statements into the ledger,
> CAS holdings, the nightly broker sync, spending and recurring payments work, and now your trades and fund
> transactions become FIFO lots, capital gains and a tax estimate for the year under both regimes
> (see [Roadmap](#roadmap)).

## What you get today

**Your money, in one place**

- Accounts of every kind: banks, cards, deposits, investments, EPF/PPF/NPS, property, loans.
  Track each one by **transactions** or, for things like EPF and FDs, by **value** you update now and then.
- **CSV import** from Indian bank and card exports. It finds the header under the bank's preamble,
  reads day-first dates, `1,23,456.78`, `Dr`/`Cr`, separate debit/credit columns and newest-first files.
  - Importing the same file twice adds **nothing**; overlapping exports only add what's new.
  - If the file has a running balance, the first import sets your opening balance from it and every
    import checks the result **adds up** to the paisa.
  - Every import can be undone.
- **Home dashboard**: net worth over 6 or 12 months, totals by account group, this month's spending
  against the same day last month, where it went, and money in/out/invested for six months.
- Categories made for Indian life (rent, food delivery, SIPs, EPF, card bill payments…). Transfers
  between your own accounts and card bill payments are never counted as spending twice.
- **Backups** as one JSON file that restores into any supported database, and a **demo household**
  (`make demo`) to look around before adding your own data.

**Postbox: every statement, kept once**

- Statements arrive from **Gmail or any IMAP mailbox** (with an app password), a **Google Drive folder**
  (read-only service account) or a **folder** on your machine — or just drop PDFs on the page.
- Each original is stored **exactly as it arrived**, once, read-only and named by its SHA-256. The same
  file sent twice, or seen in both your mail and Drive, is kept once. Re-running a sync adds nothing.
- **Locked PDFs open on their own**: save your name, date of birth, PAN or mobile once (encrypted) and
  hisaab tries the combinations Indian banks use — `NAME0703`, `07031990`, PAN, card digits… It remembers
  which recipe worked for each sender, never the password, and unlocked copies only ever exist in memory.
- Bank and card statements, CDSL/NSDL/CAMS/KFintech CAS, contract notes, AIS/26AS/Form 16 and payslips are
  recognised and matched to your accounts by their last four digits. Anything else waits in
  **Needs you**; your own filing rules come first.

**Investments from your CAS**

- Every CDSL/NSDL CAS (shares, ETFs, bonds, funds held in demat or in folios, NPS) and every CAMS/KFintech CAS
  in the postbox is read with [casparser](https://github.com/codereverser/casparser) (pinned) into
  holdings, one account per demat account plus one for your fund folios.
- On a statement's date, units and values are **exactly as printed**. After that, funds are valued at
  AMFI's NAV and shares and ETFs at the NSE (or BSE) closing price, and every price shows its date: old
  ones are flagged, never passed off as today's.
- A detailed CAMS/KFintech CAS brings your fund transactions too, for **XIRR** per fund and overall,
  and month-end history for the net-worth chart.
- The fund houses' own statements for a folio, mailed by CAMS and KFintech after every purchase or SIP,
  are read too: each purchase lands in the folio's account (once, however many mails show it), so funds
  get lots and your SIP debits are matched without waiting for a detailed CAS. A detailed CAS read later
  takes their place.
- If casparser's numbers don't add up for a holding, the warning is shown, not swallowed.
- Account and folio numbers are never stored: accounts are linked by a one-way hash, and only the last
  digits are shown.

**Brokers and the nightly sync**

- **Zerodha** (Kite Connect Personal, free) and **Groww** (Trade API) report your demat holdings every day,
  instead of once a month through the CAS. They land on the same demat account your CAS made, so nothing is
  counted twice; a newer day simply wins.
- Every night (02:30 by default) the server fetches new statements, reads any new CAS, asks your brokers,
  fetches prices and revalues everything. If the machine was off, it catches up when it starts. No cron needed.
- **Settings → Nightly sync** shows each run step by step; anything that needs you (a Kite login, a key that
  stopped working) shows on Home.
- Broker keys live in the encrypted store, and hisaab can only call the brokers' read-only endpoints: orders
  are refused before they leave the server.

**Tax and capital gains**

- Zerodha tradebooks (CSV/XLSX), contract notes and Tax P&L files dropped in the postbox, plus the fund
  transactions from your CAS, become **FIFO lots** and a capital gain for every sale, with charges in the
  cost and STT kept apart.
- A **tax estimate** for the year under the old and new regimes, with the cheaper one picked, and what's
  due at each advance-tax date after the TDS and tax you've already paid.
- Gains to **harvest** before 31 March, a CSV of the year's sales laid out the way ITR schedule CG asks,
  and checks that your units match your statements and your SIP debits match your fund purchases.

**Private by design**

- One command to set up: choose where your data lives, set a password, keys are generated for you.
- Works with **SQLite** (default, nothing to install), **PostgreSQL**, **Supabase** or **MySQL/MariaDB**,
  through a single `HISAAB_DATABASE_URL`. Every schema change is tested on all of them in CI.
- Password login (argon2), session cookie, rate-limited attempts, CSRF protection, strict security headers.
- Refuses to start on a network address without a password, so you can't expose your finances by accident.
- An encrypted store for things like statement PDF passwords and broker API keys. Values are never shown or logged.
- Dark and light themes. Fonts are bundled, so the app makes no requests to third parties.

## Quick start

### Option A — with Python and Node (best for tinkering)

Needs [uv](https://docs.astral.sh/uv/) and Node 22.

```bash
git clone https://github.com/NikhilPatel2019/hisaab.git
cd hisaab
make setup     # installs dependencies, asks a few questions, writes .env
make run       # builds the web app and serves everything on http://127.0.0.1:8000
```

Want to look around first? `make demo` loads a made-up household (every shop and number is invented).
Remove it later from Settings or with `uv run --project backend hisaab demo --remove`.

For development with live reload, use `make dev` and open http://localhost:5173.

### Option B — with Docker

```bash
git clone https://github.com/NikhilPatel2019/hisaab.git
cd hisaab
make docker-setup   # same wizard, inside the container; writes data/.env
make docker-up      # http://127.0.0.1:8000, reachable only from this computer
```

Everything the app stores, including `data/.env`, lives in `./data`. Back up that folder.

## Choosing a database

| You want | Use this URL | Notes |
|---|---|---|
| Simplest, single file | `sqlite:///./data/hisaab.db` | Default. Back up by copying the file. |
| Your own Postgres | `postgresql://user:pass@host:5432/hisaab` | `postgres://` works too. |
| Your Supabase project | `postgresql://postgres:pass@db.<project>.supabase.co:5432/postgres` | SSL is turned on automatically. |
| MySQL or MariaDB | `mysql://user:pass@host:3306/hisaab` | `utf8mb4` is set automatically. |

Special characters in passwords must be URL-encoded (`%` → `%25`, `@` → `%40`).
To run a bundled database with Docker, add `--profile postgres` or `--profile mysql` and set
`POSTGRES_PASSWORD` / `MYSQL_PASSWORD` in a `.env` next to `compose.yaml`.

## Running it on a server

1. Point a domain (for example `money.example.com`) at your server.
2. Put `HISAAB_DOMAIN=money.example.com` in a `.env` next to `compose.yaml`.
3. `make docker-setup`, then `docker compose --profile server up -d`.

Caddy fetches and renews the HTTPS certificate, and cookies are marked secure.
The app is only reachable through Caddy; port 8000 isn't published.

## Importing a CSV

1. Add the account (Accounts → Add an account). Leave the opening balance empty if your export has a
   running-balance column.
2. Import → pick the account → drop the CSV. Check the preview: money out should show without a `+`.
   If the columns or date format look wrong, open "Columns we picked" and change them.
3. Import. Re-import whenever you like; duplicates are skipped.

Card exports often list spends as positive numbers; hisaab flips them automatically for credit-card
accounts (and leaves rows marked `Cr` alone). Rows a statement PDF already brought in are matched, not
added twice, even when the CSV words them differently or dates them a day or two apart.

## Bringing in statements

Open **Settings → Connections** and add one:

- **Gmail / IMAP.** Turn on 2-Step Verification, create an app password (Google Account → Security →
  App passwords) and paste it with your address. hisaab only reads: it searches for PDF attachments
  server-side, never marks or moves mail, and by default only downloads from banks, card issuers,
  depositories and brokers it knows (add your own sender domains if needed).
- **Google Drive.** Create a service account, enable the Drive API, download its JSON key, and share your
  statements folder with the service account's email as a Viewer. If another tool replaced a locked PDF
  with an unlocked copy, hisaab keeps the file's first revision — the original.
- **Folder.** Any folder on the machine running hisaab.

Then **Settings → Statement passwords**: save the facts banks build passwords from. Press **Sync now**
on the Postbox, or let the nightly sync do it (see [The nightly sync](#the-nightly-sync)).

A CAS that lands in the postbox is read into holdings straight away (set `HISAAB_AUTO_IMPORT_CAS=false`
to do it by hand from the Investments page or with `hisaab cas`). Prices come from public end-of-day
files: AMFI's NAV list for funds, the NSE/BSE bhavcopy for shares and ETFs, and, for filling in past
months, fund NAV history from [api.mfapi.in](https://www.mfapi.in/). The nightly sync refreshes them.

Originals live in `data/vault/` (set `HISAAB_VAULT_DIR` to move it). **Back this folder up** along with
your database; the JSON backup doesn't include it.

## Statements into the ledger

Bank and card statement PDFs in the postbox are read on the spot (and by the nightly sync), entirely on
your machine. Each one is **checked to the paisa** before anything is posted: for a bank, every running
balance and opening + rows = closing; for a card, previous balance − credits + spends = total due, and
the rows must agree with the summary box. A statement posts by itself only when it adds up, its account
is known and no row is in doubt. Otherwise it waits under **Needs you** saying why: it doesn't add up
(naming the row), it needs an account (pick or create one once; next month's goes there by itself), or
some rows might already be in your ledger (say which). Scans have no text to read; download the
e-statement instead.

Rows already in the ledger, from a CSV, an overlapping statement or typed in by hand, are matched by
amount within three days and marked confirmed rather than added again. Every posted statement can be
undone from the Postbox or the Import page, which takes out exactly the rows it added.

Readers exist for HDFC Bank, ICICI Bank, SBI and Axis Bank (savings and credit card) and SBI Card, plus a
generic reader for other layouts that must pass the same check. Set `HISAAB_AUTO_IMPORT_STATEMENTS=false`
to read and check statements but post them yourself. Card pages show the latest bill: total due, minimum
due and the due date.

If a statement of yours doesn't read, `hisaab statement-check FILE --layout` prints its layout (column
positions, header words, row shapes) and the verdict, never names, numbers or amounts, so the output is
safe to share in an issue. Formats checked against a real statement are listed in
[docs/statement-formats.md](docs/statement-formats.md); the design is in
[docs/m5-statement-pdf-parsing.md](docs/m5-statement-pdf-parsing.md).

## Connecting your broker

Open **Settings → Brokers**.

- **Zerodha.** Kite Connect's **Personal** plan is free (it has no market data, which hisaab doesn't need).
  At [developers.kite.trade](https://developers.kite.trade) create a Personal app, set its redirect URL to
  `http://127.0.0.1:8000/api/brokers/kite/callback` (or `https://<your domain>/api/brokers/kite/callback`
  on a server; set `HISAAB_PUBLIC_URL` if hisaab can't work out its own address), and paste the API key and
  secret. Then press **Log in to Kite**. Zerodha requires a login once a day and doesn't allow automating it,
  so hisaab fetches right after you log in, and the nightly run uses the token while it's valid (until 6 AM).
  If you skip a day, Home reminds you; your CAS keeps the account up to date in the meantime.
- **Groww.** Needs Groww's Trade API subscription (₹499/month + GST). Create an API key with **TOTP** in
  Groww, and paste the key and the TOTP key shown as text under the QR code. hisaab makes each day's token
  itself, so Groww refreshes every night with nobody touching anything.

These keys could place trades in the wrong hands. hisaab only reads holdings, refuses every other broker
URL, keeps the keys encrypted and never shows them again. Revoke them at the broker if you stop using
hisaab. Dhan and Angel One need your trading PIN as well, so they aren't supported yet. The design is in
[docs/m4-connectors-and-sync.md](docs/m4-connectors-and-sync.md).

## The nightly sync

The server runs it at `HISAAB_SYNC_TIME` (default `02:30`, in `HISAAB_TIMEZONE`): new statements, CAS,
bank and card statements into the ledger, brokers, prices, values, recurring payments and tax, in that order. A failing step doesn't stop the others. **Settings → Nightly sync** shows the
last run and has **Run now**.

Not running the server all the time, or prefer cron? Set `HISAAB_SYNC_ENABLED=false` and run:

```cron
30 2 * * *  cd /path/to/hisaab && make sync >> data/sync.log 2>&1
```

Only one sync runs at a time, even between the server and cron (`hisaab sync` exits with 75 if another
is running; `--wait-lock 600` waits for it). `make ingest prices` still works too.

## Tax and capital gains

The **Tax** page works out the financial year you pick. Gains come from FIFO lots per account, instrument
and folio: shares and ETFs from your Zerodha tradebook (download it from Console → Reports → Tradebook and
drop it in the postbox or a connected folder; contract notes from your mail add the charges and STT), funds
from the transactions in a detailed CAMS/KFintech CAS. Each sale is taxed under the rules for its date,
including the change on 23 July 2024, and each instrument's tax class (equity, equity fund, debt fund,
other) can be changed from its **Lots** on the Investments page.

Salary and other income come from your ledger; add what's missing (Form 16 salary, TDS, advance tax you've
paid, deductions for the old regime) under **Settings → Tax**, along with your age band and residence. If
your Zerodha Tax P&L is in the postbox, the page compares it with hisaab's own figures.

The nightly sync has a `tax` step after `recurring` that reads new trade files, rebuilds the lots and runs
the checks; anything that doesn't add up (units that differ from your statement, a sale with no purchase, a
SIP debit with no fund purchase) shows under **Needs you**. **Work out again** on the Tax page does the same
by hand. It is an estimate to plan with, not a filed return. The design is in
[docs/m8-tax-and-capital-gains.md](docs/m8-tax-and-capital-gains.md).

## Commands

| | |
|---|---|
| `hisaab setup` | Write `.env`: database, password, keys. Won't overwrite an existing one without `--force`. |
| `hisaab serve` | Wait for the database, run migrations, start the server. |
| `hisaab migrate` | Bring the schema up to date. |
| `hisaab check` | Show the configuration without revealing secrets. |
| `hisaab demo` | Load a fictional household into an empty ledger (`--remove` takes it out). |
| `hisaab cas` | Read every CAS in the postbox into holdings (`--retry` for ones that failed). |
| `hisaab statements` | Read every new bank and card statement in the postbox into the ledger (`--retry-failed` for ones that failed or didn't add up). |
| `hisaab statement-check FILE` | Check how a statement reads. Prints its format and the paisa-check verdict (`--layout` for column positions), never your numbers. |
| `hisaab prices` | Fetch NAVs and closing prices and revalue holdings (`--backfill` fills in month-end history). |
| `hisaab cas-compat ORIGINAL UNLOCKED` | Check casparser reads an unlocked copy exactly like the original. Prints a verdict, never your numbers. |
| `hisaab sync` | Run the nightly sync now (`--only`/`--skip` steps, `--broker NAME`, `--status` for the last and next run). |
| `hisaab ingest` | Fetch new statements from every connection (`--connector NAME`, `--folder PATH` for a one-off, `--reprocess` to retry passwords and refile). |
| `hisaab export [file]` | Write a JSON backup of every account, transaction and balance. |
| `hisaab restore file` | Load a backup into this database (empty, or `--replace`). Works across SQLite, Postgres and MySQL. |
| `make test` / `make lint` | Run the test suites / linters and type checks. |

## Security notes

- Keep `.env` (or `data/.env`) private. `HISAAB_SECRET_KEY` decrypts your stored secrets; if you lose it,
  they can't be recovered. Re-running setup with `--force` creates a new key.
- Without HTTPS, only use hisaab on `127.0.0.1` or a network you trust.
- Found a problem? Please open a private security advisory on GitHub rather than a public issue.

## Roadmap

| | Milestone |
|---|---|
| M0 | Skeleton, login, three-database CI ✓ |
| M1 | Ledger, CSV import, first net-worth dashboard ✓ |
| M2 | Statement vault (originals kept untouched), mail and Drive ingestion ✓ |
| M3 | Holdings from your CAS, daily valuation, XIRR ✓ |
| M4 | Broker connectors (Zerodha, Groww) and the nightly sync ✓ |
| M5 | Bank and card statement parsing, checked to the paisa ✓ |
| M6 | Categories and merchant rules ✓ |
| M7 | Spending, recurring payments and dues ✓ |
| **M8** | Tax estimate and capital gains ← *you are here* |
| M9 | ITR-2 assist |
| M10 | Goals and card optimiser |
| M11 | Ask your data (local model by default) |
| M12 | Monthly review and v1.0 |

## Project layout

```
backend/    FastAPI app, SQLAlchemy models, Alembic migrations, CLI, tests
frontend/   React + Vite web app
deploy/     Caddy config for HTTPS
compose.yaml, Dockerfile, Makefile
```

## License

MIT. Not financial or tax advice: hisaab shows your own numbers; decisions are yours.
