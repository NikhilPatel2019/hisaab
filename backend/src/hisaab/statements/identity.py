"""Which account a statement is for, from the number printed in its header.

The number is read from the first page's header (never from the rows, whose narrations carry other
people's numbers) and only leaves here as its last 4 digits and a one-way hash.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence

from hisaab.secretstore import SecretBox
from hisaab.statements.words import Line

_CARD_LABELS = ("card no", "card number", "card num", "card account no")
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
        # Only a number printed in groups ("4567 89XX XXXX 1234") goes on past its first word.
        if len(pieces) == 4 or len(pieces[0]) > 6 or (len(pieces) > 1 and len(piece) > 4):
            break
    number = "".join(pieces)
    digits = sum(ch.isdigit() for ch in number)
    if len(number) < 8 or digits < 4 or not number[-4:].isdigit():
        return None
    return _clean(number)


def _above_table(lines: Sequence[Line], skip: set[int], pages: int = 1) -> list[Line]:
    """The first page's lines above its transactions table: where the header is. `pages`: how
    many pages the header may run over, for statements with a summary page in front."""
    first = min((i for i in skip if lines[i].page <= pages), default=len(lines))
    return [line for i, line in enumerate(lines[:first]) if line.page <= pages]


def find_number(lines: Sequence[Line], skip: set[int], kind: str, pages: int = 1) -> str | None:
    """The account (bank) or card (card) number in the first page's header, as printed."""
    header = _above_table(lines, skip, pages)
    labels = _CARD_LABELS if kind == "card" else _BANK_LABELS
    for label in labels:
        for line in header:
            for m in _LABEL[label].finditer(line.text):
                number = _after(line.text, m.end())
                if number:
                    return number
    if kind == "card":
        # Masked in the middle, it can't be taken for anything else: it may sit in a side panel
        # beside the table, but never in the table's own rows.
        beside = [line for i, line in enumerate(lines) if line.page == 1 and i not in skip]
        for line in beside:
            for w in line.words:
                if _MASKED_CARD.match(w.text):
                    return _clean(w.text)
    return None


def header_text(lines: Sequence[Line], skip: set[int], pages: int = 1) -> str:
    return " ".join(line.text for line in _above_table(lines, skip, pages))


def _institution(name: str) -> str:
    return re.sub(r"\b(bank|ltd|limited|of|india)\b|[^a-z]", "", name.lower())


KEY_PREFIX = "stmh:"
_LEGACY_PREFIX = "stmt:"
STATEMENT_KEY_PREFIXES = (KEY_PREFIX, _LEGACY_PREFIX)


def _raw(institution: str | None, kind: str, number: str) -> str:
    return f"statement|{_institution(institution or '')}|{kind}|{number}"


def account_key(box: SecretBox, institution: str | None, kind: str, number: str) -> str:
    """A stable, one-way key for one account, keyed by this install's secret: the number itself
    is never kept, and can't be worked back from the key without the secret."""
    return KEY_PREFIX + box.fingerprint("statement-account", _raw(institution, kind, number))[:40]


def legacy_key(institution: str | None, kind: str, number: str) -> str:
    """The unkeyed hash the first version used, so its accounts can be found and re-keyed."""
    return (
        _LEGACY_PREFIX + hashlib.sha256(_raw(institution, kind, number).encode()).hexdigest()[:40]
    )


def is_statement_key(key: str | None) -> bool:
    return bool(key) and str(key).startswith(STATEMENT_KEY_PREFIXES)


# The bank an IFSC belongs to, by its first four letters: for a bank the Postbox doesn't know
# by name. Public codes from the RBI's IFSC list.
IFSC_BANKS = {
    "HDFC": "HDFC Bank",
    "ICIC": "ICICI Bank",
    "SBIN": "State Bank of India",
    "UTIB": "Axis Bank",
    "KKBK": "Kotak Mahindra Bank",
    "IDFB": "IDFC FIRST Bank",
    "YESB": "Yes Bank",
    "INDB": "IndusInd Bank",
    "FDRL": "Federal Bank",
    "RATN": "RBL Bank",
    "BARB": "Bank of Baroda",
    "PUNB": "Punjab National Bank",
    "CNRB": "Canara Bank",
    "UBIN": "Union Bank of India",
    "BKID": "Bank of India",
    "MAHB": "Bank of Maharashtra",
    "IOBA": "Indian Overseas Bank",
    "IDIB": "Indian Bank",
    "CBIN": "Central Bank of India",
    "UCBA": "UCO Bank",
    "PSIB": "Punjab & Sind Bank",
    "KARB": "Karnataka Bank",
    "KVBL": "Karur Vysya Bank",
    "CIUB": "City Union Bank",
    "SIBL": "South Indian Bank",
    "TMBL": "Tamilnad Mercantile Bank",
    "DCBL": "DCB Bank",
    "CSBK": "CSB Bank",
    "DLXB": "Dhanlaxmi Bank",
    "JAKA": "Jammu & Kashmir Bank",
    "BDBL": "Bandhan Bank",
    "SCBL": "Standard Chartered",
    "HSBC": "HSBC",
    "CITI": "Citibank",
    "DBSS": "DBS Bank India",
    "DEUT": "Deutsche Bank",
    "AUBL": "AU Small Finance Bank",
    "ESFB": "Equitas Small Finance Bank",
    "UJVN": "Ujjivan Small Finance Bank",
    "JSFB": "Jana Small Finance Bank",
    "SURY": "Suryoday Small Finance Bank",
    "ESMF": "ESAF Small Finance Bank",
    "UTKS": "Utkarsh Small Finance Bank",
    "NESF": "North East Small Finance Bank",
    "AIRP": "Airtel Payments Bank",
    "PYTM": "Paytm Payments Bank",
    "FINO": "Fino Payments Bank",
    "IPOS": "India Post Payments Bank",
}
_IFSC = re.compile(r"\b([A-Z]{4})0[A-Z0-9]{6}\b")


def bank_from_ifsc(header: str) -> str | None:
    """The bank whose IFSC the header prints, if it's one we know."""
    for m in _IFSC.finditer(header):
        bank = IFSC_BANKS.get(m.group(1))
        if bank:
            return bank
    return None
