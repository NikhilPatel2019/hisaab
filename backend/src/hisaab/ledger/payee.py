"""A clean payee for every row, so rules can match it.

Banks write the same payee many ways: UPI names are cut at about 15 characters ("… Dairy",
"… Dair"), and card rows hide the merchant behind a payment gateway with the city glued on
("Razorpay*Swiggy LimiteBengaluru"). The bank's narration itself is never changed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from hisaab.ledger.text import guess_payee

KEY_LETTERS = 12

_UPI = re.compile(r"^(UPI|IMPS|NEFT|RTGS|MMT)[/\- :]+", re.IGNORECASE)
# SBI starts each narration with the kind of entry ("WDL TFR", "DEP TFR INB", "DEBIT ACHDr",
# "CEMTEX DEP ACHCr") and an ACH mandate number before the company's name.
_SBI_LEAD = re.compile(
    r"^(?:(?:DEP|WDL)\s+TFR(?:\s+INB)?|CEMTEX\s+DEP(?:\s+ACHCr)?|(?:DEBIT|CREDIT)\s+(?:ACH(?:Dr|Cr)|ATMCard|CMP))"
    r"\s+(?:(?:NACH|[A-Z]{4})\d{6,}\s+)?"
)
_SBI_BRANCH = re.compile(r"\s+(?:\d{6,}\s+)?AT\s+\d{5}\s+[A-Z][A-Z .]*$")
_GATEWAY = re.compile(
    r"^(?:payu|pyu|razorpay|raz|rsp|cashfree|ind|ptm|ppsl)\s*\*\s*", re.IGNORECASE
)
_WWW = re.compile(r"^www[.\s]+", re.IGNORECASE)
_CITIES = (
    "bengaluru|bangalore|navi mumbai|mumbai|new delhi|delhi|gurgaon|gurugram|noida|pune|"
    "hyderabad|secunderabad|chennai|kolkata|ahmedabad|jaipur|lucknow|indore|chandigarh|kochi|"
    "thane|faridabad|ghaziabad|bhopal|nagpur|coimbatore|mohali|vadodara|surat|nashik|mysuru|"
    "mysore|visakhapatnam|bhubaneswar|patna|kanpur|ludhiana|dehradun|singapore|dublin|london|"
    "amsterdam|luxembourg|san francisco"
)
_TAIL = re.compile(
    rf"(?:[\s,.\-]*(?:{_CITIES})|\s+(?:in|ind|india|us|usa|sg|ie|gb|nl)|[\s.]+com|[\s\-#]*\d+)\s*$",
    re.IGNORECASE,
)
_PART_NOISE = re.compile(r"^(P2[AM]|DR|CR|UPI|NA|\d+|[A-Z]{4}0[A-Z0-9]{6})$", re.IGNORECASE)
# Short bank codes UPI narrations carry next to the payee.
_BANK_CODES = frozenset(
    [
        "kkbk",
        "hdfc",
        "icic",
        "sbin",
        "utib",
        "yesb",
        "punb",
        "barb",
        "cnrb",
        "idib",
        "indb",
        "idfb",
        "fdrl",
        "airp",
        "pytm",
        "ubin",
        "bkid",
        "mahb",
        "cbin",
        "ioba",
        "karb",
        "ratn",
        "aubl",
        "esfb",
        "jiop",
        "ibkl",
        "scbl",
        "citi",
        "hsbc",
        "dbss",
        "axis",
        "kotak",
        "icici",
    ]
)


@dataclass(frozen=True)
class CleanPayee:
    payee: str | None
    key: str | None
    remark: str | None


def payee_key(payee: str | None) -> str | None:
    """'Shree Krishna Dairy' and 'SHREE KRISHNA DAIR' → 'shreekrishna'."""
    letters = re.sub(r"[^a-z]", "", (payee or "").lower())
    return letters[:KEY_LETTERS] or None


def letters(text: str | None) -> str:
    return re.sub(r"[^a-z]", "", (text or "").lower())


def key_prefix(payee: str) -> str:
    """The shortest start of `payee` that holds its whole key: a readable rule pattern."""
    seen = 0
    for i, ch in enumerate(payee):
        if ch.isascii() and ch.isalpha():
            seen += 1
            if seen == KEY_LETTERS:
                return payee[: i + 1]
    return payee


def _plain(description: str) -> str:
    """The narration on one line, without a lead that only says what kind of entry it is, or
    the branch SBI adds at the end ("… 00000000000 AT 10998 SOMEPLACE")."""
    d = " ".join(description.split())
    if not _SBI_LEAD.match(d):
        return d
    return _SBI_BRANCH.sub("", _SBI_LEAD.sub("", d)) or d


def is_transfer_narration(description: str) -> bool:
    """UPI, IMPS, NEFT or RTGS: a payment to or from a named person or business."""
    return bool(_UPI.match(_plain(description)))


def _is_noise(part: str) -> bool:
    return bool(_PART_NOISE.match(part)) or "@" in part or part.lower() in _BANK_CODES


def _upi_parts(description: str) -> list[str]:
    return [p.strip() for p in re.split(r"[/\-]", _UPI.sub("", description)) if p.strip()]


def upi_remark(description: str) -> str | None:
    """The note a UPI payment carries ('rent', 'Paid via CRED'), if any: the last free-text
    part after the payee."""
    d = _plain(description)
    if not _UPI.match(d):
        return None
    parts = [p for p in _upi_parts(d) if not _is_noise(p) and len(p) > 1]
    if len(parts) < 2:
        return None
    remark = parts[-1]
    if not re.search(r"[A-Za-z]", remark):
        return None
    return remark[:100]


def clean_card(text: str) -> str:
    """'Razorpay*Swiggy LimiteBengaluru' → 'Swiggy Limite'. Gateway prefix, web address,
    trailing city, country code and stray digits go."""
    s = " ".join(text.split())
    s = _GATEWAY.sub("", s)
    s = _WWW.sub("", s)
    for _ in range(6):
        cut = _TAIL.sub("", s).strip(" ,.-*#")
        if cut == s or not cut:
            break
        s = cut
    s = s.strip(" ,.-*#") or text.strip()
    if s.isupper() or s.islower():
        s = s.title()
    return s[:60]


def clean(description: str) -> CleanPayee:
    """The payee to show and match on, its key, and the UPI remark."""
    d = _plain(description)
    if not d:
        return CleanPayee(None, None, None)
    if _UPI.match(d):
        payee = next(
            (p.title()[:200] for p in _upi_parts(d) if not _is_noise(p) and len(p) > 1), None
        )
        if payee is None:
            payee = guess_payee(d)
        return CleanPayee(payee, payee_key(payee), upi_remark(d))
    payee = clean_card(d)
    return CleanPayee(payee, payee_key(payee), None)
