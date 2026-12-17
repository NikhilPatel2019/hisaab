"""Recurring payments: what goes out (or comes in) on a schedule, and what is due next.

Hisaab looks over the last 24 months of the ledger and *suggests* series: the same payee, a
similar amount, at a steady rhythm. You confirm or dismiss each one; nothing is tracked until you
do. A confirmed series then picks up its new payments by itself, says when one is late (missed),
when the amount moves (price changed), and when it seems to have stopped.

How a suggestion is found:

1. Rows are grouped by payee key (M6) and direction. Transfers and rows under ₹2 are left out.
2. Within a payee, amounts that repeat exactly form a cluster each (a broker's mandates: one
   payee, several fixed amounts). Other amounts are clustered within ±10%. Rows that fit no
   cluster are tried together as one *varying* cluster.
3. A cluster fits a rhythm when at least 70% of the gaps between its payments are one period, or
   two (one missed), within the rhythm's tolerance. The rhythm with the most hits wins; ties go to
   the one with more single-period gaps, then the smaller error.
4. Fitting clusters become suggestions. A yearly one picks up a payment up to 25% dearer at its
   next date, and is flagged "price changed".
5. A series that starts in the same category, at a similar amount, about one period after another
   one stopped is flagged "continues": rent paid to a new landlord is still rent.

Everything is plain arithmetic on the ledger: no lookup service, no model. Logs never carry payee
names or amounts.
"""

from __future__ import annotations

import logging
import statistics
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from hisaab.ledger.dates import add_months, on_day
from hisaab.ledger.payee import KEY_LETTERS, clean, key_prefix, letters
from hisaab.models import (
    Account,
    AppMeta,
    Category,
    RecurringKey,
    RecurringSeries,
    Rule,
    StatementImport,
    Transaction,
)

log = logging.getLogger("hisaab.recurring")

LOOKBACK_DAYS = 730
MIN_PAISE = 200  # ₹2: test debits of ₹1 are not payments
CLUSTER_TOLERANCE = 0.10
YEARLY_TOLERANCE = 0.25
FIT_SHARE = 0.70
CONTINUE_TOLERANCE = 0.25
PRICE_CHANGE_SHARE = 0.05
PRICE_CHANGE_PAISE = 1000  # ₹10
DETECTED_META = "recurring.detected_at"

Rhythm = Literal["weekly", "monthly", "days", "quarterly", "halfyearly", "yearly"]
Kind = Literal["investments", "home", "bills", "subscriptions", "family", "income", "other"]
KIND_ORDER: tuple[Kind, ...] = (
    "investments",
    "home",
    "bills",
    "subscriptions",
    "family",
    "income",
    "other",
)
KIND_LABELS = {
    "investments": "Investments",
    "home": "Home",
    "bills": "Bills",
    "subscriptions": "Subscriptions",
    "family": "Family",
    "income": "Income",
    "other": "Other",
}


@dataclass(frozen=True)
class Beat:
    """One rhythm: how long a period is, how far a payment may drift, the grace before "missed",
    and how many payments it takes to believe it."""

    rhythm: Rhythm
    every_days: int | None
    period: float
    tolerance: int
    grace: int
    min_rows: int
    months: int | None  # month-based rhythms step by calendar months

    @property
    def amount_tolerance(self) -> float:
        return YEARLY_TOLERANCE if self.rhythm == "yearly" else CLUSTER_TOLERANCE


BEATS: tuple[Beat, ...] = (
    Beat("weekly", None, 7.0, 2, 3, 6, None),  # three coffees a week apart aren't a habit yet
    Beat("monthly", None, 30.44, 6, 5, 3, 1),
    Beat("days", 28, 28.0, 3, 5, 3, None),
    Beat("days", 56, 56.0, 3, 5, 3, None),
    Beat("days", 84, 84.0, 3, 5, 3, None),
    Beat("quarterly", None, 91.31, 12, 15, 3, 3),
    Beat("halfyearly", None, 182.62, 18, 15, 3, 6),
    Beat("yearly", None, 365.25, 25, 15, 2, 12),
)


def beat_of(rhythm: str, every_days: int | None = None) -> Beat:
    for b in BEATS:
        if b.rhythm == rhythm and (rhythm != "days" or b.every_days == every_days):
            return b
    if rhythm == "days" and every_days:
        return Beat("days", every_days, float(every_days), 3, 5, 3, None)
    raise ValueError(f"Unknown rhythm {rhythm}")


def per_month(rhythm: str, every_days: int | None) -> float:
    """How many payments a month: yearly is 1/12, a 28-day pack 30.44/28."""
    b = beat_of(rhythm, every_days)
    if b.months:
        return 1 / b.months
    return 30.44 / b.period


def rhythm_label(s: RecurringSeries) -> str:
    dom = s.day_of_month
    on = f" on the {_ordinal(dom)}" if dom else ""
    if s.rhythm == "weekly":
        return "Every week"
    if s.rhythm == "days":
        return f"Every {s.every_days} days"
    if s.rhythm == "monthly":
        return f"Monthly{on}"
    if s.rhythm == "quarterly":
        return f"Every 3 months{on}"
    if s.rhythm == "halfyearly":
        return f"Every 6 months{on}"
    return "Yearly"


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


# --- dates ---------------------------------------------------------------------------------------


def due_near(b: Beat, day_of_month: int | None, paid_on: date) -> date:
    """The scheduled date a payment on `paid_on` belongs to: for a monthly series on the 1st, a
    payment on 31 January is February's."""
    if not b.months or not day_of_month:
        return paid_on
    candidates = [
        on_day(m.year, m.month, day_of_month)
        for m in (add_months(paid_on.replace(day=1), k) for k in (-1, 0, 1))
    ]
    return min(candidates, key=lambda d: abs((d - paid_on).days))


def advance(b: Beat, day_of_month: int | None, due: date) -> date:
    """The next scheduled date after `due`."""
    if b.months:
        nxt = add_months(due, b.months)
        return on_day(nxt.year, nxt.month, day_of_month) if day_of_month else nxt
    return due + timedelta(days=round(b.period))


def next_after(b: Beat, day_of_month: int | None, paid_on: date) -> date:
    return advance(b, day_of_month, due_near(b, day_of_month, paid_on))


def window(b: Beat) -> int:
    """A payment up to half a period late still belongs to its date."""
    return max(b.tolerance, int(b.period / 2))


# --- what a row looks like to detection ----------------------------------------------------------


@dataclass(frozen=True)
class Pay:
    id: int
    on: date
    amount: int  # positive
    account_id: int
    category_id: int | None
    payee: str | None
    description: str


@dataclass
class Fit:
    beat: Beat
    hits: int
    singles: int
    error: float
    day_of_month: int | None
    # The run of payments that keeps the rhythm (indexes into the sorted dates, both included).
    # A series that stopped for a year and started again is judged on its latest steady run.
    start: int = 0
    end: int = 0


# Monthly payments drift with weekends and salary days: a gap counts as one month when it is the
# next calendar month and 18-43 days on, two when it is the month after that and 46-74 days on.
MONTH_ONE = (18, 43)
MONTH_TWO = (46, 74)


def _gap(b: Beat, a: date, c: date) -> tuple[int, float] | None:
    """(1 or 2 periods, error in days) when the gap from `a` to `c` keeps the rhythm."""
    g = (c - a).days
    if b.rhythm == "monthly":
        months = (c.year - a.year) * 12 + c.month - a.month
        if months == 1 and MONTH_ONE[0] <= g <= MONTH_ONE[1]:
            return 1, abs(g - b.period)
        if months == 2 and MONTH_TWO[0] <= g <= MONTH_TWO[1]:
            return 2, abs(g - 2 * b.period)
        return None
    e1 = abs(g - b.period)
    if e1 <= b.tolerance:
        return 1, e1
    e2 = abs(g - 2 * b.period)
    if b.rhythm != "yearly" and e2 <= b.tolerance:
        return 2, e2
    return None


def _break(b: Beat) -> float:
    """A gap longer than this ends a run: more than one missed period."""
    return MONTH_TWO[1] if b.rhythm == "monthly" else 2 * b.period + b.tolerance


def fit_rhythm(dates: Sequence[date]) -> Fit | None:
    """The rhythm these dates keep, if any, and the run of them that keeps it."""
    dates = sorted(dates)
    if len(dates) < 2:
        return None
    best: Fit | None = None
    for b in BEATS:
        runs: list[tuple[int, int]] = []
        i0 = 0
        for i in range(1, len(dates) + 1):
            if i == len(dates) or (dates[i] - dates[i - 1]).days > _break(b):
                runs.append((i0, i - 1))
                i0 = i
        for r0, r1 in runs:
            if r1 - r0 + 1 < b.min_rows:
                continue
            singles = doubles = 0
            err = 0.0
            for i in range(r0, r1):
                got = _gap(b, dates[i], dates[i + 1])
                if got is None:
                    continue
                k, e = got
                singles += k == 1
                doubles += k == 2
                err += e
            hits = singles + doubles
            if not singles or hits < FIT_SHARE * (r1 - r0):
                continue
            f = Fit(b, hits, singles, err / hits, None, r0, r1)
            rank = (f.hits, f.singles, -f.error, r1)
            if best is None or rank > (best.hits, best.singles, -best.error, best.end):
                best = f
    if best is not None and best.beat.months:
        days = Counter(d.day for d in dates[best.start : best.end + 1])
        best.day_of_month = days.most_common(1)[0][0]
    return best


def _within(a: int, b: int, share: float) -> bool:
    return abs(a - b) <= share * max(a, b)


LANE_GAP = 5  # two payments of one amount closer than this are two mandates, not one


def _lanes(c: list[Pay]) -> list[list[Pay]]:
    """One amount paid twice on the same day, month after month, is two series: split them."""
    lanes: list[list[Pay]] = []
    for p in sorted(c, key=lambda p: p.on):
        for lane in lanes:
            if (p.on - lane[-1].on).days >= LANE_GAP:
                lane.append(p)
                break
        else:
            lanes.append([p])
    return lanes


def clusters(pays: Sequence[Pay]) -> tuple[list[list[Pay]], list[Pay]]:
    """Fixed-amount clusters, and the rows that fit none. Amounts that repeat exactly are a
    cluster each; the rest are grouped within ±10% of the cluster's smallest."""
    by_amount: dict[int, list[Pay]] = defaultdict(list)
    for p in pays:
        by_amount[p.amount].append(p)
    exact = [v for v in by_amount.values() if len(v) >= 2]
    rest = sorted((p for v in by_amount.values() if len(v) < 2 for p in v), key=lambda p: p.amount)
    loose: list[list[Pay]] = []
    for p in rest:
        if loose and p.amount <= loose[-1][0].amount * (1 + CLUSTER_TOLERANCE):
            loose[-1].append(p)
        else:
            loose.append([p])
    out: list[list[Pay]] = []
    leftovers: list[Pay] = []
    for c in exact + loose:
        for lane in _lanes(c):
            if len(lane) >= 2:
                out.append(lane)
            else:
                leftovers.extend(lane)
    return out, leftovers


@dataclass
class Found:
    """A series found in the ledger, before it is written."""

    key: str
    direction: str
    pays: list[Pay]
    fit: Fit
    varies: bool
    price_changed: bool = False
    extra_keys: set[str] = field(default_factory=set)

    @property
    def first(self) -> date:
        return self.pays[0].on

    @property
    def last(self) -> date:
        return self.pays[-1].on

    @property
    def amounts(self) -> list[int]:
        return [p.amount for p in self.pays]

    @property
    def amount(self) -> int:
        """The amount to expect next: the median when it varies, else the latest."""
        if self.varies:
            return int(statistics.median(self.amounts))
        return self.amounts[-1]


def _price_moved(old: int, new: int) -> bool:
    return abs(new - old) > max(PRICE_CHANGE_SHARE * old, PRICE_CHANGE_PAISE)


def _fitted(pays: list[Pay], leftovers: list[Pay]) -> tuple[list[Pay], Fit] | None:
    """The run of `pays` that keeps a rhythm; the rest go back to `leftovers`."""
    pays = sorted(pays, key=lambda p: p.on)
    fit = fit_rhythm([p.on for p in pays])
    if fit is None:
        return None
    kept = pays[fit.start : fit.end + 1]
    leftovers.extend(pays[: fit.start] + pays[fit.end + 1 :])
    fit.start, fit.end = 0, len(kept) - 1
    return kept, fit


def _extend(f: Found, leftovers: list[Pay]) -> None:
    """A fixed series picks up payments at its own dates that cost a little more or less: the
    premium that went up 18% (±25% for a yearly one), the rent that moved between two amounts
    (±10%)."""
    b = f.fit.beat
    tol = b.amount_tolerance
    ref = f.amounts[-1]
    near = int(0.6 * b.period)
    trial = list(f.pays)
    added = []
    for p in sorted(leftovers, key=lambda p: p.on):
        if not (_within(p.amount, ref, tol) or _within(p.amount, f.amounts[0], tol)):
            continue
        if all(abs((p.on - q.on).days) >= near for q in trial):
            trial.append(p)
            added.append(p)
    if not added:
        return
    spare: list[Pay] = []
    got = _fitted(trial, spare)
    if got is None:
        return
    kept, fit = got
    if fit.beat != b or len(kept) <= len(f.pays):
        return
    for p in added:
        if p in kept:
            leftovers.remove(p)
    leftovers.extend(p for p in f.pays if p not in kept)
    f.pays, f.fit = kept, fit


def _monthly_varying(key: str, direction: str, pays: Sequence[Pay]) -> Found | None:
    """A payee paid about once in nearly every month, whatever the amount: family support.
    At least five months, a payment in 80% of them, about one payment a month."""
    if len(pays) < 5:
        return None
    pays = sorted(pays, key=lambda p: p.on)
    first, last = pays[0].on, pays[-1].on
    span = (last.year - first.year) * 12 + last.month - first.month + 1
    per_month = Counter((p.on.year, p.on.month) for p in pays)
    if span < 5 or len(per_month) < 0.8 * span:
        return None
    counts = sorted(per_month.values())
    if counts[len(counts) // 2] != 1 or len(pays) > 1.5 * len(per_month):
        return None
    monthly = beat_of("monthly")
    dom = Counter(p.on.day for p in pays).most_common(1)[0][0]
    fit = Fit(monthly, len(per_month) - 1, len(per_month) - 1, 0.0, dom, 0, len(pays) - 1)
    return Found(key, direction, list(pays), fit, varies=True)


def find_in_group(key: str, direction: str, pays: Sequence[Pay]) -> list[Found]:
    pays = [p for p in pays if p.amount >= MIN_PAISE]
    fixed, leftovers = clusters(pays)
    found: list[Found] = []
    for c in fixed:
        got = _fitted(c, leftovers)
        if got is None:
            leftovers.extend(c)
            continue
        kept, fit = got
        found.append(Found(key, direction, kept, fit, varies=False))
    for f in sorted(found, key=lambda f: -len(f.pays)):
        _extend(f, leftovers)
    leftovers.sort(key=lambda p: p.on)
    # Fixed amounts explain most of this payee: what's left is one-offs, or one more series.
    covered = sum(len(f.pays) for f in found)
    if covered < 0.75 * len(pays):
        mv = _monthly_varying(key, direction, pays)
        if mv is not None:
            return [mv]
    if len(leftovers) >= 2:
        spare: list[Pay] = []
        got = _fitted(leftovers, spare)
        if got is not None:
            kept, fv = got
            amounts = [p.amount for p in kept]
            mid = statistics.median(amounts)
            close = all(_within(a, int(mid), fv.beat.amount_tolerance) for a in amounts)
            # Amounts that wander need more payments to be believed than a fixed one: two
            # premiums a year apart within 25% are a yearly series (its price changed); two
            # gifts a year apart aren't.
            yearly = fv.beat.rhythm == "yearly"
            need = (2 if close else 3) if yearly else 4
            if len(kept) >= need:
                found.append(Found(key, direction, kept, fv, varies=not close))
    found = _quiet(found, pays)
    for f in found:
        f.pays.sort(key=lambda p: p.on)
        # A new price matters for what goes out; interest or pay that moves a little doesn't.
        if not f.varies and f.direction == "out" and len(f.pays) >= 2:
            f.price_changed = _price_moved(f.amounts[-2], f.amounts[-1])
    return found


def _quiet(found: list[Found], pays: Sequence[Pay]) -> list[Found]:
    """Keep a series only if it stands out from the payee's other payments, while it ran and
    over the two years: a few same-priced food orders a week apart, among dozens of others,
    aren't a schedule. Payments of the payee's other series don't count against it (a broker's
    several mandates)."""
    taken = {p.id for f in found for p in f.pays}
    spare = [p for p in pays if p.id not in taken]
    out = []
    for f in found:
        noise = sum(1 for p in spare if f.first <= p.on <= f.last)
        busy = f.fit.beat.period < 60 and len(spare) > 3 * len(f.pays)
        if noise <= len(f.pays) and not busy:
            out.append(f)
    return out


# --- naming and kinds ----------------------------------------------------------------------------


def kind_for(cat: Category | None, direction: str) -> Kind:
    if direction == "in" or (cat is not None and cat.kind == "income"):
        return "income"
    if cat is None:
        return "other"
    if cat.kind == "investment":
        return "investments"
    if cat.name == "Subscriptions":
        return "subscriptions"
    by_group: dict[str, Kind] = {"Home": "home", "Bills": "bills", "Family": "family"}
    return by_group.get(cat.group_name or "", "other")


def _mode[T](values: Iterable[T]) -> T | None:
    c = Counter(values)
    return c.most_common(1)[0][0] if c else None


# --- detection -----------------------------------------------------------------------------------


@dataclass
class DetectResult:
    suggestions: int = 0
    by_rhythm: dict[str, int] = field(default_factory=dict)
    by_kind: dict[str, int] = field(default_factory=dict)
    running: int = 0
    stopped: int = 0
    continues: int = 0
    skipped_dismissed: int = 0
    found: list[Found] = field(default_factory=list)

    def text(self) -> str:
        if not self.suggestions:
            return "No new recurring payments found"
        s = "s" if self.suggestions != 1 else ""
        return f"{self.suggestions} recurring payment{s} suggested ({self.running} still running)"


def _pays(session: Session, today: date) -> dict[tuple[str, str], list[Pay]]:
    """Rows detection may look at, by payee key and direction."""
    taken = select(RecurringSeries.id).where(RecurringSeries.status.in_(("active", "ended")))
    q = (
        select(
            Transaction.id,
            Transaction.posted_on,
            Transaction.amount_paise,
            Transaction.account_id,
            Transaction.category_id,
            Transaction.payee,
            Transaction.description,
            Transaction.payee_key,
        )
        .outerjoin(Category, Transaction.category_id == Category.id)
        .where(
            Transaction.posted_on >= today - timedelta(days=LOOKBACK_DAYS),
            Transaction.posted_on <= today,
            Transaction.payee_key.is_not(None),
            Transaction.payee_key != "",
            or_(Category.kind.is_(None), Category.kind != "transfer"),
            or_(Transaction.category_source.is_(None), Transaction.category_source != "transfer"),
            or_(Transaction.recurring_id.is_(None), Transaction.recurring_id.not_in(taken)),
        )
    )
    groups: dict[tuple[str, str], list[Pay]] = defaultdict(list)
    for tid, on, amt, acct, cat, payee, desc, key in session.execute(q):
        if not amt:
            continue
        direction = "out" if amt < 0 else "in"
        groups[(key or "", direction)].append(Pay(tid, on, abs(int(amt)), acct, cat, payee, desc))
    return groups


def _dismissed_like(dismissed: Sequence[RecurringSeries], f: Found) -> bool:
    """Was a suggestion like this dismissed before (payee key, amount and rhythm)?"""
    for d in dismissed:
        if d.direction != f.direction or d.rhythm != f.fit.beat.rhythm:
            continue
        if d.rhythm == "days" and d.every_days != f.fit.beat.every_days:
            continue
        if f.key not in {k.payee_key for k in d.keys}:
            continue
        if d.varies or f.varies:
            lo, hi = d.amount_min_paise * 0.9, d.amount_max_paise * 1.1
            if lo <= f.amount <= hi or d.varies == f.varies:
                return True
        elif _within(d.amount_paise, f.amount, f.fit.beat.amount_tolerance):
            return True
    return False


def _clear_suggestions(session: Session) -> None:
    # A list, not a subquery: MySQL won't update a table filtered by a select on itself.
    old = list(
        session.scalars(select(RecurringSeries.id).where(RecurringSeries.status == "suggested"))
    )
    if not old:
        return
    session.execute(
        update(Transaction)
        .where(Transaction.recurring_id.in_(old))
        .values(recurring_id=None)
        .execution_options(synchronize_session=False)
    )
    session.execute(
        update(RecurringSeries)
        .where(RecurringSeries.continues_from_id.in_(old))
        .values(continues_from_id=None, flag=None)
        .execution_options(synchronize_session=False)
    )
    for s in session.scalars(select(RecurringSeries).where(RecurringSeries.status == "suggested")):
        session.delete(s)
    session.flush()


State = Literal["on_track", "missed", "stopped"]


def _state(b: Beat, day_of_month: int | None, next_due: date | None, today: date) -> State:
    if next_due is None:
        return "stopped"
    if today <= next_due + timedelta(days=b.grace):
        return "on_track"
    if today <= advance(b, day_of_month, next_due) + timedelta(days=b.grace):
        return "missed"
    return "stopped"


def state_of(s: RecurringSeries, today: date) -> State:
    """Where a series stands by its dates: paid up, one payment late, or two periods gone."""
    return _state(beat_of(s.rhythm, s.every_days), s.day_of_month, s.next_due_on, today)


def detect(session: Session, today: date, *, dry_run: bool = False) -> DetectResult:
    """Find series in the ledger and (unless `dry_run`) write them as suggestions, replacing the
    previous suggestions. Confirmed, ended and dismissed series stay as they are; rows that are
    payments of a confirmed series aren't looked at again."""
    groups = _pays(session, today)
    cats = {c.id: c for c in session.scalars(select(Category))}
    dismissed = list(
        session.scalars(select(RecurringSeries).where(RecurringSeries.status == "dismissed"))
    )
    result = DetectResult()
    for (key, direction), pays in sorted(groups.items()):
        for f in find_in_group(key, direction, pays):
            if _dismissed_like(dismissed, f):
                result.skipped_dismissed += 1
                continue
            result.found.append(f)
    result.found.sort(key=lambda f: (f.first, f.key, f.amount))
    if dry_run:
        for f in result.found:
            _count(result, f, cats, today)
        return result

    _clear_suggestions(session)
    for f in result.found:
        _write(session, f, cats)
        _count(result, f, cats, today)
    session.flush()
    result.continues = flag_continuations(session)
    meta = session.get(AppMeta, DETECTED_META)
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    if meta is None:
        session.add(AppMeta(name=DETECTED_META, value=stamp))
    else:
        meta.value = stamp
    session.flush()
    return result


def _count(result: DetectResult, f: Found, cats: dict[int, Category], today: date) -> None:
    cat_id = _mode(p.category_id for p in f.pays)
    kind = kind_for(cats.get(cat_id) if cat_id is not None else None, f.direction)
    rhythm = f.fit.beat.rhythm if f.fit.beat.rhythm != "days" else f"{f.fit.beat.every_days}-day"
    rhythm = f"{rhythm} (varies)" if f.varies else rhythm
    result.suggestions += 1
    result.by_rhythm[rhythm] = result.by_rhythm.get(rhythm, 0) + 1
    result.by_kind[kind] = result.by_kind.get(kind, 0) + 1
    nxt = next_after(f.fit.beat, f.fit.day_of_month, f.last)
    if _state(f.fit.beat, f.fit.day_of_month, nxt, today) == "stopped":
        result.stopped += 1
    else:
        result.running += 1


def _write(session: Session, f: Found, cats: dict[int, Category]) -> RecurringSeries:
    cat_id = _mode(p.category_id for p in f.pays)
    cat = cats.get(cat_id) if cat_id is not None else None
    accounts = Counter(p.account_id for p in f.pays)
    acct, n = accounts.most_common(1)[0]
    name = _mode(p.payee for p in f.pays if p.payee) or clean(f.pays[-1].description).payee
    b = f.fit.beat
    s = RecurringSeries(
        name=(name or f.key)[:100],
        kind=kind_for(cat, f.direction),
        status="suggested",
        direction=f.direction,
        category_id=cat_id,
        account_id=acct if n >= 0.8 * len(f.pays) else None,
        rhythm=b.rhythm,
        every_days=b.every_days,
        day_of_month=f.fit.day_of_month,
        amount_paise=f.amount,
        amount_min_paise=min(f.amounts),
        amount_max_paise=max(f.amounts),
        varies=f.varies,
        first_paid_on=f.first,
        last_paid_on=f.last,
        last_amount_paise=f.amounts[-1],
        next_due_on=next_after(b, f.fit.day_of_month, f.last),
        flag="price_changed" if f.price_changed else None,
    )
    s.keys = [RecurringKey(payee_key=k) for k in sorted({f.key} | f.extra_keys)]
    session.add(s)
    session.flush()
    ids = [p.id for p in f.pays]
    for i in range(0, len(ids), 500):
        session.execute(
            update(Transaction)
            .where(Transaction.id.in_(ids[i : i + 500]))
            .values(recurring_id=s.id)
            .execution_options(synchronize_session=False)
        )
    return s


# --- "is this your rent continuing under a new payee?" -------------------------------------------


def _continues(old: RecurringSeries, new: RecurringSeries) -> bool:
    if old.id == new.id or old.direction != new.direction:
        return False
    if old.category_id is None or old.category_id != new.category_id:
        return False
    if old.rhythm != new.rhythm or old.every_days != new.every_days:
        return False
    if {k.payee_key for k in old.keys} & {k.payee_key for k in new.keys}:
        return False
    if not old.last_paid_on or not new.first_paid_on:
        return False
    if not _within(old.amount_paise, new.amount_paise, CONTINUE_TOLERANCE):
        return False
    b = beat_of(old.rhythm, old.every_days)
    gap = (new.first_paid_on - old.last_paid_on).days
    return -b.tolerance <= gap <= 2 * b.period + b.tolerance


def flag_continuations(session: Session) -> int:
    """Flag a series that looks like another one carrying on under a new payee. Asked once: a
    series you said "no" to keeps `continues_from_id` without the flag."""
    every = list(
        session.scalars(
            select(RecurringSeries).where(
                RecurringSeries.status.in_(("suggested", "active", "ended"))
            )
        )
    )
    n = 0
    taken: set[int] = set()
    for new in sorted(every, key=lambda s: s.first_paid_on or date.max):
        if new.continues_from_id is not None or new.flag not in (None, "price_changed"):
            continue
        olds = [o for o in every if o.id not in taken and _continues(o, new)]
        if not olds:
            continue
        assert new.first_paid_on is not None
        first = new.first_paid_on
        old = min(olds, key=lambda o: abs((first - (o.last_paid_on or first)).days))
        new.flag, new.continues_from_id = "continues", old.id
        taken.add(old.id)
        n += 1
    session.flush()
    return n


def join(
    session: Session, target: RecurringSeries, other: RecurringSeries, chain: bool = True
) -> int:
    """Make `other` part of `target`: its payee keys and payments move over, and it goes. With
    `chain`, a series `other` was itself flagged as continuing goes too. Joining confirms the
    target. Returns how many series were folded in."""
    if target.id == other.id:
        raise RecurringProblem("A series can't be joined with itself.")
    if target.direction != other.direction:
        raise RecurringProblem("One of these is money in and the other money out.")
    folded = 0
    todo: RecurringSeries | None = other
    while todo is not None:
        nxt = None
        if chain and todo.flag == "continues" and todo.continues_from_id not in (None, target.id):
            nxt = session.get(RecurringSeries, todo.continues_from_id)
        have = {k.payee_key for k in target.keys}
        for k in todo.keys:
            if k.payee_key not in have:
                target.keys.append(RecurringKey(payee_key=k.payee_key))
        session.execute(
            update(Transaction)
            .where(Transaction.recurring_id == todo.id)
            .values(recurring_id=target.id)
            .execution_options(synchronize_session=False)
        )
        session.execute(
            update(RecurringSeries)
            .where(RecurringSeries.continues_from_id == todo.id)
            .values(continues_from_id=None)
            .execution_options(synchronize_session=False)
        )
        if todo.first_paid_on and (
            target.first_paid_on is None or todo.first_paid_on < target.first_paid_on
        ):
            target.first_paid_on = todo.first_paid_on
        if todo.last_paid_on and (
            target.last_paid_on is None or todo.last_paid_on > target.last_paid_on
        ):
            target.last_paid_on = todo.last_paid_on
            target.last_amount_paise = todo.last_amount_paise
        session.delete(todo)
        session.flush()
        folded += 1
        todo = nxt
    session.refresh(target)
    if target.flag == "continues":
        target.flag = None
    target.continues_from_id = None
    if target.status == "suggested":
        target.status = "active"
    _recompute(session, target)
    session.flush()
    return folded


# --- confirmed series: payments, missed, ended ---------------------------------------------------


class RecurringProblem(Exception):
    """Why something can't be done as asked. Fixed text, safe to show."""


def amount_fits(s: RecurringSeries, amount: int) -> bool:
    if s.varies:
        return s.amount_min_paise * 0.5 <= amount <= s.amount_max_paise * 1.5
    tol = beat_of(s.rhythm, s.every_days).amount_tolerance
    return _within(s.amount_paise, amount, tol)


def _recompute(session: Session, s: RecurringSeries) -> None:
    """Dates and amounts from the series' own payments."""
    rows = list(
        session.execute(
            select(Transaction.posted_on, Transaction.amount_paise)
            .where(Transaction.recurring_id == s.id)
            .order_by(Transaction.posted_on, Transaction.id)
        )
    )
    if not rows:
        return
    amounts = [abs(int(a)) for _, a in rows]
    s.first_paid_on, s.last_paid_on = rows[0][0], rows[-1][0]
    s.last_amount_paise = amounts[-1]
    s.amount_min_paise, s.amount_max_paise = min(amounts), max(amounts)
    s.amount_paise = int(statistics.median(amounts)) if s.varies else amounts[-1]
    b = beat_of(s.rhythm, s.every_days)
    s.next_due_on = next_after(b, s.day_of_month, s.last_paid_on)


@dataclass
class MatchResult:
    matched: int = 0
    missed: int = 0
    ended: int = 0
    resumed: int = 0
    price_changed: int = 0

    def text(self) -> str:
        parts = [f"{self.matched} payment{'s' if self.matched != 1 else ''} matched"]
        if self.missed:
            parts.append(f"{self.missed} missed")
        if self.ended:
            parts.append(f"{self.ended} stopped")
        if self.price_changed:
            parts.append(f"{self.price_changed} changed price")
        if self.resumed:
            parts.append(f"{self.resumed} came back")
        return ", ".join(parts)


def _candidates(session: Session, s: RecurringSeries) -> list[Transaction]:
    keys = [k.payee_key for k in s.keys]
    if not keys:
        return []
    sign = Transaction.amount_paise < 0 if s.direction == "out" else Transaction.amount_paise > 0
    q = (
        select(Transaction)
        .outerjoin(Category, Transaction.category_id == Category.id)
        .where(
            Transaction.payee_key.in_(keys),
            sign,
            Transaction.recurring_id.is_(None),
            or_(Category.kind.is_(None), Category.kind != "transfer"),
        )
        .order_by(Transaction.posted_on, Transaction.id)
    )
    if s.last_paid_on is not None:
        q = q.where(Transaction.posted_on > s.last_paid_on)
    return [t for t in session.scalars(q) if abs(t.amount_paise) >= MIN_PAISE]


def match_series(session: Session, s: RecurringSeries, today: date, res: MatchResult) -> None:
    b = beat_of(s.rhythm, s.every_days)
    if s.status == "ended":
        if s.flag is None and any(
            amount_fits(s, abs(t.amount_paise)) for t in _candidates(session, s)
        ):
            s.flag = "resumed"
            res.resumed += 1
        return
    if s.status != "active":
        return
    due = s.next_due_on or (
        next_after(b, s.day_of_month, s.last_paid_on) if s.last_paid_on else None
    )
    for t in _candidates(session, s):
        amount = abs(t.amount_paise)
        if not amount_fits(s, amount):
            continue
        if due is not None:
            if t.posted_on < due - timedelta(days=b.tolerance):
                continue  # an extra payment, not this period's
            while t.posted_on > due + timedelta(days=window(b)):
                due = advance(b, s.day_of_month, due)
        t.recurring_id = s.id
        res.matched += 1
        if (
            not s.varies
            and s.direction == "out"
            and s.last_amount_paise
            and _price_moved(s.last_amount_paise, amount)
            and s.flag in (None, "missed")
        ):
            s.flag = "price_changed"
            res.price_changed += 1
        s.last_paid_on, s.last_amount_paise = t.posted_on, amount
        if s.first_paid_on is None:
            s.first_paid_on = t.posted_on
        if not s.varies:
            s.amount_paise = amount
        else:
            s.amount_min_paise = min(s.amount_min_paise, amount)
            s.amount_max_paise = max(s.amount_max_paise, amount)
        due = (
            advance(b, s.day_of_month, due)
            if due is not None and b.months
            else next_after(b, s.day_of_month, t.posted_on)
        )
        if s.flag == "missed":
            s.flag = None
    s.next_due_on = due
    state = state_of(s, today)
    if state == "stopped":
        s.status, s.flag = "ended", "missed"
        res.ended += 1
    elif state == "missed":
        if s.flag is None:
            s.flag = "missed"
            res.missed += 1
    elif s.flag == "missed":
        s.flag = None


def match(session: Session, today: date) -> MatchResult:
    """Confirmed series pick up their new payments; late ones are flagged missed, and a series
    two periods late is marked stopped (flagged, so you see it)."""
    res = MatchResult()
    for s in session.scalars(
        select(RecurringSeries)
        .where(RecurringSeries.status.in_(("active", "ended")))
        .order_by(RecurringSeries.id)
    ):
        match_series(session, s, today, res)
    session.flush()
    return res


def nightly(session: Session, today: date) -> str:
    """The sync's `recurring` step: match payments, then look for new suggestions."""
    m = match(session, today)
    d = detect(session, today)
    session.commit()
    return f"{m.text()}. {d.text()}"


# --- your answers --------------------------------------------------------------------------------


def confirm(
    session: Session,
    s: RecurringSeries,
    today: date,
    *,
    category_id: int | None = None,
    move_rows: bool = False,
    own_name: str | None = None,
) -> int:
    """Confirm a suggestion. With `move_rows`, its payments (and future ones, by a rule on payee
    and amount) move to `category_id`; rows you sorted yourself never move. Returns rows moved."""
    if s.status not in ("suggested", "dismissed"):
        raise RecurringProblem("This one is already confirmed.")
    moved = 0
    if category_id is not None:
        cat = session.get(Category, category_id)
        if cat is None:
            raise RecurringProblem("Unknown category.")
        s.category_id = cat.id
        s.kind = kind_for(cat, s.direction)
        if move_rows:
            moved = _move_rows(session, s, cat, own_name)
    s.status = "active"
    if s.flag == "continues":
        s.flag = None
    if state_of(s, today) == "stopped":
        s.status = "ended"
    session.flush()
    return moved


def _move_rows(session: Session, s: RecurringSeries, cat: Category, own_name: str | None) -> int:
    """M6's ask-once rule, narrowed to this series' amounts, then its rows sorted by it."""
    from hisaab.ledger import rules

    rows = list(session.scalars(select(Transaction).where(Transaction.recurring_id == s.id)))
    lo = int(s.amount_min_paise * (1 - CLUSTER_TOLERANCE))
    hi = int(s.amount_max_paise * (1 + CLUSTER_TOLERANCE))
    for key in sorted({k.payee_key for k in s.keys}):
        sample = next((t for t in rows if t.payee_key == key), None)
        payee = clean(sample.description).payee if sample is not None else None
        got = letters(payee)
        if not payee or not got:
            continue
        op = "starts" if len(got) >= KEY_LETTERS else "is"
        pattern = (key_prefix(payee) if op == "starts" else payee)[:300]
        rule = session.scalar(
            select(Rule).where(
                Rule.source != "builtin",
                Rule.field == "payee",
                Rule.op == op,
                Rule.pattern == pattern,
                Rule.direction == s.direction,
                Rule.min_paise == lo,
                Rule.max_paise == hi,
            )
        )
        if rule is None:
            rule = Rule(
                source="learned",
                field="payee",
                op=op,
                pattern=pattern,
                direction=s.direction,
                min_paise=lo,
                max_paise=hi,
                hits=0,
                enabled=True,
            )
            session.add(rule)
        rule.category_id = cat.id
        rule.enabled = True
        rule.position = rules.top_position(session)
        session.flush()
    before = {t.id: t.category_id for t in rows}
    ids = [t.id for t in rows if t.category_source != "manual"]
    rules.apply(session, own_name=own_name, ids=ids)
    return sum(1 for t in rows if t.category_id != before[t.id])


def dismiss(session: Session, s: RecurringSeries) -> None:
    """Not a recurring payment: remembered (payee, amount, rhythm) so it isn't suggested again."""
    session.execute(
        update(Transaction)
        .where(Transaction.recurring_id == s.id)
        .values(recurring_id=None)
        .execution_options(synchronize_session=False)
    )
    s.status, s.flag = "dismissed", None
    session.flush()


def end(session: Session, s: RecurringSeries) -> None:
    """You say it has stopped. Its payments stay linked; it can be brought back."""
    if s.status == "dismissed":
        raise RecurringProblem("A dismissed suggestion can't be ended; bring it back first.")
    s.status, s.flag = "ended", None
    session.flush()


def reopen(session: Session, s: RecurringSeries, today: date) -> MatchResult:
    """Bring an ended series back: it picks up the payments since it stopped."""
    if s.status not in ("ended", "dismissed"):
        raise RecurringProblem("Only an ended or dismissed series can be brought back.")
    s.status, s.flag = "active", None
    b = beat_of(s.rhythm, s.every_days)
    if s.last_paid_on is not None:
        s.next_due_on = next_after(b, s.day_of_month, s.last_paid_on)
    res = MatchResult()
    match_series(session, s, today, res)
    if s.status == "ended":  # nothing came since; it's back, but due now
        s.status = "active"
        s.flag = "missed"
        s.next_due_on = due_near(b, s.day_of_month, today)
    session.flush()
    return res


# --- card dues -----------------------------------------------------------------------------------


class CardDue(BaseModel):
    account_id: int
    account: str
    statement_id: int
    period_end: date | None
    due_date: date | None
    total_due_paise: int
    minimum_due_paise: int | None
    credit_limit_paise: int | None
    paid_paise: int = Field(description="Payments and credits on the card since the statement.")
    status: Literal["paid", "part_paid", "unpaid", "nothing_due"]
    overdue: bool
    seen_until: date | None = Field(
        description="The ledger's latest row on this card or a bank account: a payment after "
        "this can't be seen yet."
    )


def latest_bill(session: Session, account_id: int) -> StatementImport | None:
    return session.scalar(
        select(StatementImport)
        .where(
            StatementImport.account_id == account_id,
            StatementImport.kind == "card",
            StatementImport.total_due_paise.is_not(None),
            StatementImport.status.not_in(("failed", "scan", "mismatch")),
        )
        .order_by(StatementImport.period_end.desc(), StatementImport.id.desc())
        .limit(1)
    )


def card_due(session: Session, account: Account, today: date) -> CardDue | None:
    """A card's latest bill, and whether it's paid: payments and credits posted on the card after
    the statement date count, whenever the statement itself arrived."""
    si = latest_bill(session, account.id)
    if si is None or si.total_due_paise is None:
        return None
    q = select(Transaction.amount_paise).where(
        Transaction.account_id == account.id, Transaction.amount_paise > 0
    )
    if si.period_end is not None:
        q = q.where(Transaction.posted_on > si.period_end)
    paid = sum(int(a) for a in session.scalars(q))
    total = si.total_due_paise
    if paid < total and si.period_end is not None:
        paid += _paid_from_bank(session, account.id, si)
    banks = select(Account.id).where(Account.kind.in_(("bank", "cash", "wallet")))
    seen_until = session.scalar(
        select(func.max(Transaction.posted_on)).where(
            or_(Transaction.account_id == account.id, Transaction.account_id.in_(banks))
        )
    )
    status: Literal["paid", "part_paid", "unpaid", "nothing_due"]
    if total <= 0:
        status = "nothing_due"
    elif paid >= total:
        status = "paid"
    elif paid > 0:
        status = "part_paid"
    else:
        status = "unpaid"
    overdue = status in ("unpaid", "part_paid") and si.due_date is not None and si.due_date < today
    return CardDue(
        account_id=account.id,
        account=account.name,
        statement_id=si.id,
        period_end=si.period_end,
        due_date=si.due_date,
        total_due_paise=total,
        minimum_due_paise=si.minimum_due_paise,
        credit_limit_paise=si.credit_limit_paise,
        paid_paise=paid,
        status=status,
        overdue=overdue,
        seen_until=seen_until,
    )


ROUND_UP, ROUND_DOWN = 10_000, 100


def _paid_from_bank(session: Session, card_id: int, si: StatementImport) -> int:
    """A card bill paid from a bank account shows on the card only with the next statement (or
    gets paired with another card when the card number changed). A card bill payment from a
    bank of the total, or the minimum (rounded: ₹1 under to ₹100 over), after the statement date
    and by a week after the due date, counts for this bill."""
    assert si.period_end is not None
    until = (si.due_date or si.period_end + timedelta(days=30)) + timedelta(days=7)
    peers_here = select(Transaction.id).where(Transaction.account_id == card_id)
    amounts = {si.total_due_paise, si.minimum_due_paise} - {None, 0}
    if not amounts:
        return 0
    rows = session.execute(
        select(Transaction.amount_paise)
        .join(Category, Transaction.category_id == Category.id)
        .join(Account, Transaction.account_id == Account.id)
        .where(
            Category.name == "Card bill payment",
            Account.kind != "credit_card",
            or_(
                *(
                    Transaction.amount_paise.between(-(a + ROUND_UP), -(a - ROUND_DOWN))
                    for a in amounts
                    if a is not None
                )
            ),
            Transaction.posted_on > si.period_end,
            Transaction.posted_on <= until,
            or_(
                Transaction.transfer_peer_id.is_(None),
                Transaction.transfer_peer_id.not_in(peers_here),
            ),
        )
        .order_by(Transaction.amount_paise)
    ).all()
    return min(-int(rows[0][0]), si.total_due_paise or 0) if rows else 0


def card_dues(session: Session, today: date) -> list[CardDue]:
    out = []
    for a in session.scalars(
        select(Account)
        .where(Account.kind == "credit_card", Account.archived.is_(False))
        .order_by(Account.id)
    ):
        d = card_due(session, a, today)
        if d is not None:
            out.append(d)
    return out


# --- upcoming and flags --------------------------------------------------------------------------


class UpcomingItem(BaseModel):
    source: Literal["series", "card"]
    series_id: int | None = None
    account_id: int | None = None
    name: str
    kind: str
    due_on: date
    direction: Literal["in", "out"]
    amount_paise: int = Field(description="What to expect (positive); for a card, what's left.")
    varies: bool = False
    state: Literal["due", "missed", "paid", "part_paid", "unpaid", "nothing_due"]
    card: CardDue | None = None


class Upcoming(BaseModel):
    days: int
    items: list[UpcomingItem]
    out_paise: int
    in_paise: int


class Flag(BaseModel):
    kind: Literal["missed", "price_changed", "continues", "resumed", "stopped", "card_overdue"]
    text: str
    href: str
    series_id: int | None = None
    account_id: int | None = None


def upcoming(session: Session, today: date, days: int = 30) -> Upcoming:
    """Series due in the next `days` (and any already late), and card bills."""
    until = today + timedelta(days=days)
    items: list[UpcomingItem] = []
    for s in session.scalars(
        select(RecurringSeries).where(
            RecurringSeries.status == "active", RecurringSeries.next_due_on.is_not(None)
        )
    ):
        assert s.next_due_on is not None
        b = beat_of(s.rhythm, s.every_days)
        due = s.next_due_on
        late = state_of(s, today) != "on_track"
        n = 0
        while due <= until and n < 10:
            items.append(
                UpcomingItem(
                    source="series",
                    series_id=s.id,
                    account_id=s.account_id,
                    name=s.name,
                    kind=s.kind,
                    due_on=due,
                    direction="in" if s.direction == "in" else "out",
                    amount_paise=s.amount_paise,
                    varies=s.varies,
                    state="missed" if late and n == 0 else "due",
                )
            )
            due = advance(b, s.day_of_month, due)
            n += 1
    for d in card_dues(session, today):
        if d.due_date is None or not (today - timedelta(days=30) <= d.due_date <= until):
            continue
        items.append(
            UpcomingItem(
                source="card",
                account_id=d.account_id,
                name=d.account,
                kind="card",
                due_on=d.due_date,
                direction="out",
                amount_paise=max(0, d.total_due_paise - d.paid_paise),
                state=d.status,
                card=d,
            )
        )
    items.sort(key=lambda i: (i.due_on, i.name))
    return Upcoming(
        days=days,
        items=items,
        out_paise=sum(i.amount_paise for i in items if i.direction == "out"),
        in_paise=sum(i.amount_paise for i in items if i.direction == "in"),
    )


FLAG_TEXT = {
    "missed": "{name}: the {due} payment hasn't come",
    "price_changed": "{name} changed price: now {amount}",
    "continues": "{name} may be {old} continuing under a new payee",
    "resumed": "{name} was paid again after it stopped",
    "stopped": "{name} seems to have stopped",
}


def _rupees(paise: int) -> str:
    r = paise / 100
    return f"₹{r:,.0f}" if paise % 100 == 0 else f"₹{r:,.2f}"


def flags(session: Session, today: date) -> list[Flag]:
    """Anything to look at: a payment that hasn't come, a price change, a series that may carry
    on under a new payee, a card bill past its date."""
    out: list[Flag] = []
    series = list(
        session.scalars(
            select(RecurringSeries)
            .where(RecurringSeries.status.in_(("active", "ended")))
            .order_by(RecurringSeries.next_due_on)
        )
    )
    names = {s.id: s.name for s in series}
    for s in series:
        kind: str | None = s.flag
        if s.status == "active" and kind is None and state_of(s, today) != "on_track":
            kind = "missed"
        if s.status == "ended" and kind == "missed":
            kind = "stopped"
        if kind is None or kind not in FLAG_TEXT:
            continue
        due = s.next_due_on.strftime("%d %b").lstrip("0") if s.next_due_on else "last"
        text = FLAG_TEXT[kind].format(
            name=s.name,
            due=due,
            amount=_rupees(s.last_amount_paise or s.amount_paise),
            old=names.get(s.continues_from_id or 0, "an earlier series"),
        )
        out.append(
            Flag(kind=kind, text=text, href=f"/recurring?series={s.id}", series_id=s.id)  # type: ignore[arg-type]
        )
    for d in card_dues(session, today):
        if d.overdue and d.due_date is not None and (today - d.due_date).days <= 45:
            left = _rupees(d.total_due_paise - d.paid_paise)
            due = d.due_date.strftime("%d %b").lstrip("0")
            upto = (
                f" (your ledger runs to {d.seen_until.strftime('%d %b').lstrip('0')})"
                if d.seen_until is not None and d.seen_until < d.due_date
                else ""
            )
            out.append(
                Flag(
                    kind="card_overdue",
                    text=f"{d.account}: no payment seen for {left} of the bill due {due}{upto}",
                    href=f"/accounts/{d.account_id}",
                    account_id=d.account_id,
                )
            )
    return out
