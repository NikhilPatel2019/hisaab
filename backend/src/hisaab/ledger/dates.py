"""Calendar arithmetic shared by balances, spending and recurring payments."""

from __future__ import annotations

import calendar
from datetime import date


def month_end(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def add_months(d: date, n: int) -> date:
    """The same day `n` months on, or the month's last day when it has fewer days."""
    m = d.month - 1 + n
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def on_day(year: int, month: int, day: int) -> date:
    """Day `day` of a month, or its last day when the month is shorter."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def month_key(d: date) -> str:
    return f"{d.year}-{d.month:02d}"


def months_between(start: date, end: date) -> list[str]:
    """'2026-01', '2026-02', … for every month from start's to end's, both included."""
    out = []
    cur = start.replace(day=1)
    while cur <= end:
        out.append(month_key(cur))
        cur = add_months(cur, 1)
    return out
