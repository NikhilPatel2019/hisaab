"""Tax year 2025-26 (1 Apr 2025 – 31 Mar 2026; assessment year 2026-27). Budget 2025's slabs:
slab income up to ₹12 lakh is tax free in the new regime."""

from __future__ import annotations

from datetime import date

from hisaab.tax.rules.base import (
    CG_FROM_23_JUL_2024,
    NEW_SURCHARGE,
    OLD_REGIME,
    Regime,
    Slab,
    TaxYearRules,
    advance_tax_dates,
)

NEW_SLABS = (
    Slab(400_000, 0),
    Slab(800_000, 500),
    Slab(1_200_000, 1000),
    Slab(1_600_000, 1500),
    Slab(2_000_000, 2000),
    Slab(2_400_000, 2500),
    Slab(None, 3000),
)

NEW_REGIME = Regime(
    name="new",
    slabs={"below60": NEW_SLABS, "60to80": NEW_SLABS, "80plus": NEW_SLABS},
    std_deduction=75_000,
    rebate_limit=1_200_000,
    rebate_max=60_000,
    rebate_marginal_relief=True,
    deductions=False,
    surcharge=NEW_SURCHARGE,
)

RULES = TaxYearRules(
    year="2025-26",
    version="2025-26.1",
    start=date(2025, 4, 1),
    end=date(2026, 3, 31),
    new=NEW_REGIME,
    old=OLD_REGIME,
    cess_bp=400,
    cg_periods=((date(2026, 3, 31), CG_FROM_23_JUL_2024),),
    equity_lt_exemption=125_000,
    special_surcharge_cap_bp=1500,
    advance_tax=advance_tax_dates(2025),
    advance_tax_threshold=10_000,
    notes=("The section 87A rebate doesn't cover tax on special-rate capital gains.",),
)
