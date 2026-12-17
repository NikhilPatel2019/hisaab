"""Where the money went: spending by group, category and payee, against what is usual.

What counts (M6's meaning, unchanged): rows in expense categories, plus money out that isn't
sorted yet. Money back in an expense category (a refund, a friend paying you back) nets that
category, and a category never goes below zero, so a refund month can't look like negative
spending. Transfers and card bill payments never count; investments get their own line.

"Usual" is the median of the six months before the period: one trip or one laptop doesn't move it.
Everything here is plain sums over the ledger, worked out in Python so it is the same on every
database.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from hisaab.ledger.dates import add_months, month_key, months_between
from hisaab.models import Account, Category, Transaction

NOT_SORTED = "Not sorted yet"
NO_GROUP = "Other"
INVEST_GROUP = "Investments"
INCOME_GROUP = "Income"
USUAL_MONTHS = 6
CHART_MONTHS = 12
TOP_PAYEES = 10
BIGGEST = 8

Side = Literal["spend", "income", "invest"]


@dataclass(frozen=True)
class Row:
    id: int
    posted_on: date
    amount: int
    account_id: int
    category_id: int | None
    kind: str | None
    group: str | None
    category: str | None
    payee_key: str
    payee: str | None
    description: str


def fetch(session: Session, start: date, end: date, account_id: int | None = None) -> list[Row]:
    q = (
        select(
            Transaction.id,
            Transaction.posted_on,
            Transaction.amount_paise,
            Transaction.account_id,
            Transaction.category_id,
            Category.kind,
            Category.group_name,
            Category.name,
            Transaction.payee_key,
            Transaction.payee,
            Transaction.description,
        )
        .outerjoin(Category, Transaction.category_id == Category.id)
        .where(Transaction.posted_on >= start, Transaction.posted_on <= end)
    )
    if account_id is not None:
        q = q.where(Transaction.account_id == account_id)
    return [
        Row(
            r[0],
            r[1],
            int(r[2]),
            r[3],
            r[4],
            r[5],
            r[6],
            r[7],
            r[8] or "",
            r[9],
            r[10],
        )
        for r in session.execute(q)
    ]


def side_of(r: Row) -> Side | None:
    """Which line a row belongs to: spending, income, investing, or none (transfers, and money
    in that isn't sorted yet)."""
    if r.kind == "expense" or (r.kind is None and r.amount < 0):
        return "spend"
    if r.kind == "income":
        return "income"
    if r.kind == "investment":
        return "invest"
    return None


def _net(out: int, back: int) -> int:
    """Spent after money back, never below zero."""
    return max(0, out - back)


def monthly_spent(rows: Iterable[Row]) -> dict[str, int]:
    """Month → spending, each category netted (and floored at zero) within its month."""
    flows: dict[tuple[str, int | None], list[int]] = defaultdict(lambda: [0, 0])
    for r in rows:
        if side_of(r) != "spend":
            continue
        f = flows[(month_key(r.posted_on), r.category_id)]
        if r.amount < 0:
            f[0] -= r.amount
        else:
            f[1] += r.amount
    out: dict[str, int] = defaultdict(int)
    for (m, _), (o, b) in flows.items():
        out[m] += _net(o, b)
    return dict(out)


def spent_by_category(rows: Iterable[Row]) -> dict[int | None, int]:
    """Category → spending over all the given rows, netted and floored."""
    flows: dict[int | None, list[int]] = defaultdict(lambda: [0, 0])
    for r in rows:
        if side_of(r) != "spend":
            continue
        f = flows[r.category_id]
        if r.amount < 0:
            f[0] -= r.amount
        else:
            f[1] += r.amount
    return {c: _net(o, b) for c, (o, b) in flows.items()}


def running_spent(rows: Iterable[Row]) -> dict[date, int]:
    """Day → spending so far that month, each category floored at zero as it goes."""
    by_day: dict[date, list[Row]] = defaultdict(list)
    for r in rows:
        if side_of(r) == "spend":
            by_day[r.posted_on].append(r)
    out: dict[date, int] = {}
    run: dict[tuple[str, int | None], int] = defaultdict(int)
    for d in sorted(by_day):
        for r in by_day[d]:
            run[(month_key(d), r.category_id)] -= r.amount
        m = month_key(d)
        out[d] = sum(max(0, v) for (mk, _), v in run.items() if mk == m)
    return out


# --- the Spending page ---------------------------------------------------------------------------


class SpendNode(BaseModel):
    key: str
    level: Literal["group", "category", "payee"]
    label: str
    group: str | None = None
    category_id: int | None = None
    payee_key: str | None = None
    spent_paise: int = Field(description="Net of money back, never below zero.")
    back_paise: int = Field(description="Money back (refunds, paid back) in the period.")
    usual_paise: int = Field(description="Median of the 6 months before, for a period as long.")
    count: int
    series: list[int] = Field(description="Spending per month for the 12 months of `months`.")
    children: list[SpendNode] = []


class BigPayment(BaseModel):
    id: int
    posted_on: date
    payee: str | None
    description: str
    account: str
    category: str | None
    amount_paise: int


class Spending(BaseModel):
    date_from: date
    date_to: date
    direction: Literal["out", "in"]
    months: list[str]
    total_paise: int
    back_paise: int
    usual_paise: int
    invested_paise: int
    total_series: list[int]
    invested_series: list[int]
    nodes: list[SpendNode]
    biggest: list[BigPayment]


@dataclass
class _Acc:
    """Money out and back for one node: over the period, and per month."""

    label: str
    out: int = 0
    back: int = 0
    count: int = 0
    month_out: dict[str, int] | None = None
    month_back: dict[str, int] | None = None

    def add(self, r: Row, sign: int, in_period: bool) -> None:
        if self.month_out is None or self.month_back is None:
            self.month_out, self.month_back = defaultdict(int), defaultdict(int)
        v = r.amount * sign  # positive: the way this side counts
        m = month_key(r.posted_on)
        if v > 0:
            self.month_out[m] += v
        else:
            self.month_back[m] -= v
        if in_period:
            self.count += 1
            if v > 0:
                self.out += v
            else:
                self.back -= v

    def month(self, m: str) -> int:
        if self.month_out is None or self.month_back is None:
            return 0
        return _net(self.month_out.get(m, 0), self.month_back.get(m, 0))


def _median(values: list[int]) -> int:
    return int(statistics.median(values)) if values else 0


def spending(
    session: Session,
    date_from: date,
    date_to: date,
    *,
    account_id: int | None = None,
    direction: Literal["out", "in"] = "out",
    include_investments: bool = False,
    group_by: Literal["group", "category", "payee"] = "group",
) -> Spending:
    if date_to < date_from:
        date_from, date_to = date_to, date_from
    chart = months_between(add_months(date_to.replace(day=1), -(CHART_MONTHS - 1)), date_to)
    usual_months = months_between(
        add_months(date_from.replace(day=1), -USUAL_MONTHS),
        add_months(date_from.replace(day=1), -1),
    )
    span = len(months_between(date_from, date_to))
    start = min(
        date_from, add_months(date_from.replace(day=1), -USUAL_MONTHS), date(*_ym(chart[0]), 1)
    )
    rows = fetch(session, start, date_to, account_id)

    sign = -1 if direction == "out" else 1
    wanted: set[Side] = {"spend"} if direction == "out" else {"income"}
    if include_investments and direction == "out":
        wanted.add("invest")

    groups: dict[str, _Acc] = {}
    cats: dict[tuple[str, int | None], _Acc] = {}
    payees: dict[tuple[int | None, str], _Acc] = {}
    payee_names: dict[tuple[int | None, str], Counter[str]] = defaultdict(Counter)
    invested = _Acc("Invested")
    for r in rows:
        side = side_of(r)
        in_period = date_from <= r.posted_on <= date_to
        if side == "invest":
            invested.add(r, -1, in_period)
        if side not in wanted:
            continue
        if side == "invest":
            g = INVEST_GROUP
        elif side == "income":
            g = INCOME_GROUP
        elif r.category_id is None:
            g = NOT_SORTED
        else:
            g = r.group or NO_GROUP
        s = -1 if side == "invest" else sign
        groups.setdefault(g, _Acc(g)).add(r, s, in_period)
        cats.setdefault((g, r.category_id), _Acc(r.category or NOT_SORTED)).add(r, s, in_period)
        pk = (r.category_id, r.payee_key)
        payees.setdefault(pk, _Acc("")).add(r, s, in_period)
        if in_period:
            payee_names[pk][r.payee or r.description[:40]] += 1

    def node_values(acc: _Acc, parts: list[_Acc]) -> tuple[int, list[int], int]:
        """Spent over the period, per chart month, and usual: a group or a whole is the sum of
        its categories, each netted on its own."""
        spent = sum(_net(p.out, p.back) for p in parts)
        series = [sum(p.month(m) for p in parts) for m in chart]
        usual = _median([sum(p.month(m) for p in parts) for m in usual_months]) * span
        return spent, series, usual

    def payee_nodes(cid: int | None) -> list[SpendNode]:
        out = []
        for (c, key), acc in payees.items():
            if c != cid or not acc.count:
                continue
            spent, series, usual = node_values(acc, [acc])
            names = payee_names[(c, key)]
            label = names.most_common(1)[0][0] if names else (key or "Other payees")
            out.append(
                SpendNode(
                    key=f"p:{cid if cid is not None else 'none'}:{key}",
                    level="payee",
                    label=label,
                    category_id=cid,
                    payee_key=key or None,
                    spent_paise=spent,
                    back_paise=acc.back,
                    usual_paise=usual,
                    count=acc.count,
                    series=series,
                )
            )
        out.sort(key=lambda n: (-n.spent_paise, n.label))
        return out[:TOP_PAYEES]

    def category_nodes(g: str | None) -> list[SpendNode]:
        out = []
        for (gg, cid), acc in cats.items():
            if g is not None and gg != g:
                continue
            spent, series, usual = node_values(acc, [acc])
            if not acc.count and not usual:
                continue
            out.append(
                SpendNode(
                    key=f"c:{cid if cid is not None else 'none'}",
                    level="category",
                    label=acc.label,
                    group=gg,
                    category_id=cid,
                    spent_paise=spent,
                    back_paise=acc.back,
                    usual_paise=usual,
                    count=acc.count,
                    series=series,
                    children=payee_nodes(cid),
                )
            )
        out.sort(key=lambda n: (-n.spent_paise, -n.usual_paise, n.label))
        return out

    nodes: list[SpendNode]
    if group_by == "group":
        nodes = []
        for g in groups:
            parts = [acc for (gg, _), acc in cats.items() if gg == g]
            spent, series, usual = node_values(groups[g], parts)
            kids = category_nodes(g)
            if not kids:
                continue
            nodes.append(
                SpendNode(
                    key=f"g:{g}",
                    level="group",
                    label=g,
                    group=g,
                    spent_paise=spent,
                    back_paise=sum(p.back for p in parts),
                    usual_paise=usual,
                    count=sum(p.count for p in parts),
                    series=series,
                    children=kids,
                )
            )
        nodes.sort(key=lambda n: (-n.spent_paise, -n.usual_paise, n.label))
    elif group_by == "category":
        nodes = category_nodes(None)
    else:
        nodes = sorted(
            (p for c in {cid for (_, cid) in cats} for p in payee_nodes(c)),
            key=lambda n: (-n.spent_paise, n.label),
        )

    every = list(cats.values())
    total, total_series, usual = node_values(_Acc("all"), every)
    inv_spent, inv_series, _ = node_values(invested, [invested])

    accounts = dict(session.execute(select(Account.id, Account.name)).all())
    big = sorted(
        (
            r
            for r in rows
            if date_from <= r.posted_on <= date_to
            and side_of(r) in wanted
            and r.amount * (-1 if side_of(r) == "invest" else sign) > 0
        ),
        key=lambda r: -abs(r.amount),
    )[:BIGGEST]
    return Spending(
        date_from=date_from,
        date_to=date_to,
        direction=direction,
        months=chart,
        total_paise=total,
        back_paise=sum(p.back for p in every),
        usual_paise=usual,
        invested_paise=inv_spent,
        total_series=total_series,
        invested_series=inv_series,
        nodes=nodes,
        biggest=[
            BigPayment(
                id=r.id,
                posted_on=r.posted_on,
                payee=r.payee,
                description=r.description,
                account=accounts.get(r.account_id, ""),
                category=r.category,
                amount_paise=r.amount,
            )
            for r in big
        ],
    )


def _ym(m: str) -> tuple[int, int]:
    y, mm = m.split("-")
    return int(y), int(mm)
