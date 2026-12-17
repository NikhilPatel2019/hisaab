"""Tax HTTP API: the year's estimate, capital gains, harvest, your entries and settings."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from hisaab.api import require_user
from hisaab.db import get_session
from hisaab.docs.api import RunnerState, optional_box, runner_of, vault_of
from hisaab.invest.num import e6_str
from hisaab.models import TAX_ENTRY_KINDS, Holding, Instrument, TaxEntry
from hisaab.tax import checks, classes, compute, jobs, rules, service
from hisaab.tax.rules.base import AGE_BANDS, TAX_CLASSES

router = APIRouter(prefix="/api", dependencies=[Depends(require_user)])
Db = Annotated[Session, Depends(get_session)]

EntryKind = Literal[
    "salary_gross",
    "tds",
    "advance_tax",
    "self_assessment",
    "deduction_80c",
    "deduction_80d",
    "deduction_other",
    "other_income",
    "loss_cf_st",
    "loss_cf_lt",
]
TaxClass = Literal["equity", "equity_fund", "debt_fund", "listed_other", "unlisted_other"]
YEAR = r"^\d{4}-\d{2}$"
assert set(TAX_ENTRY_KINDS) == set(EntryKind.__args__)  # type: ignore[attr-defined]
assert set(TAX_CLASSES) == set(TaxClass.__args__)  # type: ignore[attr-defined]


def today(request: Request) -> date:
    return datetime.now(ZoneInfo(request.app.state.settings.timezone)).date()


def _year(request: Request, year: str | None) -> str:
    return year or rules.year_of(today(request))


# --- summary ------------------------------------------------------------------------------------


class Line(BaseModel):
    label: str
    amount_paise: int


class RegimeOut(BaseModel):
    regime: Literal["new", "old"]
    taxable_income_paise: int
    slab_income_paise: int
    special_income_paise: int
    deductions_paise: int
    slab_tax_paise: int
    special_tax_paise: int
    rebate_paise: int
    surcharge_paise: int
    cess_paise: int
    total_paise: int
    lines: list[Line]
    notes: list[str]


class InstalmentOut(BaseModel):
    due: date
    cumulative_pct: int
    due_paise: int
    paid_paise: int
    short_paise: int


class PaymentOut(BaseModel):
    kind: str
    on: date | None
    amount_paise: int
    source: str
    entry_id: int | None = None
    transaction_id: int | None = None


class MissingOut(BaseModel):
    key: str
    title: str
    how: str


class GainsTotals(BaseModel):
    short_paise: int
    long_paise: int
    losses_paise: int
    exemption_used_paise: int
    exemption_left_paise: int
    carry_st_paise: int
    carry_lt_paise: int
    set_off: list[Line]


class SummaryOut(BaseModel):
    year: str
    years: list[str]
    rules_version: str
    rules_assumed: bool
    regime_pref: Literal["auto", "new", "old"]
    age_band: str
    income: dict[str, int]
    salary_source: Literal["form16", "ledger", "none"]
    gains: GainsTotals
    regimes: list[RegimeOut]
    chosen: Literal["new", "old"]
    saving_paise: int  # how much the chosen regime saves over the other
    tds_paise: int
    paid_paise: int
    to_pay_paise: int
    payments: list[PaymentOut]
    advance_applies: bool
    instalments: list[InstalmentOut]
    next_instalment: InstalmentOut | None
    missing: list[MissingOut]
    notes: list[str]


def _reg(r: compute.RegimeResult) -> RegimeOut:
    return RegimeOut(
        regime=r.regime,  # type: ignore[arg-type]
        taxable_income_paise=r.taxable_income,
        slab_income_paise=r.slab_income,
        special_income_paise=r.special_income,
        deductions_paise=r.deductions,
        slab_tax_paise=r.slab_tax,
        special_tax_paise=r.special_tax,
        rebate_paise=r.rebate,
        surcharge_paise=r.surcharge,
        cess_paise=r.cess,
        total_paise=r.total,
        lines=[Line(label=a, amount_paise=b) for a, b in r.lines],
        notes=r.notes,
    )


def _inst(i: compute.Instalment) -> InstalmentOut:
    return InstalmentOut(
        due=i.due,
        cumulative_pct=i.cumulative_pct_bp // 100,
        due_paise=i.due_paise,
        paid_paise=i.paid_paise,
        short_paise=i.short_paise,
    )


def years_for(db: Session, on: date) -> list[str]:
    now = rules.year_of(on)
    found = {now, service.last_year(on)}
    from sqlalchemy import distinct

    from hisaab.models import CapitalGain

    found |= set(db.scalars(select(distinct(CapitalGain.tax_year))))
    found |= set(db.scalars(select(distinct(TaxEntry.tax_year))))
    return sorted((y for y in found if y <= now), reverse=True)


@router.get("/tax/summary")
def tax_summary(
    request: Request, db: Db, year: Annotated[str | None, Query(pattern=YEAR)] = None
) -> SummaryOut:
    on = today(request)
    y = _year(request, year)
    s = service.summary(db, y, on)
    db.commit()  # settings row on first use
    other = "old" if s.chosen == "new" else "new"
    return SummaryOut(
        year=y,
        years=years_for(db, on),
        rules_version=s.rules_version,
        rules_assumed=s.rules_assumed,
        regime_pref=s.regime_pref,  # type: ignore[arg-type]
        age_band=s.age_band,
        income=s.income,
        salary_source=s.salary_source,  # type: ignore[arg-type]
        gains=GainsTotals(
            short_paise=s.gains["short"],
            long_paise=s.gains["long"],
            losses_paise=s.gains["losses"],
            exemption_used_paise=s.set_off.exemption_used,
            exemption_left_paise=s.set_off.exemption_left,
            carry_st_paise=s.set_off.carry_st,
            carry_lt_paise=s.set_off.carry_lt,
            set_off=[Line(label=a, amount_paise=b) for a, b in s.set_off.lines],
        ),
        regimes=[_reg(s.regimes["new"]), _reg(s.regimes["old"])],
        chosen=s.chosen,  # type: ignore[arg-type]
        saving_paise=s.regimes[other].total - s.regimes[s.chosen].total,
        tds_paise=s.tds,
        paid_paise=s.paid,
        to_pay_paise=s.to_pay,
        payments=[PaymentOut(**p) for p in s.payments],  # type: ignore[arg-type]
        advance_applies=s.advance_applies,
        instalments=[_inst(i) for i in s.instalments],
        next_instalment=_inst(s.next_instalment) if s.next_instalment else None,
        missing=[MissingOut(**m) for m in s.missing],
        notes=s.notes,
    )


# --- gains --------------------------------------------------------------------------------------


class LotOut(BaseModel):
    buy_txn_id: int | None
    buy_date: date | None
    sell_date: date | None = None
    units: str
    cost_paise: int | None
    sale_paise: int | None = None
    charges_paise: int | None = None
    stt_paise: int | None = None
    value_paise: int | None = None
    gain_paise: int | None
    holding_days: int | None = None
    term: Literal["short", "long"] | None
    long_term_on: date | None = None
    tax_class: str
    rate: str | None = None
    section: str | None = None
    approximate: bool = False
    note: str | None = None


class SaleOut(BaseModel):
    id: int  # the sell transaction
    account_id: int
    account: str
    instrument_id: int
    name: str
    isin: str
    sell_date: date
    units: str
    sale_paise: int
    cost_paise: int
    charges_paise: int
    stt_paise: int
    gain_paise: int
    terms: list[Literal["short", "long"]]
    tax_class: str
    class_label: str
    notes: list[str]
    lots: list[LotOut] = []


class HeldOut(BaseModel):
    account_id: int
    account: str
    instrument_id: int
    name: str
    tax_class: str
    class_label: str
    units: str
    cost_paise: int | None
    value_paise: int
    gain_paise: int | None
    short_gain_paise: int
    long_gain_paise: int
    next_long_term_on: date | None
    approximate: bool
    lots: list[LotOut]


class GainsOut(BaseModel):
    year: str
    kind: Literal["realised", "unrealised"]
    sales: list[SaleOut]
    held: list[HeldOut]


def _sale(s: service.SaleView, with_lots: bool) -> SaleOut:
    return SaleOut(
        id=s.sell_txn_id,
        account_id=s.account_id,
        account=s.account,
        instrument_id=s.instrument_id,
        name=s.name,
        isin=s.isin,
        sell_date=s.sell_date,
        units=e6_str(s.units_e6) or "0",
        sale_paise=s.sale_paise,
        cost_paise=s.cost_paise,
        charges_paise=s.charges_paise,
        stt_paise=s.stt_paise,
        gain_paise=s.gain_paise,
        terms=s.terms,  # type: ignore[arg-type]
        tax_class=s.tax_class,
        class_label=classes.LABELS.get(s.tax_class, s.tax_class),
        notes=s.notes,
        lots=[
            LotOut(
                buy_txn_id=c.buy_txn_id,
                buy_date=c.buy_date,
                sell_date=c.sell_date,
                units=e6_str(c.units_e6) or "0",
                cost_paise=c.cost_paise,
                sale_paise=c.sale_paise,
                charges_paise=c.charges_paise,
                stt_paise=c.stt_paise,
                gain_paise=c.gain_paise,
                holding_days=c.holding_days,
                term=c.term,  # type: ignore[arg-type]
                tax_class=c.tax_class,
                rate=service.rate_label(c),
                section=service.section_of(c),
                note=c.note,
            )
            for c in s.lots
        ]
        if with_lots
        else [],
    )


def _lot(v: service.LotView) -> LotOut:
    return LotOut(
        buy_txn_id=v.buy_txn_id,
        buy_date=v.buy_date,
        units=e6_str(v.units_e6) or "0",
        cost_paise=v.cost_paise,
        value_paise=v.value_paise,
        gain_paise=v.gain_paise,
        term=v.term_today,  # type: ignore[arg-type]
        long_term_on=v.long_term_on,
        tax_class=v.tax_class,
        approximate=v.approximate,
        note=v.note,
    )


@router.get("/tax/gains")
def tax_gains(
    request: Request,
    db: Db,
    year: Annotated[str | None, Query(pattern=YEAR)] = None,
    kind: Literal["realised", "unrealised"] = "realised",
) -> GainsOut:
    y = _year(request, year)
    if kind == "realised":
        return GainsOut(
            year=y, kind=kind, sales=[_sale(s, True) for s in service.sales_of(db, y)], held=[]
        )
    on = today(request)
    groups: dict[tuple[int, int], list[service.LotView]] = {}
    for v in service.open_lots(db, on):
        groups.setdefault((v.account_id, v.instrument_id), []).append(v)
    held = []
    for vs in groups.values():
        vs.sort(key=lambda v: v.buy_date or date.min)
        f = vs[0]
        known = [v.cost_paise for v in vs if v.cost_paise is not None]
        cost = sum(known) if len(known) == len(vs) else None
        value = sum(v.value_paise for v in vs)
        soon = [v.long_term_on for v in vs if v.long_term_on and v.long_term_on > on]
        held.append(
            HeldOut(
                account_id=f.account_id,
                account=f.account,
                instrument_id=f.instrument_id,
                name=f.name,
                tax_class=f.tax_class,
                class_label=classes.LABELS.get(f.tax_class, f.tax_class),
                units=e6_str(sum(v.units_e6 for v in vs)) or "0",
                cost_paise=cost,
                value_paise=value,
                gain_paise=None if cost is None else value - cost,
                short_gain_paise=sum(v.gain_paise or 0 for v in vs if v.term_today == "short"),
                long_gain_paise=sum(v.gain_paise or 0 for v in vs if v.term_today == "long"),
                next_long_term_on=min(soon) if soon else None,
                approximate=any(v.approximate for v in vs),
                lots=[_lot(v) for v in vs],
            )
        )
    held.sort(key=lambda h: -h.value_paise)
    return GainsOut(year=y, kind=kind, sales=[], held=held)


@router.get("/tax/gains/{sale_id}")
def tax_sale(request: Request, db: Db, sale_id: int) -> SaleOut:
    found = service.sales_of(db, "", sell_txn_id=sale_id)
    if not found:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No sale with id {sale_id}.")
    return _sale(found[0], True)


@router.get("/tax/export", response_class=Response)
def tax_export(
    request: Request, db: Db, year: Annotated[str | None, Query(pattern=YEAR)] = None
) -> Response:
    y = _year(request, year)
    return Response(
        content=service.export_csv(db, y),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="capital-gains-{y}.csv"',
            "Cache-Control": "private, no-store",
        },
    )


# --- harvest ------------------------------------------------------------------------------------


class PickOut(BaseModel):
    account_id: int
    account: str
    instrument_id: int
    name: str
    units: str
    gain_paise: int
    lots: int


class SoonOut(BaseModel):
    account: str
    instrument_id: int
    name: str
    buy_date: date | None
    units: str
    gain_paise: int
    long_term_on: date
    days: int
    saves_paise: int


class LossOut(BaseModel):
    account: str
    instrument_id: int
    name: str
    buy_date: date | None
    units: str
    loss_paise: int
    term: Literal["short", "long"] | None


class HarvestOut(BaseModel):
    year: str
    in_year: bool
    exemption_paise: int
    used_paise: int
    left_paise: int
    picks: list[PickOut]
    picks_gain_paise: int
    soon: list[SoonOut]
    losses: list[LossOut]


@router.get("/tax/harvest")
def tax_harvest(
    request: Request, db: Db, year: Annotated[str | None, Query(pattern=YEAR)] = None
) -> HarvestOut:
    y = _year(request, year)
    h = service.harvest(db, y, today(request))
    db.commit()
    return HarvestOut(
        year=y,
        in_year=h.in_year,
        exemption_paise=h.exemption_paise,
        used_paise=h.used_paise,
        left_paise=h.left_paise,
        picks=[
            PickOut(
                account_id=p.account_id,
                account=p.account,
                instrument_id=p.instrument_id,
                name=p.name,
                units=e6_str(p.units_e6) or "0",
                gain_paise=p.gain_paise,
                lots=p.lots,
            )
            for p in h.picks
        ],
        picks_gain_paise=h.picks_gain_paise,
        soon=[
            SoonOut(
                account=x.lot.account,
                instrument_id=x.lot.instrument_id,
                name=x.lot.name,
                buy_date=x.lot.buy_date,
                units=e6_str(x.lot.units_e6) or "0",
                gain_paise=x.lot.gain_paise or 0,
                long_term_on=x.lot.long_term_on,  # type: ignore[arg-type]
                days=x.days,
                saves_paise=x.saves_paise,
            )
            for x in h.soon
        ],
        losses=[
            LossOut(
                account=v.account,
                instrument_id=v.instrument_id,
                name=v.name,
                buy_date=v.buy_date,
                units=e6_str(v.units_e6) or "0",
                loss_paise=-(v.gain_paise or 0),
                term=v.term_today,  # type: ignore[arg-type]
            )
            for v in h.losses
        ],
    )


# --- checks and the cross-check -----------------------------------------------------------------


class MismatchOut(BaseModel):
    account_id: int
    account: str
    instrument_id: int
    name: str
    as_of: date
    held: str
    traded: str
    hint: str


class SipFlagOut(BaseModel):
    transaction_id: int
    on: date
    amount_paise: int
    text: str


class IssueOut(BaseModel):
    kind: str
    name: str
    on: date | None
    text: str


class CrossOut(BaseModel):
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


class ChecksOut(BaseModel):
    at: datetime | None
    mismatches: list[MismatchOut]
    no_trades: int
    issues: list[IssueOut]
    sip_total: int
    sip_matched: int
    sip_unchecked: int
    sip_flags: list[SipFlagOut]
    crosscheck: list[CrossOut] | None


@router.get("/tax/checks")
def tax_checks(
    request: Request, db: Db, year: Annotated[str | None, Query(pattern=YEAR)] = None
) -> ChecksOut:
    y = _year(request, year)
    c = checks.recall(db) or checks.Checks()
    cross = service.crosscheck(db, y)
    return ChecksOut(
        at=datetime.fromisoformat(c.at) if c.at else None,
        mismatches=[MismatchOut(**m.__dict__) for m in c.mismatches],
        no_trades=len(c.no_trades),
        issues=[
            IssueOut(kind=i["kind"], name=i.get("name", ""), on=i.get("on"), text=i["text"])
            for i in c.issues
        ],
        sip_total=c.sip_total,
        sip_matched=c.sip_matched,
        sip_unchecked=c.sip_unchecked,
        sip_flags=[SipFlagOut(**f.__dict__) for f in c.sip_flags],
        crosscheck=None if cross is None else [CrossOut(**r.__dict__) for r in cross],
    )


@router.post("/tax/refresh", status_code=status.HTTP_202_ACCEPTED)
def tax_refresh(request: Request, wait: bool = False) -> RunnerState:
    """Read new broker documents, rebuild the lots and gains, run the checks."""
    factory, vault, box = request.app.state.sessionmaker, vault_of(request), optional_box(request)

    def job() -> None:
        with factory() as s:
            jobs.refresh(s, vault, box)

    runner = runner_of(request)
    if not runner.start_job("Working out capital gains", job, wait=wait):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Something else is running. Try again in a minute."
        )
    return RunnerState(running=runner.running, current=runner.current, started_at=runner.started_at)


# --- entries and settings -----------------------------------------------------------------------


class EntryIn(BaseModel):
    tax_year: str = Field(pattern=YEAR)
    kind: EntryKind
    amount_paise: int = Field(ge=0, le=10**15)
    paid_on: date | None = None
    note: str | None = Field(default=None, max_length=200)


class EntryPatch(BaseModel):
    kind: EntryKind | None = None
    amount_paise: int | None = Field(default=None, ge=0, le=10**15)
    paid_on: date | None = None
    note: str | None = Field(default=None, max_length=200)


class EntryOut(EntryIn):
    id: int
    source: str


def _entry(e: TaxEntry) -> EntryOut:
    return EntryOut(
        id=e.id,
        tax_year=e.tax_year,
        kind=e.kind,  # type: ignore[arg-type]
        amount_paise=e.amount_paise,
        paid_on=e.paid_on,
        note=e.note,
        source=e.source,
    )


@router.get("/tax/entries")
def list_entries(db: Db, year: Annotated[str | None, Query(pattern=YEAR)] = None) -> list[EntryOut]:
    q = select(TaxEntry).order_by(TaxEntry.tax_year.desc(), TaxEntry.kind, TaxEntry.id)
    if year:
        q = q.where(TaxEntry.tax_year == year)
    return [_entry(e) for e in db.scalars(q)]


@router.post("/tax/entries", status_code=status.HTTP_201_CREATED)
def create_entry(db: Db, body: EntryIn) -> EntryOut:
    e = TaxEntry(**body.model_dump(), source="you")
    db.add(e)
    db.commit()
    return _entry(e)


def _get_entry(db: Session, entry_id: int) -> TaxEntry:
    e = db.get(TaxEntry, entry_id)
    if e is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No tax entry with id {entry_id}.")
    return e


@router.patch("/tax/entries/{entry_id}")
def patch_entry(db: Db, entry_id: int, body: EntryPatch) -> EntryOut:
    e = _get_entry(db, entry_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        if v is None and k in ("kind", "amount_paise"):
            continue
        setattr(e, k, v)
    db.commit()
    return _entry(e)


@router.delete("/tax/entries/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_entry(db: Db, entry_id: int) -> None:
    db.delete(_get_entry(db, entry_id))
    db.commit()


class SettingsOut(BaseModel):
    regime: Literal["auto", "new", "old"]
    age_band: Literal["below60", "60to80", "80plus"]
    resident: bool


class SettingsIn(SettingsOut):
    pass


assert set(AGE_BANDS) == {"below60", "60to80", "80plus"}


@router.get("/tax/settings")
def get_settings(db: Db) -> SettingsOut:
    s = service.settings_of(db)
    db.commit()
    return SettingsOut(regime=s.regime, age_band=s.age_band, resident=bool(s.resident))  # type: ignore[arg-type]


@router.put("/tax/settings")
def put_settings(db: Db, body: SettingsIn) -> SettingsOut:
    s = service.settings_of(db)
    s.regime, s.age_band, s.resident = body.regime, body.age_band, body.resident
    db.commit()
    return body


# --- lots per holding, and tax class per instrument -----------------------------------------------


class HoldingLots(BaseModel):
    holding_id: int
    instrument_id: int
    name: str
    tax_class: str
    tax_class_source: Literal["auto", "you"]
    class_label: str
    lots: list[LotOut]
    approximate: bool


@router.get("/holdings/{holding_id}/lots")
def holding_lots(request: Request, db: Db, holding_id: int) -> HoldingLots:
    h = db.get(Holding, holding_id)
    if h is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No holding with id {holding_id}.")
    inst = db.get(Instrument, h.instrument_id)
    assert inst is not None
    vs = service.instrument_lots(db, h.account_id, h.instrument_id, h.folio, today(request))
    vs.sort(key=lambda v: v.buy_date or date.min)
    tc = classes.class_of(inst)
    db.commit()
    return HoldingLots(
        holding_id=h.id,
        instrument_id=inst.id,
        name=inst.name,
        tax_class=tc,
        tax_class_source=inst.tax_class_source,  # type: ignore[arg-type]
        class_label=classes.LABELS.get(tc, tc),
        lots=[_lot(v) for v in vs],
        approximate=any(v.approximate for v in vs),
    )


class InstrumentPatch(BaseModel):
    tax_class: TaxClass | None  # None: back to automatic


class InstrumentOut(BaseModel):
    id: int
    name: str
    tax_class: str
    tax_class_source: Literal["auto", "you"]


@router.patch("/instruments/{instrument_id}")
def patch_instrument(db: Db, instrument_id: int, body: InstrumentPatch) -> InstrumentOut:
    inst = db.get(Instrument, instrument_id)
    if inst is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No instrument with id {instrument_id}.")
    if body.tax_class is None:
        inst.tax_class, inst.tax_class_source = classes.auto_class(inst), "auto"
    else:
        inst.tax_class, inst.tax_class_source = body.tax_class, "you"
    db.commit()
    jobs.rebuild_only(db)
    return InstrumentOut(
        id=inst.id,
        name=inst.name,
        tax_class=inst.tax_class or classes.auto_class(inst),
        tax_class_source=inst.tax_class_source,  # type: ignore[arg-type]
    )
