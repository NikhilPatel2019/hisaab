"""One rules file per tax year. A year with no file of its own uses the latest one, and says so."""

from __future__ import annotations

from datetime import date

from hisaab.tax.rules import y2024_25, y2025_26, y2026_27
from hisaab.tax.rules.base import TaxYearRules

YEARS: dict[str, TaxYearRules] = {
    r.year: r for r in (y2024_25.RULES, y2025_26.RULES, y2026_27.RULES)
}


def year_of(on: date) -> str:
    """The tax year a day falls in: 17 Dec 2026 → "2026-27"."""
    first = on.year if on.month >= 4 else on.year - 1
    return f"{first}-{(first + 1) % 100:02d}"


def bounds(year: str) -> tuple[date, date]:
    first = int(year[:4])
    return date(first, 4, 1), date(first + 1, 3, 31)


def known(year: str) -> bool:
    return year in YEARS


def for_year(year: str) -> TaxYearRules:
    """The rules for a tax year; an older year than we have uses the oldest file, a newer one
    the latest (callers say "rules for … assumed")."""
    if year in YEARS:
        return YEARS[year]
    keys = sorted(YEARS)
    return YEARS[keys[0]] if year < keys[0] else YEARS[keys[-1]]


def for_sale(on: date) -> TaxYearRules:
    return for_year(year_of(on))
