"""State Bank of India account statements, and SBI Card credit card statements.

SBI writes dates as "1 Nov 2026" and closes with a summary (Brought Forward, Total Debit, Total
Credit, Closing Balance). SBI Card is its own issuer with its own layout: amounts end in "C"
for credits and "D" for debits, dates look like "05 Nov 26".
"""

from __future__ import annotations

from hisaab.statements.engine import Col, Template

SAVINGS = Template(
    name="sbi-savings",
    version=1,
    kind="bank",
    institution="State Bank of India",
    columns=(
        Col("date", ("txn date",)),
        Col("value_date", ("value date",)),
        Col("desc", ("description",)),
        Col("ref", ("ref no./cheque no", "ref no/cheque no", "ref no./cheque"), optional=True),
        Col("debit", ("debit",)),
        Col("credit", ("credit",)),
        Col("balance", ("balance",)),
    ),
    facts={
        "opening": ("brought forward", "opening balance"),
        "closing": ("closing balance",),
    },
    date_formats=("%d %b %Y", "%d-%b-%Y", "%d %b %y"),
    stop=("statement summary",),
)

CARD = Template(
    name="sbi-card",
    version=1,
    kind="card",
    institution="SBI Card",
    columns=(
        Col("date", ("date",)),
        Col("desc", ("transaction details",)),
        Col("amount", ("amount ( ` )", "amount (`)", "amount (rs.)", "amount")),
    ),
    facts={
        "previous_balance": ("previous balance",),
        "payments": ("payments, reversals & other credits", "payments, reversals"),
        "purchases": ("purchases & other debits",),
        "fees": ("fee, taxes & interest charges", "fees, taxes & interest charges"),
        "total_due": ("total outstanding", "total amount due"),
        "minimum_due": ("minimum amount due",),
        "due_date": ("payment due date",),
        "credit_limit": ("credit limit",),
        "statement_date": ("statement date",),
    },
    date_formats=("%d %b %y", "%d %b %Y"),
    plain_amount="debit",
)

TEMPLATES = (SAVINGS, CARD)
