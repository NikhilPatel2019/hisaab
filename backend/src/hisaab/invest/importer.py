"""Turning a CAS in the postbox into holdings.

A CAS is a complete picture of each account on its statement date, so importing one replaces
that account's holdings for that date: importing it again changes nothing, and an older CAS
imported later only fills in history.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from hisaab.docs import passwords
from hisaab.docs.vault import Vault, VaultError
from hisaab.invest import cas, fundmail
from hisaab.invest.num import to_e6, to_paise
from hisaab.models import (
    Account,
    AppMeta,
    BalanceSnapshot,
    CasImport,
    Document,
    Holding,
    Instrument,
    InvestmentTxn,
    Price,
)
from hisaab.secretstore import SecretBox

log = logging.getLogger("hisaab.invest")

# Market prices beat a statement's price for the same day; a statement never overwrites them.
MARKET_SOURCES = ("amfi", "mfapi", "nse", "bse")


@dataclass
class ImportSummary:
    imported: int = 0
    failed: int = 0
    with_warnings: int = 0
    fund_mails: int = 0  # of `imported`: a fund house's statement for one folio

    def text(self) -> str:
        parts = [f"{self.imported - self.fund_mails} CAS read"]
        if self.fund_mails:
            parts.append(f"{self.fund_mails} fund statements read")
        if self.with_warnings:
            parts.append(f"{self.with_warnings} with warnings")
        if self.failed:
            parts.append(f"{self.failed} failed")
        return " · ".join(parts)


def password_for(session: Session, box: SecretBox | None, doc: Document) -> str:
    if not doc.encrypted or doc.unlocked_with in ("empty", "none"):
        return ""
    if not doc.unlocked_with:
        raise cas.CasError("This CAS is still locked. Add its password in the Postbox first.")
    pw = passwords.resolve(session, box, doc.unlocked_with) if box else None
    if pw is None:
        raise cas.CasError("The password that opened this CAS was removed.")
    return pw


def upsert_instrument(session: Session, h: cas.CasHolding) -> Instrument:
    inst = session.scalar(select(Instrument).where(Instrument.isin == h.isin))
    if inst is None:
        inst = Instrument(
            isin=h.isin,
            kind=h.kind,
            name=h.name[:200],
            amfi_code=h.amfi_code,
            symbol=h.symbol,
            asset_class=h.asset_class,
        )
        session.add(inst)
        session.flush()
        return inst
    # Fill in what we didn't know; keep what's there (you may have renamed it).
    if not inst.amfi_code and h.amfi_code:
        inst.amfi_code = h.amfi_code
    if not inst.symbol and h.symbol:
        inst.symbol = h.symbol
    if inst.asset_class == "other" and h.asset_class != "other":
        inst.asset_class = h.asset_class
    # A broker names a share by its ticker; a statement's full name is better.
    if inst.name in (inst.isin, inst.symbol) and h.name not in (h.isin, h.symbol):
        inst.name = h.name[:200]
    return inst


def upsert_price(
    session: Session, instrument_id: int, on: object, price_e6: int, source: str
) -> None:
    row = session.scalar(
        select(Price).where(Price.instrument_id == instrument_id, Price.price_date == on)
    )
    if row is None:
        session.add(
            Price(instrument_id=instrument_id, price_date=on, price_e6=price_e6, source=source)
        )
    elif source in MARKET_SOURCES or row.source not in MARKET_SOURCES:
        row.price_e6, row.source = price_e6, source


def account_for(session: Session, acc: cas.CasAccount) -> Account:
    found = session.scalar(select(Account).where(Account.external_key == acc.key))
    if found is not None:
        if found.archived:
            found.archived = False
        return found
    from hisaab.invest.brokers.service import adopt_for_cas

    adopted = adopt_for_cas(session, acc)
    if adopted is not None:
        return adopted
    a = Account(
        name=acc.name,
        kind="retirement" if acc.kind == "nps" else "investment",
        tracking="holdings",
        institution=acc.institution,
        mask=acc.mask,
        external_key=acc.key,
    )
    session.add(a)
    session.flush()
    return a


def _txn_hash(t: cas.CasTxn, n: int) -> str:
    key = "|".join(
        str(x)
        for x in (
            t.isin,
            t.folio,
            t.on.isoformat(),
            t.type,
            t.units,
            t.amount,
            t.description.upper(),
            n,
        )
    )
    return hashlib.sha256(key.encode()).hexdigest()


def apply(session: Session, result: cas.CasResult, doc_id: int | None) -> tuple[int, int]:
    """Write one parsed CAS. Returns (holdings, new transactions)."""
    holdings = txns = 0
    as_of = result.period_end
    for acc in result.accounts:
        account = account_for(session, acc)
        session.execute(
            delete(Holding).where(Holding.account_id == account.id, Holding.as_of == as_of)
        )
        merged: dict[tuple[int, str], Holding] = {}
        total = 0
        for h in acc.holdings:
            inst = upsert_instrument(session, h)
            units, price = to_e6(h.units) or 0, to_e6(h.price) or 0
            value, cost = to_paise(h.value) or 0, to_paise(h.cost)
            total += value
            if price:
                upsert_price(session, inst.id, h.price_date or as_of, price, "cas")
            k = (inst.id, h.folio)
            if k in merged:  # the same fund twice in one folio: add them up
                m = merged[k]
                m.units_e6 += units
                m.value_paise += value
                m.cost_paise = None if m.cost_paise is None or cost is None else m.cost_paise + cost
                continue
            merged[k] = Holding(
                account_id=account.id,
                instrument_id=inst.id,
                folio=h.folio,
                as_of=as_of,
                units_e6=units,
                price_e6=price,
                value_paise=value,
                cost_paise=cost,
                document_id=doc_id,
            )
        session.add_all(merged.values())
        holdings += len(merged)

        snap = session.scalar(
            select(BalanceSnapshot).where(
                BalanceSnapshot.account_id == account.id, BalanceSnapshot.as_of == as_of
            )
        )
        if snap is None:
            session.add(
                BalanceSnapshot(
                    account_id=account.id, as_of=as_of, balance_paise=total, source="cas"
                )
            )
        elif snap.source != "manual":
            snap.balance_paise, snap.source = total, "cas"

        seen: Counter[tuple[object, ...]] = Counter()
        existing = set(
            session.scalars(
                select(InvestmentTxn.dedupe_hash).where(InvestmentTxn.account_id == account.id)
            )
        )
        inst_ids = {i.isin: i.id for i in session.scalars(select(Instrument))}
        # Rows a fund house's own statement added first: the CAS's row takes their place.
        from_mail: dict[tuple[object, ...], list[InvestmentTxn]] = {}
        for r in session.scalars(
            select(InvestmentTxn).where(
                InvestmentTxn.account_id == account.id, InvestmentTxn.source == FUND_MAIL
            )
        ):
            from_mail.setdefault(same_row_key(r), []).append(r)
        for t in acc.txns:
            ident = (t.isin, t.folio, t.on, t.type, t.units, t.amount, t.description.upper())
            seen[ident] += 1
            digest = _txn_hash(t, seen[ident])
            if digest in existing:
                continue
            if t.isin not in inst_ids:
                _add_txn_instrument(session, t, inst_ids)
            twins = from_mail.get(
                _key(inst_ids[t.isin], t.on, t.type, to_e6(t.units), to_paise(t.amount))
            )
            if twins:
                r = twins.pop(0)
                r.folio, r.type = t.folio, t.type[:24]
                r.description = t.description[:200] or t.type
                r.units_e6, r.price_e6 = to_e6(t.units), to_e6(t.price)
                r.amount_paise, r.balance_e6 = to_paise(t.amount), to_e6(t.balance)
                r.dedupe_hash, r.document_id, r.source = digest, doc_id, "cas"
                existing.add(digest)
                continue
            session.add(
                InvestmentTxn(
                    account_id=account.id,
                    instrument_id=inst_ids[t.isin],
                    folio=t.folio,
                    txn_date=t.on,
                    type=t.type[:24],
                    description=t.description[:200] or t.type,
                    units_e6=to_e6(t.units),
                    price_e6=to_e6(t.price),
                    amount_paise=to_paise(t.amount),
                    balance_e6=to_e6(t.balance),
                    dedupe_hash=digest,
                    document_id=doc_id,
                )
            )
            existing.add(digest)
            txns += 1
    return holdings, txns


def _add_txn_instrument(session: Session, t: cas.CasTxn, ids: dict[str, int]) -> None:
    """A fully redeemed fund has transactions but no holding: create its instrument."""
    inst = Instrument(
        isin=t.isin,
        kind="mf",
        name=(t.name or t.isin)[:200],
        asset_class=t.asset_class,
        amfi_code=t.amfi_code,
    )
    session.add(inst)
    session.flush()
    ids[t.isin] = inst.id


def import_document(
    session: Session, vault: Vault, box: SecretBox | None, doc: Document
) -> CasImport:
    row = session.scalar(select(CasImport).where(CasImport.document_id == doc.id))
    if row is None:
        row = CasImport(document_id=doc.id, status="failed", warnings="[]")
        session.add(row)
    if doc.kind == FUND_DOC_KIND:
        return import_fund_mail(session, vault, box, doc, row)
    try:
        data = vault.get(doc.sha256)
        result = cas.read(data, password_for(session, box, doc))
    except (cas.CasError, VaultError) as exc:
        row.status, row.message, row.holdings, row.txns = "failed", str(exc)[:500], 0, 0
        session.commit()
        return row
    try:
        holdings, txns = apply(session, result, doc.id)
    except Exception:
        session.rollback()
        log.error("Applying CAS document %s failed", doc.id, exc_info=True)
        row = session.scalar(select(CasImport).where(CasImport.document_id == doc.id)) or CasImport(
            document_id=doc.id, warnings="[]"
        )
        row.status, row.message = (
            "failed",
            "Something went wrong saving this CAS. The server log has details.",
        )
        session.add(row)
        session.commit()
        return row
    row.file_type = result.file_type
    row.period_end = result.period_end
    row.status = "warnings" if result.warnings else "ok"
    row.message = None
    row.warnings = json.dumps([w[:300] for w in result.warnings[:50]])
    row.holdings, row.txns = holdings, txns
    # Fill in the document's period if filing didn't find one.
    if doc.period_end is None:
        doc.period_start, doc.period_end = result.period_start, result.period_end
    session.commit()
    log.info("Imported CAS document %s: %s holdings, %s transactions", doc.id, holdings, txns)
    return row


def pending(session: Session, retry_failed: bool = False) -> list[Document]:
    # A fund statement once tried as a CAS (before hisaab could read them) isn't done yet.
    done = (
        select(CasImport.document_id)
        .join(Document, Document.id == CasImport.document_id)
        .where(or_(Document.kind != FUND_DOC_KIND, CasImport.file_type == "FUND_MAIL"))
    )
    if retry_failed:
        done = done.where(CasImport.status != "failed")
    q = (
        select(Document)
        .where(
            Document.kind.in_(("cas", FUND_DOC_KIND)),
            Document.status == "filed",
            Document.id.not_in(done),
        )
        .order_by(Document.period_end.is_(None), Document.period_end, Document.id)
    )
    return list(session.scalars(q))


def import_pending(
    session: Session, vault: Vault, box: SecretBox | None, *, retry_failed: bool = False
) -> ImportSummary:
    """Read every filed CAS that hasn't been read yet, oldest first."""
    summary = ImportSummary()
    for doc in pending(session, retry_failed):
        row = import_document(session, vault, box, doc)
        if row.status == "failed":
            summary.failed += 1
        else:
            summary.imported += 1
            summary.fund_mails += int(doc.kind == FUND_DOC_KIND)
            if row.status == "warnings":
                summary.with_warnings += 1
    return summary


# --- a fund house's statement for one folio -------------------------------------------------

FUND_DOC_KIND = "fund_statement"
FUND_MAIL = "rta_mail"
_UNITS_STEP = 1000  # units_e6 compared to the third decimal place, as statements print them


def _key(
    instrument_id: int, on: object, type_: str, units_e6: int | None, amount_paise: int | None
) -> tuple[object, ...]:
    """What makes two rows the same purchase whoever reported it: the fund, the day and the
    units (or, for a tax row, the amount)."""
    if type_ in ("STAMP_DUTY_TAX", "STT_TAX", "TDS_TAX"):
        return (instrument_id, on, "tax", abs(amount_paise or 0))
    return (instrument_id, on, "units", round((units_e6 or 0) / _UNITS_STEP))


def same_row_key(t: InvestmentTxn) -> tuple[object, ...]:
    return _key(t.instrument_id, t.txn_date, t.type, t.units_e6, t.amount_paise)


def _fund_instrument(session: Session, t: fundmail.FundTxn) -> Instrument:
    return upsert_instrument(
        session,
        cas.CasHolding(
            isin=t.isin,
            name=t.name or t.isin,
            kind="mf",
            asset_class=cas.asset_class_of("mf", None, t.name),
            units=Decimal(0),
            price=Decimal(0),
            value=Decimal(0),
        ),
    )


def _holds_balance(
    session: Session, account_id: int, instrument_id: int, on: object, balance_e6: int
) -> bool:
    """Whether the account's first holding of this fund on or after `on` is that balance."""
    units = session.scalars(
        select(Holding.units_e6)
        .where(
            Holding.account_id == account_id,
            Holding.instrument_id == instrument_id,
            Holding.as_of >= on,
        )
        .order_by(Holding.as_of)
    ).first()
    return units is not None and abs(units - balance_e6) <= 2 * _UNITS_STEP


def _fund_account(
    session: Session,
    inst: Instrument,
    folio: str,
    pan: str | None,
    last: tuple[object, int] | None = None,
) -> tuple[Account, str] | None:
    """The account holding this fund, and the folio as that account already names it."""
    tail = re.sub(r"\D", "", folio)[-4:]
    held = list(
        session.execute(
            select(Holding.account_id, Holding.folio)
            .join(Account, Account.id == Holding.account_id)
            .where(Holding.instrument_id == inst.id, Account.is_demo.is_(False))
            .distinct()
        ).tuples()
    )
    accounts = {a for a, _ in held}
    same_folio = [(a, f) for a, f in held if f and f.split(":")[0] == tail]
    if same_folio:
        account_id, tag = same_folio[0]
        found = session.get(Account, account_id)
        if found is not None:
            return found, tag
    if len(accounts) > 1 and last is not None:
        # The same fund in two accounts (two folios, or a broker's view of one): the account
        # that held what the statement ends with.
        on, balance_e6 = last
        fits = {a for a in accounts if _holds_balance(session, a, inst.id, on, balance_e6)}
        if len(fits) == 1:
            accounts = fits
    if len(accounts) > 1:
        # A broker that reports your funds shows the same folio a CAS does: the CAS's own
        # account for your folios is where the rows belong.
        folios = [
            a
            for a in accounts
            if (acc := session.get(Account, a)) is not None
            and (acc.external_key or "").startswith("mf:")
        ]
        if len(folios) == 1:
            accounts = set(folios)
    if len(accounts) == 1:
        account_id = accounts.pop()
        found = session.get(Account, account_id)
        if found is not None:
            # The folio as the holding names it, when the account has just the one.
            tags = {f for a, f in held if a == account_id and f}
            return found, tags.pop() if len(tags) == 1 else cas.folio_tag(folio)
    if pan:
        # The same account a CAS of yours makes (or made) for your fund folios.
        mf = cas.CasAccount(
            key="mf:" + cas._hash(pan),
            kind="mf",
            name="Mutual funds",
            institution="MF folios (via CAS)",
            mask=None,
            value=Decimal(0),
        )
        return account_for(session, mf), cas.folio_tag(folio)
    return None


def apply_fund_mail(session: Session, fm: fundmail.FundMail, doc_id: int | None) -> int:
    """Write one statement's rows. Rows already known (from this statement, an earlier one, a
    confirmation or a CAS) are skipped. Returns the number of new rows."""
    added = 0
    by_account: dict[int, Counter[tuple[object, ...]]] = {}
    this_doc: Counter[tuple[int, tuple[object, ...]]] = Counter()
    ends: dict[str, tuple[object, int]] = {}
    for t in fm.txns:
        if t.balance is not None:
            ends[t.isin] = (t.on, to_e6(t.balance) or 0)
    for t in fm.txns:
        inst = _fund_instrument(session, t)
        found = _fund_account(session, inst, fm.folio, fm.pan, ends.get(t.isin))
        if found is None:
            raise cas.CasError(
                "No account holds this fund yet. Import a CAS first, or file this statement "
                "under your mutual funds account."
            )
        account, folio = found
        known = by_account.get(account.id)
        if known is None:
            known = Counter(
                same_row_key(r)
                for r in session.scalars(
                    select(InvestmentTxn).where(InvestmentTxn.account_id == account.id)
                )
            )
            by_account[account.id] = known
        units, amount = to_e6(t.units) or 0, to_paise(t.amount) or 0
        rows = [(t.type, units, to_e6(t.price), amount if units > 0 else -amount, to_e6(t.balance))]
        if t.stamp:
            rows.append(("STAMP_DUTY_TAX", 0, None, to_paise(t.stamp) or 0, None))
        for type_, u, price, amt, bal in rows:
            k = _key(inst.id, t.on, type_, u, amt)
            this_doc[(account.id, k)] += 1
            if this_doc[(account.id, k)] <= known[k]:
                continue
            known[k] += 1
            n = this_doc[(account.id, k)]
            digest = hashlib.sha256(
                f"fundmail|{account.id}|{inst.isin}|{t.on.isoformat()}|{type_}|{u}|{amt}|{n}".encode()
            ).hexdigest()
            label = {
                "PURCHASE_SIP": "SIP purchase",
                "PURCHASE": "Purchase",
                "REDEMPTION": "Redemption",
                "SWITCH_IN": "Switch in",
                "SWITCH_OUT": "Switch out",
                "DIVIDEND_REINVEST": "IDCW reinvested",
                "STAMP_DUTY_TAX": "Stamp duty",
            }.get(type_, type_)
            session.add(
                InvestmentTxn(
                    account_id=account.id,
                    instrument_id=inst.id,
                    folio=folio,
                    txn_date=t.on,
                    type=type_,
                    description=label,
                    units_e6=u if type_ != "STAMP_DUTY_TAX" else None,
                    price_e6=price,
                    amount_paise=amt,
                    balance_e6=bal,
                    dedupe_hash=digest,
                    document_id=doc_id,
                    source=FUND_MAIL,
                )
            )
            added += 1
    return added


def import_fund_mail(
    session: Session, vault: Vault, box: SecretBox | None, doc: Document, row: CasImport
) -> CasImport:
    try:
        data = vault.get(doc.sha256)
        fm = fundmail.read(data, password_for(session, box, doc), encrypted=doc.encrypted)
        added = apply_fund_mail(session, fm, doc.id)
    except (fundmail.FundMailError, cas.CasError, VaultError) as exc:
        session.rollback()
        row = session.scalar(select(CasImport).where(CasImport.document_id == doc.id)) or CasImport(
            document_id=doc.id, warnings="[]"
        )
        row.file_type = "FUND_MAIL"
        row.status, row.message, row.holdings, row.txns = "failed", str(exc)[:500], 0, 0
        session.add(row)
        session.commit()
        return row
    row.file_type = "FUND_MAIL"
    row.period_end = fm.period_end
    row.status = "warnings" if fm.warnings else "ok"
    row.message = None if fm.txns else "No transactions in this statement."
    row.warnings = json.dumps(fm.warnings[:50])
    row.holdings, row.txns = 0, added
    if doc.period_end is None and fm.period_end:
        doc.period_start = min(t.on for t in fm.txns)
        doc.period_end = fm.period_end
    session.commit()
    log.info("Read fund statement %s: %s new rows", doc.id, added)
    return row


REFILED = "fundmail.refiled"


def refile_fund_mail(session: Session, vault: Vault, box: SecretBox | None) -> int:
    """Once: file the fund houses' statements that arrived before hisaab could read them.
    They were kept as "other"; your own filing is never changed."""
    from hisaab.docs.ingest import MANUAL, Context, apply_classification, readable_text

    if session.get(AppMeta, REFILED) is not None:
        return 0
    ctx = Context.load(session)
    changed = 0
    docs = session.scalars(
        select(Document).where(
            Document.kind == "other",
            Document.institution.in_(("CAMS", "KFintech")),
            Document.status != "ignored",
        )
    ).all()
    for doc in docs:
        if doc.classified_by == MANUAL:
            continue
        apply_classification(doc, readable_text(session, vault, box, doc), ctx)
        changed += int(doc.kind == FUND_DOC_KIND)
    session.add(AppMeta(name=REFILED, value="1"))
    session.commit()
    return changed
