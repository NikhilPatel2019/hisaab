"""Reading a statement's table and header facts with a template.

A template names its columns by their header words, not by coordinates: the reader finds the
header row on each page and works out where each column starts from it, so small layout shifts
don't break anything. Lines without a date are the narration of the row above, as long as they
only have words in the text columns and sit right under it. Everything that isn't part of the
table is searched for header facts ("Opening Balance", "Total Amount Due", …).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from hisaab.docs.classify import find_masks, find_period
from hisaab.statements.identity import find_number, header_text
from hisaab.statements.model import (
    DATE_FORMATS,
    Kind,
    Layout,
    Row,
    Statement,
    amount_of,
    is_amount,
    marker_of,
    parse_date,
)
from hisaab.statements.words import Line, Pages, StatementError, Word

Role = Literal["date", "value_date", "desc", "ref", "debit", "credit", "amount", "balance", "skip"]
AMOUNT_ROLES = ("debit", "credit", "amount", "balance")
TEXT_ROLES = ("desc", "ref", "skip")
MAX_ROWS = 10_000
AMOUNT_WIDTH = 64.0  # points: about "12,34,56,789.00" in a statement's small type

# Every fact a template may look for. Card amounts are what you owe, as printed.
FACTS = (
    "opening",
    "closing",
    "previous_balance",
    "payments",
    "credits",
    "purchases",
    "cash_advances",
    "fees",
    "total_due",
    "minimum_due",
    "due_date",
    "credit_limit",
    "statement_date",
)
DATE_FACTS = ("due_date", "statement_date")


@dataclass(frozen=True)
class Col:
    role: Role
    names: tuple[str, ...]  # header phrases, lower case; any one of them marks the column
    optional: bool = False


@dataclass(frozen=True)
class Template:
    name: str
    version: int
    kind: Kind
    institution: str | None
    columns: tuple[Col, ...]
    facts: Mapping[str, tuple[str, ...]]
    date_formats: tuple[str, ...] = DATE_FORMATS
    # Rows that carry the opening balance instead of a transaction.
    opening_rows: tuple[str, ...] = ("opening balance", "balance b/f", "b/f", "brought forward")
    # Rows that carry the closing balance and end the table.
    closing_rows: tuple[str, ...] = ("closing balance",)
    # Words that end the table on a page (totals, summaries, footers).
    stop: tuple[str, ...] = ()
    # Lines to drop wherever they are: section headings, page numbers, notes.
    skip: tuple[str, ...] = ()
    # A single amount column without a Cr/Dr marker: is it money out (cards) or signed?
    plain_amount: Literal["debit", "credit", "signed"] = "signed"
    # Card: the total due is printed rounded to the rupee, while the rows are to the paisa.
    rounds_total: bool = False
    # Card statements print what you owe; "Cr" on a balance means the bank owes you.
    descending: bool = False
    # A row's narration starts on a line just above its date line (less than a line's height
    # above it), as in ICICI's net-banking download. That line belongs to the row below it.
    lead_line: bool = False
    # How close above its date line that narration line sits, as a share of a line's height.
    lead_gap: float = 0.75
    # Some statements draw the table's headings as pictures, so only one word of the header row
    # is text. A line that is just this word stands for the header, and the columns are where
    # the issuer always prints them: (role, x0, x1) in points.
    implied_by: str | None = None
    implied_columns: tuple[tuple[Role, float, float], ...] = ()
    # Pages that may carry the statement's period and account number: some issuers put a
    # relationship summary in front of the statement itself.
    header_pages: int = 1


_PAGE_NO = re.compile(r"\bpage\s*(?:no\.?\s*)?:?\s*\d+(?:\s*(?:of|/)\s*\d+)?\b")
COMMON_SKIP = (
    "computer generated",
    "computer-generated",
    "does not require signature",
    "contd",
    "continued",
    "carried forward",
    "c/f",
)


def norm(text: str) -> str:
    return " ".join(text.lower().replace(" ", " ").split())


def _token(w: str) -> str:
    return w.lower().strip(":").rstrip(".").strip()


def _find_phrase(words: Sequence[Word], phrase: str, used: set[int]) -> tuple[int, int] | None:
    """Index range of `phrase` (lower-case, space-separated) in `words`, avoiding used ones."""
    parts = phrase.split()
    n = len(parts)
    for i in range(len(words) - n + 1):
        if any(i + k in used for k in range(n)):
            continue
        if all(_token(words[i + k].text) == parts[k] for k in range(n)):
            return i, i + n
    return None


def _contains(text: str, phrases: Sequence[str]) -> bool:
    t = f" {norm(text)} "
    return any((f" {p} " in t) if " " not in p.strip() else (p in t) for p in phrases)


@dataclass
class Columns:
    spans: list[tuple[Role, float, float]]  # (role, x0, x1), sorted by x0
    words: list[str] = field(default_factory=list)  # the header words, for statement-check

    def boundary(self, i: int) -> float:
        """Where column i ends. Text is left-aligned under its header and runs right; amounts
        are right-aligned under theirs and may be wider than the header word."""
        _ra, ax0, ax1 = self.spans[i]
        rb, bx0, bx1 = self.spans[i + 1]
        if rb not in AMOUNT_ROLES:
            return bx0 - 2
        overhang = min(bx0, bx1 - AMOUNT_WIDTH)
        if self.spans[i][0] in AMOUNT_ROLES:
            return max((ax1 + bx0) / 2, overhang)
        return max(ax1 + 1, overhang)

    def role_of(self, w: Word) -> Role:
        c = w.center
        spans = self.spans
        for i in range(len(spans) - 1):
            if c < self.boundary(i):
                return spans[i][0]
        return spans[-1][0]

    def cells(self, line: Line) -> dict[Role, list[Word]]:
        out: dict[Role, list[Word]] = {}
        for w in line.words:
            out.setdefault(self.role_of(w), []).append(w)
        return out

    def has(self, role: Role) -> bool:
        return any(r == role for r, _, _ in self.spans)


def find_header(
    lines: Sequence[Line], i: int, columns: Sequence[Col]
) -> tuple[Columns, int] | None:
    """Columns if line i (alone, or with the line under it) is the table header.
    Returns the columns and how many lines the header takes."""
    line = lines[i]
    candidates: list[tuple[list[Word], int]] = [(line.words, 1)]
    if i + 1 < len(lines):
        nxt = lines[i + 1]
        if nxt.page == line.page and 0 < nxt.top - line.top <= 14:
            candidates.append((sorted(line.words + nxt.words, key=lambda w: w.x0), 2))
    for words, size in candidates:
        found = _match_columns(words, columns)
        if found is not None:
            return found, size
    return None


def header_at(t: Template, lines: Sequence[Line], i: int) -> tuple[Columns, int] | None:
    """The template's header row at line i: its printed headings, or the word that stands for
    them when the headings aren't text."""
    found = find_header(lines, i, t.columns)
    if found is not None or t.implied_by is None:
        return found
    if norm(lines[i].text) == t.implied_by:
        spans = sorted(t.implied_columns, key=lambda s: s[1])
        return Columns(spans=list(spans), words=[t.implied_by]), 1
    return None


_UNIT = re.compile(r"^\((?:dr|cr|rs|inr|₹|`)\.?\)$", re.IGNORECASE)


def _match_columns(words: Sequence[Word], columns: Sequence[Col]) -> Columns | None:
    used: set[int] = set()
    spans: list[tuple[Role, float, float]] = []
    header_words: list[str] = []
    # Longest phrases first, so "value date" isn't taken for "date".
    order = sorted(
        range(len(columns)), key=lambda k: -max(len(n.split()) for n in columns[k].names)
    )
    for k in order:
        col = columns[k]
        hit = None
        for name in sorted(col.names, key=lambda n: -len(n.split())):
            hit = _find_phrase(words, name, used)
            if hit:
                break
        if hit is None:
            if col.optional:
                continue
            return None
        a, b = hit
        # A unit or side after the name belongs to it: "Withdrawal (Dr.)", "Amount (Rs.)".
        while b < len(words) and b not in used and _UNIT.match(words[b].text):
            b += 1
        used.update(range(a, b))
        spans.append((col.role, words[a].x0, words[b - 1].x1))
        header_words.extend(_token(words[j].text) for j in range(a, b))
    spans.sort(key=lambda s: s[1])
    return Columns(spans=spans, words=header_words)


def _text(ws: Sequence[Word] | None) -> str:
    return " ".join(w.text for w in ws or ())


# A rupee sign some statements' fonts draw as a letter ("C1,234.00") or print as its own word.
_RUPEE_PREFIX = re.compile(r"^(?:₹|`|C)(?=[\d,]*\d)")
_MARKERS = {"cr", "dr", "c", "d"}


def _amount_text(ws: Sequence[Word] | None) -> str:
    """An amount cell's text without what isn't the amount: a rupee sign in front (on its own or
    stuck to the number), another figure that strayed into the column, and icons after it.
    A sign in front and a Cr/Dr marker after stay."""
    tokens = [w.text for w in ws or ()]
    numbers = [i for i, t in enumerate(tokens) if any(ch.isdigit() for ch in t)]
    if not numbers:
        return " ".join(tokens)
    # The money, not a reward-points figure printed just before it: the last one with paise
    # or commas, else the first number there is.
    money = [i for i in numbers if is_amount(_RUPEE_PREFIX.sub("", tokens[i]))]
    paise = [i for i in money if re.search(r"\.\d{2}$", tokens[i])]
    first = (paise or money or numbers)[-1 if (paise or money) else 0]
    sign = "".join(t for t in tokens[:first] if t in ("+", "-"))
    number = _RUPEE_PREFIX.sub("", tokens[first])
    after = [t for t in tokens[first + 1 :] if _token(t) in _MARKERS]
    return " ".join(filter(None, (sign + number, *after[:1])))


def _height(line: Line) -> float:
    return max((w.bottom - w.top for w in line.words), default=8.0)


@dataclass
class _Table:
    rows: list[Row] = field(default_factory=list)
    used: set[int] = field(default_factory=set)  # line indexes the table consumed
    opening: int | None = None
    closing: int | None = None
    columns: Columns | None = None
    layout: Layout = field(default_factory=Layout)


def _shape(cells: Mapping[Role, list[Word]], columns: Columns) -> str:
    return "+".join(r for r, _, _ in columns.spans if cells.get(r))


def _amount(t: Template, cells: Mapping[Role, list[Word]]) -> int | None:
    if "debit" in cells or "credit" in cells:
        d = amount_of(_amount_text(cells.get("debit")))
        c = amount_of(_amount_text(cells.get("credit")))
        if d is None and c is None:
            return None
        return abs(c or 0) - abs(d or 0)
    raw = _amount_text(cells.get("amount"))
    value = amount_of(raw)
    if value is None:
        return None
    marker = marker_of(raw)
    if raw.startswith("+"):
        return abs(value)  # "+ ₹1,000.00": money back onto the card or into the account
    if marker == "cr":
        return abs(value)
    if marker == "dr":
        return -abs(value)
    if t.plain_amount == "debit":
        return -abs(value)
    if t.plain_amount == "credit":
        return abs(value)
    return value


def _date_among(
    words: Sequence[Word], formats: tuple[str, ...], start: float
) -> tuple[date | None, str]:
    """The date among words that strayed into its column. Before it: text from a side panel at
    the same height, left of the column's header, dropped. After it: a mode like "UPI", kept for
    the description, or a time."""
    for k in range(len(words)):
        if k and words[k - 1].x1 > start + 2:
            break  # not a side panel: this cell doesn't start with a date
        for n in (3, 2, 1):
            if k + n > len(words):
                continue
            when = parse_date(" ".join(w.text for w in words[k : k + n]), formats)
            if when is not None:
                rest = (w.text for w in words[k + n :])
                return when, " ".join(
                    w for w in rest if not re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", w)
                )
    return None, ""


def _leads_row(t: Template, lines: Sequence[Line], i: int, cols: Columns) -> bool:
    """Line i is the first line of the next row's narration, printed just above its date."""
    if not t.lead_line or i + 1 >= len(lines):
        return False
    line, nxt = lines[i], lines[i + 1]
    if nxt.page != line.page or not 0 < nxt.top - line.top < t.lead_gap * _height(line):
        return False
    day_words = cols.cells(nxt).get("date") or []
    if parse_date(_text(day_words), t.date_formats) is not None:
        return True
    start = next((x0 for role, x0, _x1 in cols.spans if role == "date"), 0.0)
    return _date_among(day_words, t.date_formats, start)[0] is not None


def read_table(t: Template, lines: Sequence[Line]) -> _Table:
    out = _Table()
    in_table = False
    prev_line: Line | None = None
    lead = ""  # narration printed above the next row's date line (lead_line templates)
    i = 0
    while i < len(lines):
        line = lines[i]
        header = header_at(t, lines, i)
        if header is not None:
            found, size = header
            if out.columns is None:
                out.layout.header_words = found.words
                out.layout.columns = [(r, round(x0)) for r, x0, _ in found.spans]
            else:
                out.layout.header_repeats += 1
            out.columns = found
            in_table = True
            prev_line = None
            out.used.update(range(i, i + size))
            i += size
            continue
        if prev_line is not None and prev_line.page != line.page:
            prev_line = None
        cols = out.columns
        if not in_table or cols is None:
            i += 1
            continue
        cells = cols.cells(line)
        when = parse_date(_text(cells.get("date")), t.date_formats)
        spill = ""
        day_words = cells.get("date") or []
        if when is None and len(day_words) > 1:
            start = next((x0 for role, x0, _x1 in cols.spans if role == "date"), 0.0)
            when, spill = _date_among(day_words, t.date_formats, start)
        amount = _amount(t, cells) if when else None
        balance = amount_of(_amount_text(cells.get("balance")))
        lowered = norm(line.text)
        if when is not None and amount is not None and not _contains(lowered, t.opening_rows):
            if len(out.rows) >= MAX_ROWS:
                raise StatementError(f"This statement has more than {MAX_ROWS} rows.")
            ref = _text(cells.get("ref")).strip() or None
            out.rows.append(
                Row(
                    n=len(out.rows) + 1,
                    posted_on=when,
                    amount_paise=amount,
                    description=" ".join(
                        filter(None, (lead, spill, _text(cells.get("desc")).strip()))
                    ),
                    reference=ref[:100] if ref else None,
                    balance_paise=balance,
                )
            )
            lead = ""
            out.used.add(i)
            shape = _shape(cells, cols)
            out.layout.shapes[shape] = out.layout.shapes.get(shape, 0) + 1
            prev_line = line
            i += 1
            continue
        if _contains(lowered, t.closing_rows):
            if balance is not None:
                out.closing = balance
                out.used.add(i)
            in_table = False
            i += 1
            continue
        if _contains(lowered, t.opening_rows) and balance is not None:
            if out.opening is None and not out.rows:
                out.opening = balance
            out.used.add(i)
            i += 1
            continue
        if t.stop and _contains(lowered, t.stop):
            in_table = False
            i += 1
            continue
        if _PAGE_NO.search(lowered) or _contains(lowered, t.skip + COMMON_SKIP):
            out.used.add(i)
            i += 1
            continue
        # A wrapped narration: only text columns, right under the row it belongs to.
        only_text = all(r in TEXT_ROLES for r in cells)
        if only_text and cells.get("desc") and _leads_row(t, lines, i, cols):
            lead = _text(cells.get("desc")).strip()
            out.used.add(i)
            out.layout.continuation_lines += 1
            i += 1
            continue
        near = prev_line is not None and line.top - prev_line.top <= 3 * _height(prev_line) + 2
        if out.rows and only_text and near and cells.get("desc"):
            row = out.rows[-1]
            row.description = f"{row.description} {_text(cells.get('desc'))}".strip()
            extra_ref = _text(cells.get("ref")).strip()
            if extra_ref:
                row.reference = f"{row.reference or ''}{extra_ref}"[:100]
            out.used.add(i)
            out.layout.continuation_lines += 1
            prev_line = line
        i += 1
    if t.descending:
        out.rows.reverse()
    for row in out.rows:
        row.description = row.description[:500] or "(no description)"
    return out


# --- header facts -------------------------------------------------------------------------------

_FILLERS = {":", "-", "=", "+", "rs", "rs.", "inr", "₹", "(rs.)", "(₹)", "(inr)", "`"}


def _value_right(line: Line, end: int, want_date: bool) -> str | None:
    rest = [w.text for w in line.words[end:] if _token(w.text) not in _FILLERS]
    if not rest:
        return None
    if want_date:
        for n in (3, 1, 2):
            cand = " ".join(rest[:n])
            if parse_date(cand):
                return cand
        return None
    first = _RUPEE_PREFIX.sub("", rest[0])
    if not is_amount(first):
        return None
    if len(rest) > 1 and _token(rest[1]) in ("cr", "dr", "c", "d"):
        return f"{first} {rest[1]}"
    return first


def _value_below(
    lines: Sequence[Line], i: int, x0: float, x1: float, skip: set[int], want_date: bool
) -> str | None:
    line = lines[i]
    for j in range(i + 1, min(i + 7, len(lines))):
        below = lines[j]
        if below.page != line.page or below.top - line.top > 36:
            break
        if j in skip:
            continue
        ws = [w for w in below.words if x0 - 18 <= w.center <= x1 + 18]
        if not any(ch.isdigit() for w in ws for ch in w.text):
            continue  # nothing here, or the label carrying on: "(Current Billing Cycle)"
        text = " ".join(_RUPEE_PREFIX.sub("", w.text) for w in ws if _token(w.text) not in _FILLERS)
        if want_date:
            return text if parse_date(text) else None
        return text if amount_of(text) is not None else None
    return None


def read_facts(
    labels: Mapping[str, tuple[str, ...]], lines: Sequence[Line], skip: set[int]
) -> dict[str, str]:
    """The text printed for each fact's label: to its right on the same line, or under it."""
    found: dict[str, str] = {}
    for fact, phrases in labels.items():
        want_date = fact in DATE_FACTS
        for i, line in enumerate(lines):
            if i in skip or fact in found:
                continue
            for phrase in phrases:
                hit = _find_phrase(line.words, phrase, set())
                if hit is None:
                    continue
                a, b = hit
                value = _value_right(line, b, want_date)
                if value is None:
                    value = _value_below(
                        lines, i, line.words[a].x0, line.words[b - 1].x1, skip, want_date
                    )
                if value is not None:
                    found[fact] = value
                    break
            if fact not in found:
                value = _stacked_value(lines, i, phrases, skip, want_date)
                if value is not None:
                    found[fact] = value
    return found


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text.lower())


def _stacked_value(
    lines: Sequence[Line], i: int, phrases: tuple[str, ...], skip: set[int], want_date: bool
) -> str | None:
    """A label set over two or three short lines in a narrow column ('Opening' over 'Balance'),
    with its figure under the last of them."""
    line = lines[i]
    wanted = [_squash(p) for p in phrases]
    for w in line.words:
        start = _squash(w.text)
        if not any(p.startswith(start) and p != start for p in wanted):
            continue
        text, x0, x1 = start, w.x0, w.x1
        for j in range(i + 1, min(i + 4, len(lines))):
            below = lines[j]
            if below.page != line.page or below.top - line.top > 16:
                break
            under = [u for u in below.words if w.x0 - 12 <= u.center <= w.x1 + 12]
            if not under:
                continue
            text += "".join(_squash(u.text) for u in under)
            x0, x1 = min(x0, under[0].x0), max(x1, under[-1].x1)
            if text in wanted:
                return _value_below(lines, j, x0, x1, skip, want_date)
            if not any(p.startswith(text) for p in wanted):
                break
    return None


def _card_amount(text: str | None) -> int | None:
    """A card summary figure: what you owe is positive; 'Cr' means the bank owes you."""
    if text is None:
        return None
    value = amount_of(text)
    if value is None:
        return None
    return -abs(value) if marker_of(text) == "cr" else abs(value)


def build(t: Template, pages: Pages) -> Statement:
    table = read_table(t, pages.lines)
    if table.columns is None:
        raise StatementError("Couldn't find the transactions table.")
    facts = read_facts(t.facts, pages.lines, table.used)
    first_page = " ".join(line.text for line in pages.lines if line.page <= t.header_pages)
    number = find_number(pages.lines, table.used, t.kind, t.header_pages)
    masks = [number[-4:]] if number else find_masks(first_page)
    start, end = find_period(first_page)
    s = Statement(
        kind=t.kind,
        format=t.name,
        version=t.version,
        pages=pages.count,
        rows=table.rows,
        mask=masks[0] if masks else None,
        period_start=start,
        period_end=end,
        layout=table.layout,
        number=number,
        header=header_text(pages.lines, table.used, t.header_pages),
    )
    if t.kind == "bank":
        s.opening_paise = amount_of(facts["opening"]) if "opening" in facts else table.opening
        s.closing_paise = amount_of(facts["closing"]) if "closing" in facts else table.closing
    else:
        s.previous_balance_paise = _card_amount(facts.get("previous_balance"))
        s.credits_paise = _sum(facts, ("payments", "credits"))
        s.debits_paise = _sum(facts, ("purchases", "cash_advances"))
        s.fees_paise = _abs(amount_of(facts["fees"])) if "fees" in facts else None
        s.total_due_paise = _card_amount(facts.get("total_due"))
        if t.rounds_total:
            s.total_due_paise = _unrounded(s)
        s.minimum_due_paise = (
            _abs(amount_of(facts["minimum_due"])) if "minimum_due" in facts else None
        )
        s.credit_limit_paise = (
            _abs(amount_of(facts["credit_limit"])) if "credit_limit" in facts else None
        )
        s.due_date = parse_date(facts["due_date"]) if "due_date" in facts else None
        statement_date = parse_date(facts["statement_date"]) if "statement_date" in facts else None
        if s.period_end is None and statement_date is not None:
            s.period_end = statement_date
    if s.period_start is None:
        s.period_start = s.first_date
    if s.period_end is None:
        s.period_end = s.last_date
    return s


def _unrounded(s: Statement) -> int | None:
    """What the summary box works out to, to the paisa, when the total printed is that rounded."""
    total, prev = s.total_due_paise, s.previous_balance_paise
    if total is None or prev is None or s.credits_paise is None or s.debits_paise is None:
        return total
    exact = prev - s.credits_paise + s.debits_paise + (s.fees_paise or 0)
    if total % 100 == 0 and abs(exact - total) < 100 and (exact + 50) // 100 * 100 == total:
        return exact
    return total


def _sum(facts: Mapping[str, str], names: tuple[str, ...]) -> int | None:
    values = [amount_of(facts[n]) for n in names if n in facts]
    known = [abs(v) for v in values if v is not None]
    return sum(known) if known else None


def _abs(v: int | None) -> int | None:
    return None if v is None else abs(v)


def shapes_of(lines: Sequence[Line]) -> Counter[str]:
    """Line shapes for statement-check: D(ate) A(mount) N(umber) T(ext), never the words."""
    out: Counter[str] = Counter()
    for line in lines:
        tokens: list[str] = []
        for w in line.words:
            t = w.text
            if parse_date(t):
                k = "D"
            elif is_amount(t):
                k = "A"
            elif re.fullmatch(r"[\d/.-]+", t):
                k = "N"
            else:
                k = "T"
            if not tokens or tokens[-1] != k:
                tokens.append(k)
        out[" ".join(tokens)] += 1
    return out
