"""Spending, recurring payments and what's due: the HTTP side of M7."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hisaab.api import require_user
from hisaab.db import get_session
from hisaab.ledger import recurring as rec
from hisaab.ledger.api import own_name, today
from hisaab.ledger.spending import Spending, spending
from hisaab.models import Account, AppMeta, Category, RecurringSeries, Transaction

router = APIRouter(prefix="/api", dependencies=[Depends(require_user)])
Db = Annotated[Session, Depends(get_session)]

Status = Literal["suggested", "active", "dismissed", "ended"]
RhythmIn = Literal["weekly", "monthly", "days", "quarterly", "halfyearly", "yearly"]
KindIn = Literal["investments", "home", "bills", "subscriptions", "family", "income", "other"]


# --- spending ------------------------------------------------------------------------------------


@router.get("/spending")
def get_spending(
    request: Request,
    db: Db,
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
    account_id: int | None = None,
    direction: Literal["out", "in"] = "out",
    include_investments: bool = False,
    group_by: Literal["group", "category", "payee"] = "group",
) -> Spending:
    """Spending (or income) for a period by group → category → payee, each with money back,
    "vs usual" (median of the 6 months before) and 12 months of history. Defaults to this
    month so far."""
    now = today(request)
    end = date_to or now
    start = date_from or end.replace(day=1)
    return spending(
        db,
        start,
        end,
        account_id=account_id,
        direction=direction,
        include_investments=include_investments,
        group_by=group_by,
    )


# --- recurring -----------------------------------------------------------------------------------


class SeriesOut(BaseModel):
    id: int
    name: str
    kind: KindIn
    status: Status
    direction: Literal["in", "out"]
    category_id: int | None
    category: str | None
    account_id: int | None
    account: str | None
    rhythm: RhythmIn
    every_days: int | None
    day_of_month: int | None
    rhythm_label: str
    amount_paise: int
    amount_min_paise: int
    amount_max_paise: int
    varies: bool
    monthly_paise: int = Field(description="The amount scaled to a month: yearly ÷ 12 and so on.")
    first_paid_on: date | None
    last_paid_on: date | None
    last_amount_paise: int | None
    next_due_on: date | None
    state: Literal["on_track", "missed", "stopped"]
    flag: Literal["missed", "price_changed", "continues", "resumed"] | None
    continues_from_id: int | None
    continues_from: str | None
    payments: int
    payee_keys: list[str]


class KindTotal(BaseModel):
    kind: KindIn
    label: str
    monthly_paise: int
    series: int


class RecurringList(BaseModel):
    series: list[SeriesOut]
    monthly_out_paise: int
    monthly_in_paise: int
    by_kind: list[KindTotal]
    detected_at: str | None


def _series_out(db: Session, rows: list[RecurringSeries], on: date) -> list[SeriesOut]:
    ids = [s.id for s in rows]
    counts: dict[int, int] = {}
    if ids:
        counts = {
            int(i or 0): int(n)
            for i, n in db.execute(
                select(Transaction.recurring_id, func.count())
                .where(Transaction.recurring_id.in_(ids))
                .group_by(Transaction.recurring_id)
            )
        }
    cats = dict(db.execute(select(Category.id, Category.name)).all())
    accts = dict(db.execute(select(Account.id, Account.name)).all())
    names = {s.id: s.name for s in rows}
    missing = {s.continues_from_id for s in rows if s.continues_from_id not in (None, *names)}
    if missing:
        names |= dict(
            db.execute(
                select(RecurringSeries.id, RecurringSeries.name).where(
                    RecurringSeries.id.in_(missing)
                )
            ).all()
        )
    out = []
    for s in rows:
        out.append(
            SeriesOut(
                id=s.id,
                name=s.name,
                kind=s.kind,  # type: ignore[arg-type]
                status=s.status,  # type: ignore[arg-type]
                direction=s.direction,  # type: ignore[arg-type]
                category_id=s.category_id,
                category=cats.get(s.category_id) if s.category_id else None,
                account_id=s.account_id,
                account=accts.get(s.account_id) if s.account_id else None,
                rhythm=s.rhythm,  # type: ignore[arg-type]
                every_days=s.every_days,
                day_of_month=s.day_of_month,
                rhythm_label=rec.rhythm_label(s),
                amount_paise=s.amount_paise,
                amount_min_paise=s.amount_min_paise,
                amount_max_paise=s.amount_max_paise,
                varies=s.varies,
                monthly_paise=round(s.amount_paise * rec.per_month(s.rhythm, s.every_days)),
                first_paid_on=s.first_paid_on,
                last_paid_on=s.last_paid_on,
                last_amount_paise=s.last_amount_paise,
                next_due_on=s.next_due_on,
                state=rec.state_of(s, on),
                flag=s.flag,  # type: ignore[arg-type]
                continues_from_id=s.continues_from_id,
                continues_from=names.get(s.continues_from_id) if s.continues_from_id else None,
                payments=counts.get(s.id, 0),
                payee_keys=sorted(k.payee_key for k in s.keys),
            )
        )
    return out


def _get(db: Session, series_id: int) -> RecurringSeries:
    s = db.get(RecurringSeries, series_id)
    if s is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No recurring series with id {series_id}.")
    return s


def _one(db: Session, s: RecurringSeries, on: date) -> SeriesOut:
    return _series_out(db, [s], on)[0]


@router.get("/recurring")
def list_recurring(
    request: Request, db: Db, status_: Annotated[Status | None, Query(alias="status")] = None
) -> RecurringList:
    """Every series (or those with one status), and what goes out on a schedule each month."""
    on = today(request)
    q = select(RecurringSeries)
    if status_ is not None:
        q = q.where(RecurringSeries.status == status_)
    rows = list(db.scalars(q.order_by(RecurringSeries.next_due_on, RecurringSeries.id)))
    out = _series_out(db, rows, on)
    live = [s for s in out if s.status == "active"]
    by_kind = []
    for k in rec.KIND_ORDER:
        mine = [s for s in live if s.kind == k]
        if mine:
            by_kind.append(
                KindTotal(
                    kind=k,
                    label=rec.KIND_LABELS[k],
                    monthly_paise=sum(s.monthly_paise for s in mine),
                    series=len(mine),
                )
            )
    meta = db.get(AppMeta, rec.DETECTED_META)
    return RecurringList(
        series=out,
        monthly_out_paise=sum(s.monthly_paise for s in live if s.direction == "out"),
        monthly_in_paise=sum(s.monthly_paise for s in live if s.direction == "in"),
        by_kind=by_kind,
        detected_at=meta.value if meta is not None else None,
    )


class DetectOut(BaseModel):
    suggestions: int
    running: int
    stopped: int
    continues: int
    skipped_dismissed: int
    by_rhythm: dict[str, int]
    by_kind: dict[str, int]
    matched: int
    text: str


@router.post("/recurring/detect")
def detect_recurring(request: Request, db: Db, dry_run: bool = False) -> DetectOut:
    """Look for recurring payments. Confirmed series pick up new payments first; then the
    suggestions are found again (dismissed ones stay dismissed). `dry_run` writes nothing."""
    on = today(request)
    m = rec.match(db, on) if not dry_run else rec.MatchResult()
    r = rec.detect(db, on, dry_run=dry_run)
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return DetectOut(
        suggestions=r.suggestions,
        running=r.running,
        stopped=r.stopped,
        continues=r.continues,
        skipped_dismissed=r.skipped_dismissed,
        by_rhythm=r.by_rhythm,
        by_kind=r.by_kind,
        matched=m.matched,
        text=r.text(),
    )


class ConfirmIn(BaseModel):
    category_id: int | None = Field(
        default=None, description="File the series under this category."
    )
    move_rows: bool = Field(
        default=False,
        description="Also move its payments (not ones you sorted yourself), and future ones, "
        "to that category: a rule on payee and amount.",
    )
    name: str | None = Field(default=None, min_length=1, max_length=100)
    kind: KindIn | None = None


class ConfirmOut(BaseModel):
    series: SeriesOut
    moved: int


def _problem(exc: rec.RecurringProblem) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, str(exc))


@router.post("/recurring/{series_id}/confirm")
def confirm_recurring(series_id: int, body: ConfirmIn, request: Request, db: Db) -> ConfirmOut:
    s = _get(db, series_id)
    on = today(request)
    try:
        moved = rec.confirm(
            db,
            s,
            on,
            category_id=body.category_id,
            move_rows=body.move_rows,
            own_name=own_name(request, db) if body.move_rows else None,
        )
    except rec.RecurringProblem as exc:
        raise _problem(exc) from exc
    if body.name:
        s.name = body.name.strip()
    if body.kind:
        s.kind = body.kind
    rec.match_series(db, s, on, rec.MatchResult())
    db.commit()
    return ConfirmOut(series=_one(db, s, on), moved=moved)


@router.post("/recurring/{series_id}/dismiss")
def dismiss_recurring(series_id: int, request: Request, db: Db) -> SeriesOut:
    s = _get(db, series_id)
    rec.dismiss(db, s)
    db.commit()
    return _one(db, s, today(request))


@router.post("/recurring/{series_id}/end")
def end_recurring(series_id: int, request: Request, db: Db) -> SeriesOut:
    s = _get(db, series_id)
    try:
        rec.end(db, s)
    except rec.RecurringProblem as exc:
        raise _problem(exc) from exc
    db.commit()
    return _one(db, s, today(request))


@router.post("/recurring/{series_id}/reopen")
def reopen_recurring(series_id: int, request: Request, db: Db) -> SeriesOut:
    s = _get(db, series_id)
    on = today(request)
    try:
        rec.reopen(db, s, on)
    except rec.RecurringProblem as exc:
        raise _problem(exc) from exc
    db.commit()
    return _one(db, s, on)


class SeriesPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    kind: KindIn | None = None
    amount_paise: int | None = Field(default=None, gt=0)
    varies: bool | None = None
    amount_min_paise: int | None = Field(default=None, gt=0)
    amount_max_paise: int | None = Field(default=None, gt=0)
    rhythm: RhythmIn | None = None
    every_days: int | None = Field(default=None, ge=2, le=400)
    day_of_month: int | None = Field(default=None, ge=1, le=31)
    next_due_on: date | None = None
    category_id: int | None = None
    clear_flag: bool = Field(
        default=False,
        description="Seen it: drops the flag. For 'continues' it means they are not the same "
        "and it isn't asked again.",
    )


@router.patch("/recurring/{series_id}")
def update_recurring(series_id: int, body: SeriesPatch, request: Request, db: Db) -> SeriesOut:
    s = _get(db, series_id)
    given = body.model_fields_set
    if body.name is not None:
        s.name = body.name.strip()
    if body.kind is not None:
        s.kind = body.kind
    if "category_id" in given:
        if body.category_id is not None and db.get(Category, body.category_id) is None:
            raise HTTPException(422, "Unknown category.")
        s.category_id = body.category_id
    if body.rhythm is not None:
        if body.rhythm == "days" and not (body.every_days or s.every_days):
            raise HTTPException(422, "Say every how many days.")
        s.rhythm = body.rhythm
        s.every_days = (body.every_days or s.every_days) if body.rhythm == "days" else None
    elif body.every_days is not None and s.rhythm == "days":
        s.every_days = body.every_days
    if "day_of_month" in given:
        s.day_of_month = body.day_of_month
    if body.varies is not None:
        s.varies = body.varies
    if body.amount_paise is not None:
        s.amount_paise = body.amount_paise
        if not s.varies:
            s.amount_min_paise = min(s.amount_min_paise, body.amount_paise)
            s.amount_max_paise = max(s.amount_max_paise, body.amount_paise)
    if body.amount_min_paise is not None:
        s.amount_min_paise = body.amount_min_paise
    if body.amount_max_paise is not None:
        s.amount_max_paise = body.amount_max_paise
    if s.amount_min_paise > s.amount_max_paise:
        raise HTTPException(422, "The smallest amount is above the largest.")
    if body.next_due_on is not None:
        s.next_due_on = body.next_due_on
    if body.clear_flag:
        s.flag = None
    db.commit()
    return _one(db, s, today(request))


class JoinIn(BaseModel):
    other_id: int = Field(description="The series that becomes part of this one.")
    chain: bool = Field(
        default=True, description="Also take any earlier series it was itself continuing."
    )


class JoinOut(BaseModel):
    series: SeriesOut
    joined: int


@router.post("/recurring/{series_id}/join")
def join_recurring(series_id: int, body: JoinIn, request: Request, db: Db) -> JoinOut:
    """'Yes, it's the same thing under a new payee': one series, with the whole history."""
    s = _get(db, series_id)
    other = _get(db, body.other_id)
    try:
        n = rec.join(db, s, other, chain=body.chain)
    except rec.RecurringProblem as exc:
        raise _problem(exc) from exc
    on = today(request)
    rec.match_series(db, s, on, rec.MatchResult())
    db.commit()
    return JoinOut(series=_one(db, s, on), joined=n)


class Payment(BaseModel):
    id: int
    posted_on: date
    amount_paise: int
    account: str
    payee: str | None
    description: str


class Payments(BaseModel):
    series: SeriesOut
    payments: list[Payment]
    expected: list[date] = Field(description="The next few dates it's expected on.")


@router.delete("/recurring/{series_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_recurring(series_id: int, db: Db) -> None:
    """Forget a series completely; its payments stay in the ledger, unlinked."""
    s = _get(db, series_id)
    rec.dismiss(db, s)
    db.delete(s)
    db.commit()


@router.get("/recurring/{series_id}/payments")
def series_payments(series_id: int, request: Request, db: Db) -> Payments:
    s = _get(db, series_id)
    rows = db.execute(
        select(Transaction, Account.name)
        .join(Account, Transaction.account_id == Account.id)
        .where(Transaction.recurring_id == s.id)
        .order_by(Transaction.posted_on.desc(), Transaction.id.desc())
    ).all()
    expected: list[date] = []
    if s.next_due_on is not None and s.status in ("active", "suggested"):
        b = rec.beat_of(s.rhythm, s.every_days)
        d = s.next_due_on
        for _ in range(3):
            expected.append(d)
            d = rec.advance(b, s.day_of_month, d)
    return Payments(
        series=_one(db, s, today(request)),
        payments=[
            Payment(
                id=t.id,
                posted_on=t.posted_on,
                amount_paise=t.amount_paise,
                account=acct,
                payee=t.payee,
                description=t.description,
            )
            for t, acct in rows
        ],
        expected=expected,
    )


# --- what's due ----------------------------------------------------------------------------------


@router.get("/upcoming")
def get_upcoming(
    request: Request, db: Db, days: Annotated[int, Query(ge=1, le=120)] = 30
) -> rec.Upcoming:
    """Recurring payments due in the next `days` (and any late), and card bills, with totals."""
    return rec.upcoming(db, today(request), days)


@router.get("/cards/dues")
def get_card_dues(request: Request, db: Db) -> list[rec.CardDue]:
    """Every card's latest bill and whether it's paid."""
    return rec.card_dues(db, today(request))
