"""Axis Bank: account statements and credit card statements.

The account statement carries its opening and closing balances as rows of the table itself
("OPENING BALANCE", "CLOSING BALANCE") with a "TRANSACTION TOTAL" between them. Card
statements put "Dr" or "Cr" after every amount.
"""

from __future__ import annotations

from hisaab.statements.engine import Col, Template

SAVINGS = Template(
    name="axis-savings",
    version=1,
    kind="bank",
    institution="Axis Bank",
    columns=(
        Col("date", ("tran date",)),
        Col("ref", ("chq no", "chq. no"), optional=True),
        Col("desc", ("particulars",)),
        Col("debit", ("debit",)),
        Col("credit", ("credit",)),
        Col("balance", ("balance",)),
        Col("skip", ("init br", "init. br"), optional=True),
    ),
    facts={},
    date_formats=("%d-%m-%Y", "%d/%m/%Y"),
    stop=("transaction total",),
)

CARD = Template(
    name="axis-card",
    version=1,
    kind="card",
    institution="Axis Bank",
    columns=(
        Col("date", ("date",)),
        Col("desc", ("transaction details",)),
        Col("skip", ("merchant category",), optional=True),
        Col("amount", ("amount (rs.)", "amount")),
    ),
    facts={
        "previous_balance": ("previous balance",),
        "payments": ("payments",),
        "credits": ("credits",),
        "purchases": ("purchase", "purchases"),
        "cash_advances": ("cash advance",),
        "fees": ("other debit & charges", "other debits & charges"),
        "total_due": ("total payment due", "total amount due"),
        "minimum_due": ("minimum payment due", "minimum amount due"),
        "due_date": ("payment due date",),
        "credit_limit": ("credit limit",),
        "statement_date": ("statement generation date", "statement date"),
    },
    date_formats=("%d/%m/%Y", "%d-%m-%Y"),
    plain_amount="debit",
)

TEMPLATES = (SAVINGS, CARD)
