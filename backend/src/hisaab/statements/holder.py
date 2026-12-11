"""Whose statement is it? The name saved for statement passwords against the first page.

Only a verdict comes out of here: the name printed on a statement is never stored or logged.
"""

from __future__ import annotations

import re
from typing import Literal

Holder = Literal["yes", "maybe", "no"]

_TITLES = {"mr", "mrs", "ms", "miss", "dr", "shri", "smt", "kumari", "m/s"}


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z]+", text.lower()) if t not in _TITLES]


def holder_of(saved_name: str | None, header: str) -> Holder:
    """Is the saved name the one on this statement?

    'yes' when every part of it is there (all but the surname may be initials; spacing, case and
    titles don't matter), 'maybe' when only some of it is (a short form, a missing part), and 'no'
    when none of it is: then the statement is most likely someone else's.
    """
    parts = [p for p in _tokens(saved_name or "") if len(p) > 1]
    if not parts:
        return "maybe"
    seq = _tokens(header)
    if not seq:
        return "maybe"  # nothing readable to compare with
    words = set(seq)
    joined = "".join(parts)
    runs = {"".join(seq[i : i + n]) for n in (2, 3) for i in range(len(seq) - n + 1)}
    *given, surname = parts
    if surname in words and all(p in words or p[0] in words for p in given):
        return "yes"
    if joined in words or joined in runs:
        return "yes"
    if any(p in words for p in parts if len(p) >= 4):
        return "maybe"
    if any(joined[:k] in words for k in range(5, len(joined))):
        return "maybe"
    return "no"
