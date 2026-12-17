"""Tax year 2024-25 (1 Apr 2024 – 31 Mar 2025; assessment year 2025-26).

Capital gains rules changed on 23 July 2024: a sale's own date picks its rates. The ₹1.25 lakh
exemption on long-term equity gains is for the whole year, across both halves.
"""

from __future__ import annotations

from datetime import date

from hisaab.tax.rules.base import (
    CG_BEFORE_23_JUL_2024,
    CG_FROM_23_JUL_2024,
    NEW_SURCHARGE,
    OLD_REGIME,
    Regime,
    Slab,
    TaxYearRules,
    advance_tax_dates,
)

NEW_SLABS = (
    Slab(300_000, 0),
    Slab(700_000, 500),
    Slab(1_000_000, 1000),
    Slab(1_200_000, 1500),
    Slab(1_500_000, 2000),
    Slab(None, 3000),
)

RULES = TaxYearRules(
    year="2024-25",
    version="2024-25.1",
    start=date(2024, 4, 1),
    end=date(2025, 3, 31),
    new=Regime(
        name="new",
        slabs={"below60": NEW_SLABS, "60to80": NEW_SLABS, "80plus": NEW_SLABS},
        std_deduction=75_000,
        rebate_limit=700_000,
        rebate_max=25_000,
        rebate_marginal_relief=True,
        deductions=False,
        surcharge=NEW_SURCHARGE,
    ),
    old=OLD_REGIME,
    cess_bp=400,
    cg_periods=(
        (date(2024, 7, 22), CG_BEFORE_23_JUL_2024),
        (date(2025, 3, 31), CG_FROM_23_JUL_2024),
    ),
    equity_lt_exemption=125_000,
    special_surcharge_cap_bp=1500,
    advance_tax=advance_tax_dates(2024),
    advance_tax_threshold=10_000,
    notes=(
        "Sales up to 22 July 2024 use the old rates (15% short term, 10% long term).",
        "Indexation on older non-equity long-term gains isn't applied.",
    ),
)
