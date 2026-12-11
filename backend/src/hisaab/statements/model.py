"""What a statement says, once read: header facts and rows, all amounts in integer paise."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from hisaab.ledger.text import parse_amount, strip_time

Kind = Literal["bank", "card"]

# Formats a statement may write a date in. Day-first: Indian statements never put the month first.
DATE_FORMATS = (
    "%d/%m/%Y",
    "%d/%m/%y",
    "%d-%m-%Y",
    "%d-%m-%y",
    "%d.%m.%Y",
    "%d %b %Y",
    "%d %b %y",
    "%d-%b-%Y",
    "%d-%b-%y",
    "%d %B %Y",
    "%d %B, %Y",
    "%d %b, %Y",
    "%b %d, %Y",
    "%Y-%m-%d",
)

_AMOUNT = re.compile(r"^[-(+]?(?:₹|rs\.?|inr)?\s*[\d,]*\d(?:\.\d{1,2})?\)?$", re.IGNORECASE)


def parse_date(text: str, formats: tuple[str, ...] = DATE_FORMATS) -> date | None:
    t = strip_time(" ".join(text.split()).strip("|").strip())
    for fmt in formats:
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    return None


def is_amount(token: str) -> bool:
    """A number written like money ('1,23,456.78', '450.00'), not a date or a reference."""
    t = token.strip()
    return bool(_AMOUNT.match(t)) and ("." in t or "," in t)


def amount_of(text: str) -> int | None:
    """Paise from '1,234.50', '1,234.50 Cr' or '1,234.50Dr'. None for a blank or a non-amount."""
    t = " ".join(text.split())
    if not t:
        return None
    marker = marker_of(t)
    core = re.sub(r"\s*(cr|dr|c|d)\.?$", "", t, flags=re.IGNORECASE) if marker else t
    core = core.replace(" ", "")
    if not is_amount(core):
        return None
    try:
        value = parse_amount(core)
    except ValueError:
        return None
    if value is None:
        return None
    if marker == "dr":
        return -abs(value)
    if marker == "cr":
        return abs(value)
    return value


def marker_of(text: str) -> str | None:
    """'cr' or 'dr' if an amount carries a credit/debit marker (Cr, CR, Dr, C, D)."""
    m = re.search(r"(?:\d|\s)(cr|dr|c|d)\.?$", text.strip(), re.IGNORECASE)
    if not m:
        return None
    return "cr" if m.group(1).lower().startswith("c") else "dr"


@dataclass
class Row:
    n: int  # position in the statement, 1-based: how rows are named in messages
    posted_on: date
    amount_paise: int
    description: str
    reference: str | None = None
    balance_paise: int | None = None


@dataclass
class Layout:
    """Layout facts only, for `hisaab statement-check`: never names, narrations or amounts."""

    header_words: list[str] = field(default_factory=list)
    columns: list[tuple[str, int]] = field(default_factory=list)  # (role, x position)
    shapes: dict[str, int] = field(default_factory=dict)
    continuation_lines: int = 0
    header_repeats: int = 0


@dataclass
class Statement:
    kind: Kind
    format: str
    version: int
    pages: int
    rows: list[Row] = field(default_factory=list)
    mask: str | None = None
    period_start: date | None = None
    period_end: date | None = None
    # bank
    opening_paise: int | None = None
    closing_paise: int | None = None
    # card: what you owe is positive here, as the statement prints it
    previous_balance_paise: int | None = None
    credits_paise: int | None = None
    debits_paise: int | None = None
    fees_paise: int | None = None
    total_due_paise: int | None = None
    minimum_due_paise: int | None = None
    due_date: date | None = None
    credit_limit_paise: int | None = None
    layout: Layout = field(default_factory=Layout)
    # Read from the header to tell whose account this is. Kept in memory only, never stored.
    number: str | None = field(default=None, repr=False)
    header: str = field(default="", repr=False)

    @property
    def first_date(self) -> date | None:
        return min((r.posted_on for r in self.rows), default=None)

    @property
    def last_date(self) -> date | None:
        return max((r.posted_on for r in self.rows), default=None)

    @property
    def end_balance_paise(self) -> int | None:
        """The account's balance on the last day, signed like the ledger (a card owed is < 0)."""
        if self.kind == "card":
            return None if self.total_due_paise is None else -self.total_due_paise
        return self.closing_paise

    @property
    def start_balance_paise(self) -> int | None:
        if self.kind == "card":
            return None if self.previous_balance_paise is None else -self.previous_balance_paise
        return self.opening_paise
