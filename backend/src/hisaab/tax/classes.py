"""Which tax class an instrument's gains fall in, worked out from what we know about it.

You can always set it yourself (a hybrid fund, say), and then it's never changed for you.
"""

from __future__ import annotations

import re
from datetime import date

from hisaab.models import Instrument

LABELS = {
    "equity": "Listed shares and equity ETFs",
    "equity_fund": "Equity mutual fund",
    "debt_fund": "Debt fund (bought from April 2023)",
    "listed_other": "Gold ETF or other listed",
    "unlisted_other": "Fund of funds or other",
}

# Debt funds bought before this day keep the old treatment: long term after 24 months.
DEBT_FUND_CUTOFF = date(2023, 4, 1)

_FOF = re.compile(r"\b(FOF|FUND OF FUNDS?|OVERSEAS|INTERNATIONAL|GLOBAL|US EQUITY|NASDAQ)\b")
_ETF = re.compile(r"\b(ETF|BEES|EXCHANGE TRADED)\b")
_EQUITY_HYBRID = re.compile(r"\b(ARBITRAGE|EQUITY SAVINGS|AGGRESSIVE HYBRID|BALANCED ADVANTAGE)\b")


def auto_class(inst: Instrument) -> str:
    name = (inst.name or "").upper()
    if inst.kind in ("equity", "bond"):
        if inst.kind == "bond" or inst.asset_class == "debt":
            # A debt ETF is a specified mutual fund: slab rate like any debt fund.
            return "debt_fund" if _ETF.search(name) else "listed_other"
        if inst.asset_class == "gold":
            return "listed_other"
        return "equity"
    if inst.kind == "mf":
        if _FOF.search(name):
            return "unlisted_other"
        if inst.asset_class == "equity":
            return "equity_fund"
        if inst.asset_class == "debt":
            return "debt_fund"
        if inst.asset_class == "gold":
            return "listed_other" if _ETF.search(name) else "unlisted_other"
        if inst.asset_class == "hybrid":
            return "equity_fund" if _EQUITY_HYBRID.search(name) else "unlisted_other"
    return "unlisted_other"


def class_of(inst: Instrument) -> str:
    return inst.tax_class or auto_class(inst)


def class_for_lot(tax_class: str, buy_date: date | None) -> str:
    """A debt fund bought before 1 April 2023 is taxed like other funds (24 months)."""
    if tax_class == "debt_fund" and buy_date is not None and buy_date < DEBT_FUND_CUTOFF:
        return "unlisted_other"
    return tax_class


def refresh(instruments: list[Instrument]) -> int:
    """Fill in tax classes worked out automatically. Ones you set are left alone."""
    n = 0
    for inst in instruments:
        if inst.tax_class_source == "you":
            continue
        want = auto_class(inst)
        if inst.tax_class != want:
            inst.tax_class, inst.tax_class_source = want, "auto"
            n += 1
    return n
