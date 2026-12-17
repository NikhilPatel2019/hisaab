"""Ledger HTTP API: accounts, categories, transactions, snapshots, imports, dashboard, backup."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Annotated, Any, ClassVar, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.orm import Session

from hisaab.api import require_user
from hisaab.db import get_session
from hisaab.ledger import balances, csvimport, rules
from hisaab.ledger.backup import export_all, ledger_is_empty
from hisaab.ledger.demo import load_demo, remove_demo
from hisaab.ledger.payee import clean
from hisaab.models import (
    ACCOUNT_KINDS,
    CATEGORY_KINDS,
    LIABILITY_KINDS,
    Account,
    BalanceSnapshot,
    Category,
    ImportBatch,
    RecurringSeries,
    Rule,
    Transaction,
)
from hisaab.secretstore import SecretBox

router = APIRouter(prefix="/api", dependencies=[Depends(require_user)])
Db = Annotated[Session, Depends(get_session)]

AccountKind = Literal[
    "bank",
    "cash",
    "wallet",
    "deposit",
    "investment",
    "retirement",
    "property",
    "other_asset",
    "credit_card",
    "loan",
    "other_liability",
]
Tracking = Literal["transactions", "balance", "holdings"]
CategoryKind = Literal["expense", "income", "transfer", "investment"]
assert set(AccountKind.__args__) == set(ACCOUNT_KINDS)  # type: ignore[attr-defined]
assert set(CategoryKind.__args__) == set(CATEGORY_KINDS)  # type: ignore[attr-defined]


def today(request: Request) -> date:
    return datetime.now(ZoneInfo(request.app.state.settings.timezone)).date()


def box_of(request: Request) -> SecretBox | None:
    box: SecretBox | None = request.app.state.secret_box
    return box


def own_name(request: Request, db: Session) -> str | None:
    return rules.own_name_of(db, box_of(request))


def _get(db: Session, model: type[Any], id_: int, what: str) -> Any:
    obj = db.get(model, id_)
    if obj is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No {what} with id {id_}.")
    return obj


class _Patch(BaseModel):
    """PATCH bodies: leave a field out to keep it; null is only allowed where it means 'clear'."""

    not_null: ClassVar[tuple[str, ...]] = ()

    @model_validator(mode="after")
    def _no_nulls(self) -> _Patch:
        for name in self.not_null:
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} can't be empty")
        return self


# --- accounts -------------------------------------------------------------------------------


class AccountIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    kind: AccountKind
    tracking: Tracking = "transactions"
    institution: str | None = Field(default=None, max_length=100)
    mask: str | None = Field(default=None, max_length=8)
    opening_balance_paise: int = 0
    notes: str | None = None

    @field_validator("name")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


class AccountPatch(_Patch):
    not_null = ("name", "opening_balance_paise", "archived")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    institution: str | None = Field(default=None, max_length=100)
    mask: str | None = Field(default=None, max_length=8)
    opening_balance_paise: int | None = None
    archived: bool | None = None
    notes: str | None = None


class AccountOut(BaseModel):
    id: int
    name: str
    kind: AccountKind
    tracking: Tracking
    institution: str | None
    mask: str | None
    opening_balance_paise: int
    archived: bool
    is_demo: bool
    is_liability: bool
    notes: str | None
    balance_paise: int
    transactions: int
    last_activity: date | None


def _account_out(db: Session, a: Account, on: date, bal: dict[int, int]) -> AccountOut:
    count, last_txn = db.execute(
        select(func.count(Transaction.id), func.max(Transaction.posted_on)).where(
            Transaction.account_id == a.id
        )
    ).one()
    last_snap = db.scalar(
        select(func.max(BalanceSnapshot.as_of)).where(BalanceSnapshot.account_id == a.id)
    )
    last = max((d for d in (last_txn, last_snap) if d), default=None)
    return AccountOut(
        id=a.id,
        name=a.name,
        kind=a.kind,  # type: ignore[arg-type]
        tracking=a.tracking,  # type: ignore[arg-type]
        institution=a.institution,
        mask=a.mask,
        opening_balance_paise=a.opening_balance_paise,
        archived=a.archived,
        is_demo=a.is_demo,
        is_liability=a.kind in LIABILITY_KINDS,
        notes=a.notes,
        balance_paise=bal.get(a.id, 0),
        transactions=int(count),
        last_activity=last,
    )


@router.get("/accounts")
def list_accounts(request: Request, db: Db) -> list[AccountOut]:
    on = today(request)
    bal = balances.balances_on(db, on)
    rows = db.scalars(select(Account).order_by(Account.archived, Account.kind, Account.name))
    return [_account_out(db, a, on, bal) for a in rows]


@router.post("/accounts", status_code=status.HTTP_201_CREATED)
def create_account(body: AccountIn, request: Request, db: Db) -> AccountOut:
    a = Account(**body.model_dump())
    db.add(a)
    db.commit()
    on = today(request)
    return _account_out(db, a, on, balances.balances_on(db, on))


@router.get("/accounts/{account_id}")
def get_account(account_id: int, request: Request, db: Db) -> AccountOut:
    a = _get(db, Account, account_id, "account")
    on = today(request)
    return _account_out(db, a, on, balances.balances_on(db, on))


@router.patch("/accounts/{account_id}")
def update_account(account_id: int, body: AccountPatch, request: Request, db: Db) -> AccountOut:
    a = _get(db, Account, account_id, "account")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(a, k, v)
    db.commit()
    on = today(request)
    return _account_out(db, a, on, balances.balances_on(db, on))


@router.delete("/accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_account(account_id: int, db: Db, force: bool = False) -> None:
    a = _get(db, Account, account_id, "account")
    used = db.scalar(select(func.count()).where(Transaction.account_id == a.id)) or 0
    used += db.scalar(select(func.count()).where(BalanceSnapshot.account_id == a.id)) or 0
    if used and not force:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"This account has {used} entries. Archive it instead, or delete with force.",
        )
    db.delete(a)
    db.commit()


# --- categories -----------------------------------------------------------------------------


class CategoryOut(BaseModel):
    id: int
    name: str
    kind: CategoryKind
    parent_id: int | None
    group_name: str | None
    hidden: bool
    transactions: int
    rules: int


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    kind: CategoryKind
    group_name: str | None = Field(default=None, max_length=40)


class CategoryPatch(_Patch):
    not_null = ("name", "hidden")
    name: str | None = Field(default=None, min_length=1, max_length=60)
    group_name: str | None = Field(default=None, max_length=40)
    hidden: bool | None = None


class MergeIn(BaseModel):
    into_id: int


def _category_out(db: Session, c: Category) -> CategoryOut:
    return _categories_out(db, [c])[0]


def _categories_out(db: Session, cats: list[Category]) -> list[CategoryOut]:
    txns = dict(
        db.execute(
            select(Transaction.category_id, func.count())
            .where(Transaction.category_id.is_not(None))
            .group_by(Transaction.category_id)
        ).all()
    )
    used = dict(db.execute(select(Rule.category_id, func.count()).group_by(Rule.category_id)).all())
    return [
        CategoryOut(
            id=c.id,
            name=c.name,
            kind=c.kind,  # type: ignore[arg-type]
            parent_id=c.parent_id,
            group_name=c.group_name,
            hidden=bool(c.hidden),
            transactions=int(txns.get(c.id, 0)),
            rules=int(used.get(c.id, 0)),
        )
        for c in cats
    ]


@router.get("/categories")
def list_categories(db: Db) -> list[CategoryOut]:
    return _categories_out(
        db, list(db.scalars(select(Category).order_by(Category.kind, Category.name)))
    )


@router.post("/categories", status_code=status.HTTP_201_CREATED)
def create_category(body: CategoryIn, db: Db) -> CategoryOut:
    name = body.name.strip()
    if db.scalar(select(Category).where(Category.kind == body.kind, Category.name == name)):
        raise HTTPException(status.HTTP_409_CONFLICT, "That category already exists.")
    group = (body.group_name or "").strip() or None
    c = Category(name=name, kind=body.kind, group_name=group, hidden=False)
    db.add(c)
    db.commit()
    return _category_out(db, c)


@router.patch("/categories/{category_id}")
def update_category(category_id: int, body: CategoryPatch, db: Db) -> CategoryOut:
    c: Category = _get(db, Category, category_id, "category")
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes:
        name = changes["name"].strip()
        clash = db.scalar(
            select(Category).where(
                Category.kind == c.kind, Category.name == name, Category.id != c.id
            )
        )
        if clash is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "Another category has that name. Merge them instead."
            )
        c.name = name
    if "group_name" in changes:
        c.group_name = (changes["group_name"] or "").strip() or None
    if "hidden" in changes:
        c.hidden = changes["hidden"]
    db.commit()
    return _category_out(db, c)


@router.post("/categories/{category_id}/merge")
def merge_category(category_id: int, body: MergeIn, db: Db) -> CategoryOut:
    """Move every row and rule of this category into another one, then remove this one."""
    src: Category = _get(db, Category, category_id, "category")
    dst: Category = _get(db, Category, body.into_id, "category")
    if src.id == dst.id:
        raise HTTPException(422, "Pick a different category to merge into.")
    if src.kind != dst.kind:
        raise HTTPException(422, "Only categories of the same kind can be merged.")
    db.execute(
        update(Transaction).where(Transaction.category_id == src.id).values(category_id=dst.id)
    )
    db.execute(update(Rule).where(Rule.category_id == src.id).values(category_id=dst.id))
    db.delete(src)
    db.commit()
    return _category_out(db, dst)


# --- transactions ---------------------------------------------------------------------------


class TxnOut(BaseModel):
    id: int
    account_id: int
    account: str
    posted_on: date
    amount_paise: int
    description: str
    payee: str | None
    reference: str | None
    category_id: int | None
    category: str | None
    category_kind: CategoryKind | None
    notes: str | None
    source: str
    import_id: int | None
    category_source: Literal["manual", "rule", "transfer"] | None = None
    rule_id: int | None = None
    why: str | None = Field(default=None, description="Why the row has its category.")
    transfer_peer_id: int | None = None
    peer_account: str | None = None
    payee_key: str | None = None
    # The recurring payment (confirmed, or ended) this row is a payment of.
    recurring_id: int | None = None
    recurring: str | None = None
    # Only in the answer to a category change: rows from the same payee "also the others"
    # would sort, and (after make_rule) how many it did.
    others_same_payee: int | None = None
    learned: int | None = None


class TxnPage(BaseModel):
    items: list[TxnOut]
    total: int
    sum_paise: int


class TxnIn(BaseModel):
    account_id: int
    posted_on: date
    amount_paise: int = Field(description="Negative = money out of this account.")
    description: str = Field(min_length=1, max_length=500)
    payee: str | None = Field(default=None, max_length=200)
    category_id: int | None = None
    notes: str | None = None


class TxnPatch(_Patch):
    not_null = ("posted_on", "amount_paise", "description")
    posted_on: date | None = None
    amount_paise: int | None = None
    description: str | None = Field(default=None, min_length=1, max_length=500)
    payee: str | None = Field(default=None, max_length=200)
    category_id: int | None = None
    notes: str | None = None
    make_rule: bool | None = Field(
        default=None,
        description="Also sort the other rows from this payee, and future ones, the same way.",
    )


def _txn_query() -> Any:
    return (
        select(Transaction, Account.name, Category.name, Category.kind)
        .join(Account, Transaction.account_id == Account.id)
        .outerjoin(Category, Transaction.category_id == Category.id)
    )


class _Why:
    """Rule labels and the accounts of transfer halves, for a page of rows."""

    def __init__(self, db: Session, txns: list[Transaction]) -> None:
        rule_ids = {t.rule_id for t in txns if t.rule_id is not None}
        self.rules = (
            {
                r.id: rules.rule_label(r)
                for r in db.scalars(select(Rule).where(Rule.id.in_(rule_ids)))
            }
            if rule_ids
            else {}
        )
        series_ids = {t.recurring_id for t in txns if t.recurring_id is not None}
        self.series: dict[int, str] = (
            {
                i: name
                for i, name in db.execute(
                    select(RecurringSeries.id, RecurringSeries.name).where(
                        RecurringSeries.id.in_(series_ids),
                        RecurringSeries.status.in_(("active", "ended")),
                    )
                )
            }
            if series_ids
            else {}
        )
        peer_ids = {t.transfer_peer_id for t in txns if t.transfer_peer_id not in (None, t.id)}
        self.peers: dict[int, str] = (
            {
                i: name
                for i, name in db.execute(
                    select(Transaction.id, Account.name)
                    .join(Account, Transaction.account_id == Account.id)
                    .where(Transaction.id.in_(peer_ids))
                )
            }
            if peer_ids
            else {}
        )

    def of(self, t: Transaction) -> tuple[str | None, int | None, str | None]:
        peer = t.transfer_peer_id if t.transfer_peer_id != t.id else None
        peer_account = self.peers.get(peer) if peer is not None else None
        if t.category_source == "manual":
            return "You", peer, peer_account
        if t.category_source == "transfer":
            return (
                (f"Transfer → {peer_account}" if peer_account else "Transfer"),
                peer,
                peer_account,
            )
        if t.category_source == "rule":
            return self.rules.get(t.rule_id or 0, "A rule"), peer, peer_account
        return None, peer, peer_account


def _txn_out(
    t: Transaction, account: str, cat: str | None, kind: str | None, why: _Why | None = None
) -> TxnOut:
    reason, peer, peer_account = why.of(t) if why is not None else (None, None, None)
    series = why.series.get(t.recurring_id) if why is not None and t.recurring_id else None
    return TxnOut(
        id=t.id,
        account_id=t.account_id,
        account=account,
        posted_on=t.posted_on,
        amount_paise=t.amount_paise,
        description=t.description,
        payee=t.payee,
        reference=t.reference,
        category_id=t.category_id,
        category=cat,
        category_kind=kind,  # type: ignore[arg-type]
        notes=t.notes,
        source=t.source,
        import_id=t.import_id,
        category_source=t.category_source,  # type: ignore[arg-type]
        rule_id=t.rule_id,
        why=reason,
        transfer_peer_id=peer,
        peer_account=peer_account,
        payee_key=t.payee_key or None,
        recurring_id=t.recurring_id if series is not None else None,
        recurring=series,
    )


@router.get("/transactions")
def list_transactions(
    db: Db,
    account_id: int | None = None,
    category_id: int | None = None,
    uncategorised: bool = False,
    q: Annotated[str | None, Query(max_length=100)] = None,
    date_from: date | None = None,
    date_to: date | None = None,
    group: Annotated[str | None, Query(max_length=40)] = None,
    payee_key: Annotated[str | None, Query(max_length=12)] = None,
    direction: Literal["in", "out"] | None = None,
    spending: Annotated[
        bool, Query(description="Only rows that count as spending (M6/M7's meaning).")
    ] = False,
    recurring_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TxnPage:
    filters: list[Any] = []
    if group is not None:
        filters.append(
            Transaction.category_id.in_(
                select(Category.id).where(
                    Category.kind == "expense",
                    or_(Category.group_name == group, Category.group_name.is_(None))
                    if group == "Other"
                    else Category.group_name == group,
                )
            )
        )
    if payee_key is not None:
        filters.append(Transaction.payee_key == payee_key)
    if direction == "out":
        filters.append(Transaction.amount_paise < 0)
    elif direction == "in":
        filters.append(Transaction.amount_paise > 0)
    if spending:
        filters.append(
            or_(
                Transaction.category_id.in_(select(Category.id).where(Category.kind == "expense")),
                and_(Transaction.category_id.is_(None), Transaction.amount_paise < 0),
            )
        )
    if recurring_id is not None:
        filters.append(Transaction.recurring_id == recurring_id)
    if account_id is not None:
        filters.append(Transaction.account_id == account_id)
    if category_id is not None:
        filters.append(Transaction.category_id == category_id)
    if uncategorised:
        filters.append(Transaction.category_id.is_(None))
    if q:
        needle = q.lower()  # matched literally: % and _ are not wildcards here
        filters.append(
            or_(
                func.lower(Transaction.description).contains(needle, autoescape=True),
                func.lower(func.coalesce(Transaction.payee, "")).contains(needle, autoescape=True),
                func.lower(func.coalesce(Transaction.notes, "")).contains(needle, autoescape=True),
            )
        )
    if date_from:
        filters.append(Transaction.posted_on >= date_from)
    if date_to:
        filters.append(Transaction.posted_on <= date_to)

    total, total_sum = db.execute(
        select(func.count(Transaction.id), func.coalesce(func.sum(Transaction.amount_paise), 0))
        .select_from(Transaction)
        .where(*filters)
    ).one()
    rows = db.execute(
        _txn_query()
        .where(*filters)
        .order_by(Transaction.posted_on.desc(), Transaction.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    why = _Why(db, [r[0] for r in rows])
    return TxnPage(
        items=[_txn_out(r[0], r[1], r[2], r[3], why=why) for r in rows],
        total=int(total),
        sum_paise=int(total_sum),
    )


def _check_category(db: Session, category_id: int | None) -> None:
    if category_id is not None and db.get(Category, category_id) is None:
        raise HTTPException(422, "Unknown category.")


def _one_txn(db: Session, txn_id: int) -> TxnOut:
    row = db.execute(_txn_query().where(Transaction.id == txn_id)).one()
    return _txn_out(row[0], row[1], row[2], row[3], why=_Why(db, [row[0]]))


@router.post("/transactions", status_code=status.HTTP_201_CREATED)
def create_transaction(body: TxnIn, request: Request, db: Db) -> TxnOut:
    account = _get(db, Account, body.account_id, "account")
    if account.tracking != "transactions":
        raise HTTPException(
            422,
            "This account is tracked by value, not transactions. Add a balance update instead."
            if account.tracking == "balance"
            else "This account's value comes from your CAS and market prices.",
        )
    _check_category(db, body.category_id)
    cp = clean(body.description)
    t = Transaction(
        **body.model_dump(exclude={"payee"}),
        payee=body.payee or cp.payee,
        payee_key=cp.key or "",
        upi_remark=cp.remark,
        category_source="manual" if body.category_id is not None else None,
        source="manual",
    )
    db.add(t)
    db.flush()
    if t.category_source is None:
        rules.sort_new(db, [t.id], box_of(request))
    db.commit()
    return _one_txn(db, t.id)


@router.patch("/transactions/{txn_id}")
def update_transaction(txn_id: int, body: TxnPatch, request: Request, db: Db) -> TxnOut:
    """A category you set is yours: no rule changes it. With make_rule, the other rows from
    the same payee (the same way round) and future ones get it too, by a rule you can see."""
    t: Transaction = _get(db, Transaction, txn_id, "transaction")
    changes = body.model_dump(exclude_unset=True, exclude={"make_rule"})
    if "category_id" in changes:
        _check_category(db, changes["category_id"])
    for k, v in changes.items():
        setattr(t, k, v)
    if "category_id" in changes:
        t.category_source, t.rule_id = "manual", None
    if "description" in changes:
        cp = clean(t.description)
        t.payee_key, t.upi_remark = cp.key or "", cp.remark
    db.flush()
    others = learned = None
    if body.make_rule:
        if t.category_id is None:
            raise HTTPException(422, "Pick a category first.")
        try:
            _rule, res = rules.learn(db, t, t.category_id, own_name(request, db))
        except rules.RuleProblem as exc:
            raise HTTPException(422, str(exc)) from exc
        learned = res.changed
    elif "category_id" in changes and t.category_id is not None:
        others = rules.others_like(db, t)
    db.commit()
    out = _one_txn(db, t.id)
    out.others_same_payee, out.learned = others, learned
    return out


@router.delete("/transactions/{txn_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_transaction(txn_id: int, request: Request, db: Db) -> None:
    t = _get(db, Transaction, txn_id, "transaction")
    released = rules.release_peers(db, [t.id])
    db.delete(t)
    db.flush()
    rules.apply(db, own_name=own_name(request, db), ids=released)
    db.commit()


class PairIn(BaseModel):
    other_id: int


@router.post("/transactions/{txn_id}/pair")
def pair_transactions(txn_id: int, body: PairIn, db: Db) -> TxnOut:
    """These two rows are one transfer between your accounts."""
    a = _get(db, Transaction, txn_id, "transaction")
    b = _get(db, Transaction, body.other_id, "transaction")
    try:
        rules.pair(db, a, b)
    except rules.RuleProblem as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return _one_txn(db, a.id)


@router.delete("/transactions/{txn_id}/pair")
def unpair_transactions(txn_id: int, request: Request, db: Db) -> TxnOut:
    """Not a transfer after all: both halves are sorted by the rules again, and aren't paired
    again by themselves."""
    t = _get(db, Transaction, txn_id, "transaction")
    if t.transfer_peer_id in (None, t.id):
        raise HTTPException(422, "This row isn't paired.")
    rules.unpair(db, t, own_name(request, db))
    db.commit()
    return _one_txn(db, t.id)


# --- sorting by payee -----------------------------------------------------------------------


class GroupRow(BaseModel):
    id: int
    posted_on: date
    amount_paise: int
    account: str
    description: str
    upi_remark: str | None


class SeenAs(BaseModel):
    category: str
    count: int


class UnsortedGroup(BaseModel):
    payee_key: str
    direction: Literal["in", "out"]
    payee: str | None
    count: int
    total_paise: int
    sample: str
    last_on: date
    accounts: list[str]
    first_on: date
    smallest_paise: int = Field(description="Smallest single amount, as a positive number.")
    largest_paise: int = Field(description="Largest single amount, as a positive number.")
    names: list[str] = Field(description="Every way the payee's name is written, most used first.")
    upi_ids: list[str] = Field(description="UPI ids (name@bank) seen in the narrations.")
    remarks: list[str] = Field(description="UPI remarks, most used first.")
    recent: list[GroupRow] = Field(description="The latest rows, newest first.")
    other_way: int = Field(description="Unsorted rows from this payee the other way round.")
    seen_as: list[SeenAs] = Field(
        description="Where rows from this payee that are already sorted went, either way round."
    )


class UnsortedGroups(BaseModel):
    rows_total: int
    rows_unsorted: int
    groups_total: int
    groups: list[UnsortedGroup]


@router.get("/transactions/unsorted-groups")
def unsorted_groups(db: Db, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> UnsortedGroups:
    """Rows not sorted yet, grouped by payee (the same way round), biggest group first."""
    rules.fill_keys(db)
    db.commit()
    direction = case((Transaction.amount_paise < 0, "out"), else_="in")
    unsorted = Transaction.category_id.is_(None)
    total = db.scalar(select(func.count()).select_from(Transaction)) or 0
    left = db.scalar(select(func.count()).select_from(Transaction).where(unsorted)) or 0
    grouped = db.execute(
        select(
            Transaction.payee_key,
            direction,
            func.count(),
            func.sum(Transaction.amount_paise),
            func.max(Transaction.posted_on),
        )
        .where(unsorted, Transaction.payee_key.is_not(None), Transaction.payee_key != "")
        .group_by(Transaction.payee_key, direction)
        .order_by(func.count().desc(), func.sum(Transaction.amount_paise))
    ).all()
    groups = []
    for key, way, n, amount, last in grouped[:limit]:
        groups.append(_group_detail(db, key, way, int(n), int(amount or 0), last))
    return UnsortedGroups(
        rows_total=int(total), rows_unsorted=int(left), groups_total=len(grouped), groups=groups
    )


_UPI_ID = re.compile(r"[a-z0-9][a-z0-9._-]{1,63}@[a-z][a-z0-9]{1,30}", re.IGNORECASE)
_EMPTY_REMARK = re.compile(r"^(no remarks?|upi|na|nil|pay(ment)?( to| from)?)$", re.IGNORECASE)
RECENT_ROWS = 8


def _most_used(values: list[str | None], n: int = 5) -> list[str]:
    counts: dict[str, int] = {}
    for v in values:
        v = (v or "").strip()
        if v:
            counts[v] = counts.get(v, 0) + 1
    return [v for v, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]


def _group_detail(
    db: Session, key: str, way: str, n: int, amount: int, last: date
) -> UnsortedGroup:
    """Everything that helps decide one payee's category: what its rows look like, and where
    rows from the same payee that are already sorted went."""
    unsorted = Transaction.category_id.is_(None)
    out = Transaction.amount_paise < 0
    sign = out if way == "out" else ~out
    rows = db.execute(
        select(Transaction, Account.name)
        .join(Account, Transaction.account_id == Account.id)
        .where(unsorted, Transaction.payee_key == key, sign)
        .order_by(Transaction.posted_on.desc(), Transaction.id.desc())
    ).all()
    txns = [t for t, _ in rows]
    sizes = [abs(t.amount_paise) for t in txns]
    upi_ids = _most_used(
        [m.group(0).lower() for t in txns for m in _UPI_ID.finditer(t.description)]
    )
    other_way = db.scalar(
        select(func.count())
        .select_from(Transaction)
        .where(unsorted, Transaction.payee_key == key, ~sign)
    )
    seen = db.execute(
        select(Category.name, func.count())
        .join(Transaction, Transaction.category_id == Category.id)
        .where(Transaction.payee_key == key)
        .group_by(Category.name)
        .order_by(func.count().desc(), Category.name)
    ).all()
    latest = txns[0]
    return UnsortedGroup(
        payee_key=key,
        direction="out" if way == "out" else "in",
        payee=latest.payee,
        count=n,
        total_paise=amount,
        sample=latest.description,
        last_on=last,
        accounts=sorted({name for _, name in rows}),
        first_on=min(t.posted_on for t in txns),
        smallest_paise=min(sizes),
        largest_paise=max(sizes),
        names=_most_used([t.payee for t in txns]),
        upi_ids=upi_ids,
        remarks=_most_used(
            [t.upi_remark for t in txns if not _EMPTY_REMARK.match((t.upi_remark or "").strip())]
        ),
        recent=[
            GroupRow(
                id=t.id,
                posted_on=t.posted_on,
                amount_paise=t.amount_paise,
                account=name,
                description=t.description,
                upi_remark=t.upi_remark,
            )
            for t, name in rows[:RECENT_ROWS]
        ],
        other_way=int(other_way or 0),
        seen_as=[SeenAs(category=c, count=int(k)) for c, k in seen],
    )


class SortGroupIn(BaseModel):
    payee_key: str = Field(min_length=1, max_length=12)
    direction: Literal["in", "out"]
    category_id: int


class SortGroupOut(BaseModel):
    sorted: int
    rule_id: int
    rule: str


@router.post("/transactions/sort-group")
def sort_group(body: SortGroupIn, request: Request, db: Db) -> SortGroupOut:
    """Pick a category for every unsorted row from this payee, and make a rule for future ones."""
    _check_category(db, body.category_id)
    sign = (
        Transaction.amount_paise < 0 if body.direction == "out" else Transaction.amount_paise >= 0
    )
    group = select(Transaction).where(
        Transaction.category_id.is_(None), Transaction.payee_key == body.payee_key, sign
    )
    latest = db.scalar(group.order_by(Transaction.posted_on.desc(), Transaction.id.desc()))
    if latest is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Nothing left to sort from this payee.")
    try:
        rule, _res = rules.learn(db, latest, body.category_id, own_name(request, db))
    except rules.RuleProblem as exc:
        raise HTTPException(422, str(exc)) from exc
    # Rows the rule didn't reach (this one, ones you cleared by hand) are yours to sort here.
    for t in db.scalars(group):
        t.category_id, t.category_source, t.rule_id = body.category_id, "rule", rule.id
    db.flush()
    n = db.scalar(
        select(func.count()).select_from(Transaction).where(Transaction.rule_id == rule.id)
    )
    db.commit()
    return SortGroupOut(sorted=int(n or 0), rule_id=rule.id, rule=rules.rule_label(rule))


# --- balance snapshots ----------------------------------------------------------------------


class SnapshotIn(BaseModel):
    as_of: date
    balance_paise: int
    note: str | None = Field(default=None, max_length=200)


class SnapshotOut(BaseModel):
    id: int
    as_of: date
    balance_paise: int
    note: str | None
    source: str
    ledger_paise: int | None = Field(
        description="For transaction-tracked accounts: what hisaab works out for that day."
    )


@router.get("/accounts/{account_id}/snapshots")
def list_snapshots(account_id: int, db: Db) -> list[SnapshotOut]:
    a = _get(db, Account, account_id, "account")
    out = []
    for s in db.scalars(
        select(BalanceSnapshot)
        .where(BalanceSnapshot.account_id == a.id)
        .order_by(BalanceSnapshot.as_of.desc())
    ):
        ledger = balances.ledger_balance(db, a, s.as_of) if a.tracking == "transactions" else None
        out.append(
            SnapshotOut(
                id=s.id,
                as_of=s.as_of,
                balance_paise=s.balance_paise,
                note=s.note,
                source=s.source,
                ledger_paise=ledger,
            )
        )
    return out


@router.post("/accounts/{account_id}/snapshots", status_code=status.HTTP_201_CREATED)
def upsert_snapshot(account_id: int, body: SnapshotIn, db: Db) -> SnapshotOut:
    a = _get(db, Account, account_id, "account")
    s = db.scalar(
        select(BalanceSnapshot).where(
            BalanceSnapshot.account_id == a.id, BalanceSnapshot.as_of == body.as_of
        )
    )
    if s is None:
        s = BalanceSnapshot(account_id=a.id, as_of=body.as_of, balance_paise=0)
        db.add(s)
    s.balance_paise = body.balance_paise
    s.note = body.note
    s.source = "manual"
    db.commit()
    ledger = balances.ledger_balance(db, a, s.as_of) if a.tracking == "transactions" else None
    return SnapshotOut(
        id=s.id,
        as_of=s.as_of,
        balance_paise=s.balance_paise,
        note=s.note,
        source=s.source,
        ledger_paise=ledger,
    )


@router.delete("/snapshots/{snapshot_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_snapshot(snapshot_id: int, db: Db) -> None:
    db.delete(_get(db, BalanceSnapshot, snapshot_id, "balance update"))
    db.commit()


# --- imports --------------------------------------------------------------------------------


class ImportRequest(BaseModel):
    account_id: int
    filename: str = Field(min_length=1, max_length=255)
    content: str = Field(max_length=csvimport.MAX_CHARS)
    mapping: csvimport.Mapping | None = None


class ImportOut(BaseModel):
    id: int
    account_id: int
    account: str
    kind: Literal["csv", "statement"]
    filename: str
    rows_added: int
    rows_duplicate: int
    rows_skipped: int
    created_at: datetime
    transactions_left: int


def _import_account(db: Session, account_id: int) -> Account:
    account: Account = _get(db, Account, account_id, "account")
    if account.tracking != "transactions":
        raise HTTPException(
            422,
            "This account is tracked by value, so it has no transactions to import.",
        )
    return account


@router.post("/imports/preview")
def preview_import(body: ImportRequest, db: Db) -> csvimport.Preview:
    account = _import_account(db, body.account_id)
    try:
        return csvimport.preview(db, account, body.content, body.mapping)
    except csvimport.ImportProblem as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/imports", status_code=status.HTTP_201_CREATED)
def run_import(body: ImportRequest, request: Request, db: Db) -> csvimport.ImportResult:
    account = _import_account(db, body.account_id)
    if body.mapping is None:
        raise HTTPException(422, "Preview first to get a mapping.")
    try:
        return csvimport.run_import(
            db, account, body.filename, body.content, body.mapping, box_of(request)
        )
    except csvimport.ImportProblem as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc


@router.get("/imports")
def list_imports(db: Db, account_id: int | None = None) -> list[ImportOut]:
    left = (
        select(Transaction.import_id, func.count().label("n"))
        .where(Transaction.import_id.is_not(None))
        .group_by(Transaction.import_id)
        .subquery()
    )
    query = (
        select(ImportBatch, Account.name, func.coalesce(left.c.n, 0))
        .join(Account, ImportBatch.account_id == Account.id)
        .outerjoin(left, left.c.import_id == ImportBatch.id)
        .order_by(ImportBatch.created_at.desc(), ImportBatch.id.desc())
    )
    if account_id is not None:
        query = query.where(ImportBatch.account_id == account_id)
    return [
        ImportOut(
            id=b.id,
            account_id=b.account_id,
            account=name,
            kind=b.kind,
            filename=b.filename,
            rows_added=b.rows_added,
            rows_duplicate=b.rows_duplicate,
            rows_skipped=b.rows_skipped,
            created_at=b.created_at,
            transactions_left=int(n),
        )
        for b, name, n in db.execute(query).all()
    ]


class UndoResult(BaseModel):
    transactions_removed: int


@router.delete("/imports/{import_id}")
def undo_import(import_id: int, db: Db) -> UndoResult:
    batch = _get(db, ImportBatch, import_id, "import")
    if batch.kind == "statement":
        from hisaab.statements.importer import undo_batch

        removed = undo_batch(db, batch)
        if removed is not None:
            return UndoResult(transactions_removed=removed)
    txns = list(db.scalars(select(Transaction).where(Transaction.import_id == batch.id)))
    released = rules.release_peers(db, [t.id for t in txns])
    for t in txns:
        db.delete(t)
    db.delete(batch)
    db.flush()
    rules.apply(db, ids=released)
    db.commit()
    return UndoResult(transactions_removed=len(txns))


# --- dashboard, backup, demo ----------------------------------------------------------------


@router.get("/dashboard")
def get_dashboard(
    request: Request, db: Db, months: Annotated[int, Query(ge=2, le=36)] = 12
) -> balances.Dashboard:
    return balances.dashboard(db, today(request), months)


@router.get("/export", response_model=None)
def export_backup(request: Request, db: Db) -> JSONResponse:
    name = f"hisaab-backup-{today(request).isoformat()}.json"
    return JSONResponse(
        export_all(db), headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )


class DemoResult(BaseModel):
    accounts: int
    transactions: int
    snapshots: int


@router.post("/demo", status_code=status.HTTP_201_CREATED)
def demo_load(request: Request, db: Db) -> DemoResult:
    if not ledger_is_empty(db):
        raise HTTPException(status.HTTP_409_CONFLICT, "Demo data only loads into an empty ledger.")
    return DemoResult(**load_demo(db, today(request)))


class DemoRemoved(BaseModel):
    accounts_removed: int


@router.delete("/demo")
def demo_remove(db: Db) -> DemoRemoved:
    return DemoRemoved(accounts_removed=remove_demo(db))
