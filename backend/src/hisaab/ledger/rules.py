"""Sorting transactions into categories.

For each row, the first of these that applies decides:

1. Set by you: left alone, always.
2. A transfer pair: a debit in one of your accounts and an equal credit in another, a few days
   apart, and no other row that could be either half. Both become transfers.
3. Your rules, top to bottom (made by hand, or learned when you said yes to "also the others").
4. The built-in rules, top to bottom.
5. Nothing matched: not sorted yet.

Re-running recomputes rows whose category came from a rule or from nothing, and can show what
would change first. Logs never carry narrations, payees or amounts.
"""

from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from hisaab.ledger import builtin_rules as pack
from hisaab.ledger.payee import KEY_LETTERS, clean, is_transfer_narration, key_prefix, letters
from hisaab.ledger.text import guess_payee, normalise_text
from hisaab.models import Account, AppMeta, Category, Rule, Transaction
from hisaab.statements.holder import holder_of

if TYPE_CHECKING:
    from hisaab.secretstore import SecretBox

log = logging.getLogger("hisaab.rules")

PACK_META = "rules.builtin_version"
# Days between the two halves of a transfer. Card credits post later than the bank debit.
WINDOW_DAYS = 3
CARD_WINDOW_DAYS = 5
OWN_TRANSFER = "Own transfer"
CARD_BILL = "Card bill payment"


# --- the built-in pack ---------------------------------------------------------------------------


def ensure_builtins(session: Session) -> None:
    """Write the built-in rules if this version of the pack isn't in the table yet. A rule you
    switched off stays off; one dropped from the pack goes."""
    meta = session.get(AppMeta, PACK_META)
    have = {r.builtin_key: r for r in session.scalars(select(Rule).where(Rule.source == "builtin"))}
    if meta is not None and meta.value == pack.PACK_VERSION and have:
        return
    cats = {c.name: c.id for c in session.scalars(select(Category))}
    keys = {b.key for b in pack.PACK}
    try:
        with session.begin_nested():
            for i, b in enumerate(pack.PACK):
                r = have.get(b.key)
                if r is None:
                    cat = cats.get(b.category)
                    if cat is None:  # renamed or merged away before this rule existed
                        continue
                    r = Rule(source="builtin", builtin_key=b.key, enabled=True, hits=0)
                    r.category_id = cat
                    session.add(r)
                r.position = i
                r.field, r.op, r.pattern = b.field, b.op, b.pattern
                r.direction, r.set_payee = b.direction, b.payee
            for key, r in have.items():
                if key not in keys:
                    session.delete(r)
            if meta is None:
                session.add(AppMeta(name=PACK_META, value=pack.PACK_VERSION))
            else:
                meta.value = pack.PACK_VERSION
    except IntegrityError:
        # Another process wrote the pack a moment ago: theirs is the same.
        log.info("Built-in rules were written by another process")
    session.flush()


# --- matching ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Facts:
    """What rules look at, worked out once per row."""

    payee: str | None
    payee_letters: str
    narration: str
    remark: str
    amount: int
    account_id: int
    transferish: bool


def facts_of(t: Transaction) -> Facts:
    c = clean(t.description)
    return Facts(
        payee=c.payee,
        payee_letters=letters(c.payee),
        narration=normalise_text(t.description),
        remark=normalise_text(c.remark or ""),
        amount=t.amount_paise,
        account_id=t.account_id,
        transferish=is_transfer_narration(t.description),
    )


def is_own_name(saved: str | None, payee: str | None) -> bool:
    """Is this UPI payee you? Uses the name saved for statement passwords. UPI names are cut
    at about 15 characters, so a long enough start of your name counts too."""
    if not saved or not payee:
        return False
    if holder_of(saved, payee) == "yes":
        return True
    got = letters(payee)
    if len(got) < 8:
        return False
    toks = [t for t in re.findall(r"[a-z]+", saved.lower()) if len(t) > 1]
    forms = {"".join(toks), "".join(reversed(toks))}
    return any(f.startswith(got) for f in forms)


def compile_pattern(pattern: str) -> re.Pattern[str]:
    """Raises re.error for a pattern that isn't a valid regular expression."""
    return re.compile(pattern, re.IGNORECASE)


@dataclass
class Compiled:
    rule: Rule
    needle: str
    regex: re.Pattern[str] | None

    def matches(self, f: Facts, own_name: str | None) -> bool:
        r = self.rule
        if r.account_id is not None and r.account_id != f.account_id:
            return False
        if r.direction == "out" and f.amount >= 0:
            return False
        if r.direction == "in" and f.amount <= 0:
            return False
        size = abs(f.amount)
        if r.min_paise is not None and size < r.min_paise:
            return False
        if r.max_paise is not None and size > r.max_paise:
            return False
        if r.op == "own_name":
            return f.transferish and is_own_name(own_name, f.payee)
        value = (
            f.payee_letters
            if r.field == "payee"
            else f.remark
            if r.field == "remark"
            else f.narration
        )
        if not value:
            return False
        if r.op == "pattern":
            return self.regex is not None and self.regex.search(value) is not None
        if not self.needle:
            return False
        if r.op == "is":
            return value == self.needle
        if r.op == "starts":
            return value.startswith(self.needle)
        return self.needle in value


def compile_rule(r: Rule) -> Compiled:
    needle = letters(r.pattern) if r.field == "payee" else normalise_text(r.pattern)
    regex = None
    if r.op == "pattern":
        try:
            regex = compile_pattern(r.pattern)
        except re.error:
            log.warning("Rule %s has a pattern that doesn't compile; skipped", r.id)
    return Compiled(r, needle, regex)


def ordered_rules(session: Session) -> list[Rule]:
    """Your rules by position, then the built-in ones by position."""
    rules = list(session.scalars(select(Rule).where(Rule.enabled.is_(True))))
    return sorted(rules, key=lambda r: (r.source == "builtin", r.position, r.id))


def first_match(compiled: Sequence[Compiled], f: Facts, own_name: str | None) -> Rule | None:
    for c in compiled:
        if c.matches(f, own_name):
            return c.rule
    return None


def own_name_of(session: Session, box: SecretBox | None) -> str | None:
    if box is None:
        return None
    from hisaab.docs import passwords

    return passwords.get_facts(session, box).get("name")


# --- transfer pairs ------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Half:
    id: int
    account_id: int
    posted_on: date
    amount: int


def find_pairs(
    pool: Iterable[_Half], targets: set[int] | None, card_accounts: set[int], demo: set[int]
) -> list[tuple[int, int]]:
    """(debit id, credit id) pairs: same amount, opposite sign, two different accounts, within
    the window, and exactly one candidate on each side. At least one half must be in `targets`
    (None: any)."""
    by_size: dict[int, list[_Half]] = defaultdict(list)
    for h in pool:
        if h.amount:
            by_size[abs(h.amount)].append(h)

    def fits(d: _Half, c: _Half) -> bool:
        if d.account_id == c.account_id or ((d.account_id in demo) != (c.account_id in demo)):
            return False
        window = (
            CARD_WINDOW_DAYS
            if d.account_id in card_accounts or c.account_id in card_accounts
            else WINDOW_DAYS
        )
        return abs((d.posted_on - c.posted_on).days) <= window

    pairs = []
    for halves in by_size.values():
        debits = [h for h in halves if h.amount < 0]
        credits = [h for h in halves if h.amount > 0]
        if not debits or not credits:
            continue
        for d in debits:
            cands = [c for c in credits if fits(d, c)]
            if len(cands) != 1:
                continue
            c = cands[0]
            if targets is not None and d.id not in targets and c.id not in targets:
                continue
            if sum(1 for x in debits if fits(x, c)) != 1:
                continue
            pairs.append((d.id, c.id))
    return pairs


# --- applying ------------------------------------------------------------------------------------


@dataclass
class Change:
    txn_id: int
    category_id: int | None
    source: str | None
    rule_id: int | None
    peer_id: int | None
    set_payee: str | None


@dataclass
class ApplyResult:
    checked: int = 0
    changed: int = 0
    sorted: int = 0
    unsorted: int = 0
    pairs: int = 0
    rule_changes: int = 0
    # Category name → rows gained (positive) or lost (negative).
    deltas: dict[str, int] = field(default_factory=dict)

    def text(self) -> str:
        if not self.checked:
            return "Nothing new to sort"
        parts = [f"sorted {self.sorted}", f"{self.unsorted} not sorted"]
        if self.pairs:
            parts.append(f"{self.pairs} transfer pair{'s' if self.pairs != 1 else ''} found")
        return ", ".join(parts).capitalize()


def fill_keys(session: Session) -> int:
    """Give rows from before M6 a payee key and remark. '' means: no letters to key on."""
    rows = list(session.scalars(select(Transaction).where(Transaction.payee_key.is_(None))))
    for t in rows:
        c = clean(t.description)
        t.payee_key = c.key or ""
        if t.upi_remark is None:
            t.upi_remark = c.remark
        if t.payee is not None and t.payee == guess_payee(t.description) and c.payee:
            t.payee = c.payee[:200]
    if rows:
        session.flush()
    return len(rows)


def apply(
    session: Session,
    *,
    own_name: str | None = None,
    ids: Iterable[int] | None = None,
    only_unsorted: bool = False,
    dry_run: bool = False,
) -> ApplyResult:
    """Sort rows by the rules. `ids`: only these rows (new ones); `only_unsorted`: only rows not
    sorted yet; neither: every row not set by you. With `dry_run` nothing is written."""
    ensure_builtins(session)
    fill_keys(session)
    target_ids = set(ids) if ids is not None else None
    q = select(Transaction).where(
        or_(Transaction.category_source.is_(None), Transaction.category_source != "manual")
    )
    if target_ids is not None:
        if not target_ids:
            return ApplyResult()
        q = q.where(Transaction.id.in_(target_ids))
    if only_unsorted:
        q = q.where(Transaction.category_source.is_(None))
    rows = list(session.scalars(q.order_by(Transaction.id)))
    # A row already paired stays paired: the pair is checked when one half goes away.
    rows = [
        t
        for t in rows
        if not (t.category_source == "transfer" and t.transfer_peer_id not in (None, t.id))
    ]
    result = ApplyResult(checked=len(rows))
    if not rows:
        return result

    accounts = {a.id: a for a in session.scalars(select(Account))}
    cards = {i for i, a in accounts.items() if a.kind == "credit_card"}
    demo = {i for i, a in accounts.items() if a.is_demo}
    cats = {c.id: c for c in session.scalars(select(Category))}
    by_name = {(c.kind, c.name): c.id for c in cats.values()}

    # Pairs: the pool is every unpaired row not set by you, so a new row finds its other half
    # among rows sorted earlier.
    pool = [
        _Half(i, a, d, amt)
        for i, a, d, amt in session.execute(
            select(
                Transaction.id,
                Transaction.account_id,
                Transaction.posted_on,
                Transaction.amount_paise,
            ).where(
                Transaction.transfer_peer_id.is_(None),
                or_(Transaction.category_source.is_(None), Transaction.category_source != "manual"),
            )
        )
    ]
    row_ids = {t.id for t in rows}
    pairs = find_pairs(pool, row_ids, cards, demo)
    changes: dict[int, Change] = {}
    extra: dict[int, Transaction] = {}
    for d, c in pairs:
        for half in (d, c):
            if half not in row_ids:
                t = session.get(Transaction, half)
                if t is not None:
                    extra[half] = t
    pool_by_id = {h.id: h for h in pool}
    for d, c in pairs:
        is_card = pool_by_id[d].account_id in cards or pool_by_id[c].account_id in cards
        cat = by_name.get(("transfer", CARD_BILL if is_card else OWN_TRANSFER))
        changes[d] = Change(d, cat, "transfer", None, c, None)
        changes[c] = Change(c, cat, "transfer", None, d, None)
    result.pairs = len(pairs)

    compiled = [compile_rule(r) for r in ordered_rules(session)]
    for t in rows:
        if t.id in changes:
            continue
        rule = first_match(compiled, facts_of(t), own_name)
        if rule is None:
            changes[t.id] = Change(t.id, None, None, None, t.transfer_peer_id, None)
        else:
            changes[t.id] = Change(
                t.id, rule.category_id, "rule", rule.id, t.transfer_peer_id, rule.set_payee
            )

    every = {t.id: t for t in rows} | extra
    named = Counter[str]()
    set_payees = {c.rule.set_payee for c in compiled if c.rule.set_payee}
    now = datetime.now(UTC)
    hits: Counter[int] = Counter()
    for tid, ch in changes.items():
        t = every[tid]
        if tid in row_ids:
            if ch.category_id is not None:
                result.sorted += 1
            else:
                result.unsorted += 1
        if t.category_id != ch.category_id:
            result.changed += 1
            if t.category_id is not None and t.category_id in cats:
                named[cats[t.category_id].name] -= 1
            if ch.category_id is not None and ch.category_id in cats:
                named[cats[ch.category_id].name] += 1
        elif t.rule_id != ch.rule_id or t.category_source != ch.source:
            result.rule_changes += 1
        if dry_run:
            continue
        if ch.rule_id is not None and t.rule_id != ch.rule_id:
            hits[ch.rule_id] += 1
        t.category_id, t.category_source, t.rule_id = ch.category_id, ch.source, ch.rule_id
        t.transfer_peer_id = ch.peer_id
        cp = clean(t.description)
        auto = {None, "", guess_payee(t.description), cp.payee} | set_payees
        shown = ch.set_payee or cp.payee
        if t.payee in auto and shown:
            t.payee = shown[:200]
    result.deltas = {k: v for k, v in sorted(named.items(), key=lambda kv: -abs(kv[1])) if v}
    if not dry_run:
        for rid, n in hits.items():
            session.execute(
                update(Rule).where(Rule.id == rid).values(hits=Rule.hits + n, last_hit_at=now)
            )
        session.flush()
    return result


def sort_new(session: Session, ids: Iterable[int], box: SecretBox | None = None) -> ApplyResult:
    """New rows from an import, a statement or a manual add go through the rules as they come."""
    ids = list(ids)
    if not ids:
        return ApplyResult()
    return apply(session, own_name=own_name_of(session, box), ids=ids)


# --- pairs by hand, and rows going away ----------------------------------------------------------


class RuleProblem(Exception):
    """Why something can't be done as asked. Fixed text, safe to show."""


def release_peers(session: Session, doomed: Iterable[int]) -> list[int]:
    """Rows about to be deleted: their other halves become unpaired and, if their category came
    from the pair, unsorted (sort them again with `apply(ids=…)` after the delete)."""
    doomed = set(doomed)
    if not doomed:
        return []
    out = []
    for chunk in _chunks(sorted(doomed)):
        for p in session.scalars(
            select(Transaction).where(
                Transaction.transfer_peer_id.in_(chunk), Transaction.id.not_in(doomed)
            )
        ):
            p.transfer_peer_id = None
            if p.category_source == "transfer":
                p.category_source, p.category_id, p.rule_id = None, None, None
            out.append(p.id)
    session.flush()
    return out


def _chunks(ids: list[int], n: int = 500) -> Iterable[list[int]]:
    for i in range(0, len(ids), n):
        yield ids[i : i + n]


def unpair(session: Session, t: Transaction, own_name: str | None = None) -> list[int]:
    """Undo a pair. Neither half is paired again by itself (each points at itself); both are
    sorted by the rules again unless you set their category."""
    peer = (
        session.get(Transaction, t.transfer_peer_id)
        if t.transfer_peer_id not in (None, t.id)
        else None
    )
    halves = [t] + ([peer] if peer is not None else [])
    for h in halves:
        h.transfer_peer_id = h.id
        if h.category_source == "transfer":
            h.category_source, h.category_id, h.rule_id = None, None, None
    session.flush()
    apply(session, own_name=own_name, ids=[h.id for h in halves])
    return [h.id for h in halves]


def pair(session: Session, a: Transaction, b: Transaction) -> None:
    """Pair two rows by hand: both become transfers."""
    if a.id == b.id or a.account_id == b.account_id:
        raise RuleProblem("A transfer is between two different accounts.")
    if a.amount_paise != -b.amount_paise or a.amount_paise == 0:
        raise RuleProblem("The two halves of a transfer are the same amount, one in and one out.")
    for h in (a, b):
        if h.transfer_peer_id not in (None, h.id, a.id, b.id):
            raise RuleProblem("One of these is already paired with another row. Unpair it first.")
    cards = {
        i
        for (i,) in session.execute(
            select(Account.id).where(
                Account.id.in_([a.account_id, b.account_id]), Account.kind == "credit_card"
            )
        )
    }
    cat = session.scalar(
        select(Category.id).where(
            Category.kind == "transfer", Category.name == (CARD_BILL if cards else OWN_TRANSFER)
        )
    )
    a.transfer_peer_id, b.transfer_peer_id = b.id, a.id
    for h in (a, b):
        h.category_source, h.category_id, h.rule_id = "transfer", cat, None
    session.flush()


# --- learning from you ---------------------------------------------------------------------------


def _same_payee(session: Session, t: Transaction) -> list[Transaction]:
    """Other rows from this payee, the same way round, that rules may still sort."""
    if not t.payee_key:
        return []
    sign = Transaction.amount_paise < 0 if t.amount_paise < 0 else Transaction.amount_paise > 0
    return list(
        session.scalars(
            select(Transaction).where(
                Transaction.payee_key == t.payee_key,
                sign,
                Transaction.id != t.id,
                or_(Transaction.category_source.is_(None), Transaction.category_source == "rule"),
            )
        )
    )


def others_like(session: Session, t: Transaction) -> int:
    """How many other rows "also the others from this payee" would change."""
    fill_keys(session)
    return sum(1 for x in _same_payee(session, t) if x.category_id != t.category_id)


def top_position(session: Session) -> int:
    top = session.scalar(select(func.min(Rule.position)).where(Rule.source != "builtin"))
    return (top if top is not None else 1) - 1


def learn(
    session: Session, t: Transaction, category_id: int, own_name: str | None = None
) -> tuple[Rule, ApplyResult]:
    """'Also the other rows from this payee, and future ones': a rule at the top of your list,
    then the rows it covers sorted by it."""
    fill_keys(session)
    payee = clean(t.description).payee
    got = letters(payee)
    if not payee or not got:
        raise RuleProblem("This row has no payee name to make a rule from.")
    op = "starts" if len(got) >= KEY_LETTERS else "is"
    pattern = key_prefix(payee) if op == "starts" else payee
    direction = "out" if t.amount_paise < 0 else "in"
    rule = session.scalar(
        select(Rule).where(
            Rule.source != "builtin",
            Rule.field == "payee",
            Rule.op == op,
            Rule.pattern == pattern[:300],
            Rule.direction == direction,
            Rule.account_id.is_(None),
            and_(Rule.min_paise.is_(None), Rule.max_paise.is_(None)),
        )
    )
    if rule is None:
        rule = Rule(
            source="learned",
            field="payee",
            op=op,
            pattern=pattern[:300],
            direction=direction,
            hits=0,
            enabled=True,
        )
        session.add(rule)
    rule.category_id = category_id
    rule.enabled = True
    rule.position = top_position(session)
    session.flush()
    ids = [x.id for x in _same_payee(session, t)]
    return rule, apply(session, own_name=own_name, ids=ids)


# --- why a row has its category ------------------------------------------------------------------

FIELD_WORDS = {"payee": "Payee", "narration": "Narration", "remark": "UPI note"}
OP_WORDS = {
    "contains": "contains",
    "starts": "starts with",
    "is": "is",
    "pattern": "matches",
    "own_name": "is",
}


def rule_label(r: Rule) -> str:
    """'Payee starts with "Shree Krishna"', or the built-in merchant's name."""
    if r.op == "own_name":
        return "Your own name"
    if r.source == "builtin":
        name = r.set_payee or pack.LABELS.get(r.builtin_key or "", r.builtin_key or "rule")
        return f"Built-in: {name}"
    return f'{FIELD_WORDS.get(r.field, r.field)} {OP_WORDS.get(r.op, r.op)} "{r.pattern}"'
