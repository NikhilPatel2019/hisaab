"""HDFC Bank: savings/current account statements and credit card statements.

Account statements wrap narrations over two or three lines and end with a statement summary
whose labels sit on one line and figures on the next. Card statements list domestic and
international spends in one amount column, marking credits with "Cr" (or, in the current
layout, a "+" in front). The current layout prints the total due rounded to the rupee.
"""

from __future__ import annotations

from hisaab.statements.engine import Col, Template

SAVINGS = Template(
    name="hdfc-savings",
    version=1,
    kind="bank",
    institution="HDFC Bank",
    columns=(
        Col("date", ("date",)),
        Col("desc", ("narration",)),
        Col("ref", ("chq./ref.no", "chq/ref no", "chq./ref no")),
        Col("value_date", ("value dt", "value date")),
        Col("debit", ("withdrawal amt", "withdrawal amount")),
        Col("credit", ("deposit amt", "deposit amount")),
        Col("balance", ("closing balance",)),
    ),
    facts={
        "opening": ("opening balance",),
        "closing": ("closing bal", "closing balance"),
    },
    date_formats=("%d/%m/%y", "%d/%m/%Y"),
    stop=("statement summary",),
)

CARD = Template(
    name="hdfc-card",
    version=2,
    kind="card",
    institution="HDFC Bank",
    columns=(
        Col("date", ("date",)),
        Col("desc", ("transaction description",)),
        Col("amount", ("amount (in rs.)", "amount")),
    ),
    facts={
        "previous_balance": ("opening balance", "previous balance", "previous statement dues"),
        "payments": ("payment/credits", "payments/credits"),
        "purchases": ("purchase/debits", "purchases/debits", "purchases/debit", "purchase/debit"),
        "fees": ("finance charges",),
        "total_due": ("total dues", "total amount due"),
        "minimum_due": ("minimum amount due", "minimum due"),
        "due_date": ("payment due date", "due date"),
        "credit_limit": ("total credit limit", "credit limit"),
        "statement_date": ("statement date",),
    },
    date_formats=("%d/%m/%Y", "%d/%m/%y"),
    skip=("domestic transactions", "international transactions"),
    stop=("reward points summary", "important information"),
    plain_amount="debit",
    rounds_total=True,
)

TEMPLATES = (SAVINGS, CARD)
