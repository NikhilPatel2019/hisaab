"""Made-up look-alike statements for tests: each format's layout, invented content.

The column layout of every format is copied from how that issuer lays its statements out;
every name, narration, account number and amount here is invented. Text is placed with real
positions (Helvetica metrics) so the reader sees what it would see in a bank's PDF: right-aligned
amounts, wrapped narrations, headers repeated on every page.
"""

from __future__ import annotations

import io
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date

from pdfminer.fontmetrics import FONT_METRICS

from .pdfs import lock

_WIDTHS = FONT_METRICS["Helvetica"][1]
SIZE = 8.0
PAGE_H = 842.0


def width(text: str, size: float = SIZE) -> float:
    return sum(_WIDTHS.get(c, 556) for c in text) * size / 1000


def inr(paise: int) -> str:
    """12345678 → '1,23,456.78' (always positive; callers add Cr/Dr)."""
    rupees, p = divmod(abs(paise), 100)
    s = str(rupees)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join([*groups, tail])
    return f"{s}.{p:02d}"


@dataclass(frozen=True)
class Item:
    x: float
    top: float
    text: str
    align: str = "L"


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def render(pages: list[list[Item]], size: float = SIZE) -> bytes:
    """A PDF with one Helvetica text object per item, placed exactly."""
    objects: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    font_id = 3
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids = []
    for items in pages:
        ops = []
        for it in items:
            x = it.x - width(it.text, size) if it.align == "R" else it.x
            y = PAGE_H - it.top - size
            ops.append(f"BT /F1 {size} Tf 1 0 0 1 {x:.2f} {y:.2f} Tm ({_esc(it.text)}) Tj ET")
        stream = "\n".join(ops).encode("latin-1")
        content_id = len(objects) + 1
        objects.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        )
        page_id = len(objects) + 1
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {content_id} 0 R "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )
        kids.append(page_id)
    objects[1] = (
        f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    ).encode()
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return out.getvalue()


def blank_scan(pages: int = 2) -> bytes:
    """Pages with nothing but a drawn rectangle: what a scanned statement looks like to us."""
    objects: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    kids = []
    for _ in range(pages):
        stream = b"0.5 g 40 40 515 760 re f"
        objects.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        )
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {len(objects)} 0 R >>".encode()
        )
        kids.append(len(objects))
    objects[1] = (
        f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode()
    )
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return out.getvalue()


# --- the transactions a test wants on a statement ------------------------------------------------


@dataclass(frozen=True)
class Txn:
    on: date
    desc: str
    amount: int  # paise. Bank: money in > 0. Card: a spend < 0, a payment or refund > 0.
    ref: str = ""
    fee: bool = False  # card: a charge (finance charge, GST on a fee)


@dataclass
class Printed:
    """One row as it will be printed. Tests change these to make a statement that doesn't add up."""

    on: date
    desc: str
    amount: int
    ref: str
    balance: int | None = None


@dataclass
class Spec:
    txns: list[Txn]
    start: date
    end: date
    mask: str = "4321"
    opening: int = 0  # bank: opening balance. Card: previous balance owed (positive).
    per_page: int = 12
    due: date | None = None
    minimum: int = 0
    limit: int = 20000000
    # Change printed rows (after balances are worked out) to tamper with a statement.
    alter: Callable[[list[Printed]], list[Printed]] | None = None
    # Change summary figures as printed, e.g. {"closing": 1}.
    alter_facts: dict[str, int] = field(default_factory=dict)
    # Print the date run into the next column's word, with no gap ("02-11-2026UPI").
    glued: bool = False
    # False: the header prints no account or card number (only the holder's name and dates).
    number: bool = True
    # True: summary box labels set over two short lines ("Opening" over "Balance").
    stacked: bool = False
    # True: a side panel's figure ("3.5%") printed left of each first-page row, at its height.
    sidebar: bool = False
    # A bank name to print in place of the layout's own: a bank hisaab has no template for.
    issuer: str | None = None
    # A line with the branch's IFSC, printed under the letterhead.
    ifsc: str | None = None


def _wrap(text: str, n: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > n:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines or [""]


def _printed_bank(spec: Spec) -> list[Printed]:
    bal = spec.opening
    rows = []
    for t in spec.txns:
        bal += t.amount
        rows.append(Printed(t.on, t.desc, t.amount, t.ref, bal))
    return spec.alter(rows) if spec.alter else rows


# --- bank statement layouts ---------------------------------------------------------------------

BankCol = tuple[str, float, str, str]  # header text, x, align, what goes there


@dataclass(frozen=True)
class BankLayout:
    letterhead: Callable[[Spec], list[str]]
    cols: tuple[BankCol, ...]
    date_fmt: str
    wrap: int
    opening_row: str | None = None  # a row carrying the opening balance (ICICI "B/F")
    end: Callable[[Spec, list[Printed], int], list[list[Item]]] | None = None


def _fmt(d: date, f: str) -> str:
    return d.strftime(f).lstrip("0") if f.startswith("%d %b %Y") and d.day < 10 else d.strftime(f)


def _summary_labels(
    labels: list[tuple[str, float, str]], top: float, title: str | None = None
) -> list[Item]:
    items = []
    if title:
        items.append(Item(30, top, title))
        top += 14
    for label, x, value in labels:
        items.append(Item(x, top, label))
        items.append(Item(x, top + 11, value))
    return items


def _hdfc_end(spec: Spec, rows: list[Printed], top: int) -> list[list[Item]]:
    debits = [r for r in rows if r.amount < 0]
    credits = [r for r in rows if r.amount > 0]
    closing = rows[-1].balance if rows else spec.opening
    closing = (closing or 0) + spec.alter_facts.get("closing", 0)
    opening = spec.opening + spec.alter_facts.get("opening", 0)
    return [
        _summary_labels(
            [
                ("Opening Balance", 30, inr(opening)),
                ("Dr Count", 130, str(len(debits))),
                ("Cr Count", 190, str(len(credits))),
                ("Debits", 250, inr(sum(-r.amount for r in debits))),
                ("Credits", 340, inr(sum(r.amount for r in credits))),
                ("Closing Bal", 430, inr(closing)),
            ],
            top,
            "STATEMENT SUMMARY :-",
        )
    ]


def _sbi_end(spec: Spec, rows: list[Printed], top: int) -> list[list[Item]]:
    closing = (rows[-1].balance if rows else spec.opening) or 0
    return [
        _summary_labels(
            [
                ("Brought Forward", 30, inr(spec.opening + spec.alter_facts.get("opening", 0))),
                ("Total Debit", 160, inr(sum(-r.amount for r in rows if r.amount < 0))),
                ("Total Credit", 290, inr(sum(r.amount for r in rows if r.amount > 0))),
                ("Closing Balance", 420, inr(closing + spec.alter_facts.get("closing", 0))),
            ],
            top,
            "Statement Summary",
        )
    ]


def _icici_end(spec: Spec, rows: list[Printed], top: int) -> list[list[Item]]:
    return [
        [
            Item(150, top, "TOTAL"),
            Item(420, top, inr(sum(r.amount for r in rows if r.amount > 0)), "R"),
            Item(500, top, inr(sum(-r.amount for r in rows if r.amount < 0)), "R"),
        ]
    ]


def _axis_end(spec: Spec, rows: list[Printed], top: int) -> list[list[Item]]:
    closing = (rows[-1].balance if rows else spec.opening) or 0
    return [
        [
            Item(135, top, "TRANSACTION TOTAL"),
            Item(400, top, inr(sum(-r.amount for r in rows if r.amount < 0)), "R"),
            Item(470, top, inr(sum(r.amount for r in rows if r.amount > 0)), "R"),
            Item(135, top + 12, "CLOSING BALANCE"),
            Item(540, top + 12, inr(closing + spec.alter_facts.get("closing", 0)), "R"),
        ]
    ]


BANKS: dict[str, BankLayout] = {
    "hdfc-savings": BankLayout(
        letterhead=lambda s: [
            "HDFC BANK LIMITED",
            "Statement of account",
            "MR SAMPLE PERSON  (fictional, for tests)",
            f"Account No : 5010000000{s.mask}",
            f"Account Number XXXXXXXXXX{s.mask}",
            f"Statement From : {s.start:%d/%m/%Y} To : {s.end:%d/%m/%Y}",
        ],
        cols=(
            ("Date", 30, "L", "date"),
            ("Narration", 75, "L", "desc"),
            ("Chq./Ref.No.", 235, "L", "ref"),
            ("Value Dt", 320, "L", "vdate"),
            ("Withdrawal Amt.", 430, "R", "debit"),
            ("Deposit Amt.", 500, "R", "credit"),
            ("Closing Balance", 570, "R", "balance"),
        ),
        date_fmt="%d/%m/%y",
        wrap=30,
        end=_hdfc_end,
    ),
    "icici-savings": BankLayout(
        letterhead=lambda s: [
            "ICICI Bank Limited",
            f"Statement of Transactions in Savings Account Number: XXXXXXXX{s.mask}",
            f"Period : {s.start:%d-%m-%Y} to {s.end:%d-%m-%Y}",
        ],
        cols=(
            ("DATE", 30, "L", "date"),
            ("MODE**", 85, "L", "mode"),
            ("PARTICULARS", 150, "L", "desc"),
            ("DEPOSITS", 420, "R", "credit"),
            ("WITHDRAWALS", 500, "R", "debit"),
            ("BALANCE", 570, "R", "balance"),
        ),
        date_fmt="%d-%m-%Y",
        wrap=40,
        opening_row="B/F",
        end=_icici_end,
    ),
    "sbi-savings": BankLayout(
        letterhead=lambda s: [
            "State Bank of India",
            f"Account Number : XXXXXXX{s.mask}",
            f"Account Statement from {_fmt(s.start, '%d %b %Y')} to {_fmt(s.end, '%d %b %Y')}",
        ],
        cols=(
            ("Txn Date", 30, "L", "date"),
            ("Value Date", 85, "L", "vdate"),
            ("Description", 140, "L", "desc"),
            ("Ref No./Cheque No.", 300, "L", "ref"),
            ("Debit", 450, "R", "debit"),
            ("Credit", 510, "R", "credit"),
            ("Balance", 570, "R", "balance"),
        ),
        date_fmt="%d %b %Y",
        wrap=32,
        end=_sbi_end,
    ),
    "axis-savings": BankLayout(
        letterhead=lambda s: [
            "AXIS BANK",
            f"Statement of Account No : XXXXXXXXXXX{s.mask} for the period "
            f"(From : {s.start:%d-%m-%Y} To : {s.end:%d-%m-%Y})",
        ],
        cols=(
            ("Tran Date", 30, "L", "date"),
            ("Chq No", 85, "L", "ref"),
            ("Particulars", 135, "L", "desc"),
            ("Debit", 400, "R", "debit"),
            ("Credit", 470, "R", "credit"),
            ("Balance", 540, "R", "balance"),
            ("Init. Br", 550, "L", "branch"),
        ),
        date_fmt="%d-%m-%Y",
        wrap=40,
        opening_row="OPENING BALANCE",
        end=_axis_end,
    ),
}


def bank_pdf(fmt: str, spec: Spec, *, password: str | None = None) -> bytes:
    lay = BANKS[fmt]
    rows = _printed_bank(spec)
    pages: list[list[Item]] = []
    page: list[Item] = []
    top = 40.0

    def new_page(first: bool) -> None:
        nonlocal page, top
        if page:
            pages.append(page)
        page, top = [], 40.0
        if first:
            head = lay.letterhead(spec)
            if spec.issuer:
                head = [spec.issuer, *head[1:]]
            if spec.ifsc:
                head = [*head, f"IFSC : {spec.ifsc}"]
            for line in head:
                if not spec.number and spec.mask in line:
                    continue
                page.append(Item(30, top, line))
                top += 13
            top += 8
        for text, x, align, _what in lay.cols:
            page.append(Item(x, top, text, align))
        top += 16

    new_page(True)
    if lay.opening_row:
        cols = {w: (x, a) for _t, x, a, w in lay.cols}
        if lay.opening_row == "B/F":
            page.append(Item(cols["date"][0], top, _fmt(spec.start, lay.date_fmt)))
        page.append(Item(cols["desc"][0], top, lay.opening_row))
        page.append(Item(cols["balance"][0], top, inr(spec.opening), "R"))
        top += 13
    on_page = 0
    for r in rows:
        if on_page == spec.per_page:
            new_page(False)
            on_page = 0
        lines = _wrap(r.desc, lay.wrap)
        for _text, x, align, what in lay.cols:
            value = {
                "date": _fmt(r.on, lay.date_fmt),
                "vdate": _fmt(r.on, lay.date_fmt),
                "desc": lines[0],
                # Axis keeps a narrow column for cheque numbers only.
                "ref": r.ref if fmt != "axis-savings" or len(r.ref) <= 6 else "",
                "mode": "UPI" if r.desc.upper().startswith("UPI") else "",
                "debit": inr(r.amount) if r.amount < 0 else "",
                "credit": inr(r.amount) if r.amount > 0 else "",
                "balance": inr(r.balance or 0) + (" Dr" if (r.balance or 0) < 0 else ""),
                "branch": "123",
            }[what]
            if value:
                page.append(Item(x, top, value, align))
        if spec.glued:
            # The first row's date and mode come out as one word, as in ICICI's statements.
            day = next(i for i in reversed(page) if i.text == _fmt(r.on, lay.date_fmt))
            page.remove(day)
            page.append(Item(day.x, top, day.text + "UPI"))
        top += 11
        desc_x = next(x for _t, x, _a, w in lay.cols if w == "desc")
        for extra in lines[1:]:
            page.append(Item(desc_x, top, extra))
            top += 11
        top += 3
        on_page += 1
    if lay.end:
        for extra in lay.end(spec, rows, int(top + 10)):
            page.extend(extra)
    pages.append(page)
    for i, p in enumerate(pages, start=1):
        p.append(Item(260, 800, f"Page {i} of {len(pages)}"))
        p.append(Item(30, 812, "This is a computer generated statement."))
    data = render(pages)
    return lock(data, password) if password else data


# --- card statement layouts ---------------------------------------------------------------------


@dataclass(frozen=True)
class CardLayout:
    head: Callable[[Spec, dict[str, int]], list[Item]]
    cols: tuple[tuple[str, float, str, str], ...]
    date_fmt: str
    amount: Callable[[int], str]
    section: str | None = None


def _box(spec: Spec, rows: list[Printed]) -> dict[str, int]:
    spends = sum(-r.amount for r in rows if r.amount < 0)
    fees = sum(-t.amount for t in spec.txns if t.fee and t.amount < 0)
    payments = sum(r.amount for r in rows if r.amount > 0)
    total = spec.opening + spends - payments
    box = {
        "previous": spec.opening,
        "payments": payments,
        "purchases": spends - fees,
        "fees": fees,
        "total": total,
        "minimum": spec.minimum,
        "limit": spec.limit,
    }
    for k, v in spec.alter_facts.items():
        box[k] = box[k] + v
    return box


def _due(spec: Spec) -> date:
    return spec.due or spec.end


def _hdfc_card_head(spec: Spec, b: dict[str, int]) -> list[Item]:
    items = [
        Item(30, 40, "HDFC Bank Credit Cards"),
        Item(30, 53, "Name : SAMPLE PERSON (fictional)"),
        Item(30, 66, f"Card No: 4100 XXXX XXXX {spec.mask}"),
        Item(30, 79, f"Billing Period {spec.start:%d/%m/%Y} - {spec.end:%d/%m/%Y}"),
        Item(330, 79, f"Statement Date {spec.end:%d/%m/%Y}"),
        Item(30, 95, f"Payment Due Date {_due(spec):%d/%m/%Y}"),
        Item(250, 95, f"Minimum Amount Due {inr(b['minimum'])}"),
        Item(30, 108, f"Credit Limit {inr(b['limit'])}"),
        Item(250, 108, "Available Credit Limit 1,00,000.00"),
    ]
    box = [
        ("Opening Balance", 30, inr(b["previous"])),
        ("Payment/Credits", 130, inr(b["payments"])),
        ("Purchase/Debits", 230, inr(b["purchases"])),
        ("Finance Charges", 330, inr(b["fees"])),
        ("Total Dues", 430, inr(b["total"])),
    ]
    if not spec.stacked:
        return items + _summary_labels(box, 124)
    for label, x, value in box:
        head, tail = re.split(r"(?<=/)|\s", label, maxsplit=1)
        items += [Item(x, 124, head), Item(x, 135, tail), Item(x, 150, value)]
    return items


def _icici_card_head(spec: Spec, b: dict[str, int]) -> list[Item]:
    items = [
        Item(30, 40, "ICICI Bank Credit Card Statement"),
        Item(30, 53, f"Card Account No 4375 XXXX XXXX {spec.mask}"),
        Item(30, 66, f"Statement period : {spec.start:%d %b %Y} to {spec.end:%d %b %Y}"),
        Item(30, 79, f"Payment Due Date {_due(spec):%d/%m/%Y}"),
        Item(250, 79, f"Minimum Amount due {inr(b['minimum'])}"),
        Item(30, 92, f"Credit Limit {inr(b['limit'])}"),
    ]
    items += _summary_labels(
        [
            ("Previous Balance", 30, inr(b["previous"])),
            ("Purchases / Charges", 130, inr(b["purchases"] + b["fees"])),
            ("Cash Advances", 250, inr(0)),
            ("Payments / Credits", 340, inr(b["payments"])),
            ("Total Amount due", 460, inr(b["total"])),
        ],
        108,
    )
    return items


def _sbi_card_head(spec: Spec, b: dict[str, int]) -> list[Item]:
    lines = [
        "SBI Card",
        f"Credit Card Number XXXX XXXX XXXX {spec.mask}",
        f"Statement Period : {spec.start:%d %b %y} to {spec.end:%d %b %y}",
        f"Previous Balance {inr(b['previous'])}",
        f"Payments, Reversals & other Credits {inr(b['payments'])}",
        f"Purchases & Other Debits {inr(b['purchases'])}",
        f"Fee, Taxes & Interest Charges {inr(b['fees'])}",
        f"Total Outstanding {inr(b['total'])}",
        f"Minimum Amount Due {inr(b['minimum'])}",
        f"Payment Due Date {_due(spec):%d %b %y}",
        f"Credit Limit {inr(b['limit'])}",
    ]
    return [Item(30, 40 + 12 * i, t) for i, t in enumerate(lines)]


def _axis_card_head(spec: Spec, b: dict[str, int]) -> list[Item]:
    items = [
        Item(30, 40, "Axis Bank Credit Card Statement"),
        Item(30, 53, f"Card No: 5123 45XX XXXX {spec.mask}"),
        Item(30, 66, f"Statement Period {spec.start:%d/%m/%Y} - {spec.end:%d/%m/%Y}"),
        Item(30, 79, f"Payment Due Date {_due(spec):%d/%m/%Y}"),
        Item(250, 79, f"Minimum Payment Due {inr(b['minimum'])}"),
        Item(30, 92, f"Credit Limit {inr(b['limit'])}"),
    ]
    items += _summary_labels(
        [
            ("Previous Balance", 30, inr(b["previous"])),
            ("Payments", 115, inr(b["payments"])),
            ("Credits", 175, inr(0)),
            ("Purchase", 230, inr(b["purchases"])),
            ("Cash Advance", 290, inr(0)),
            ("Other Debit & Charges", 360, inr(b["fees"])),
            ("Total Payment Due", 480, inr(b["total"])),
        ],
        108,
    )
    return items


CARDS: dict[str, CardLayout] = {
    "hdfc-card": CardLayout(
        head=_hdfc_card_head,
        cols=(
            ("Date", 30, "L", "date"),
            ("Transaction Description", 110, "L", "desc"),
            ("Amount (in Rs.)", 560, "R", "amount"),
        ),
        date_fmt="%d/%m/%Y",
        amount=lambda a: inr(a) + (" Cr" if a > 0 else ""),
        section="Domestic Transactions",
    ),
    "icici-card": CardLayout(
        head=_icici_card_head,
        cols=(
            ("Date", 30, "L", "date"),
            ("SerNo.", 90, "L", "ref"),
            ("Transaction Details", 150, "L", "desc"),
            ("Reward Points", 380, "L", "points"),
            ("Amount (in Rs.)", 560, "R", "amount"),
        ),
        date_fmt="%d/%m/%Y",
        amount=lambda a: inr(a) + (" CR" if a > 0 else ""),
    ),
    "sbi-card": CardLayout(
        head=_sbi_card_head,
        cols=(
            ("Date", 30, "L", "date"),
            ("Transaction Details", 100, "L", "desc"),
            ("Amount ( ` )", 560, "R", "amount"),
        ),
        date_fmt="%d %b %y",
        amount=lambda a: inr(a) + (" C" if a > 0 else " D"),
    ),
    "axis-card": CardLayout(
        head=_axis_card_head,
        cols=(
            ("DATE", 30, "L", "date"),
            ("TRANSACTION DETAILS", 100, "L", "desc"),
            ("MERCHANT CATEGORY", 330, "L", "category"),
            ("AMOUNT (Rs.)", 560, "R", "amount"),
        ),
        date_fmt="%d/%m/%Y",
        amount=lambda a: inr(a) + (" Cr" if a > 0 else " Dr"),
    ),
}


def card_pdf(fmt: str, spec: Spec, *, password: str | None = None) -> bytes:
    lay = CARDS[fmt]
    rows = [Printed(t.on, t.desc, t.amount, t.ref) for t in spec.txns]
    rows = spec.alter(rows) if spec.alter else rows
    box = _box(spec, [Printed(t.on, t.desc, t.amount, t.ref) for t in spec.txns])
    pages: list[list[Item]] = []
    page: list[Item] = [i for i in lay.head(spec, box) if spec.number or spec.mask not in i.text]
    top = max(i.top for i in page) + 30

    def header() -> None:
        nonlocal top
        for text, x, align, _w in lay.cols:
            page.append(Item(x, top, text, align))
        top += 16

    header()
    if lay.section:
        page.append(Item(30, top, lay.section))
        top += 13
    on_page = 0
    for r in rows:
        if on_page == spec.per_page:
            pages.append(page)
            page, top, on_page = [], 40.0, 0
            header()
        for _text, x, align, what in lay.cols:
            value = {
                "date": r.on.strftime(lay.date_fmt),
                "desc": r.desc,
                "ref": r.ref,
                "points": "12" if r.amount < 0 else "",
                "category": "MISC",
                "amount": lay.amount(r.amount),
            }[what]
            if value:
                page.append(Item(x, top, value, align))
        if spec.sidebar and not pages:
            page.append(Item(2, top, "3.5%"))
        top += 14
        on_page += 1
    pages.append(page)
    for i, p in enumerate(pages, start=1):
        p.append(Item(260, 800, f"Page {i} of {len(pages)}"))
    data = render(pages)
    return lock(data, password) if password else data


def statement_pdf(fmt: str, spec: Spec, *, password: str | None = None) -> bytes:
    if fmt in BANKS:
        return bank_pdf(fmt, spec, password=password)
    return card_pdf(fmt, spec, password=password)


# --- ready-made months --------------------------------------------------------------------------


def november_bank(mask: str = "4321") -> Spec:
    d = date(2026, 11, 1)
    txns = [
        Txn(
            d.replace(day=2),
            "UPI/SAMPLE GROCER/ok/payment for groceries 600011223344",
            -45050,
            "600011223344",
        ),
        Txn(
            d.replace(day=3),
            "NEFT CR-SAMPLE EMPLOYER PVT LTD-SALARY NOV 2026 REF N307260001",
            8500000,
            "N307260001",
        ),
        Txn(d.replace(day=5), "ATM WDL SAMPLE BRANCH CASH", -500000, "000512"),
        Txn(d.replace(day=7), "UPI/TEA STALL/chai 611122223333", -2000, "611122223333"),
        Txn(d.replace(day=7), "UPI/TEA STALL/chai 611122223333", -2000, "611122223333"),
        Txn(d.replace(day=9), "POS 4100XXXXXXXX9876 SAMPLE PHARMACY", -123456, ""),
        Txn(
            d.replace(day=12),
            "ACH D- SAMPLE MUTUAL FUND SIP NOVEMBER INSTALMENT",
            -1000000,
            "ACH000123",
        ),
        Txn(
            d.replace(day=15),
            "IMPS-612233334444-FRIEND NAME-refund for dinner",
            150000,
            "612233334444",
        ),
        Txn(d.replace(day=18), "UPI/ELECTRICITY BOARD/bill 613344445555", -234567, "613344445555"),
        Txn(d.replace(day=21), "INTEREST PAID TILL 20-NOV-2026", 4512, ""),
        Txn(
            d.replace(day=24),
            "UPI/SAMPLE RESTAURANT/dinner with family and friends 614455556666",
            -321000,
            "614455556666",
        ),
        Txn(d.replace(day=27), "CHQ DEP-SAMPLE PERSON-CLEARING", 2500000, "000777"),
        Txn(
            d.replace(day=28),
            "UPI/RENT/house rent for december 615566667777",
            -2500000,
            "615566667777",
        ),
        Txn(d.replace(day=30), "SMS CHARGES QTR", -1770, ""),
    ]
    return Spec(txns=txns, start=d, end=date(2026, 11, 30), mask=mask, opening=1234567, per_page=6)


def november_card(mask: str = "9876") -> Spec:
    txns = [
        Txn(date(2026, 10, 15), "SAMPLE SUPERMARKET BENGALURU", -245000),
        Txn(date(2026, 10, 18), "PAYMENT RECEIVED - THANK YOU", 1500000),
        Txn(date(2026, 10, 20), "SAMPLE AIRLINES MUMBAI", -1234500),
        Txn(date(2026, 10, 25), "CLOUD SERVICES SEATTLE USD 12.00", -101050),
        Txn(date(2026, 10, 28), "REFUND SAMPLE SHOP ONLINE", 49900),
        Txn(date(2026, 11, 2), "SAMPLE FUEL STATION", -300000),
        Txn(date(2026, 11, 5), "SAMPLE STREAMING SUBSCRIPTION", -64900),
        Txn(date(2026, 11, 10), "LATE PAYMENT FEE", -60000, fee=True),
        Txn(date(2026, 11, 10), "IGST ON LATE PAYMENT FEE", -10800, fee=True),
    ]
    return Spec(
        txns=txns,
        start=date(2026, 10, 13),
        end=date(2026, 11, 12),
        mask=mask,
        opening=1500000,
        per_page=5,
        due=date(2026, 12, 2),
        minimum=150000,
        limit=20000000,
    )


BANK_FORMATS = tuple(BANKS)
CARD_FORMATS = tuple(CARDS)

__all__ = ["Printed", "Spec", "Txn", "replace", "statement_pdf"]
