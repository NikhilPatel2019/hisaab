"""The fallback for banks without a template of their own.

It looks for a header row by vocabulary (Date, Narration/Description/Particulars,
Withdrawal/Debit, Deposit/Credit, Balance) and builds a template from it on the spot. What it
reads must pass the same paisa check as any template; without a printed balance to check
against, it waits for you.
"""

from __future__ import annotations

from collections.abc import Sequence

from hisaab.statements.engine import Col, Columns, Role, Template, find_header
from hisaab.statements.model import Kind
from hisaab.statements.words import Line

VERSION = 1

VOCAB: tuple[tuple[Role, tuple[str, ...]], ...] = (
    ("value_date", ("value date", "value dt")),
    ("date", ("txn date", "tran date", "transaction date", "posting date", "trans date", "date")),
    (
        "desc",
        (
            "transaction description",
            "transaction details",
            "transaction remarks",
            "narration",
            "description",
            "particulars",
            "details",
            "remarks",
        ),
    ),
    (
        "ref",
        ("chq./ref.no", "chq/ref no", "ref no./cheque no", "cheque no", "chq no", "ref no"),
    ),
    (
        "debit",
        (
            "withdrawal amt",
            "withdrawal amount",
            "debit amount",
            "withdrawals",
            "withdrawal",
            "debit",
        ),
    ),
    ("credit", ("deposit amt", "deposit amount", "credit amount", "deposits", "deposit", "credit")),
    ("balance", ("closing balance", "running balance", "balance")),
    ("amount", ("amount (in rs.)", "amount (rs.)", "amount (inr)", "amount")),
)

BANK_FACTS = {
    "opening": ("opening balance", "brought forward", "balance b/f"),
    "closing": ("closing balance", "closing bal"),
}
CARD_FACTS = {
    "previous_balance": ("previous balance", "opening balance", "previous statement balance"),
    "payments": ("payments/credits", "payment/credits", "payments / credits", "payments"),
    "purchases": ("purchases/debits", "purchase/debits", "purchases / charges", "purchases"),
    "fees": ("finance charges", "fees & charges"),
    "total_due": ("total amount due", "total dues", "total due", "total outstanding"),
    "minimum_due": ("minimum amount due", "minimum due", "minimum payment due"),
    "due_date": ("payment due date", "due date"),
    "credit_limit": ("credit limit",),
    "statement_date": ("statement date",),
}

# Every vocabulary word, for statement-check's --layout: only these are ever printed.
WORDS = frozenset(w for _, names in VOCAB for n in names for w in n.split())


def _probe(kind: Kind) -> tuple[Col, ...]:
    """Every column it could be, all optional: what the header turns out to have decides."""
    return tuple(Col(role, names, optional=True) for role, names in VOCAB)


def template_for(lines: Sequence[Line], kind: Kind, limit: int = 400) -> Template | None:
    probe = _probe(kind)
    for i in range(min(len(lines), limit)):
        found = find_header(lines, i, probe)
        if found is None:
            continue
        cols, _ = found
        if not _usable(cols):
            continue
        roles = [r for r, _, _ in cols.spans]
        names = {r: n for r, n in VOCAB}
        columns = []
        for role in roles:
            columns.append(Col(role, names[role]))
        return Template(
            name="generic",
            version=VERSION,
            kind=kind,
            institution=None,
            columns=_dedupe(columns),
            facts=BANK_FACTS if kind == "bank" else CARD_FACTS,
            plain_amount="debit" if kind == "card" else "signed",
            stop=("statement summary", "transaction total"),
        )
    return None


def _dedupe(cols: list[Col]) -> tuple[Col, ...]:
    seen: set[str] = set()
    out = []
    for c in cols:
        if c.role in seen:
            continue
        seen.add(c.role)
        out.append(c)
    return tuple(out)


def _usable(cols: Columns) -> bool:
    if not (cols.has("date") and cols.has("desc")):
        return False
    return (cols.has("debit") and cols.has("credit")) or cols.has("amount")
