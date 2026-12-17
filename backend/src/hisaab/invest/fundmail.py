"""The fund houses' own mail: a folio's statement of account after a purchase or SIP.

CAMS and KFintech send one of these, for the fund houses they serve, to every investor after
each transaction, as a password-protected PDF. casparser only reads the consolidated CAS, so
these are read here, from the text: every row that moves units, with its date, amount, NAV,
units and the balance after it.

The layouts differ by registrar and fund house, so rows are found by shape, not position: a
row names a kind of transaction and ends in numbers, and of those numbers the amount is the
NAV times the units, and the last one is the balance. Where the balance after the previous
row is known, the units must add up to it; a row that doesn't is reported, not guessed at.

Folio numbers and the PAN are read only to link the rows to your account: the folio is kept as
its last digits and a short hash, the PAN only as a hash, as for a CAS.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

ISIN = re.compile(r"\bIN[A-Z0-9]{9}[0-9]\b")
PAN = re.compile(r"\b[A-Z]{3}[PCHFATBLJG][A-Z][0-9]{4}[A-Z]\b")
_FOLIO = re.compile(r"Folio\s*(?:Number|No)\.?\s*:?\s*([0-9][0-9 /]{3,24}[0-9])", re.I)
_NUM = re.compile(r"\(?-?(?<![\w.])\d[\d,]*\.\d+\)?")
_DATE = re.compile(
    r"\b(\d{1,2})[-/ ]((?:0?[1-9]|1[0-2])|[A-Za-z]{3,9})[-/ ](\d{4})\b",
)
_KIND = re.compile(
    r"purchase|systematic|\bsip\b|redemption|redeem|switch|reinvest|\bsell\b",
    re.IGNORECASE,
)
_STAMP = re.compile(r"Stamp\s*Duty", re.IGNORECASE)
_OPENING = re.compile(r"Opening\s+(?:Unit\s+)?Balance", re.IGNORECASE)
_SKIP = re.compile(r"^\s*(?:Gross\b|Total\b|SIP\s+Registration|Opening)", re.IGNORECASE)
_MONTHS = {
    m: i
    for i, m in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"),
        start=1,
    )
}
# Units are printed to three or four places; a row's units and balance may differ by a
# rounding step.
_UNIT_STEP = Decimal("0.002")


class FundMailError(Exception):
    """The message is shown as-is, so it never holds anything from the statement."""


@dataclass
class FundTxn:
    isin: str
    name: str
    on: date
    type: str  # PURCHASE | PURCHASE_SIP | REDEMPTION | SWITCH_IN | SWITCH_OUT | DIVIDEND_REINVEST
    units: Decimal  # signed: + in, - out
    price: Decimal
    amount: Decimal  # always positive
    balance: Decimal | None
    stamp: Decimal | None = None


@dataclass
class FundMail:
    folio: str  # as printed; the caller keeps only a tag of it
    pan: str | None
    txns: list[FundTxn] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def period_end(self) -> date | None:
        return max((t.on for t in self.txns), default=None)


def _dec(s: str) -> Decimal | None:
    try:
        return Decimal(s.strip("()").replace(",", ""))
    except InvalidOperation:
        return None


def _nums(text: str) -> list[Decimal]:
    out: list[Decimal] = []
    for raw in _NUM.findall(text):
        d = _dec(raw)
        if d is not None:
            out.append(d)
    return out


def _date(text: str) -> date | None:
    for m in _DATE.finditer(text):
        day, mon, year = m.groups()
        month = int(mon) if mon.isdigit() else _MONTHS.get(mon[:3].lower())
        if not month:
            continue
        try:
            return datetime(int(year), month, int(day)).date()
        except ValueError:
            continue
    return None


def _type_of(text: str) -> str:
    t = text.lower()
    if "switch" in t and re.search(r"switch[\s-]*out|switch\s+to", t):
        return "SWITCH_OUT"
    if "switch" in t:
        return "SWITCH_IN"
    if "redemption" in t or "redeem" in t or re.search(r"\bsell\b", t):
        return "REDEMPTION"
    if "reinvest" in t:
        return "DIVIDEND_REINVEST"
    if "systematic" in t or re.search(r"\bsip\b", t):
        return "PURCHASE_SIP"
    return "PURCHASE"


def _scheme_name(line: str, nxt: str) -> str:
    """The scheme's name from its heading line ("<name> - ISIN - <isin> …")."""
    head = re.split(r"\(?\s*-?\s*:?\s*ISIN\b", line, maxsplit=1, flags=re.I)[0]
    if re.search(r"Folio", head, re.I):
        # Some fund houses print the folio and ISIN on one line and the scheme on the next.
        head = re.split(r"NAV\s+as\s+on", nxt, maxsplit=1, flags=re.I)[0]
        head = re.sub(r"^[A-Z0-9]{3,8}\s+(?=[A-Z][a-z])", "", head.strip())
    head = re.sub(r"<[^>]+>", "", head)
    head = re.sub(r"\s*\([A-Z0-9 -]{2,12}\)\s*$", "", head.strip(" -:"))
    return re.sub(r"\s+", " ", head).strip(" -:")[:200]


def _pick(nums: list[Decimal], prev: Decimal | None, out: bool) -> tuple[Decimal, ...] | None:
    """(amount, price, units, balance) out of a row's numbers, by what must hold between them."""
    if len(nums) < 4:
        return None
    balance = nums[-1]
    rest = nums[:-1]
    found: list[tuple[int, tuple[Decimal, ...]]] = []
    for ui in range(len(rest) - 1, -1, -1):
        units = abs(rest[ui])
        if units == 0:
            continue
        for pi, price in enumerate(rest):
            if pi == ui or price <= 0:
                continue
            for ai, amount in enumerate(rest):
                if ai in (ui, pi):
                    continue
                amount = abs(amount)
                tol = max(Decimal("0.05"), amount * Decimal("0.0005"))
                if abs(units * price - amount) > tol:
                    continue
                score = 0
                if prev is not None:
                    signed = -units if out else units
                    if abs(prev + signed - balance) <= _UNIT_STEP:
                        score = 2
                found.append((score * 100 + ui, (amount, price, units, balance)))
    if not found:
        return None
    return max(found, key=lambda f: f[0])[1]


def read_lines(lines: list[str]) -> FundMail:
    text = "\n".join(lines)
    folio_m = _FOLIO.search(text)
    if folio_m is None:
        raise FundMailError("This statement has no folio number we can read.")
    pan_m = PAN.search(text)
    out = FundMail(
        folio=re.sub(r"\s+", "", folio_m.group(1)), pan=pan_m.group(0) if pan_m else None
    )
    isin: str | None = None
    name = ""
    balances: dict[str, Decimal] = {}
    last_date: date | None = None
    last: FundTxn | None = None
    pending_stamp: Decimal | None = None
    opened: set[str] = set()
    since_last = 99
    for i, ln in enumerate(lines):
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        since_last += 1
        if re.search(r"\bISIN\b", ln, re.I):
            m = ISIN.search(ln)
            if m:
                isin = m.group(0)
                name = _scheme_name(ln, nxt) or name
                continue
        if _STAMP.search(ln):
            # The duty is the line's last number ("Stamp Duty @ 0.005 % 0.05"). Most layouts
            # print it just after its row; some just before the next one.
            found = [n for n in _nums(re.split(r"Stamp", ln, maxsplit=1, flags=re.I)[1]) if n]
            if found:
                if last is not None and last.stamp is None and since_last <= 4:
                    last.stamp = found[-1]
                else:
                    if pending_stamp is not None and last is not None and last.stamp is None:
                        last.stamp = pending_stamp
                    pending_stamp = found[-1]
            continue
        if _OPENING.search(ln) and isin and isin not in opened:
            # Some layouts print the folio's first purchase, then the period's opening balance;
            # a page that continues the table repeats the opening balance, which is ignored.
            opened.add(isin)
            opening = _nums(ln)
            if opening:
                balances[isin] = opening[-1]
            continue
        on = _date(ln)
        if on is not None and re.search(r"\bGross\b", ln, re.I):
            last_date = on
        if _SKIP.search(ln) or not _KIND.search(ln) or isin is None:
            continue
        nums = _nums(ln)
        if len(nums) < 4:
            continue
        kind = _type_of(ln)
        going_out = kind in ("REDEMPTION", "SWITCH_OUT")
        picked = _pick(nums, balances.get(isin), going_out)
        if picked is None:
            continue
        amount, price, units, balance = picked
        if on is None and re.search(r"NAV\s*D(?:a)?t", ln, re.I):
            on = _date(nxt)  # "(NAV Dt:" with the date on the next line
        when = on or last_date
        if when is None:
            out.warnings.append("A row has no date we can read; it was left out.")
            continue
        signed = -units if going_out else units
        prev = balances.get(isin)
        if prev is not None and abs(prev + signed - balance) > _UNIT_STEP:
            out.warnings.append(
                f"Units don't add up to the balance on {when.isoformat()}; check this statement."
            )
        balances[isin] = balance
        last = FundTxn(isin, name, when, kind, signed, price, amount, balance, pending_stamp)
        pending_stamp = None
        out.txns.append(last)
        since_last = 0
    if pending_stamp is not None and last is not None and last.stamp is None:
        last.stamp = pending_stamp
    # A statement with no rows (a quarter with no SIP) is still a statement: it adds nothing.
    return out


def read(data: bytes, password: str = "", *, encrypted: bool = False) -> FundMail:
    from hisaab.statements.words import ScanError, StatementError, read_pages

    try:
        pages = read_pages(data, password, encrypted=encrypted)
    except ScanError as exc:
        raise FundMailError("This statement is a scan and can't be read.") from exc
    except StatementError as exc:
        raise FundMailError(str(exc)) from exc
    return read_lines([" ".join(w.text for w in line.words) for line in pages.lines])
