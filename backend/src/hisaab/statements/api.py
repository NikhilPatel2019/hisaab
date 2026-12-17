"""HTTP API for bank and card statements: what each one said, and posting it into the ledger."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from hisaab.api import require_user
from hisaab.db import get_session
from hisaab.docs.api import optional_box, vault_of
from hisaab.ledger import recurring
from hisaab.ledger.api import AccountKind
from hisaab.ledger.api import today as today_of
from hisaab.models import STATEMENT_STATUSES, Account, Document, StatementImport, Transaction
from hisaab.statements import importer
from hisaab.statements.check import check
from hisaab.statements.identity import STATEMENT_KEY_PREFIXES
from hisaab.statements.words import StatementError

router = APIRouter(prefix="/api", dependencies=[Depends(require_user)])
Db = Annotated[Session, Depends(get_session)]

StatementStatus = Literal[
    "posted", "waiting", "mismatch", "needs_account", "ambiguous", "scan", "failed"
]
assert set(StatementStatus.__args__) == set(STATEMENT_STATUSES)  # type: ignore[attr-defined]


def _auto(request: Request) -> bool:
    return bool(request.app.state.settings.auto_import_statements)


def _get(db: Session, id_: int) -> StatementImport:
    si = db.get(StatementImport, id_)
    if si is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No statement with id {id_}.")
    return si


class StatementOut(BaseModel):
    id: int
    document_id: int
    filename: str | None
    account_id: int | None
    account_name: str | None
    format: str | None
    format_version: int | None
    kind: Literal["bank", "card"]
    mask: str | None
    period_start: date | None
    period_end: date | None
    opening_paise: int | None
    closing_paise: int | None
    previous_balance_paise: int | None
    total_due_paise: int | None
    minimum_due_paise: int | None
    due_date: date | None
    credit_limit_paise: int | None
    status: StatementStatus
    message: str | None
    rows_found: int
    rows_added: int
    rows_matched: int
    rows_ambiguous: int
    import_id: int | None
    created_at: datetime
    updated_at: datetime
    statement_balance_paise: int | None = Field(
        description="Posted: the balance the statement gives for its last day (a card owed < 0)."
    )
    ledger_balance_paise: int | None = Field(
        description="Posted: what the ledger says for that day now."
    )


def _out(db: Session, si: StatementImport) -> StatementOut:
    doc = db.get(Document, si.document_id)
    acct = db.get(Account, si.account_id) if si.account_id else None
    lc = importer.ledger_check(db, si)
    return StatementOut(
        id=si.id,
        document_id=si.document_id,
        filename=doc.filename if doc else None,
        account_id=si.account_id,
        account_name=acct.name if acct else None,
        format=si.format,
        format_version=si.format_version,
        kind=si.kind,  # type: ignore[arg-type]
        mask=si.mask,
        period_start=si.period_start,
        period_end=si.period_end,
        opening_paise=si.opening_paise,
        closing_paise=si.closing_paise,
        previous_balance_paise=si.previous_balance_paise,
        total_due_paise=si.total_due_paise,
        minimum_due_paise=si.minimum_due_paise,
        due_date=si.due_date,
        credit_limit_paise=si.credit_limit_paise,
        status=si.status,  # type: ignore[arg-type]
        message=si.message,
        rows_found=si.rows_found,
        rows_added=si.rows_added,
        rows_matched=si.rows_matched,
        rows_ambiguous=si.rows_ambiguous,
        import_id=si.import_id,
        created_at=si.created_at,
        updated_at=si.updated_at,
        statement_balance_paise=lc.statement_paise if lc else None,
        ledger_balance_paise=lc.ledger_paise if lc else None,
    )


class FoundAccount(BaseModel):
    account_id: int
    name: str
    institution: str | None
    kind: str
    statements: int = Field(description="Statements filed under it.")
    waiting: int = Field(description="Of those, how many still need you or aren't posted yet.")


class FoundAccounts(BaseModel):
    accounts: list[FoundAccount]
    banks: int
    unfiled: int = Field(description="Statements read but not filed under any account yet.")


@router.get("/statements/found-accounts")
def found_accounts(db: Db) -> FoundAccounts:
    """The accounts the statements themselves identified, and what was filed under each."""
    found_by = or_(*(Account.external_key.startswith(p) for p in STATEMENT_KEY_PREFIXES))
    filed = func.count(StatementImport.id)
    waiting = func.coalesce(func.sum(case((StatementImport.status != "posted", 1), else_=0)), 0)
    rows = db.execute(
        select(Account, filed, waiting)
        .outerjoin(StatementImport, StatementImport.account_id == Account.id)
        .where(found_by, Account.archived.is_(False))
        .group_by(Account.id)
        .order_by(Account.institution, Account.kind, Account.name)
    ).all()
    out = [
        FoundAccount(
            account_id=a.id,
            name=a.name,
            institution=a.institution,
            kind=a.kind,
            statements=n,
            waiting=int(w),
        )
        for a, n, w in rows
    ]
    unfiled = db.scalar(
        select(func.count(StatementImport.id)).where(StatementImport.account_id.is_(None))
    )
    return FoundAccounts(
        accounts=out,
        banks=len({a.institution for a, _, _ in rows if a.institution}),
        unfiled=unfiled or 0,
    )


@router.get("/statements")
def list_statements(
    db: Db,
    account_id: int | None = None,
    document_id: int | None = None,
    status_: Annotated[StatementStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[StatementOut]:
    q = select(StatementImport)
    if account_id is not None:
        q = q.where(StatementImport.account_id == account_id)
    if document_id is not None:
        q = q.where(StatementImport.document_id == document_id)
    if status_ is not None:
        q = q.where(StatementImport.status == status_)
    q = q.order_by(StatementImport.period_end.desc(), StatementImport.id.desc()).limit(limit)
    return [_out(db, si) for si in db.scalars(q)]


class LedgerRow(BaseModel):
    id: int
    posted_on: date
    description: str
    amount_paise: int


class StatementRowOut(BaseModel):
    n: int
    posted_on: date
    description: str
    reference: str | None
    amount_paise: int
    balance_paise: int | None
    status: Literal["new", "matched", "ambiguous", "added"]
    txn_id: int | None
    candidates: list[LedgerRow]


class CheckOut(BaseModel):
    ok: bool
    checked: bool
    message: str
    row: int | None
    diff_paise: int | None


class StatementDetail(StatementOut):
    check: CheckOut | None
    rows: list[StatementRowOut]
    unmatched: list[LedgerRow] = Field(
        description="Ledger rows in the statement's period that it doesn't have. Never deleted."
    )
    read_error: str | None


def _ledger_rows(db: Session, ids: list[int]) -> dict[int, LedgerRow]:
    if not ids:
        return {}
    return {
        t.id: LedgerRow(
            id=t.id, posted_on=t.posted_on, description=t.description, amount_paise=t.amount_paise
        )
        for t in db.scalars(select(Transaction).where(Transaction.id.in_(ids)))
    }


@router.get("/statements/{statement_id}")
def get_statement(request: Request, db: Db, statement_id: int) -> StatementDetail:
    """The statement read again from the original: its check, rows and what each one is."""
    si = _get(db, statement_id)
    base = _out(db, si).model_dump()
    doc = db.get(Document, si.document_id)
    empty = StatementDetail(**base, check=None, rows=[], unmatched=[], read_error=None)
    if doc is None:
        return empty.model_copy(update={"read_error": "The statement's document is gone."})
    try:
        s = importer.read_document(db, vault_of(request), optional_box(request), doc)
    except StatementError as exc:
        return empty.model_copy(update={"read_error": str(exc)})
    c = check(s)
    rows: list[StatementRowOut] = []
    unmatched: list[LedgerRow] = []
    ledger: dict[int, LedgerRow] = {}
    plan = importer.plan(db, si.account_id, s, si) if si.account_id else None
    if plan is not None:
        ids = [i for p in plan.rows for i in p.candidates] + plan.unmatched
        ledger = _ledger_rows(db, ids)
        unmatched = [ledger[i] for i in plan.unmatched if i in ledger]
    by_n = {p.n: p for p in plan.rows} if plan else {}
    for r in s.rows:
        p = by_n.get(r.n)
        rows.append(
            StatementRowOut(
                n=r.n,
                posted_on=r.posted_on,
                description=r.description,
                reference=r.reference,
                amount_paise=r.amount_paise,
                balance_paise=r.balance_paise,
                status=p.status if p else "new",
                txn_id=p.txn_id if p else None,
                candidates=[ledger[i] for i in p.candidates if i in ledger] if p else [],
            )
        )
    return StatementDetail(
        **base,
        check=CheckOut(
            ok=c.ok, checked=c.checked, message=c.message, row=c.row, diff_paise=c.diff_paise
        ),
        rows=rows,
        unmatched=unmatched,
        read_error=None,
    )


class Choice(BaseModel):
    row: int = Field(ge=1)
    txn_id: int | None = Field(
        default=None, description="The ledger row it is; leave out to add it as a new row."
    )


class PostBody(BaseModel):
    choices: list[Choice] = Field(default_factory=list)
    force: bool = Field(default=False, description="Post even though it doesn't add up.")


@router.post("/statements/{statement_id}/post")
def post_statement(request: Request, db: Db, statement_id: int, body: PostBody) -> StatementOut:
    si = _get(db, statement_id)
    try:
        importer.post(
            db,
            vault_of(request),
            optional_box(request),
            si,
            choices={c.row: c.txn_id for c in body.choices},
            force=body.force,
        )
    except (importer.PostError, StatementError) as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    return _out(db, si)


@router.post("/statements/{statement_id}/reread")
def reread_statement(request: Request, db: Db, statement_id: int) -> StatementOut:
    si = _get(db, statement_id)
    try:
        si = importer.reread(
            db, vault_of(request), optional_box(request), si, auto_post=_auto(request)
        )
    except importer.PostError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    return _out(db, si)


class ReadBody(BaseModel):
    document_id: int


@router.post("/statements/read")
def read_statement(request: Request, db: Db, body: ReadBody) -> StatementOut:
    """Read one filed statement now, without waiting for the nightly sync."""
    doc = db.get(Document, body.document_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No document with that id.")
    if doc.kind not in importer.DOC_KINDS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "File it as a bank or card statement first."
        )
    si = importer.import_document(
        db, vault_of(request), optional_box(request), doc, auto_post=_auto(request)
    )
    return _out(db, si)


class NewAccount(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    kind: AccountKind | None = None
    institution: str | None = Field(default=None, max_length=100)


class AccountBody(BaseModel):
    account_id: int | None = None
    create: NewAccount | None = None


@router.post("/statements/{statement_id}/account")
def set_statement_account(
    request: Request, db: Db, statement_id: int, body: AccountBody
) -> StatementOut:
    """Say which account a statement is for (or create it). Next month's is filed the same way."""
    si = _get(db, statement_id)
    if si.status == "posted":
        raise HTTPException(status.HTTP_409_CONFLICT, "Undo this statement first.")
    doc = db.get(Document, si.document_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The statement's document is gone.")
    if body.account_id is not None:
        account = db.get(Account, body.account_id)
        if account is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No account with that id.")
    elif body.create is not None:
        account = Account(
            name=body.create.name.strip(),
            kind=body.create.kind or ("credit_card" if si.kind == "card" else "bank"),
            institution=body.create.institution or doc.institution,
            mask=si.mask,
        )
        db.add(account)
        db.flush()
    else:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Pick an account, or give a new one a name."
        )
    importer.remember_account(db, doc, si, account)
    db.commit()
    si = importer.import_document(
        db, vault_of(request), optional_box(request), doc, auto_post=_auto(request)
    )
    return _out(db, si)


class UndoResult(BaseModel):
    transactions_removed: int


@router.delete("/statements/{statement_id}/import")
def undo_statement(db: Db, statement_id: int) -> UndoResult:
    si = _get(db, statement_id)
    if si.status != "posted":
        raise HTTPException(status.HTTP_409_CONFLICT, "This statement isn't in the ledger.")
    return UndoResult(transactions_removed=importer.undo(db, si))


class Dues(BaseModel):
    account_id: int
    statement_id: int | None
    period_end: date | None
    total_due_paise: int | None
    minimum_due_paise: int | None
    due_date: date | None
    credit_limit_paise: int | None
    paid_paise: int | None = Field(
        default=None, description="Payments and credits on the card since the statement date."
    )
    status: Literal["paid", "part_paid", "unpaid", "nothing_due"] | None = None
    overdue: bool = False


@router.get("/accounts/{account_id}/dues")
def account_dues(db: Db, account_id: int, request: Request) -> Dues:
    """A card's latest bill: total due, minimum due, the due date, and whether it's paid."""
    account = db.get(Account, account_id)
    if account is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No account with id {account_id}.")
    si = recurring.latest_bill(db, account_id)
    if si is None:
        return Dues(
            account_id=account_id,
            statement_id=None,
            period_end=None,
            total_due_paise=None,
            minimum_due_paise=None,
            due_date=None,
            credit_limit_paise=None,
        )
    paid = recurring.card_due(db, account, today_of(request))
    return Dues(
        account_id=account_id,
        statement_id=si.id,
        period_end=si.period_end,
        total_due_paise=si.total_due_paise,
        minimum_due_paise=si.minimum_due_paise,
        due_date=si.due_date,
        credit_limit_paise=si.credit_limit_paise,
        paid_paise=paid.paid_paise if paid else None,
        status=paid.status if paid else None,
        overdue=paid.overdue if paid else False,
    )


# --- for Home → Needs you ---------------------------------------------------------------------

NEED_TITLES = {
    "mismatch": "doesn't add up",
    "needs_account": "needs an account",
    "ambiguous": "has rows that might already be in your ledger",
    "scan": "is a scan; download the e-statement instead",
}


def needs_you(db: Session) -> list[tuple[str, str, str]]:
    """(kind, title, href) for statements waiting on you, and accounts whose ledger disagrees
    with their latest statement."""
    out: list[tuple[str, str, str]] = []
    rows = db.execute(
        select(StatementImport, Document)
        .join(Document, Document.id == StatementImport.document_id)
        .where(StatementImport.status.in_(tuple(NEED_TITLES)))
        .order_by(StatementImport.id)
        .limit(20)
    ).all()
    for si, doc in rows:
        name = doc.institution or "A"
        what = "card statement" if si.kind == "card" else "statement"
        month = f" for {si.period_end:%b %Y}" if si.period_end else ""
        out.append(
            (
                f"statement_{si.status}",
                f"{name} {what}{month} {NEED_TITLES[si.status]}",
                f"/postbox?doc={doc.id}",
            )
        )
    for account in db.scalars(select(Account).where(Account.archived.is_(False))):
        last = importer.latest_posted(db, account.id)
        if last is None:
            continue
        lc = importer.ledger_check(db, last)
        if lc is not None and not lc.matches:
            out.append(
                (
                    "statement_differs",
                    f"{account.name} differs from its {lc.on:%d %b} statement",
                    f"/accounts/{account.id}",
                )
            )
    return out
