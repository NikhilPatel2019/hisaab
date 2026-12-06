# Statement formats

hisaab reads bank and card statement PDFs with one small template per format, plus a generic reader
for layouts it doesn't know. Every template is tested against made-up look-alike PDFs generated in the
tests (`backend/tests/statement_pdfs.py`). A format counts as **supported** only once it has also read a
real statement on someone's own machine with `hisaab statement-check`, recorded below.

## Checking a statement

```bash
cd backend
uv run hisaab statement-check path/to/statement.pdf            # asks for the password if needed
uv run hisaab statement-check path/to/statement.pdf --layout   # adds column positions and row shapes
```

It prints the format and version that read the file, pages and rows found, which header facts it
found (their names, not their values) and the paisa-check verdict. It never prints names, narrations,
account numbers, dates or amounts, so the output is safe to paste into an issue. Exit codes: 0 adds
up, 1 doesn't add up or can't be checked, 2 can't be read (not a PDF, a scan, a wrong password).

If a statement reads wrong, open an issue with the `--layout` output. Please don't attach the statement.

## Formats

| Format | Issuer | Kind | Version | Real statement checked |
|---|---|---|---|---|
| `hdfc-savings` | HDFC Bank | Savings / current | 1 | not yet |
| `hdfc-card` | HDFC Bank | Credit card | 1 | not yet |
| `icici-savings` | ICICI Bank | Savings / current | 1 | not yet |
| `icici-card` | ICICI Bank | Credit card | 1 | not yet |
| `sbi-savings` | State Bank of India | Savings / current | 1 | not yet |
| `sbi-card` | SBI Card | Credit card | 1 | not yet |
| `axis-savings` | Axis Bank | Savings / current | 1 | not yet |
| `axis-card` | Axis Bank | Credit card | 1 | not yet |
| `generic` | anything else | either | 1 | accepted only when it passes the paisa check |

## Recorded results

Only the date, format, version and verdict. Nothing from the statement itself.

| Date | Format | Version | Verdict |
|---|---|---|---|
