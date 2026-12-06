"""The paisa check: does the statement add up, exactly?

Bank: opening balance plus every row must equal the closing balance, and every running balance
printed on a row must equal the one worked out. The first row that disagrees is named, by its
number, never its content.

Card: previous balance − payments and credits + spends and charges = total due, from the
summary box; and the rows must add up to the box's own totals.

Messages are fixed text: no amounts, narrations or account numbers.
"""

from __future__ import annotations

from dataclasses import dataclass

from hisaab.statements.model import Statement


@dataclass
class Check:
    ok: bool
    checked: bool  # False: nothing printed to check against
    message: str
    row: int | None = None  # the first row whose balance disagrees
    diff_paise: int | None = None  # statement minus worked out, for the review screen only
    opening_paise: int | None = None  # what the check used, printed or read off the rows
    closing_paise: int | None = None


def check(s: Statement) -> Check:
    return _card(s) if s.kind == "card" else _bank(s)


def _bank(s: Statement) -> Check:
    rows = s.rows
    opening = s.opening_paise
    if opening is None and rows and rows[0].balance_paise is not None:
        opening = rows[0].balance_paise - rows[0].amount_paise
    if opening is None:
        return Check(
            False, False, "No opening or running balance is printed, so this can't be checked."
        )
    balance = opening
    for r in rows:
        balance += r.amount_paise
        if r.balance_paise is not None and r.balance_paise != balance:
            return Check(
                False,
                True,
                f"Row {r.n}'s balance doesn't match.",
                row=r.n,
                diff_paise=r.balance_paise - balance,
                opening_paise=opening,
            )
    closing = s.closing_paise
    if closing is None:
        last = next((r.balance_paise for r in reversed(rows) if r.balance_paise is not None), None)
        if last is None:
            return Check(
                False,
                False,
                "No closing or running balance is printed, so this can't be checked.",
                opening_paise=opening,
            )
        closing = last
    if closing != balance:
        return Check(
            False,
            True,
            "The rows don't add up to the closing balance.",
            diff_paise=closing - balance,
            opening_paise=opening,
            closing_paise=closing,
        )
    return Check(True, True, "Adds up to the paisa.", opening_paise=opening, closing_paise=closing)


def _card(s: Statement) -> Check:
    if s.previous_balance_paise is None or s.total_due_paise is None:
        return Check(False, False, "The summary box wasn't found, so this can't be checked.")
    prev, total = s.previous_balance_paise, s.total_due_paise
    spends = sum(-r.amount_paise for r in s.rows if r.amount_paise < 0)
    credits = sum(r.amount_paise for r in s.rows if r.amount_paise > 0)
    opening, closing = -prev, -total
    worked_out = prev + spends - credits
    if worked_out != total:
        return Check(
            False,
            True,
            "The rows don't add up to the total due.",
            diff_paise=total - worked_out,
            opening_paise=opening,
            closing_paise=closing,
        )
    if s.debits_paise is not None and s.credits_paise is not None:
        box_debits = s.debits_paise + (s.fees_paise or 0)
        box = prev - s.credits_paise + box_debits
        if box != total:
            return Check(
                False,
                True,
                "The summary box doesn't add up.",
                diff_paise=total - box,
                opening_paise=opening,
                closing_paise=closing,
            )
        if credits != s.credits_paise:
            return Check(
                False,
                True,
                "The payments and credits don't match the summary.",
                diff_paise=s.credits_paise - credits,
                opening_paise=opening,
                closing_paise=closing,
            )
        if spends != box_debits:
            return Check(
                False,
                True,
                "The spends and charges don't match the summary.",
                diff_paise=box_debits - spends,
                opening_paise=opening,
                closing_paise=closing,
            )
    return Check(True, True, "Adds up to the paisa.", opening_paise=opening, closing_paise=closing)
