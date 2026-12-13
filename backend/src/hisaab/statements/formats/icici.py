"""ICICI Bank: account statements and credit card statements (Amazon Pay cards included).

The account statement has separate Deposits and Withdrawals columns and opens with a "B/F"
row carrying the opening balance. Card statements mark credits with "CR" after the amount and
print the summary as a row of labels with the figures underneath.
"""

from __future__ import annotations

from hisaab.statements.engine import Col, Template

SAVINGS = Template(
    name="icici-savings",
    version=1,
    kind="bank",
    institution="ICICI Bank",
    columns=(
        Col("date", ("date",)),
        Col("desc", ("mode**", "mode"), optional=True),
        Col("desc", ("particulars",)),
        Col("credit", ("deposits",)),
        Col("debit", ("withdrawals",)),
        Col("balance", ("balance",)),
    ),
    facts={
        "opening": ("opening balance",),
        "closing": ("closing balance",),
    },
    date_formats=("%d-%m-%Y", "%d/%m/%Y"),
    stop=("total",),
)

# "OpTransactionHistory…": the account statement downloaded from net banking. A three-line header
# ("Transaction / Date", "Withdrawal / Amount (INR)", …), a serial number before each date, one
# amount in Withdrawal or Deposit and the running balance. The remarks column is wide and its
# header sits off-centre, so "Cheque Number" marks where it starts; each row's remarks begin on
# the line just above its date.
NETBANKING = Template(
    name="icici-savings-netbanking",
    version=1,
    kind="bank",
    institution="ICICI Bank",
    columns=(
        Col("skip", ("s no",), optional=True),
        Col("date", ("transaction",)),
        Col("desc", ("cheque number",)),
        Col("desc", ("transaction remarks",)),
        Col("debit", ("withdrawal",)),
        Col("credit", ("deposit",)),
        Col("balance", ("balance",)),
    ),
    facts={},
    date_formats=("%d.%m.%Y",),
    stop=("sincerly", "sincerely", "legends for transactions"),
    lead_line=True,
)

CARD = Template(
    name="icici-card",
    version=1,
    kind="card",
    institution="ICICI Bank",
    columns=(
        Col("date", ("date",)),
        Col("ref", ("serno", "ser no"), optional=True),
        Col("desc", ("transaction details",)),
        Col("skip", ("reward points",), optional=True),
        Col("skip", ("intl.# amount", "intl amount"), optional=True),
        Col("amount", ("amount (in rs.)", "amount (in`)", "amount (inr)", "amount")),
    ),
    facts={
        "previous_balance": ("previous balance",),
        "purchases": ("purchases / charges", "purchases/charges"),
        "cash_advances": ("cash advances",),
        "payments": ("payments / credits", "payments/credits"),
        "total_due": ("total amount due",),
        "minimum_due": ("minimum amount due",),
        "due_date": ("payment due date", "due date"),
        "credit_limit": ("credit limit",),
        "statement_date": ("statement date",),
    },
    date_formats=("%d/%m/%Y",),
    plain_amount="debit",
)

TEMPLATES = (SAVINGS, NETBANKING, CARD)
