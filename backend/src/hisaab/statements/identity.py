"""Which account a statement is for, from the number printed in its header.

The number is read from the first page's header (never from the rows, whose narrations carry other
people's numbers) and only leaves here as its last 4 digits and a one-way hash.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence

from hisaab.statements.words import Line

_CARD_LABELS = ("card no", "card number", "card num")
_BANK_LABELS = ("account no", "account number", "account num", "a/c no", "a/c number", "a/c")
_LABEL = {
    lab: re.compile(r"(?<![a-z])" + re.escape(lab).replace(r"\ ", r"\s*") + r"\b\.?", re.I)
    for lab in _CARD_LABELS + _BANK_LABELS
}
_PIECE = re.compile(r"^[\dXx*•]{2,}$")
_SKIP = {":", "-", ">", "#", ":-", "no", "no.", "number"}
# A card number masked in the middle, printed without a label: 4 to 6 digits, Xs, 4 digits.
_MASKED_CARD = re.compile(r"^\d{4,6}[Xx*•]{4,8}\d{4}$")


def _clean(number: str) -> str:
    return re.sub(r"[*•x]", "X", number.upper())


def _after(text: str, start: int) -> str | None:
    """The number written after a label: '1234567890', 'XXXXXXXX1234' or '4567 89XX XXXX 1234'."""
    pieces: list[str] = []
    for token in text[start:].split():
        if not pieces and token.lower() in _SKIP:
            continue
        piece = token.strip(":,")
        if not _PIECE.match(piece):
            break
        pieces.append(piece)
        if len(pieces) == 4:
            break
    number = "".join(pieces)
    digits = sum(ch.isdigit() for ch in number)
    if len(number) < 8 or digits < 4 or not number[-4:].isdigit():
        return None
    return _clean(number)


def find_number(lines: Sequence[Line], skip: set[int], kind: str) -> str | None:
    """The account (bank) or card (card) number in the first page's header, as printed."""
    header = [line for i, line in enumerate(lines) if line.page == 1 and i not in skip]
    labels = _CARD_LABELS if kind == "card" else _BANK_LABELS
    for label in labels:
        for line in header:
            for m in _LABEL[label].finditer(line.text):
                number = _after(line.text, m.end())
                if number:
                    return number
    if kind == "card":
        for line in header:
            for w in line.words:
                if _MASKED_CARD.match(w.text):
                    return _clean(w.text)
    return None


def header_text(lines: Sequence[Line], skip: set[int]) -> str:
    return " ".join(line.text for i, line in enumerate(lines) if line.page == 1 and i not in skip)


def _institution(name: str) -> str:
    return re.sub(r"\b(bank|ltd|limited|of|india)\b|[^a-z]", "", name.lower())


def account_key(institution: str | None, kind: str, number: str) -> str:
    """A stable, one-way key for one account: the number itself is never kept."""
    raw = f"statement|{_institution(institution or '')}|{kind}|{number}"
    return "stmt:" + hashlib.sha256(raw.encode()).hexdigest()[:40]
