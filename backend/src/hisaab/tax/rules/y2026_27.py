"""Tax year 2026-27 (1 Apr 2026 – 31 Mar 2027), the first under the Income-tax Act, 2025.
Slabs and rates as 2025-26; share buybacks are taxed as capital gains from 1 Apr 2026."""

from __future__ import annotations

from datetime import date

from hisaab.tax.rules.base import CG_ACT_2025, OLD_REGIME, TaxYearRules, advance_tax_dates
from hisaab.tax.rules.y2025_26 import NEW_REGIME

RULES = TaxYearRules(
    year="2026-27",
    version="2026-27.1",
    start=date(2026, 4, 1),
    end=date(2027, 3, 31),
    new=NEW_REGIME,
    old=OLD_REGIME,
    cess_bp=400,
    cg_periods=((date(2027, 3, 31), CG_ACT_2025),),
    equity_lt_exemption=125_000,
    special_surcharge_cap_bp=1500,
    advance_tax=advance_tax_dates(2026),
    advance_tax_threshold=10_000,
    buyback_as_capital_gains=True,
    notes=(
        "Income-tax Act, 2025: s.196 (was 111A), s.198 (was 112A), s.197 (was 112).",
        "The section 87A rebate doesn't cover tax on special-rate capital gains.",
        "Share buybacks are capital gains on the sale value from 1 April 2026.",
    ),
)
