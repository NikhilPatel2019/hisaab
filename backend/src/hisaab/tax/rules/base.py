"""The shape of one tax year's rules. Amounts are in whole rupees here (as the Act writes
them) and rates in basis points (2000 = 20%), so nothing is a float."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

AGE_BANDS = ("below60", "60to80", "80plus")
REGIMES = ("new", "old")
# How an instrument's gains are taxed. See tax/classes.py for how one is picked.
TAX_CLASSES = (
    "equity",  # listed shares and equity ETFs, STT paid
    "equity_fund",  # equity-oriented mutual funds
    "debt_fund",  # specified mutual funds (more than 65% debt), bought from 1 Apr 2023
    "listed_other",  # gold ETFs, listed bonds and other listed non-equity
    "unlisted_other",  # gold and international funds of funds, other funds, unlisted
)


@dataclass(frozen=True)
class Slab:
    upto: int | None  # rupees; None for "and above"
    rate_bp: int


@dataclass(frozen=True)
class Regime:
    name: str  # new | old
    # One slab table per age band (the new regime has the same one for all).
    slabs: dict[str, tuple[Slab, ...]]
    std_deduction: int  # on salary
    rebate_limit: int  # section 87A: income up to this…
    rebate_max: int  # …gets up to this much tax back
    rebate_marginal_relief: bool
    deductions: bool  # chapter VI-A (80C, 80D, …) allowed
    surcharge: tuple[tuple[int, int], ...]  # (income above, rate_bp), ascending

    def basic_exemption(self, age_band: str) -> int:
        first = self.slabs.get(age_band, self.slabs["below60"])[0]
        return first.upto or 0


@dataclass(frozen=True)
class CgRule:
    """How one tax class's gains are taxed for a sale on a given date."""

    months: int | None  # held more than this many months → long term; None: always short
    st_rate_bp: int | None  # None: added to income, taxed at slab rates
    lt_rate_bp: int | None
    st_section: str = "slab"
    lt_section: str = ""
    lt_exempt: bool = False  # the yearly ₹1.25 lakh exemption applies (equity, s.112A)


@dataclass(frozen=True)
class CgRules:
    version: str
    by_class: dict[str, CgRule]


@dataclass(frozen=True)
class TaxYearRules:
    year: str  # "2026-27"
    version: str
    start: date
    end: date
    new: Regime
    old: Regime
    cess_bp: int
    # (sales up to and including this date, rules); the last entry covers the rest of the year.
    cg_periods: tuple[tuple[date, CgRules], ...]
    equity_lt_exemption: int
    special_surcharge_cap_bp: int  # surcharge on special-rate gains is capped at 15%
    advance_tax: tuple[tuple[date, int], ...]  # (due date, cumulative % in bp)
    advance_tax_threshold: int
    # Section 87A rebate never covers tax on special-rate gains (as amended from 2025-26).
    rebate_excludes_special: bool = True
    # Share buybacks taxed as capital gains on the sale value, not as dividend.
    buyback_as_capital_gains: bool = False
    notes: tuple[str, ...] = field(default_factory=tuple)

    def regime(self, name: str) -> Regime:
        return self.new if name == "new" else self.old

    def cg_for(self, sale: date) -> CgRules:
        for until, rules in self.cg_periods:
            if sale <= until:
                return rules
        return self.cg_periods[-1][1]


# Shared pieces, reused by the year files.

OLD_SLABS = {
    "below60": (Slab(250_000, 0), Slab(500_000, 500), Slab(1_000_000, 2000), Slab(None, 3000)),
    "60to80": (Slab(300_000, 0), Slab(500_000, 500), Slab(1_000_000, 2000), Slab(None, 3000)),
    "80plus": (Slab(500_000, 0), Slab(1_000_000, 2000), Slab(None, 3000)),
}
OLD_SURCHARGE = ((5_000_000, 1000), (10_000_000, 1500), (20_000_000, 2500), (50_000_000, 3700))
NEW_SURCHARGE = ((5_000_000, 1000), (10_000_000, 1500), (20_000_000, 2500))

OLD_REGIME = Regime(
    name="old",
    slabs=OLD_SLABS,
    std_deduction=50_000,
    rebate_limit=500_000,
    rebate_max=12_500,
    rebate_marginal_relief=False,
    deductions=True,
    surcharge=OLD_SURCHARGE,
)

# From 23 July 2024 (Finance (No. 2) Act, 2024).
CG_FROM_23_JUL_2024 = CgRules(
    version="cg-2024-07-23",
    by_class={
        "equity": CgRule(12, 2000, 1250, "111A", "112A", lt_exempt=True),
        "equity_fund": CgRule(12, 2000, 1250, "111A", "112A", lt_exempt=True),
        "debt_fund": CgRule(None, None, None, "50AA"),
        "listed_other": CgRule(12, None, 1250, "slab", "112"),
        "unlisted_other": CgRule(24, None, 1250, "slab", "112"),
    },
)
# Sales up to 22 July 2024. Indexation, which non-equity long-term gains could use then, isn't
# applied: the 20% shown is the rate before indexation.
CG_BEFORE_23_JUL_2024 = CgRules(
    version="cg-2018",
    by_class={
        "equity": CgRule(12, 1500, 1000, "111A", "112A", lt_exempt=True),
        "equity_fund": CgRule(12, 1500, 1000, "111A", "112A", lt_exempt=True),
        "debt_fund": CgRule(None, None, None, "50AA"),
        "listed_other": CgRule(12, None, 2000, "slab", "112"),
        "unlisted_other": CgRule(36, None, 2000, "slab", "112"),
    },
)
# The same rules under the Income-tax Act, 2025, with its section numbers.
CG_ACT_2025 = CgRules(
    version="cg-act-2025",
    by_class={
        "equity": CgRule(12, 2000, 1250, "196", "198", lt_exempt=True),
        "equity_fund": CgRule(12, 2000, 1250, "196", "198", lt_exempt=True),
        "debt_fund": CgRule(None, None, None, "slab"),
        "listed_other": CgRule(12, None, 1250, "slab", "197"),
        "unlisted_other": CgRule(24, None, 1250, "slab", "197"),
    },
)


def advance_tax_dates(first_year: int) -> tuple[tuple[date, int], ...]:
    return (
        (date(first_year, 6, 15), 1500),
        (date(first_year, 9, 15), 4500),
        (date(first_year, 12, 15), 7500),
        (date(first_year + 1, 3, 15), 10000),
    )
