"""Turning broker documents in the Postbox into trades.

A tradebook gives every trade since the account was opened; contract notes, which come by mail
after each trading day, keep it current and add the charges. Both name a trade by the
exchange's trade number, so the same trade is one row whichever arrives first. A Tax P&L is kept
for the cross-check only.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict, dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from hisaab.docs import passwords
from hisaab.docs.ingest import readable_text
from hisaab.docs.vault import Vault, VaultError
from hisaab.invest.num import to_e6, to_paise
from hisaab.models import (
    Account,
    BrokerConnection,
    Document,
    Holding,
    Instrument,
    InvestmentTxn,
    TradeImport,
)
from hisaab.secretstore import SecretBox
from hisaab.tax import readers

log = logging.getLogger("hisaab.tax")

SHEET_MIMES = readers.SHEET_MIMES


@dataclass
class Summary:
    read: int = 0
    added: int = 0
    updated: int = 0
    failed: int = 0
    waiting: int = 0  # need an account picked

    def text(self) -> str:
        parts = [f"{self.read} broker documents read", f"{self.added} trades added"]
        if self.updated:
            parts.append(f"{self.updated} given their charges")
        if self.waiting:
            parts.append(f"{self.waiting} waiting for an account")
        if self.failed:
            parts.append(f"{self.failed} failed")
        return " · ".join(parts)


def is_sheet(doc: Document) -> bool:
    return doc.mime in SHEET_MIMES.values()


def trade_hash(isin: str, t: readers.Trade) -> str:
    key = f"trade|{isin}|{t.on.isoformat()}|{t.trade_id}"
    if not t.trade_id:  # no trade number: fall back to what the trade is
        key += f"|{t.side}|{t.quantity}|{t.price}"
    return hashlib.sha256(key.encode()).hexdigest()


def trade_account(session: Session, doc: Document, isins: set[str]) -> Account | None:
    """The demat account trades go into: the one you filed the document under, or your Zerodha
    connection's, or the only demat account (or the only one holding these shares)."""
    if doc.account_id:
        a = session.get(Account, doc.account_id)
        if a is not None and a.tracking == "holdings":
            return a
    for conn in session.scalars(
        select(BrokerConnection).where(
            BrokerConnection.kind == "kite", BrokerConnection.account_id.is_not(None)
        )
    ):
        a = session.get(Account, conn.account_id)
        if a is not None and not a.archived:
            return a
    demats = [
        a
        for a in session.scalars(
            select(Account).where(Account.tracking == "holdings", Account.archived.is_(False))
        )
        if (a.external_key or "").startswith(("demat:", "broker:"))
    ]
    zerodha = [a for a in demats if "ZERODHA" in f"{a.name} {a.institution or ''}".upper()]
    if len(zerodha) == 1:
        return zerodha[0]
    if len(demats) == 1:
        return demats[0]
    if isins and demats:
        holding = {
            a.id
            for a in demats
            if session.scalar(
                select(Holding.id)
                .join(Instrument, Instrument.id == Holding.instrument_id)
                .where(Holding.account_id == a.id, Instrument.isin.in_(isins))
                .limit(1)
            )
        }
        if len(holding) == 1:
            return session.get(Account, holding.pop())
    return None


def _instrument(session: Session, t: readers.Trade) -> Instrument | None:
    if t.isin:
        inst = session.scalar(select(Instrument).where(Instrument.isin == t.isin))
        if inst is None:
            inst = Instrument(
                isin=t.isin, kind="equity", name=t.symbol or t.isin, symbol=t.symbol or None
            )
            from hisaab.invest.cas import asset_class_of

            inst.asset_class = asset_class_of("equity", None, t.symbol)
            session.add(inst)
            session.flush()
        elif not inst.symbol and t.symbol:
            inst.symbol = t.symbol[:40]
        return inst
    if t.symbol:
        found = list(session.scalars(select(Instrument).where(Instrument.symbol == t.symbol)))
        if len(found) == 1:
            return found[0]
    return None


def apply_trades(
    session: Session, tf: readers.TradeFile, doc: Document, account: Account
) -> tuple[int, int, list[str]]:
    """Write trades into the account. Returns (added, updated, warnings)."""
    added = updated = 0
    warnings: list[str] = []
    unknown = 0
    existing = {
        t.dedupe_hash: t
        for t in session.scalars(
            select(InvestmentTxn).where(
                InvestmentTxn.account_id == account.id, InvestmentTxn.trade_ref.is_not(None)
            )
        )
    }
    for t in tf.trades:
        inst = _instrument(session, t)
        if inst is None:
            unknown += 1
            continue
        digest = trade_hash(inst.isin, t)
        row = existing.get(digest)
        charges, stt = to_paise(t.charges) or 0, to_paise(t.stt) or 0
        if row is not None:
            if tf.kind == "contract_note":
                changed = (row.charges_paise, row.stt_paise) != (charges, stt)
                row.charges_paise, row.stt_paise = charges, stt
                row.exchange = row.exchange or t.exchange
                updated += int(changed)
            continue
        units = to_e6(t.quantity) or 0
        value = to_paise(t.value) or 0
        sell = t.side == "SELL"
        row = InvestmentTxn(
            account_id=account.id,
            instrument_id=inst.id,
            folio="",
            txn_date=t.on,
            type=t.side,
            description=f"{'Sold' if sell else 'Bought'} {t.symbol or inst.name}"[:200],
            units_e6=-units if sell else units,
            price_e6=to_e6(t.price),
            amount_paise=-value if sell else value,
            dedupe_hash=digest,
            document_id=doc.id,
            source=tf.kind,
            trade_ref=t.trade_id[:40] or None,
            exchange=t.exchange[:8] if t.exchange else None,
            charges_paise=charges if tf.kind == "contract_note" else None,
            stt_paise=stt if tf.kind == "contract_note" else None,
        )
        session.add(row)
        existing[digest] = row
        added += 1
    if unknown:
        warnings.append(f"{unknown} trades name a share we couldn't identify (no ISIN).")
    return added, updated, warnings + tf.warnings


def _password(session: Session, box: SecretBox | None, doc: Document) -> str:
    if not doc.encrypted or doc.unlocked_with in ("empty", "none"):
        return ""
    if not doc.unlocked_with:
        raise readers.ReadError("This file is still locked. Add its password in the Postbox.")
    pw = passwords.resolve(session, box, doc.unlocked_with) if box else None
    if pw is None:
        raise readers.ReadError("The password that opened this file was removed.")
    return pw


def kind_of(session: Session, vault: Vault, box: SecretBox | None, doc: Document) -> str | None:
    if is_sheet(doc):
        try:
            text = readers.sheet_text(vault.get(doc.sha256))
        except VaultError:
            return None
    else:
        text = readable_text(session, vault, box, doc) or ""
    return readers.looks_like(f"{doc.filename} {text}")


def import_document(
    session: Session, vault: Vault, box: SecretBox | None, doc: Document
) -> TradeImport:
    row = session.scalar(select(TradeImport).where(TradeImport.document_id == doc.id))
    if row is None:
        row = TradeImport(document_id=doc.id, kind="unknown", status="failed", data="[]")
        session.add(row)
    row.added = row.updated = row.rows = 0
    kind = kind_of(session, vault, box, doc)
    if kind is None:
        row.kind, row.status = "other", "ignored"
        row.message = "Not a tradebook, contract note or Tax P&L."
        session.commit()
        return row
    row.kind = kind
    try:
        data = vault.get(doc.sha256)
        if kind == "tax_pnl":
            sales = readers.read_tax_pnl(data)
            row.data = json.dumps([_sale_json(s) for s in sales])
            row.rows, row.status, row.message = len(sales), "ok", None
            years = sorted({_year(s.exit) for s in sales})
            if years and doc.period_end is None:
                doc.period_start = min(s.exit for s in sales)
                doc.period_end = max(s.exit for s in sales)
            session.commit()
            return row
        if kind == "tradebook":
            tf = readers.read_tradebook(data)
        else:
            tf = readers.read_contract_note(
                data, _password(session, box, doc), encrypted=doc.encrypted
            )
    except (readers.ReadError, VaultError) as exc:
        row.status, row.message = "failed", str(exc)[:500]
        session.commit()
        return row
    row.rows = len(tf.trades)
    account = trade_account(session, doc, {t.isin for t in tf.trades if t.isin})
    if account is None:
        row.status = "needs_account"
        row.message = "Pick the demat account these trades belong to (file the document under it)."
        session.commit()
        return row
    try:
        added, updated, warnings = apply_trades(session, tf, doc, account)
    except Exception:
        session.rollback()
        log.error("Saving trades from document %s failed", doc.id, exc_info=True)
        row = session.scalar(
            select(TradeImport).where(TradeImport.document_id == doc.id)
        ) or TradeImport(document_id=doc.id, kind=kind, data="[]")
        row.status, row.message = "failed", "Something went wrong saving these trades."
        session.add(row)
        session.commit()
        return row
    row.added, row.updated = added, updated
    row.status = "warnings" if warnings else "ok"
    row.message = " ".join(warnings)[:500] or None
    if doc.period_end is None and tf.period_end:
        doc.period_start, doc.period_end = tf.period_start, tf.period_end
    if doc.account_id is None:
        doc.account_id = account.id
    session.commit()
    log.info("Read %s %s: %s trades added, %s updated", kind, doc.id, added, updated)
    return row


def _year(d: object) -> str:
    from hisaab.tax.rules import year_of

    return year_of(d)  # type: ignore[arg-type]


def _sale_json(s: readers.PnlSale) -> dict[str, object]:
    out = asdict(s)
    for k, v in out.items():
        if isinstance(v, Decimal):
            out[k] = str(v)
        elif hasattr(v, "isoformat"):
            out[k] = v.isoformat()
    return out


def pending(session: Session, retry_failed: bool = False) -> list[Document]:
    done = select(TradeImport.document_id)
    if retry_failed:
        done = done.where(TradeImport.status.not_in(("failed", "needs_account")))
    else:
        # A document waiting for its account is read again once it has one.
        done = done.where(TradeImport.status != "needs_account")
    q = (
        select(Document)
        .where(Document.kind == "broker", Document.status == "filed", Document.id.not_in(done))
        .order_by(Document.period_end.is_(None), Document.period_end, Document.id)
    )
    docs = list(session.scalars(q))
    waiting = {
        r.document_id: r
        for r in session.scalars(select(TradeImport).where(TradeImport.status == "needs_account"))
    }
    # Waiting ones only come back when something changed (an account was picked).
    return [d for d in docs if d.id not in waiting or d.account_id is not None]


def import_pending(
    session: Session, vault: Vault, box: SecretBox | None, *, retry_failed: bool = False
) -> Summary:
    """Read every filed broker document not read yet. Tradebooks first, then contract notes,
    so a note finds the tradebook's trade and only adds its charges."""
    out = Summary()
    docs = pending(session, retry_failed)
    kinds = {d.id: kind_of(session, vault, box, d) for d in docs}
    order = {"tradebook": 0, "contract_note": 1, "tax_pnl": 2}
    for doc in sorted(docs, key=lambda d: (order.get(kinds[d.id] or "", 3), d.id)):
        row = import_document(session, vault, box, doc)
        if row.status == "ignored":
            continue
        out.read += 1
        out.added += row.added
        out.updated += row.updated
        if row.status == "failed":
            out.failed += 1
        elif row.status == "needs_account":
            out.waiting += 1
    return out
