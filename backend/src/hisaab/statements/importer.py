"""Turning a bank or card statement in the Postbox into ledger transactions.

A statement goes into the ledger by itself only when it adds up to the paisa, its account is
known and no row is in doubt. Otherwise it waits under Needs you, saying why. Every statement
posted is one import batch, so it can be undone in one go; rows the ledger already had are
never added twice, only marked as confirmed by the statement.

Logs and messages never carry narrations, amounts or account numbers.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from hisaab.docs import passwords
from hisaab.docs.classify import match_account, sender_domain
from hisaab.docs.ingest import MANUAL
from hisaab.docs.vault import Vault, VaultError
from hisaab.ledger import balances, matcher, rules
from hisaab.ledger.csvimport import fingerprint_keys
from hisaab.ledger.payee import clean
from hisaab.models import (
    Account,
    DocRule,
    Document,
    ImportBatch,
    StatementImport,
    Transaction,
)
from hisaab.secretstore import SecretBox
from hisaab.statements import formats
from hisaab.statements.check import Check, check
from hisaab.statements.holder import Holder, holder_of
from hisaab.statements.identity import (
    account_key,
    bank_from_ifsc,
    is_statement_key,
    legacy_key,
)
from hisaab.statements.model import Kind, Statement
from hisaab.statements.words import ScanError, StatementError, read_pages

log = logging.getLogger("hisaab.statements")

KIND_OF: dict[str, Kind] = {"bank_statement": "bank", "card_statement": "card"}
DOC_KINDS = tuple(KIND_OF)
# Statuses that wait for a person. "posted" is done; "scan" and "failed" can't be read.
NEEDS_YOU = ("mismatch", "needs_account", "ambiguous", "scan")


class PostError(Exception):
    """Why a statement can't be posted as asked. Fixed text."""


@dataclass
class Summary:
    read: int = 0
    posted: int = 0
    waiting: int = 0
    needs_you: int = 0
    failed: int = 0

    def text(self) -> str:
        if not self.read:
            return "No new statements to read"
        parts = [f"{self.read} statement{'s' if self.read != 1 else ''} read"]
        if self.posted:
            parts.append(f"{self.posted} posted")
        if self.waiting:
            parts.append(f"{self.waiting} waiting for you to post")
        if self.needs_you:
            parts.append(f"{self.needs_you} need{'s' if self.needs_you == 1 else ''} you")
        if self.failed:
            parts.append(f"{self.failed} couldn't be read")
        return " · ".join(parts)


# --- reading ------------------------------------------------------------------------------------


def _password(session: Session, box: SecretBox | None, doc: Document) -> str:
    if not doc.encrypted or doc.unlocked_with in ("empty", "none"):
        return ""
    if not doc.unlocked_with:
        raise StatementError("This statement is still locked. Add its password in the Postbox.")
    pw = passwords.resolve(session, box, doc.unlocked_with) if box else None
    if pw is None:
        raise StatementError("The password that opened this statement was removed.")
    return pw


def read_document(
    session: Session, vault: Vault, box: SecretBox | None, doc: Document
) -> Statement:
    kind = KIND_OF.get(doc.kind)
    if kind is None:
        raise StatementError("This document isn't filed as a bank or card statement.")
    try:
        data = vault.get(doc.sha256)
    except VaultError as exc:
        raise StatementError("The original file is missing from the vault.") from exc
    pages = read_pages(data, _password(session, box, doc), encrypted=doc.encrypted)
    return formats.read(pages, kind, doc.institution)


# --- what each row is -----------------------------------------------------------------------------

RowStatus = Literal["new", "matched", "ambiguous", "added"]


@dataclass
class PlanRow:
    n: int
    status: RowStatus
    txn_id: int | None = None
    candidates: list[int] = field(default_factory=list)


@dataclass
class Plan:
    rows: list[PlanRow]
    hashes: list[str]
    unmatched: list[int]  # ledger rows in the period that the statement doesn't have

    def count(self, *status: RowStatus) -> int:
        return sum(1 for r in self.rows if r.status in status)


def _span(s: Statement) -> tuple[date, date] | None:
    start = s.period_start or s.first_date
    end = s.period_end or s.last_date
    if start is None or end is None:
        return None
    return (min(start, s.first_date or start), max(end, s.last_date or end))


def plan(session: Session, account_id: int, s: Statement, si: StatementImport | None) -> Plan:
    hashes = fingerprint_keys(
        (r.posted_on, r.amount_paise, r.description, r.reference) for r in s.rows
    )
    span = _span(s)
    if span is None:
        return Plan([], hashes, [])
    start, end = span
    own: dict[str, int] = {}
    if si is not None and si.import_id is not None:
        own = {
            h: tid
            for tid, h in session.execute(
                select(Transaction.id, Transaction.dedupe_hash).where(
                    Transaction.import_id == si.import_id
                )
            ).all()
            if h
        }
    exact: dict[str, int] = {}
    wanted = [h for h in hashes if h not in own]
    for i in range(0, len(wanted), 500):
        exact.update(
            {
                h: tid
                for tid, h in session.execute(
                    select(Transaction.id, Transaction.dedupe_hash).where(
                        Transaction.account_id == account_id,
                        Transaction.dedupe_hash.in_(wanted[i : i + 500]),
                    )
                ).all()
                if h
            }
        )
    exact_ids = set(exact.values())
    existing = matcher.load_existing(
        session, account_id, start, end, exclude=set(own.values()) | exact_ids
    )
    existing = _not_accounted_for(session, existing, start, end)
    rows: dict[int, PlanRow] = {}
    incoming = []
    for r, h in zip(s.rows, hashes, strict=True):
        if h in own:
            rows[r.n] = PlanRow(r.n, "added", own[h])
        elif h in exact:
            rows[r.n] = PlanRow(r.n, "matched", exact[h])
        else:
            incoming.append(
                matcher.Incoming(r.n, r.posted_on, r.amount_paise, r.description, r.reference)
            )
    for key, o in matcher.match_rows(incoming, existing, covers=(start, end)).items():
        rows[key] = PlanRow(key, o.kind, o.txn_id, o.candidates)
    seen = {p.txn_id for p in rows.values() if p.txn_id is not None}
    unmatched = [
        e.id
        for e in existing
        if start <= e.posted_on <= end
        and e.id not in seen
        and (si is None or not _confirmed_by(session, e.id, si.id))
    ]
    return Plan([rows[r.n] for r in s.rows], hashes, unmatched)


def _not_accounted_for(
    session: Session, existing: list[matcher.Existing], start: date, end: date
) -> list[matcher.Existing]:
    """Leave out ledger rows just outside the period that another statement already holds.

    The matcher looks a few days either side of the period for a row someone typed in with a
    slightly different date. A row that another statement added or confirmed is that
    statement's own, so it can't also be a row of this one, however alike the two look: a
    monthly charge at the end of one month and again at the start of the next, say.
    """
    outside = [e.id for e in existing if not start <= e.posted_on <= end]
    if not outside:
        return existing
    held: set[int] = set()
    for i in range(0, len(outside), 500):
        held.update(
            session.scalars(
                select(Transaction.id)
                .outerjoin(ImportBatch, ImportBatch.id == Transaction.import_id)
                .where(
                    Transaction.id.in_(outside[i : i + 500]),
                    or_(ImportBatch.kind == "statement", Transaction.confirmed_by.is_not(None)),
                )
            )
        )
    return [e for e in existing if e.id not in held]


def _confirmed_by(session: Session, txn_id: int, si_id: int) -> bool:
    return bool(
        session.scalar(
            select(exists().where(Transaction.id == txn_id, Transaction.confirmed_by == si_id))
        )
    )


# --- which account --------------------------------------------------------------------------------


_ACCOUNT_KINDS = {"bank_statement": ("bank",), "card_statement": ("credit_card",)}


def _fits(doc: Document, s: Statement, account: Account) -> bool:
    """Could this statement be this account's? Its kind, and its last 4 digits if both have them."""
    if account.kind not in _ACCOUNT_KINDS.get(doc.kind, (account.kind,)):
        return False
    return not (s.mask and account.mask and account.mask != s.mask)


_SHORT = {"Kotak Mahindra Bank": "Kotak", "State Bank of India": "SBI"}
SOMEONE_ELSE = (
    "This statement seems to be in someone else's name. If it's an account you track, pick it."
)


def _short(institution: str | None) -> str:
    name = institution or "Bank"
    return _SHORT.get(name, name.removesuffix(" Bank").strip() or name)


def _key_of(box: SecretBox | None, doc: Document, s: Statement) -> str | None:
    if not s.number or box is None:
        return None  # no secret to key the number with: go by the last 4 digits only
    return account_key(box, doc.institution, s.kind, s.number)


def _found_by_key(
    session: Session, box: SecretBox | None, doc: Document, s: Statement
) -> Account | None:
    key = _key_of(box, doc, s)
    if key is None or s.number is None:
        return None
    account = session.scalar(select(Account).where(Account.external_key == key))
    if account is None:
        # Made by the first version, with an unkeyed hash: re-key it now.
        old = legacy_key(doc.institution, s.kind, s.number)
        account = session.scalar(select(Account).where(Account.external_key == old))
        if account is not None:
            account.external_key = key
    if account is None and box is not None and s.number.isdigit() and len(s.number) > 4:
        # The full number, where the bank's emailed statements print it masked
        # ("XXXXXXXX1234", as ICICI does): the same bank, kind, length and last 4 digits.
        masked = "X" * (len(s.number) - 4) + s.number[-4:]
        account = session.scalar(
            select(Account).where(
                Account.external_key == account_key(box, doc.institution, s.kind, masked)
            )
        )
    return account


def _create_for(
    session: Session, box: SecretBox | None, doc: Document, s: Statement
) -> Account | None:
    """A new account for a number no account has yet: one per bank account or card."""
    key = _key_of(box, doc, s)
    if key is None or not s.mask or doc.kind not in _ACCOUNT_KINDS:
        return None
    if s.kind == "card":
        kind, label = "credit_card", "Card"
    else:
        kind, label = "bank", "Savings" if "savings" in s.header.lower() else "Account"
    account = Account(
        name=f"{_short(doc.institution)} {label} ··{s.mask}"[:100],
        kind=kind,
        institution=doc.institution,
        mask=s.mask,
        external_key=key,
        notes="Found from its statements.",
    )
    try:
        with session.begin_nested():
            session.add(account)
    except IntegrityError:
        # Another reader made this account a moment ago: use theirs.
        return session.scalar(select(Account).where(Account.external_key == key))
    return account


def holder(session: Session, box: SecretBox | None, s: Statement) -> Holder:
    """Whether the name saved for statement passwords is the one on this statement."""
    if box is None:
        return "maybe"
    return holder_of(passwords.get_facts(session, box).get("name"), s.header)


def resolve_account(
    session: Session,
    doc: Document,
    s: Statement,
    whose: Holder = "maybe",
    box: SecretBox | None = None,
) -> Account | None:
    if doc.account_id is not None:
        account = session.get(Account, doc.account_id)
        # You (or one of your rules) filed it: that stands.
        chosen = doc.classified_by == MANUAL or (doc.classified_by or "").startswith("rule:")
        if account is not None and chosen:
            return account
    if not doc.institution and doc.kind in _ACCOUNT_KINDS:
        # A bank the Postbox doesn't know by name: its IFSC says which it is.
        doc.institution = bank_from_ifsc(s.header)
    # The printed number is the surest sign: an account that has it takes the statement,
    # whatever the name check says.
    account = _found_by_key(session, box, doc, s)
    if account is not None:
        doc.account_id = None if account.archived else account.id
        return None if account.archived else account  # closed: say where this one goes
    if whose == "no":
        # Someone else's statement isn't filed under an account by guesswork.
        doc.account_id = None
        return None
    account = None
    if doc.account_id is not None:
        # The Postbox's guess. It must still fit: a bank statement's narrations can carry a
        # card's number.
        guess = session.get(Account, doc.account_id)
        if guess is not None and _could_be(doc, s, guess):
            account = guess
    if account is None:
        accounts = list(session.scalars(select(Account)))
        found = match_account(
            doc.kind, f"XXXX{s.mask}" if s.mask else None, doc.institution, accounts
        )
        account = session.get(Account, found) if found is not None else None
        if account is not None and not _could_be(doc, s, account):
            account = None
    if account is not None and s.mask and account.mask == s.mask:
        _keep_key(session, box, doc, s, account)  # matched on its last 4: it learns the number
    if account is None:
        account = _create_for(session, box, doc, s)
    doc.account_id = account.id if account is not None else None
    return account


def _could_be(doc: Document, s: Statement, account: Account) -> bool:
    """An account found by its last 4 digits or its bank: does nothing rule it out?"""
    if not _fits(doc, s, account):
        return False
    if s.number:
        if is_statement_key(account.external_key):
            return False  # it has a number of its own, and it isn't this one
        if account.mask != s.mask:
            return False  # only "the one account at this bank": with a number, be surer
    return not (doc.institution and account.institution and account.institution != doc.institution)


def _keep_key(
    session: Session, box: SecretBox | None, doc: Document, s: Statement, account: Account
) -> None:
    """Remember the number's key on an account found by its last 4 digits, for next time."""
    key = _key_of(box, doc, s)
    if account.external_key or key is None:
        return
    if session.scalar(select(exists().where(Account.external_key == key))):
        return
    account.external_key = key


def remember_account(
    session: Session, doc: Document, si: StatementImport, account: Account
) -> None:
    """File this statement under `account`, and file next month's the same way."""
    doc.account_id = account.id
    doc.classified_by = MANUAL
    if not account.mask and si.mask:
        account.mask = si.mask
    domain = sender_domain(doc.sender)
    if not domain:
        return
    sender = f"@{domain}"
    text = si.mask or None
    same = session.scalar(
        select(DocRule).where(
            DocRule.match_sender == sender,
            DocRule.match_text == text if text else DocRule.match_text.is_(None),
            DocRule.kind == doc.kind,
        )
    )
    if same is not None:
        same.account_id = account.id
        return
    session.add(
        DocRule(
            name=f"{doc.institution or domain} statements"[:100],
            match_sender=sender,
            match_text=text,
            kind=doc.kind,
            institution=doc.institution,
            account_id=account.id,
        )
    )


# --- reading one document ------------------------------------------------------------------------


def _record(si: StatementImport, s: Statement, c: Check) -> None:
    si.format, si.format_version, si.kind = s.format, s.version, s.kind
    si.mask = s.mask
    si.period_start, si.period_end = s.period_start, s.period_end
    if s.kind == "bank":
        si.opening_paise, si.closing_paise = c.opening_paise, c.closing_paise
        if si.opening_paise is None:
            si.opening_paise = s.opening_paise
        if si.closing_paise is None:
            si.closing_paise = s.closing_paise
    else:
        si.previous_balance_paise = s.previous_balance_paise
        si.total_due_paise = s.total_due_paise
        si.minimum_due_paise = s.minimum_due_paise
        si.due_date = s.due_date
        si.credit_limit_paise = s.credit_limit_paise
    si.rows_found = len(s.rows)


def _row_for(session: Session, doc: Document) -> StatementImport:
    si = session.scalar(select(StatementImport).where(StatementImport.document_id == doc.id))
    if si is None:
        si = StatementImport(
            document_id=doc.id,
            kind=KIND_OF.get(doc.kind, "bank"),
            status="failed",
            rows_found=0,
            rows_added=0,
            rows_matched=0,
            rows_ambiguous=0,
        )
        session.add(si)
    return si


def import_document(
    session: Session,
    vault: Vault,
    box: SecretBox | None,
    doc: Document,
    *,
    auto_post: bool = True,
) -> StatementImport:
    """Read one statement, check it, and post it if nothing about it is in doubt."""
    si = _row_for(session, doc)
    try:
        session.flush()
    except IntegrityError:
        # Another run is reading the same statement right now; it'll record the result.
        session.rollback()
        found = session.scalar(select(StatementImport).where(StatementImport.document_id == doc.id))
        if found is None:
            raise
        return found
    if si.status == "posted":
        return si
    si.kind = KIND_OF.get(doc.kind, si.kind)
    si.rows_added = si.rows_matched = si.rows_ambiguous = 0
    try:
        s = read_document(session, vault, box, doc)
    except ScanError as exc:
        si.status, si.message = "scan", str(exc)[:500]
        session.commit()
        log.info("Statement document %s is a scan", doc.id)
        return si
    except StatementError as exc:
        si.status, si.message = "failed", str(exc)[:500]
        session.commit()
        log.info("Statement document %s couldn't be read", doc.id)
        return si
    c = check(s)
    _record(si, s, c)
    if doc.period_end is None:
        doc.period_start, doc.period_end = s.period_start, s.period_end
    whose = holder(session, box, s)
    account = resolve_account(session, doc, s, whose, box)
    si.account_id = account.id if account is not None else None

    if c.checked and not c.ok:
        si.status, si.message = "mismatch", c.message
    elif account is None:
        si.status = "needs_account"
        si.message = (
            SOMEONE_ELSE
            if whose == "no"
            else "Pick the account this statement belongs to, or create one."
        )
    elif account.tracking != "transactions":
        si.status = "needs_account"
        si.message = "That account is tracked by its value. Pick one that keeps transactions."
    else:
        p = plan(session, account.id, s, si)
        si.rows_matched = p.count("matched")
        si.rows_ambiguous = p.count("ambiguous")
        if si.rows_ambiguous:
            si.status = "ambiguous"
            n = si.rows_ambiguous
            si.message = (
                f"{n} row{'s' if n != 1 else ''} might already be in your ledger. Say which."
            )
        elif not c.checked:
            si.status, si.message = "waiting", c.message
        elif not auto_post:
            si.status, si.message = "waiting", "Read and checked. Post it when you're ready."
        else:
            _apply(session, si, doc, account, s, p, {}, box)
    session.commit()
    log.info(
        "Statement document %s: %s (%s rows, format %s v%s)",
        doc.id,
        si.status,
        si.rows_found,
        si.format,
        si.format_version,
    )
    return si


def _apply(
    session: Session,
    si: StatementImport,
    doc: Document,
    account: Account,
    s: Statement,
    p: Plan,
    choices: Mapping[int, int | None],
    box: SecretBox | None = None,
) -> None:
    for row in p.rows:
        if row.status == "ambiguous" and row.n not in choices:
            raise PostError(f"Say what row {row.n} is before posting.")
        if row.status == "ambiguous" and choices[row.n] not in (None, *row.candidates):
            raise PostError(f"Row {row.n} can only be one of the rows shown for it.")
    had_transactions = bool(
        session.scalar(select(func.count()).where(Transaction.account_id == account.id))
    )
    first_before = session.scalar(
        select(func.min(Transaction.posted_on)).where(Transaction.account_id == account.id)
    )
    batch = ImportBatch(
        account_id=account.id,
        kind="statement",
        document_id=doc.id,
        filename=doc.filename[:255],
        file_sha256=doc.sha256,
        mapping=json.dumps({"format": s.format, "version": s.version}),
    )
    session.add(batch)
    session.flush()
    added = matched = 0
    new_rows: list[Transaction] = []
    confirm: list[int] = []
    by_n = {r.n: r for r in s.rows}
    for row, h in zip(p.rows, p.hashes, strict=True):
        target: int | None
        if row.status == "added":
            continue
        if row.status == "matched":
            target = row.txn_id
        elif row.status == "ambiguous":
            target = choices[row.n]
        else:
            target = None
        if target is not None:
            confirm.append(target)
            matched += 1
            continue
        r = by_n[row.n]
        cp = clean(r.description)
        t = Transaction(
            account_id=account.id,
            posted_on=r.posted_on,
            amount_paise=r.amount_paise,
            description=r.description,
            payee=cp.payee,
            payee_key=cp.key or "",
            upi_remark=cp.remark,
            reference=r.reference,
            source="statement",
            import_id=batch.id,
            dedupe_hash=h,
        )
        session.add(t)
        new_rows.append(t)
        added += 1
    if confirm:
        session.execute(
            update(Transaction)
            .where(Transaction.id.in_(confirm), Transaction.confirmed_by.is_(None))
            .values(confirmed_by=si.id)
        )
    start = si.opening_paise if s.kind == "bank" else s.start_balance_paise
    if (
        start is not None
        and account.tracking == "transactions"
        and _opens_the_ledger(account, start, had_transactions, first_before, new_rows)
    ):
        account.opening_balance_paise = start
    batch.rows_added = added
    batch.rows_duplicate = matched
    si.import_id = batch.id
    si.account_id = account.id
    si.rows_added, si.rows_matched, si.rows_ambiguous = added, matched, 0
    si.status = "posted"
    si.message = None
    session.flush()
    rules.sort_new(session, [t.id for t in new_rows], box)


def _opens_the_ledger(
    account: Account,
    start: int | None,
    had_transactions: bool,
    first_before: date | None,
    new_rows: list[Transaction],
) -> bool:
    """Does this statement's opening balance become the account's? Yes for the first statement
    of an empty account. And yes for one from before the ledger's first row, when it joins up:
    its opening plus its rows from before that first row is exactly the opening the ledger had."""
    if start is None:
        return False
    if not had_transactions:
        return account.opening_balance_paise == 0
    if first_before is None or not new_rows or min(t.posted_on for t in new_rows) >= first_before:
        return False
    earlier = sum(t.amount_paise for t in new_rows if t.posted_on < first_before)
    return start + earlier == account.opening_balance_paise


def post(
    session: Session,
    vault: Vault,
    box: SecretBox | None,
    si: StatementImport,
    *,
    choices: Mapping[int, int | None] | None = None,
    force: bool = False,
) -> StatementImport:
    """Post a waiting statement now, with your answers for the rows in doubt."""
    if si.status == "posted":
        raise PostError("This statement is already in the ledger.")
    doc = session.get(Document, si.document_id)
    if doc is None:
        raise PostError("The statement's document is gone.")
    s = read_document(session, vault, box, doc)
    c = check(s)
    if c.checked and not c.ok and not force:
        raise PostError("This statement doesn't add up. Post it anyway only if you're sure.")
    account = session.get(Account, si.account_id) if si.account_id else None
    if account is None:
        account = resolve_account(session, doc, s, holder(session, box, s), box)
    if account is None:
        raise PostError("Pick an account for this statement first.")
    if account.tracking != "transactions":
        raise PostError("That account is tracked by its value. Pick one that keeps transactions.")
    _record(si, s, c)
    p = plan(session, account.id, s, si)
    _apply(session, si, doc, account, s, p, choices or {}, box)
    session.commit()
    log.info("Statement document %s posted by hand", doc.id)
    return si


def undo(session: Session, si: StatementImport) -> int:
    """Take a statement back out of the ledger: exactly the rows it added, nothing else."""
    removed = 0
    released: list[int] = []
    if si.import_id is not None:
        batch = session.get(ImportBatch, si.import_id)
        txns = list(
            session.scalars(select(Transaction).where(Transaction.import_id == si.import_id))
        )
        released = rules.release_peers(session, [t.id for t in txns])
        for t in txns:
            session.delete(t)
        removed = len(txns)
        if batch is not None:
            session.delete(batch)
        session.flush()
    session.execute(
        update(Transaction).where(Transaction.confirmed_by == si.id).values(confirmed_by=None)
    )
    si.import_id = None
    si.rows_added = si.rows_matched = 0
    si.status = "waiting"
    si.message = "Undone: nothing from this statement is in the ledger now."
    rules.apply(session, ids=released)
    session.commit()
    return removed


def undo_batch(session: Session, batch: ImportBatch) -> int | None:
    """Undo from the imports list: a statement's batch goes back to waiting, not just away."""
    si = session.scalar(select(StatementImport).where(StatementImport.import_id == batch.id))
    if si is None:
        return None
    return undo(session, si)


def reread(
    session: Session,
    vault: Vault,
    box: SecretBox | None,
    si: StatementImport,
    *,
    auto_post: bool,
) -> StatementImport:
    if si.status == "posted":
        raise PostError("Undo this statement first, then read it again.")
    doc = session.get(Document, si.document_id)
    if doc is None:
        raise PostError("The statement's document is gone.")
    return import_document(session, vault, box, doc, auto_post=auto_post)


# --- the queue ------------------------------------------------------------------------------------


def pending(session: Session, retry_failed: bool = False) -> list[Document]:
    # A statement waiting for its account is tried again: you may have added the account since.
    again = ["needs_account"]
    if retry_failed:
        again += ["failed", "mismatch"]
    done = select(StatementImport.document_id).where(StatementImport.status.not_in(again))
    q = (
        select(Document)
        .where(
            Document.kind.in_(DOC_KINDS),
            Document.status == "filed",
            Document.id.not_in(done),
        )
        .order_by(Document.period_end.is_(None), Document.period_end, Document.id)
    )
    return list(session.scalars(q))


def import_pending(
    session: Session,
    vault: Vault,
    box: SecretBox | None,
    *,
    auto_post: bool = True,
    retry_failed: bool = False,
) -> Summary:
    """Read every filed statement not read yet, oldest first."""
    summary = Summary()
    for doc in pending(session, retry_failed):
        try:
            si = import_document(session, vault, box, doc, auto_post=auto_post)
        except Exception as exc:  # noqa: BLE001 - one statement mustn't stop the others
            session.rollback()
            # The kind of error only: its text could carry what was being saved.
            log.error("Reading statement document %s failed (%s)", doc.id, type(exc).__name__)
            summary.read += 1
            summary.failed += 1
            continue
        summary.read += 1
        if si.status == "posted":
            summary.posted += 1
        elif si.status == "waiting":
            summary.waiting += 1
        elif si.status in NEEDS_YOU:
            summary.needs_you += 1
        else:
            summary.failed += 1
    return summary


# --- after posting -------------------------------------------------------------------------------


@dataclass
class LedgerCheck:
    on: date
    statement_paise: int
    ledger_paise: int

    @property
    def matches(self) -> bool:
        return self.statement_paise == self.ledger_paise


def ledger_check(session: Session, si: StatementImport) -> LedgerCheck | None:
    """The ledger's balance on the statement's last day against what the statement says."""
    if si.status != "posted" or si.account_id is None or si.period_end is None:
        return None
    account = session.get(Account, si.account_id)
    if account is None or account.tracking != "transactions":
        return None
    said = (
        si.closing_paise
        if si.kind == "bank"
        else (None if si.total_due_paise is None else -si.total_due_paise)
    )
    if said is None:
        return None
    return LedgerCheck(
        si.period_end, said, balances.ledger_balance(session, account, si.period_end)
    )


def latest_posted(session: Session, account_id: int) -> StatementImport | None:
    return session.scalar(
        select(StatementImport)
        .where(StatementImport.account_id == account_id, StatementImport.status == "posted")
        .order_by(StatementImport.period_end.desc(), StatementImport.id.desc())
        .limit(1)
    )
