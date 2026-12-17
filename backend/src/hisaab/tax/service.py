"""The Tax page's numbers: the year's estimate under both regimes, gains realised and still
held, the harvest card, payments and the next advance-tax instalment, and what's missing."""

from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from hisaab.invest.num import value_paise
from hisaab.invest.valuation import prices_on
from hisaab.models import (
    Account,
    CapitalGain,
    Category,
    Document,
    Holding,
    Instrument,
    InvestmentTxn,
    TaxEntry,
    TaxSettings,
    TradeImport,
    Transaction,
)
from hisaab.tax import checks, classes, compute, lots, rules
from hisaab.tax.rules.base import TaxYearRules

INCOME_CATEGORIES = {
    "Salary": "salary",
    "Interest": "interest",
    "Dividends": "dividends",
    "Other income": "other",
}
TAX_PAYMENT = re.compile(r"income\s*tax|advance\s*tax|self\s*assess|oltas|\bcbdt\b|tin/nsdl", re.I)
EQUITY_CLASSES = ("equity", "equity_fund")


def settings_of(session: Session) -> TaxSettings:
    row = session.get(TaxSettings, 1)
    if row is None:
        row = TaxSettings(id=1, regime="auto", age_band="below60", resident=True)
        session.add(row)
        session.flush()
    return row


# --- unrealised: open lots at today's prices ---------------------------------------------------


@dataclass
class LotView:
    account_id: int
    account: str
    instrument_id: int
    name: str
    isin: str
    folio: str
    tax_class: str
    buy_txn_id: int | None
    buy_date: date | None
    units_e6: int
    cost_paise: int | None  # None: unknown (approximate lots from a broker's average)
    value_paise: int
    gain_paise: int | None
    term_today: str | None
    long_term_on: date | None
    approximate: bool = False
    note: str | None = None


def open_lots(session: Session, today: date, res: lots.Result | None = None) -> list[LotView]:
    """Every lot still held, valued at the latest price. Holdings with no transactions at all
    get one approximate lot from the statement's or broker's cost (no buy date)."""
    res = res or lots.compute(session)
    insts = {i.id: i for i in session.scalars(select(Instrument))}
    accounts = {a.id: a for a in session.scalars(select(Account))}
    px = prices_on(session, list(insts), today)
    out: list[LotView] = []
    with_lots: set[tuple[int, int]] = set()
    latest: dict[int, list[Holding]] = {
        a.id: _latest(session, a.id)
        for a in accounts.values()
        if a.tracking == "holdings" and not a.archived
    }
    # Without a market price, the newest statement's (or broker's) price will do.
    held_price: dict[int, tuple[date, int]] = {}
    for hs in latest.values():
        for h in hs:
            if h.price_e6 and h.as_of >= held_price.get(h.instrument_id, (date.min, 0))[0]:
                held_price[h.instrument_id] = (h.as_of, h.price_e6)

    def price_of(iid: int, fallback: int) -> int:
        p, h = px.get(iid), held_price.get(iid)
        if p is not None and (h is None or p.price_date >= h[0]):
            return p.price_e6
        return h[1] if h is not None else fallback

    for lot in res.open:
        inst = insts[lot.instrument_id]
        tc = classes.class_of(inst)
        with_lots.add((lot.account_id, lot.instrument_id))
        value = value_paise(lot.units_e6, price_of(inst.id, 0))
        term, lot_class, _ = lots.term_of(tc, lot.buy_date, today)
        out.append(
            LotView(
                lot.account_id,
                accounts[lot.account_id].name,
                inst.id,
                inst.name,
                inst.isin,
                lot.folio,
                lot_class,
                lot.buy_txn_id,
                lot.buy_date,
                lot.units_e6,
                lot.cost_paise,
                value,
                value - lot.cost_paise,
                term if lot.buy_date else None,
                lots.long_term_on(tc, lot.buy_date, today),
                note=lot.note,
            )
        )
    # Holdings no transaction explains: one approximate lot each.
    has_txns = {
        (a, i)
        for a, i in session.execute(
            select(InvestmentTxn.account_id, InvestmentTxn.instrument_id).distinct()
        ).tuples()
    }
    for acc in accounts.values():
        if acc.tracking != "holdings" or acc.archived:
            continue
        for h in latest.get(acc.id, []):
            if (acc.id, h.instrument_id) in has_txns or (acc.id, h.instrument_id) in with_lots:
                continue
            inst = insts[h.instrument_id]
            if inst.kind == "nps":
                continue
            value = value_paise(h.units_e6, price_of(inst.id, h.price_e6))
            out.append(
                LotView(
                    acc.id,
                    acc.name,
                    inst.id,
                    inst.name,
                    inst.isin,
                    h.folio,
                    classes.class_of(inst),
                    None,
                    None,
                    h.units_e6,
                    h.cost_paise,
                    value,
                    None if h.cost_paise is None else value - h.cost_paise,
                    None,
                    None,
                    approximate=True,
                    note="approximate: no trades yet, cost is the average price",
                )
            )
    return out


def _latest(session: Session, account_id: int) -> list[Holding]:
    from sqlalchemy import func

    as_of = session.scalar(select(func.max(Holding.as_of)).where(Holding.account_id == account_id))
    if as_of is None:
        return []
    return list(
        session.scalars(
            select(Holding).where(Holding.account_id == account_id, Holding.as_of == as_of)
        )
    )


# --- income and entries -------------------------------------------------------------------------


def ledger_income(session: Session, start: date, end: date) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    q = (
        select(Category.name, Transaction.amount_paise)
        .join(Category, Category.id == Transaction.category_id)
        .join(Account, Account.id == Transaction.account_id)
        .where(
            Category.kind == "income",
            Category.name.in_(list(INCOME_CATEGORIES)),
            Transaction.posted_on >= start,
            Transaction.posted_on <= end,
            Account.is_demo.is_(False),
        )
    )
    for name, amount in session.execute(q).tuples():
        out[INCOME_CATEGORIES[name]] += amount
    return dict(out)


def ledger_tax_payments(session: Session, start: date, end: date) -> list[tuple[date, int, int]]:
    """(date, amount, transaction id) of income tax paid from your accounts in the year."""
    q = (
        select(Transaction)
        .join(Category, Category.id == Transaction.category_id)
        .join(Account, Account.id == Transaction.account_id)
        .where(
            Category.name == "Taxes",
            Transaction.amount_paise < 0,
            Transaction.posted_on >= start,
            Transaction.posted_on <= end,
            Account.is_demo.is_(False),
        )
    )
    return [
        (t.posted_on, -t.amount_paise, t.id)
        for t in session.scalars(q)
        if TAX_PAYMENT.search(f"{t.description} {t.payee or ''}")
    ]


def entries_of(session: Session, year: str) -> list[TaxEntry]:
    return list(
        session.scalars(
            select(TaxEntry).where(TaxEntry.tax_year == year).order_by(TaxEntry.kind, TaxEntry.id)
        )
    )


# --- the estimate --------------------------------------------------------------------------------


@dataclass
class Summary:
    year: str
    rules_version: str
    rules_assumed: bool
    regime_pref: str
    age_band: str
    income: dict[str, int]
    salary_source: str  # form16 | ledger | none
    gains: dict[str, int]  # short / long / losses
    set_off: compute.SetOff
    regimes: dict[str, compute.RegimeResult]
    chosen: str
    tds: int
    paid: int  # advance tax and self-assessment
    payments: list[dict[str, object]]
    to_pay: int
    advance_applies: bool
    instalments: list[compute.Instalment]
    next_instalment: compute.Instalment | None
    missing: list[dict[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _sales(session: Session, year: str) -> list[CapitalGain]:
    return list(
        session.scalars(
            select(CapitalGain)
            .where(CapitalGain.tax_year == year)
            .order_by(CapitalGain.sell_date, CapitalGain.id)
        )
    )


def _inputs(
    session: Session, year: str
) -> tuple[TaxYearRules, compute.Income, str, dict[str, int], list[TaxEntry], dict[str, int]]:
    yr = rules.for_year(year)
    start, end = rules.bounds(year)
    led = ledger_income(session, start, end)
    entries = entries_of(session, year)
    sums: dict[str, int] = defaultdict(int)
    for e in entries:
        sums[e.kind] += e.amount_paise
    if sums.get("salary_gross"):
        salary, src = sums["salary_gross"], "form16"
    elif led.get("salary"):
        salary, src = led["salary"] + sums.get("tds", 0), "ledger"
    else:
        salary, src = 0, "none"
    inc = compute.Income(
        salary_gross=salary,
        interest=led.get("interest", 0),
        dividends=led.get("dividends", 0),
        other=led.get("other", 0) + sums.get("other_income", 0),
        deduction_80c=sums.get("deduction_80c", 0),
        deduction_80d=sums.get("deduction_80d", 0),
        deduction_other=sums.get("deduction_other", 0),
    )
    return yr, inc, src, led, entries, dict(sums)


def _tax(
    yr: TaxYearRules,
    regime: str,
    inc: compute.Income,
    sales: list[CapitalGain],
    sums: dict[str, int],
    st: TaxSettings,
) -> tuple[compute.SetOff, compute.RegimeResult]:
    g = compute.bucketise(
        yr,
        (compute.SaleGain(s.sell_date, s.term, s.tax_class, s.gain_paise) for s in sales),
    )
    so = compute.set_off(yr, g, sums.get("loss_cf_st", 0), sums.get("loss_cf_lt", 0))
    return so, compute.compute(
        yr, regime, inc, so, age_band=st.age_band, resident=bool(st.resident)
    )


def summary(session: Session, year: str, today: date) -> Summary:
    st = settings_of(session)
    yr, inc, salary_src, led, entries, sums = _inputs(session, year)
    sales = _sales(session, year)
    results: dict[str, compute.RegimeResult] = {}
    so = None
    for name in ("new", "old"):
        so, results[name] = _tax(yr, name, inc, sales, sums, st)
    assert so is not None
    if st.regime in ("new", "old"):
        chosen = st.regime
    else:
        chosen = "old" if results["old"].total < results["new"].total else "new"

    tds = sums.get("tds", 0)
    payments: list[dict[str, object]] = []
    paid_list: list[tuple[date, int]] = []
    start, end = rules.bounds(year)
    for e in entries:
        if e.kind in ("advance_tax", "self_assessment", "tds"):
            payments.append(
                {
                    "kind": e.kind,
                    "on": e.paid_on,
                    "amount_paise": e.amount_paise,
                    "source": e.source,
                    "entry_id": e.id,
                }
            )
            if e.kind == "advance_tax":
                paid_list.append((e.paid_on or end, e.amount_paise))
    if not any(e.kind in ("advance_tax", "self_assessment") for e in entries):
        for on, amount, tid in ledger_tax_payments(session, start, end):
            payments.append(
                {
                    "kind": "advance_tax",
                    "on": on,
                    "amount_paise": amount,
                    "source": "ledger",
                    "transaction_id": tid,
                }
            )
            paid_list.append((on, amount))
    paid = sum(a for _, a in paid_list) + sums.get("self_assessment", 0)
    total = results[chosen].total
    to_pay = max(0, total - tds - paid)

    # Advance tax: the tax as it stood at each due date (only gains made by then).
    by_date: dict[date, int] = {}
    for due, _pct in yr.advance_tax:
        upto = [s for s in sales if s.sell_date <= due]
        by_date[due] = _tax(yr, chosen, inc, upto, sums, st)[1].total
    applies, inst = compute.advance_tax(yr, by_date, tds, paid_list)
    if st.age_band != "below60":
        applies, inst = False, []  # seniors with no business income pay none
    nxt = next((i for i in inst if i.due >= today and i.short_paise > 0), None)

    gains = {
        "short": sum(s.gain_paise for s in sales if s.term == "short" and s.gain_paise > 0),
        "long": sum(s.gain_paise for s in sales if s.term == "long" and s.gain_paise > 0),
        "losses": -sum(s.gain_paise for s in sales if s.gain_paise < 0),
    }
    out = Summary(
        year=year,
        rules_version=yr.version,
        rules_assumed=not rules.known(year),
        regime_pref=st.regime,
        age_band=st.age_band,
        income={
            "salary": inc.salary_gross,
            "interest": inc.interest,
            "dividends": inc.dividends,
            "other": inc.other,
        },
        salary_source=salary_src,
        gains=gains,
        set_off=so,
        regimes=results,
        chosen=chosen,
        tds=tds,
        paid=paid,
        payments=payments,
        to_pay=to_pay,
        advance_applies=applies,
        instalments=inst,
        next_instalment=nxt,
        notes=list(yr.notes),
    )
    if out.rules_assumed:
        out.notes.insert(0, f"No rules file for {year} yet: {yr.year}'s rules are used.")
    out.missing = missing(session, year, salary_src, sums, led, sales)
    return out


def missing(
    session: Session,
    year: str,
    salary_src: str,
    sums: dict[str, int],
    led: dict[str, int],
    sales: list[CapitalGain],
) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if salary_src == "ledger":
        out.append(
            {
                "key": "form16",
                "title": "No Form 16: salary is take-home pay plus the TDS you entered",
                "how": "Type your gross salary and TDS from Form 16 in Settings → Tax "
                "(your employer gives it by 15 June).",
            }
        )
    elif salary_src == "none":
        out.append(
            {
                "key": "form16",
                "title": "No salary found for this year",
                "how": "If you're paid a salary, type the gross salary and TDS from Form 16 "
                "in Settings → Tax, or tag the salary credits in your ledger as Salary.",
            }
        )
    if led.get("salary") and not sums.get("tds"):
        out.append(
            {
                "key": "tds",
                "title": "No TDS entered",
                "how": "Add the TDS from your payslips or Form 16 in Settings → Tax.",
            }
        )
    c = checks.recall(session)
    if c is not None:
        shares = [n for n in c.no_trades if n.kind == "equity"]
        funds = [n for n in c.no_trades if n.kind == "mf"]
        if shares:
            out.append(
                {
                    "key": "tradebook",
                    "title": f"{len(shares)} share holdings have no trades: their cost is "
                    "the broker's average and their buy dates are unknown",
                    "how": "Drop Zerodha's tradebook for every year into the Postbox "
                    "(Console → Reports → Tradebook, equity, one CSV per financial year).",
                }
            )
        if funds:
            out.append(
                {
                    "key": "cas",
                    "title": f"{len(funds)} funds have no purchases: no lots or buy dates yet",
                    "how": "Request a detailed CAS since inception from CAMS (Mailback) or "
                    "MF Central; it comes by e-mail and the Postbox reads it.",
                }
            )
        if c.mismatches:
            out.append(
                {
                    "key": "units",
                    "title": f"{len(c.mismatches)} holdings don't add up to their trades",
                    "how": "See the checks below: a bonus, a split or a missing year of trades.",
                }
            )
        if c.sip_flags:
            out.append(
                {
                    "key": "sip",
                    "title": f"{len(c.sip_flags)} SIP debits with no fund units",
                    "how": "A newer detailed CAS may show them; else check with the fund house.",
                }
            )
    gaps = sum(1 for s in sales if s.buy_txn_id is None)
    if gaps:
        out.append(
            {
                "key": "no_purchase",
                "title": f"{gaps} sales use units with no purchase on record (counted at zero "
                "cost, short term)",
                "how": "Add the tradebook for the years before those sales.",
            }
        )
    has_pnl = session.scalar(
        select(TradeImport.id)
        .join(Document, Document.id == TradeImport.document_id)
        .where(TradeImport.kind == "tax_pnl", TradeImport.status == "ok")
        .limit(1)
    )
    if sales and not has_pnl:
        out.append(
            {
                "key": "tax_pnl",
                "title": "No Tax P&L to cross-check the gains with (optional)",
                "how": "Drop Zerodha's Tax P&L (Console → Reports → Tax P&L, XLSX) into the "
                "Postbox.",
            }
        )
    return out


# --- realised gains, grouped by sale ------------------------------------------------------------


@dataclass
class SaleView:
    sell_txn_id: int
    account_id: int
    account: str
    instrument_id: int
    name: str
    isin: str
    sell_date: date
    units_e6: int
    sale_paise: int
    cost_paise: int
    charges_paise: int
    stt_paise: int
    gain_paise: int
    terms: list[str]
    tax_class: str
    lots: list[CapitalGain]
    notes: list[str]


def sales_of(session: Session, year: str, sell_txn_id: int | None = None) -> list[SaleView]:
    q = select(CapitalGain).order_by(CapitalGain.sell_date, CapitalGain.id)
    q = (
        q.where(CapitalGain.sell_txn_id == sell_txn_id)
        if sell_txn_id
        else q.where(CapitalGain.tax_year == year)
    )
    rows = list(session.scalars(q))
    insts = {i.id: i for i in session.scalars(select(Instrument))}
    accounts = {a.id: a.name for a in session.scalars(select(Account))}
    grouped: dict[int, list[CapitalGain]] = defaultdict(list)
    for r in rows:
        grouped[r.sell_txn_id].append(r)
    out = []
    for sid, rs in grouped.items():
        first = rs[0]
        inst = insts[first.instrument_id]
        out.append(
            SaleView(
                sid,
                first.account_id,
                accounts.get(first.account_id, ""),
                inst.id,
                inst.name,
                inst.isin,
                first.sell_date,
                sum(r.units_e6 for r in rs),
                sum(r.sale_paise for r in rs),
                sum(r.cost_paise for r in rs),
                sum(r.charges_paise for r in rs),
                sum(r.stt_paise for r in rs),
                sum(r.gain_paise for r in rs),
                sorted({r.term for r in rs}),
                first.tax_class,
                rs,
                sorted({r.note for r in rs if r.note}),
            )
        )
    return sorted(out, key=lambda s: (s.sell_date, s.sell_txn_id))


def rate_label(c: CapitalGain) -> str:
    rule = rules.for_sale(c.sell_date).cg_for(c.sell_date).by_class[c.tax_class]
    if c.term == "short":
        return "slab" if rule.st_rate_bp is None else f"{rule.st_rate_bp / 100:g}%"
    return "slab" if rule.lt_rate_bp is None else f"{rule.lt_rate_bp / 100:g}%"


def section_of(c: CapitalGain) -> str:
    rule = rules.for_sale(c.sell_date).cg_for(c.sell_date).by_class[c.tax_class]
    return rule.st_section if c.term == "short" else rule.lt_section


def export_csv(session: Session, year: str) -> str:
    """Gains per lot, laid out like the ITR's capital gains schedules."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        [
            "Term",
            "Section",
            "Rate",
            "Name",
            "ISIN",
            "Units",
            "Date of acquisition",
            "Date of transfer",
            "Full value of consideration",
            "Cost of acquisition",
            "Expenditure on transfer",
            "Gain",
            "STT paid (not deducted)",
            "Note",
        ]
    )
    insts = {i.id: i for i in session.scalars(select(Instrument))}
    for c in _sales(session, year):
        inst = insts[c.instrument_id]
        w.writerow(
            [
                "Short term" if c.term == "short" else "Long term",
                section_of(c),
                rate_label(c),
                inst.name,
                inst.isin,
                str(Decimal(c.units_e6) / Decimal(1_000_000)),
                c.buy_date.isoformat() if c.buy_date else "",
                c.sell_date.isoformat(),
                _rs(c.sale_paise),
                _rs(c.cost_paise),
                _rs(c.charges_paise),
                _rs(c.gain_paise),
                _rs(c.stt_paise),
                c.note or "",
            ]
        )
    return buf.getvalue()


def _rs(paise: int) -> str:
    sign = "-" if paise < 0 else ""
    paise = abs(paise)
    return f"{sign}{paise // 100}.{paise % 100:02d}"


# --- harvest ------------------------------------------------------------------------------------


@dataclass
class HarvestPick:
    account_id: int
    account: str
    instrument_id: int
    name: str
    units_e6: int
    gain_paise: int
    lots: int


@dataclass
class SoonLong:
    lot: LotView
    days: int
    saves_paise: int


@dataclass
class Harvest:
    year: str
    exemption_paise: int
    used_paise: int
    left_paise: int
    picks: list[HarvestPick]
    picks_gain_paise: int
    soon: list[SoonLong]
    losses: list[LotView]
    in_year: bool


def harvest(session: Session, year: str, today: date) -> Harvest:
    s = summary(session, year, today)
    yr = rules.for_year(year)
    start, end = rules.bounds(year)
    in_year = start <= today <= end
    left = s.set_off.exemption_left
    used = yr.equity_lt_exemption * 100 - left
    views = open_lots(session, today)
    # FIFO: in each account a sale takes the oldest units first, so only an unbroken run of
    # long-term lots from the oldest one can be sold without touching short-term ones.
    by_key: dict[tuple[int, int], list[LotView]] = defaultdict(list)
    for v in views:
        if v.tax_class in EQUITY_CLASSES and not v.approximate and v.buy_date is not None:
            by_key[(v.account_id, v.instrument_id)].append(v)
    picks: list[HarvestPick] = []
    room = left
    for (_acc, _iid), vs in sorted(by_key.items(), key=lambda kv: kv[1][0].name):
        vs.sort(key=lambda v: v.buy_date or date.min)
        units = gain = n = 0
        for v in vs:
            if room <= 0 or v.term_today != "long" or (v.gain_paise or 0) <= 0:
                break
            g = v.gain_paise or 0
            if g <= room:
                units, gain, n, room = units + v.units_e6, gain + g, n + 1, room - g
            else:
                part = v.units_e6 * room // g
                units, gain, n, room = units + part, gain + room, n + 1, 0
        if units:
            picks.append(
                HarvestPick(
                    vs[0].account_id, vs[0].account, vs[0].instrument_id, vs[0].name, units, gain, n
                )
            )
    soon: list[SoonLong] = []
    for v in views:
        if v.tax_class not in EQUITY_CLASSES or v.long_term_on is None or v.term_today != "short":
            continue
        days = (v.long_term_on - today).days
        if 0 < days <= 60 and (v.gain_paise or 0) > 0:
            rule = yr.cg_for(today).by_class[v.tax_class]
            diff = (rule.st_rate_bp or 0) - (rule.lt_rate_bp or 0)
            soon.append(SoonLong(v, days, (v.gain_paise or 0) * diff // 10000))
    soon.sort(key=lambda x: x.days)
    losses = sorted(
        (v for v in views if v.gain_paise is not None and v.gain_paise < 0 and not v.approximate),
        key=lambda v: v.gain_paise or 0,
    )
    return Harvest(
        year,
        yr.equity_lt_exemption * 100,
        used,
        left,
        picks,
        sum(p.gain_paise for p in picks),
        soon,
        losses[:30],
        in_year,
    )


# --- cross-check with the broker's Tax P&L ------------------------------------------------------


@dataclass
class CrossRow:
    isin: str | None
    symbol: str
    sell_date: date
    broker_units: str
    our_units: str
    broker_sell_paise: int
    our_sell_paise: int
    broker_buy_paise: int
    our_buy_paise: int
    ok: bool
    reason: str | None


def crosscheck(session: Session, year: str) -> list[CrossRow] | None:
    """Sale by sale: the broker's quantity, sale value and buy value against ours, by share and
    day. None when no Tax P&L for the year has been read."""
    theirs: dict[tuple[str, date], dict[str, Decimal | str]] = {}
    found = False
    for row in session.scalars(
        select(TradeImport).where(TradeImport.kind == "tax_pnl", TradeImport.status == "ok")
    ):
        for s in json.loads(row.data or "[]"):
            exit_ = date.fromisoformat(s["exit"])
            if rules.year_of(exit_) != year or s["term"] == "intraday":
                continue
            found = True
            k = (s.get("isin") or s.get("symbol") or "", exit_)
            agg = theirs.setdefault(
                k,
                {
                    "symbol": s.get("symbol", ""),
                    "q": Decimal(0),
                    "sell": Decimal(0),
                    "buy": Decimal(0),
                },
            )
            agg["q"] = Decimal(agg["q"]) + Decimal(s["quantity"])
            agg["sell"] = Decimal(agg["sell"]) + Decimal(s["sell_value"])
            agg["buy"] = Decimal(agg["buy"]) + Decimal(s["buy_value"])
    if not found:
        return None
    insts = {i.id: i for i in session.scalars(select(Instrument))}
    buys = {
        t.id: t for t in session.scalars(select(InvestmentTxn).where(InvestmentTxn.type == "BUY"))
    }
    ours: dict[tuple[str, date], list[int]] = defaultdict(lambda: [0, 0, 0])
    for c in _sales(session, year):
        inst = insts[c.instrument_id]
        if inst.kind != "equity":
            continue
        # The broker's buy value has no charges in it: take ours out again.
        raw_cost = c.cost_paise
        b = buys.get(c.buy_txn_id or -1)
        if b is not None and b.charges_paise and b.units_e6:
            raw_cost -= b.charges_paise * c.units_e6 // abs(b.units_e6)
        o = ours[(inst.isin, c.sell_date)]
        o[0] += c.units_e6
        o[1] += c.sale_paise
        o[2] += raw_cost
    out: list[CrossRow] = []
    from hisaab.invest.num import e6_str, to_e6, to_paise

    for k in sorted(set(theirs) | set(ours), key=lambda k: (k[1], k[0])):
        t = theirs.get(k)
        o = ours.get(k, [0, 0, 0])
        tq = to_e6(t["q"]) if t else 0
        ts = to_paise(t["sell"]) if t else 0
        tb = to_paise(t["buy"]) if t else 0
        reason = None
        if t is None:
            reason = "Not in the broker's Tax P&L."
        elif not o[0]:
            reason = "Not in hisaab: a trade or contract note is missing."
        elif abs((tq or 0) - o[0]) > 1000:
            reason = "Units differ: a trade missing on one side."
        elif abs((ts or 0) - o[1]) > 100:
            reason = "Sale value differs."
        elif abs((tb or 0) - o[2]) > 100:
            reason = "Buy value differs: a different lot was matched, or a bonus or split."
        out.append(
            CrossRow(
                k[0] if k[0].startswith("IN") else None,
                str(t["symbol"]) if t else insts_name(insts, k[0]),
                k[1],
                e6_str(tq, 3) or "0",
                e6_str(o[0], 3) or "0",
                ts or 0,
                o[1],
                tb or 0,
                o[2],
                reason is None,
                reason,
            )
        )
    return out


def insts_name(insts: dict[int, Instrument], isin: str) -> str:
    return next((i.symbol or i.name for i in insts.values() if i.isin == isin), isin)


def instrument_lots(
    session: Session, account_id: int, instrument_id: int, folio: str, today: date
) -> list[LotView]:
    return [
        v
        for v in open_lots(session, today)
        if v.account_id == account_id
        and v.instrument_id == instrument_id
        and (v.folio == folio or v.approximate)
    ]


def last_year(today: date) -> str:
    return rules.year_of(rules.bounds(rules.year_of(today))[0] - timedelta(days=1))
