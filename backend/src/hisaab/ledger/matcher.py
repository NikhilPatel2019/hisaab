"""Is this row already in the ledger? Shared by CSV import and statement import.

A CSV export and a PDF statement describe the same transaction differently: banks shorten
narrations in their own ways, and one may carry the transaction date where the other has the
value date. So beyond exact fingerprints, a row matches an existing transaction on the same
account with the **same amount in paise** dated within **±3 days**:

- One candidate: it's the same transaction.
- Several: a shared reference number (UTR, cheque number) decides, then the narration, then the
  closest date. Rows nobody can tell apart (two ₹20 teas on one day) pair up in order.
- Still unsure: the row is ambiguous, and a person decides.

An existing transaction pairs with at most one incoming row. A candidate dated outside the
period the incoming file covers also needs a shared reference or a similar narration, so the
first row of December isn't taken for a different one of 30 November.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from hisaab.models import Transaction

WINDOW_DAYS = 3
_REF = re.compile(r"\d{6,}")
_WORD = re.compile(r"[a-z0-9]{3,}")
# Words that every second narration has: they say nothing about which transaction it is.
_COMMON = frozenset(
    {
        "upi",
        "neft",
        "imps",
        "rtgs",
        "ach",
        "nach",
        "pos",
        "atm",
        "txn",
        "transfer",
        "payment",
        "the",
        "and",
        "for",
        "from",
        "ref",
        "inb",
        "mob",
        "ecom",
        "ltd",
        "pvt",
        "india",
    }
)


@dataclass(frozen=True)
class Incoming:
    key: int  # the caller's own id for the row (its position, say)
    posted_on: date
    amount_paise: int
    description: str
    reference: str | None = None


@dataclass(frozen=True)
class Existing:
    id: int
    posted_on: date
    amount_paise: int
    description: str
    reference: str | None = None


@dataclass
class Outcome:
    kind: Literal["new", "matched", "ambiguous"]
    txn_id: int | None = None
    candidates: list[int] = field(default_factory=list)


def references(description: str, reference: str | None) -> set[str]:
    """Long digit runs (UTRs, cheque and card reference numbers) in a row."""
    found = set(_REF.findall(f"{reference or ''} {description}"))
    return {r.lstrip("0") for r in found if len(r.lstrip("0")) >= 6}


def words(description: str) -> set[str]:
    return {w for w in _WORD.findall(description.lower()) if w not in _COMMON and not w.isdigit()}


def similarity(a: str, b: str) -> float:
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def _same_kind(a: Existing, b: Existing) -> bool:
    return a.posted_on == b.posted_on and " ".join(a.description.lower().split()) == " ".join(
        b.description.lower().split()
    )


def _pick(row: Incoming, cands: list[Existing]) -> Existing | None:
    """The one candidate this row is, or None if a person has to say."""
    if len(cands) == 1:
        return cands[0]
    refs = references(row.description, row.reference)
    if refs:
        shared = [c for c in cands if refs & references(c.description, c.reference)]
        if len(shared) == 1:
            return shared[0]
        if shared:
            cands = shared
    scores = sorted(((similarity(row.description, c.description), c) for c in cands), key=_score)
    best, runner_up = scores[0][0], scores[1][0]
    if best >= 0.34 and best - runner_up >= 0.2:
        return scores[0][1]
    gaps = sorted(cands, key=lambda c: (abs((c.posted_on - row.posted_on).days), c.id))
    nearest = abs((gaps[0].posted_on - row.posted_on).days)
    closest = [c for c in gaps if abs((c.posted_on - row.posted_on).days) == nearest]
    if len(closest) == 1:
        return closest[0]
    # Identical rows on one day: take them in order.
    if all(_same_kind(closest[0], c) for c in closest[1:]):
        return min(closest, key=lambda c: c.id)
    return None


def _score(item: tuple[float, Existing]) -> tuple[float, int]:
    return (-item[0], item[1].id)


def _corroborated(row: Incoming, c: Existing) -> bool:
    refs = references(row.description, row.reference)
    if refs and refs & references(c.description, c.reference):
        return True
    return similarity(row.description, c.description) >= 0.5


def match_rows(
    incoming: Sequence[Incoming],
    existing: Sequence[Existing],
    *,
    covers: tuple[date, date] | None = None,
    days: int = WINDOW_DAYS,
) -> dict[int, Outcome]:
    """What each incoming row is: new, the same as an existing transaction, or ambiguous."""
    out: dict[int, Outcome] = {}
    taken: set[int] = set()
    by_amount: dict[int, list[Existing]] = {}
    for e in existing:
        by_amount.setdefault(e.amount_paise, []).append(e)
    window = timedelta(days=days)
    for row in sorted(incoming, key=lambda r: (r.posted_on, r.key)):
        cands = [
            c
            for c in by_amount.get(row.amount_paise, [])
            if c.id not in taken and abs(c.posted_on - row.posted_on) <= window
        ]
        if covers is not None:
            lo, hi = covers
            cands = [c for c in cands if lo <= c.posted_on <= hi or _corroborated(row, c)]
        if not cands:
            out[row.key] = Outcome("new")
            continue
        chosen = _pick(row, cands)
        if chosen is None:
            out[row.key] = Outcome("ambiguous", candidates=sorted(c.id for c in cands))
            continue
        taken.add(chosen.id)
        out[row.key] = Outcome("matched", txn_id=chosen.id)
    return out


def load_existing(
    session: Session,
    account_id: int,
    start: date,
    end: date,
    *,
    exclude: set[int] | None = None,
    days: int = WINDOW_DAYS,
) -> list[Existing]:
    q = select(Transaction).where(
        Transaction.account_id == account_id,
        Transaction.posted_on >= start - timedelta(days=days),
        Transaction.posted_on <= end + timedelta(days=days),
    )
    return [
        Existing(
            id=t.id,
            posted_on=t.posted_on,
            amount_paise=t.amount_paise,
            description=t.description,
            reference=t.reference,
        )
        for t in session.scalars(q.order_by(Transaction.posted_on, Transaction.id))
        if not exclude or t.id not in exclude
    ]
