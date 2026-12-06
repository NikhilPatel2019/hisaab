"""Every statement format hisaab reads, and how one is picked for a document.

A format is one issuer's layout for one kind of statement. The Postbox already knows the kind
and usually the institution; the template whose header is found on the first pages wins, and
the generic reader takes whatever is left.
"""

from __future__ import annotations

from hisaab.docs.classify import detect_institution
from hisaab.statements.engine import Template, build, find_header
from hisaab.statements.formats import axis, generic, hdfc, icici, sbi
from hisaab.statements.model import Kind, Statement
from hisaab.statements.words import Pages, StatementError

TEMPLATES: tuple[Template, ...] = (
    *hdfc.TEMPLATES,
    *icici.TEMPLATES,
    *sbi.TEMPLATES,
    *axis.TEMPLATES,
)
BY_NAME = {t.name: t for t in TEMPLATES}
SEARCH_LINES = 400


def _has_header(t: Template, pages: Pages) -> bool:
    lines = pages.lines[:SEARCH_LINES]
    return any(find_header(lines, i, t.columns) is not None for i in range(len(lines)))


def choose(pages: Pages, kind: Kind, institution: str | None) -> Template:
    first_page = " ".join(line.text for line in pages.lines if line.page == 1)
    seen = detect_institution(None, first_page)
    for name in dict.fromkeys(n for n in (institution, seen) if n):
        for t in TEMPLATES:
            if t.kind == kind and t.institution == name and _has_header(t, pages):
                return t
    g = generic.template_for(pages.lines, kind, SEARCH_LINES)
    if g is None:
        raise StatementError("Couldn't find a transactions table in this statement.")
    return g


def read(pages: Pages, kind: Kind, institution: str | None) -> Statement:
    return build(choose(pages, kind, institution), pages)
