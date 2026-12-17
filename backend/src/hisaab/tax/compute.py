"""The year's tax, worked out from income and capital gains. Pure arithmetic: no database.

The order follows the Act: set off this year's losses (short-term losses against any gain,
long-term losses only against long-term gains), then losses carried forward, then the yearly
exemption on long-term equity gains. Slab income is taxed at slab rates, special-rate gains at
their own rates after any unused basic exemption (residents). Then the section 87A rebate (never
on special-rate gains), surcharge, 4% cess, rounded to ₹10.

Amounts are paise throughout.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date

from hisaab.tax.rules.base import Regime, TaxYearRules

R = 100  # paise per rupee


@dataclass
class Bucket:
    """Gains taxed the same way: short or long term, at one rate (None: slab rate)."""

    term: str
    section: str
    rate_bp: int | None
    exempt: bool = False  # the yearly long-term equity exemption applies
    amount: int = 0

    @property
    def label(self) -> str:
        term = "Short-term" if self.term == "short" else "Long-term"
        if self.rate_bp is None:
            return f"{term} gains at slab rates"
        return f"{term} gains at {self.rate_bp / 100:g}% (s.{self.section})"

    def priority(self) -> tuple[int, int]:
        # Losses go where they save most: not where the exemption would cover it anyway, then
        # highest rate first (slab treated as the top slab).
        return (0 if self.exempt else 1, self.rate_bp if self.rate_bp is not None else 3000)


@dataclass
class SaleGain:
    sell_date: date
    term: str
    tax_class: str
    gain_paise: int


@dataclass
class Gains:
    buckets: list[Bucket]
    st_loss: int = 0  # this year's, positive
    lt_loss: int = 0


def bucketise(rules: TaxYearRules, sales: Iterable[SaleGain]) -> Gains:
    found: dict[tuple[str, str, int | None, bool], Bucket] = {}
    out = Gains([])
    for s in sales:
        rule = rules.cg_for(s.sell_date).by_class[s.tax_class]
        if s.gain_paise < 0:
            if s.term == "short":
                out.st_loss -= s.gain_paise
            else:
                out.lt_loss -= s.gain_paise
            continue
        if s.term == "short":
            k = ("short", rule.st_section, rule.st_rate_bp, False)
        else:
            k = ("long", rule.lt_section, rule.lt_rate_bp, rule.lt_exempt)
        b = found.setdefault(k, Bucket(*k))
        b.amount += s.gain_paise
    out.buckets = sorted(found.values(), key=lambda b: (b.term, -b.priority()[1]))
    return out


@dataclass
class SetOff:
    buckets: list[Bucket]
    lines: list[tuple[str, int]] = field(default_factory=list)
    carry_st: int = 0  # losses left to carry forward
    carry_lt: int = 0
    exemption_used: int = 0
    exemption_left: int = 0


def _absorb(loss: int, targets: list[Bucket]) -> int:
    for b in sorted(targets, key=lambda b: b.priority(), reverse=True):
        if loss <= 0:
            break
        take = min(loss, b.amount)
        b.amount -= take
        loss -= take
    return loss


def set_off(rules: TaxYearRules, g: Gains, cf_st: int = 0, cf_lt: int = 0) -> SetOff:
    bs = [Bucket(b.term, b.section, b.rate_bp, b.exempt, b.amount) for b in g.buckets]
    out = SetOff(bs)
    shorts = [b for b in bs if b.term == "short"]
    longs = [b for b in bs if b.term == "long"]
    # This year's losses first.
    lt_left = _absorb(g.lt_loss, longs)
    st_left = _absorb(_absorb(g.st_loss, shorts), longs)
    if g.st_loss:
        out.lines.append(("Short-term losses this year", -(g.st_loss - st_left)))
    if g.lt_loss:
        out.lines.append(("Long-term losses this year", -(g.lt_loss - lt_left)))
    # Then losses carried forward from earlier years.
    cf_st_left = _absorb(_absorb(cf_st, shorts), longs)
    cf_lt_left = _absorb(cf_lt, longs)
    if cf_st or cf_lt:
        out.lines.append(("Losses brought forward", -((cf_st - cf_st_left) + (cf_lt - cf_lt_left))))
    out.carry_st, out.carry_lt = st_left + cf_st_left, lt_left + cf_lt_left
    # The yearly exemption on long-term equity gains.
    room = rules.equity_lt_exemption * R
    for b in sorted((b for b in longs if b.exempt), key=lambda b: -(b.rate_bp or 0)):
        take = min(room, b.amount)
        b.amount -= take
        room -= take
        out.exemption_used += take
    out.exemption_left = room
    if out.exemption_used:
        out.lines.append(("Exempt long-term equity gains", -out.exemption_used))
    return out


@dataclass
class Income:
    salary_gross: int = 0
    interest: int = 0
    dividends: int = 0
    other: int = 0
    deduction_80c: int = 0
    deduction_80d: int = 0
    deduction_other: int = 0


@dataclass
class RegimeResult:
    regime: str
    gross_income: int  # slab income plus gains, before deductions
    deductions: int
    taxable_income: int
    slab_income: int
    special_income: int
    slab_tax: int
    special_tax: int
    rebate: int
    surcharge: int
    cess: int
    total: int
    lines: list[tuple[str, int]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def slab_tax(slabs: Iterable[object], income: int) -> int:
    tax, lower = 0, 0
    for s in slabs:
        upto = getattr(s, "upto", None)
        rate = getattr(s, "rate_bp", 0)
        top = income if upto is None else min(income, upto * R)
        if top > lower:
            tax += (top - lower) * rate // 10000
        if upto is None or income <= upto * R:
            break
        lower = upto * R
    return tax


def _round10(paise: int) -> int:
    """Nearest ten rupees (s.288B), in paise."""
    rupees = (paise + 50) // 100
    return ((rupees + 5) // 10) * 10 * R


def _surcharge_rate(regime: Regime, income: int) -> int:
    rate = 0
    for above, bp in regime.surcharge:
        if income > above * R:
            rate = bp
    return rate


def compute(
    rules: TaxYearRules,
    regime_name: str,
    income: Income,
    gains: SetOff,
    *,
    age_band: str = "below60",
    resident: bool = True,
) -> RegimeResult:
    regime = rules.regime(regime_name)
    lines: list[tuple[str, int]] = []
    notes: list[str] = []
    slab_gains = sum(b.amount for b in gains.buckets if b.rate_bp is None)
    special = [b for b in gains.buckets if b.rate_bp is not None and b.amount > 0]
    special_income = sum(b.amount for b in special)

    std = min(regime.std_deduction * R, income.salary_gross) if income.salary_gross else 0
    salary = income.salary_gross - std
    if income.salary_gross:
        lines.append(("Salary (gross)", income.salary_gross))
        lines.append(("Standard deduction", -std))
    if income.interest:
        lines.append(("Interest", income.interest))
    if income.dividends:
        lines.append(("Dividends", income.dividends))
    if income.other:
        lines.append(("Other income", income.other))
    if slab_gains:
        lines.append(("Capital gains at slab rates", slab_gains))
    gross_slab = salary + income.interest + income.dividends + income.other + slab_gains

    deductions = 0
    if regime.deductions:
        c80 = min(income.deduction_80c, 150_000 * R)
        d80 = min(income.deduction_80d, 100_000 * R)
        # Savings interest: up to ₹10,000 (80TTA), or ₹50,000 of any interest for seniors (80TTB).
        tt = min(income.interest, (50_000 if age_band != "below60" else 10_000) * R)
        deductions = c80 + d80 + tt + income.deduction_other
        for label, v in (
            ("80C", c80),
            ("80D", d80),
            ("80TTA/80TTB (interest)", tt),
            ("Other deductions", income.deduction_other),
        ):
            if v:
                lines.append((f"Deduction {label}", -v))
        if income.deduction_80c > c80:
            notes.append("80C is capped at ₹1.5 lakh.")
        if tt and age_band == "below60":
            notes.append("80TTA counts only savings-account interest; all interest was assumed.")
    elif income.deduction_80c or income.deduction_80d or income.deduction_other:
        notes.append("The new regime allows no 80C or 80D deductions; they count in the old one.")
    slab_income = max(0, gross_slab - deductions)

    # A resident whose slab income is below the basic exemption uses the rest against
    # special-rate gains first (highest rate first).
    special_taxable = {id(b): b.amount for b in special}
    if resident:
        room = max(0, regime.basic_exemption(age_band) * R - slab_income)
        if room and special:
            used = 0
            for b in sorted(special, key=lambda b: -(b.rate_bp or 0)):
                take = min(room, special_taxable[id(b)])
                special_taxable[id(b)] -= take
                room -= take
                used += take
            if used:
                lines.append(("Unused basic exemption against gains", -used))

    s_tax = slab_tax(regime.slabs.get(age_band, regime.slabs["below60"]), slab_income)
    sp_tax = 0
    for b in special:
        t = special_taxable[id(b)] * (b.rate_bp or 0) // 10000
        sp_tax += t
        lines.append((b.label, b.amount))

    # Section 87A. Eligibility is judged on slab income; the rebate never covers special-rate
    # tax. Over the limit, marginal relief keeps slab tax to what the income is above it.
    rebate = 0
    limit = regime.rebate_limit * R
    if resident and slab_income <= limit:
        rebate = min(s_tax, regime.rebate_max * R)
        if not rules.rebate_excludes_special:
            rebate = min(s_tax + sp_tax, regime.rebate_max * R)
    elif resident and regime.rebate_marginal_relief and s_tax > slab_income - limit:
        rebate = s_tax - (slab_income - limit)
    if rebate:
        lines.append(
            ("Rebate (section 87A)" if slab_income <= limit else "Marginal relief", -rebate)
        )
    if special and slab_income <= limit and resident:
        notes.append(
            "The 87A rebate doesn't cover tax on special-rate gains; some tribunals have "
            "allowed it for earlier years."
        )

    total_income = slab_income + special_income
    sc_rate = _surcharge_rate(regime, total_income)
    after_rebate_slab = max(0, s_tax - rebate)
    surcharge = (
        after_rebate_slab * sc_rate // 10000
        + sp_tax * min(sc_rate, rules.special_surcharge_cap_bp) // 10000
    )
    if surcharge:
        notes.append("Surcharge applies; marginal relief on surcharge isn't worked out.")
    tax = after_rebate_slab + sp_tax + surcharge
    cess = tax * rules.cess_bp // 10000
    total = _round10(tax + cess) if tax + cess > 0 else 0
    return RegimeResult(
        regime=regime_name,
        gross_income=gross_slab + special_income,
        deductions=deductions,
        taxable_income=total_income,
        slab_income=slab_income,
        special_income=special_income,
        slab_tax=s_tax,
        special_tax=sp_tax,
        rebate=rebate,
        surcharge=surcharge,
        cess=cess,
        total=total,
        lines=lines,
        notes=notes,
    )


@dataclass
class Instalment:
    due: date
    cumulative_pct_bp: int
    due_paise: int  # what should have been paid by this date in total
    paid_paise: int  # paid by this date
    short_paise: int  # still to pay for this instalment


def advance_tax(
    rules: TaxYearRules,
    tax_by_date: dict[date, int],
    tds: int,
    payments: list[tuple[date, int]],
) -> tuple[bool, list[Instalment]]:
    """Advance tax per instalment. `tax_by_date[d]` is the year's tax counting only capital
    gains made by `d`: a gain after an instalment date is only due from the next one.
    Returns (applies, instalments). It applies when tax after TDS is ₹10,000 or more."""
    last = rules.advance_tax[-1][0]
    net_full = tax_by_date.get(last, 0) - tds
    if net_full < rules.advance_tax_threshold * R:
        return False, []
    out = []
    for due, pct in rules.advance_tax:
        net = max(0, tax_by_date.get(due, 0) - tds)
        owed = net * pct // 10000
        paid = sum(a for d, a in payments if d <= due)
        out.append(Instalment(due, pct, owed, paid, max(0, owed - paid)))
    return True, out
