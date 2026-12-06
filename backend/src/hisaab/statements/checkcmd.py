"""`hisaab statement-check`: what the reader makes of a real statement, safe to paste anywhere.

It prints the format and version that read the file, page and row counts, which header facts
were found (their names, not their values) and the paisa-check verdict. With --layout it adds
header words from a fixed vocabulary, column positions and line shapes. It never prints
names, narrations, account numbers, dates or amounts.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TextIO

from hisaab.docs.classify import classify
from hisaab.docs.pdf import NotAPdf, inspect
from hisaab.statements import formats
from hisaab.statements.check import check
from hisaab.statements.engine import build, shapes_of
from hisaab.statements.formats import generic
from hisaab.statements.model import Kind
from hisaab.statements.words import Pages, ScanError, StatementError, read_pages

EXIT_OK, EXIT_DOESNT_ADD_UP, EXIT_UNREADABLE = 0, 1, 2

_FACT_NAMES = {
    "opening_paise": "opening balance",
    "closing_paise": "closing balance",
    "previous_balance_paise": "previous balance",
    "credits_paise": "payments and credits",
    "debits_paise": "purchases",
    "fees_paise": "fees and charges",
    "total_due_paise": "total due",
    "minimum_due_paise": "minimum due",
    "due_date": "due date",
    "credit_limit_paise": "credit limit",
    "mask": "account's last 4 digits",
    "period_start": "statement period",
}


def needs_password(data: bytes) -> bool:
    info = inspect(data)
    return info.encrypted and info.text is None


def _vocabulary() -> frozenset[str]:
    words = set(generic.WORDS)
    for t in formats.TEMPLATES:
        for col in t.columns:
            for name in col.names:
                words.update(name.split())
    return frozenset(words)


def run(
    data: bytes, password: str, out: TextIO, *, layout: bool = False, kind: Kind | None = None
) -> int:
    def say(msg: str = "") -> None:
        print(msg, file=out)

    try:
        info = inspect(data)
        pages = read_pages(data, password, encrypted=info.encrypted)
    except NotAPdf:
        say("✗ This file isn't a PDF.")
        return EXIT_UNREADABLE
    except ScanError:
        say("✗ This is a scan (no text layer). Download the e-statement instead.")
        return EXIT_UNREADABLE
    except StatementError as exc:
        say(f"✗ {exc}")
        return EXIT_UNREADABLE

    first_page = " ".join(line.text for line in pages.lines if line.page == 1)
    c = classify(text=first_page, sender=None, filename=None)
    if kind is None:
        kind = "card" if c.kind == "card_statement" else "bank"
    try:
        template = formats.choose(pages, kind, c.institution)
        s = build(template, pages)
    except StatementError as exc:
        say(f"Pages      {pages.count}")
        say(f"✗ {exc}")
        if layout:
            _layout_lines(say, pages)
        return EXIT_UNREADABLE

    say(
        f"Format     {s.format} v{s.version}"
        + (" (generic reader)" if s.format == "generic" else "")
    )
    say(f"Kind       {'credit card' if kind == 'card' else 'bank account'}")
    say(f"Issuer     {template.institution or c.institution or 'not recognised'}")
    say(f"Pages      {s.pages}")
    say(f"Rows       {len(s.rows)}")
    found = [name for attr, name in _FACT_NAMES.items() if getattr(s, attr) is not None]
    say(f"Found      {', '.join(found) if found else 'no header facts'}")
    result = check(s)
    if result.ok:
        say("✓ Adds up to the paisa.")
        code = EXIT_OK
    elif result.checked:
        say(f"✗ {result.message}")
        code = EXIT_DOESNT_ADD_UP
    else:
        say(f"? {result.message}")
        code = EXIT_DOESNT_ADD_UP
    if layout:
        vocab = _vocabulary()
        words = [w for w in s.layout.header_words if w in vocab]
        say()
        say(f"Header     {' '.join(words)}")
        say("Columns    " + ", ".join(f"{role}@{x}" for role, x in s.layout.columns))
        say(f"Repeats    header on {s.layout.header_repeats + 1} page(s)")
        say(f"Wrapped    {s.layout.continuation_lines} narration line(s) joined")
        say("Row shapes")
        for shape, n in sorted(s.layout.shapes.items(), key=lambda kv: -kv[1])[:10]:
            say(f"  {n:5}  {shape}")
        _layout_lines(say, pages)
    return code


def _layout_lines(say: Callable[[str], None], pages: Pages) -> None:
    say("Line shapes (D date, A amount, N other number, T text)")
    for shape, n in shapes_of(pages.lines).most_common(12):
        say(f"  {n:5}  {shape}")
