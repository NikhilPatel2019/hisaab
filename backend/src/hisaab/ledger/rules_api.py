"""Category rules over HTTP: your rules, the built-in ones, testing a draft, and re-running."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hisaab.api import require_user
from hisaab.db import get_session
from hisaab.ledger import rules
from hisaab.ledger.api import own_name
from hisaab.models import Account, Category, Rule, Transaction, as_utc

router = APIRouter(prefix="/api", dependencies=[Depends(require_user)])
Db = Annotated[Session, Depends(get_session)]

Field_ = Literal["payee", "narration", "remark"]
Op = Literal["contains", "starts", "is", "pattern"]
Direction = Literal["in", "out"]


class RuleOut(BaseModel):
    id: int
    source: Literal["user", "learned", "builtin"]
    builtin_key: str | None
    position: int
    enabled: bool
    field: str
    op: str
    pattern: str
    account_id: int | None
    direction: Direction | None
    min_paise: int | None
    max_paise: int | None
    category_id: int
    category: str
    set_payee: str | None
    label: str
    rows: int = Field(description="Rows this rule sorts now.")
    hits: int
    last_hit_at: datetime | None


class RuleIn(BaseModel):
    field: Field_ = "payee"
    op: Op = "contains"
    pattern: str = Field(min_length=1, max_length=300)
    account_id: int | None = None
    direction: Direction | None = None
    min_paise: int | None = Field(default=None, ge=0)
    max_paise: int | None = Field(default=None, ge=0)
    category_id: int
    set_payee: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def _valid(self) -> RuleIn:
        _check_pattern(self.op, self.pattern)
        if (
            self.min_paise is not None
            and self.max_paise is not None
            and self.min_paise > self.max_paise
        ):
            raise ValueError("The amount range is the wrong way round.")
        return self


class RulePatch(BaseModel):
    enabled: bool | None = None
    field: Field_ | None = None
    op: Op | None = None
    pattern: str | None = Field(default=None, min_length=1, max_length=300)
    account_id: int | None = None
    direction: Direction | None = None
    min_paise: int | None = Field(default=None, ge=0)
    max_paise: int | None = Field(default=None, ge=0)
    category_id: int | None = None
    set_payee: str | None = Field(default=None, max_length=100)


def _check_pattern(op: str, pattern: str) -> None:
    if op == "pattern":
        try:
            rules.compile_pattern(pattern)
        except re.error as exc:
            raise ValueError(f"That pattern isn't a valid regular expression ({exc.msg}).") from exc


def _check_refs(db: Session, category_id: int | None, account_id: int | None) -> None:
    if category_id is not None and db.get(Category, category_id) is None:
        raise HTTPException(422, "Unknown category.")
    if account_id is not None and db.get(Account, account_id) is None:
        raise HTTPException(422, "Unknown account.")


def _rules_out(db: Session, wanted: list[Rule]) -> list[RuleOut]:
    names = {c.id: c.name for c in db.scalars(select(Category))}
    counts = dict(
        db.execute(
            select(Transaction.rule_id, func.count())
            .where(Transaction.rule_id.is_not(None), Transaction.category_source == "rule")
            .group_by(Transaction.rule_id)
        ).all()
    )
    return [
        RuleOut(
            id=r.id,
            source=r.source,  # type: ignore[arg-type]
            builtin_key=r.builtin_key,
            position=r.position,
            enabled=r.enabled,
            field=r.field,
            op=r.op,
            pattern=r.pattern,
            account_id=r.account_id,
            direction=r.direction,  # type: ignore[arg-type]
            min_paise=r.min_paise,
            max_paise=r.max_paise,
            category_id=r.category_id,
            category=names.get(r.category_id, "?"),
            set_payee=r.set_payee,
            label=rules.rule_label(r),
            rows=int(counts.get(r.id, 0)),
            hits=r.hits,
            last_hit_at=as_utc(r.last_hit_at),
        )
        for r in wanted
    ]


def _get_rule(db: Session, rule_id: int) -> Rule:
    r = db.get(Rule, rule_id)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No rule with id {rule_id}.")
    return r


@router.get("/rules")
def list_rules(db: Db) -> list[RuleOut]:
    """Your rules in order, then the built-in ones in order."""
    rules.ensure_builtins(db)
    db.commit()
    every = list(db.scalars(select(Rule)))
    every.sort(key=lambda r: (r.source == "builtin", r.position, r.id))
    return _rules_out(db, every)


@router.post("/rules", status_code=status.HTTP_201_CREATED)
def create_rule(body: RuleIn, db: Db) -> RuleOut:
    """A new rule goes to the top of your list. Rows aren't changed until you re-run the rules
    (which shows what would change first)."""
    _check_refs(db, body.category_id, body.account_id)
    r = Rule(source="user", enabled=True, hits=0, position=rules.top_position(db))
    for k, v in body.model_dump().items():
        setattr(r, k, v)
    r.set_payee = (r.set_payee or "").strip() or None
    db.add(r)
    db.commit()
    return _rules_out(db, [r])[0]


@router.patch("/rules/{rule_id}")
def update_rule(rule_id: int, body: RulePatch, db: Db) -> RuleOut:
    r = _get_rule(db, rule_id)
    changes = body.model_dump(exclude_unset=True)
    if r.source == "builtin" and set(changes) - {"enabled"}:
        raise HTTPException(422, "Built-in rules can only be switched on or off.")
    for name in ("enabled", "field", "op", "pattern", "category_id"):
        if name in changes and changes[name] is None:
            raise HTTPException(422, f"{name} can't be empty")
    _check_refs(db, changes.get("category_id"), changes.get("account_id"))
    try:
        _check_pattern(changes.get("op", r.op), changes.get("pattern", r.pattern))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    for k, v in changes.items():
        setattr(r, k, v)
    if r.min_paise is not None and r.max_paise is not None and r.min_paise > r.max_paise:
        raise HTTPException(422, "The amount range is the wrong way round.")
    if "set_payee" in changes:
        r.set_payee = (r.set_payee or "").strip() or None
    if r.source == "learned" and set(changes) - {"enabled"}:
        r.source = "user"  # you've made it your own
    db.commit()
    return _rules_out(db, [r])[0]


@router.delete("/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_rule(rule_id: int, db: Db) -> None:
    """Rows it sorted keep their category until rules are re-run."""
    r = _get_rule(db, rule_id)
    if r.source == "builtin":
        raise HTTPException(status.HTTP_409_CONFLICT, "Switch a built-in rule off instead.")
    db.delete(r)
    db.commit()


class ReorderIn(BaseModel):
    ids: list[int] = Field(description="Every one of your rules, in the order you want them.")


@router.post("/rules/reorder")
def reorder_rules(body: ReorderIn, db: Db) -> list[RuleOut]:
    mine = {r.id: r for r in db.scalars(select(Rule).where(Rule.source != "builtin"))}
    if sorted(body.ids) != sorted(mine):
        raise HTTPException(422, "List every one of your rules, each once.")
    for i, rid in enumerate(body.ids):
        mine[rid].position = i
    db.commit()
    return list_rules(db)


class TestRow(BaseModel):
    id: int
    posted_on: date
    amount_paise: int
    description: str
    payee: str | None
    account: str
    category: str | None
    yours: bool = Field(description="Set by you, so this rule won't change it.")


class TestOut(BaseModel):
    matches: int
    would_change: int
    set_by_you: int
    sample: list[TestRow]


@router.post("/rules/test")
def test_rule(body: RuleIn, request: Request, db: Db) -> TestOut:
    """Which of your rows a draft rule matches. Nothing is saved."""
    _check_refs(db, body.category_id, body.account_id)
    draft = Rule(source="user", enabled=True, position=0, hits=0, **body.model_dump())
    compiled = rules.compile_rule(draft)
    name = own_name(request, db)
    cats = {c.id: c.name for c in db.scalars(select(Category))}
    accounts = {a.id: a.name for a in db.scalars(select(Account))}
    hits = []
    for t in db.scalars(select(Transaction).order_by(Transaction.posted_on.desc())):
        if compiled.matches(rules.facts_of(t), name):
            hits.append(t)
    yours = [t for t in hits if t.category_source == "manual"]
    change = [
        t
        for t in hits
        if t.category_source != "manual"
        and t.category_source != "transfer"
        and t.category_id != body.category_id
    ]
    return TestOut(
        matches=len(hits),
        would_change=len(change),
        set_by_you=len(yours),
        sample=[
            TestRow(
                id=t.id,
                posted_on=t.posted_on,
                amount_paise=t.amount_paise,
                description=t.description,
                payee=t.payee,
                account=accounts.get(t.account_id, "?"),
                category=cats.get(t.category_id) if t.category_id else None,
                yours=t.category_source == "manual",
            )
            for t in hits[:25]
        ],
    )


class Delta(BaseModel):
    category: str
    delta: int


class ApplyOut(BaseModel):
    dry_run: bool
    checked: int
    changed: int
    sorted: int
    unsorted: int
    pairs: int
    rule_changes: int
    deltas: list[Delta]
    text: str


@router.post("/rules/apply")
def apply_rules(request: Request, db: Db, dry_run: Annotated[bool, Query()] = True) -> ApplyOut:
    """Re-run the rules over every row not set by you. With dry_run (the default) nothing
    changes: you see what would."""
    res = rules.apply(db, own_name=own_name(request, db), dry_run=dry_run)
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return ApplyOut(
        dry_run=dry_run,
        checked=res.checked,
        changed=res.changed,
        sorted=res.sorted,
        unsorted=res.unsorted,
        pairs=res.pairs,
        rule_changes=res.rule_changes,
        deltas=[Delta(category=k, delta=v) for k, v in res.deltas.items()],
        text=res.text(),
    )
