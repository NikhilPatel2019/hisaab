"""Words with their positions, grouped into lines.

Everything happens in memory. A locked file is unlocked into an in-memory copy (the same way the
Postbox shows one), never onto disk. Reading has limits per file (pages, words, seconds) so a
malformed PDF can't stall the nightly run.
"""

from __future__ import annotations

import io
import logging
import re
import time
from dataclasses import dataclass, field

from hisaab.docs.pdf import NotAPdf, decrypted_copy

logging.getLogger("pdfminer").setLevel(logging.ERROR)

MAX_PAGES = 60
MAX_WORDS = 200_000
MAX_SECONDS = 60.0
LINE_TOLERANCE = 3.0  # points: words whose tops differ by less are on the same line


class StatementError(Exception):
    """A statement that can't be read. Messages are fixed text: never names, numbers or amounts."""


class ScanError(StatementError):
    """Pages without a text layer: a scanned or photographed statement."""


@dataclass(frozen=True)
class Word:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float

    @property
    def center(self) -> float:
        return (self.x0 + self.x1) / 2


@dataclass
class Line:
    page: int  # 1-based
    top: float
    words: list[Word] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def x0(self) -> float:
        return self.words[0].x0 if self.words else 0.0


@dataclass
class Pages:
    count: int
    lines: list[Line]


# A date run into the next column's word ("02-11-2026UPI"), as some statements print it when
# the two columns almost touch.
_GLUED_DATE = re.compile(r"^(\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4})([A-Za-z].*)$")


def _unglue(w: Word) -> list[Word]:
    m = _GLUED_DATE.match(w.text)
    if not m:
        return [w]
    head, tail = m.groups()
    # Split the width in proportion to the characters; close enough to place each in its column.
    cut = w.x0 + (w.x1 - w.x0) * len(head) / len(w.text)
    return [
        Word(text=head, x0=w.x0, x1=cut, top=w.top, bottom=w.bottom),
        Word(text=tail, x0=cut, x1=w.x1, top=w.top, bottom=w.bottom),
    ]


def _group(words: list[Word], page: int) -> list[Line]:
    lines: list[Line] = []
    for w in sorted(words, key=lambda w: (round(w.top, 1), w.x0)):
        if lines and abs(lines[-1].top - w.top) <= LINE_TOLERANCE:
            lines[-1].words.append(w)
        else:
            lines.append(Line(page=page, top=w.top, words=[w]))
    for line in lines:
        line.words.sort(key=lambda w: w.x0)
    return lines


def read_pages(data: bytes, password: str = "", *, encrypted: bool = False) -> Pages:
    """Every line of every page, top to bottom. Raises StatementError / ScanError."""
    import pdfplumber
    from pdfminer.pdfparser import PDFSyntaxError

    if encrypted:
        try:
            data = decrypted_copy(data, password)
        except PermissionError as exc:
            raise StatementError("The saved password no longer opens this statement.") from exc
        except NotAPdf as exc:
            raise StatementError("This file isn't a PDF we can read.") from exc
    started = time.monotonic()
    lines: list[Line] = []
    total_words = 0
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            count = len(pdf.pages)
            if count == 0:
                raise StatementError("This PDF has no pages.")
            if count > MAX_PAGES:
                raise StatementError(f"This statement has more than {MAX_PAGES} pages.")
            for n, page in enumerate(pdf.pages, start=1):
                if time.monotonic() - started > MAX_SECONDS:
                    raise StatementError("Reading this statement took too long.")
                raw = page.extract_words(x_tolerance=1.5, y_tolerance=2, keep_blank_chars=False)
                total_words += len(raw)
                if total_words > MAX_WORDS:
                    raise StatementError("This statement has too much text to be one statement.")
                words = [
                    part
                    for w in raw
                    if str(w["text"]).strip()
                    for part in _unglue(
                        Word(
                            text=str(w["text"]),
                            x0=float(w["x0"]),
                            x1=float(w["x1"]),
                            top=float(w["top"]),
                            bottom=float(w["bottom"]),
                        )
                    )
                ]
                lines.extend(_group(words, n))
                page.flush_cache()
    except StatementError:
        raise
    except (PDFSyntaxError, ValueError, KeyError, TypeError) as exc:
        raise StatementError("This PDF couldn't be read.") from exc
    except Exception as exc:  # noqa: BLE001 - pdfminer raises many kinds; the message stays fixed
        raise StatementError(f"This PDF couldn't be read ({type(exc).__name__}).") from exc
    if total_words < 5:
        raise ScanError("This is a scan: download the e-statement from your bank instead.")
    return Pages(count=count, lines=lines)
