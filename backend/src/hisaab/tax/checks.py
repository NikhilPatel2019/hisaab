"""Checks that keep the lots honest.

1. Units: for each account and share or fund, the units the transactions add up to on the
   latest statement's date must equal what that statement (or the broker) holds. A difference
   is a bonus, split or merger hisaab can't see, or a missing year of trades: it goes to Needs
   you, never guessed.
2. SIPs: each debit filed as "SIP & mutual funds" in the ledger should land as units in a fund
   within a few days. A debit with no purchase is flagged.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hisaab.invest.num import e6_str
from hisaab.models import (
    Account,
    AppMeta,
    CasImport,
    Category,
    Holding,
    Instrument,
    InvestmentTxn,
    Transaction,
)
from hisaab.tax import lots

KEY = "tax.checks"
TOLERANCE_E6 = 1_000  # a thousandth of a unit: statements round to three places
UNIT_TYPES = (
    lots.IN_TYPES
    | lots.OUT_TYPES
    | lots.MERGER_IN
    | lots.MERGER_OUT
    | {
        lots.SPLIT,
        lots.REVERSAL,
    }
)
SIP_CATEGORY = "SIP & mutual funds"
SIP_WINDOW_DAYS = 10


@dataclass
class Mismatch:
    account_id: int
    account: str
    instrument_id: int
    name: str
    kind: str
    as_of: str
    held: str
    traded: str
    hint: str


@dataclass
class NoTrades:
    account_id: int
    instrument_id: int
    name: str
    kind: str  # equity | mf | …


@dataclass
class SipFlag:
    transaction_id: int
    on: str
    amount_paise: int
    text: str


@dataclass
class Checks:
    at: str = ""
    mismatches: list[Mismatch] = field(default_factory=list)
    no_trades: list[NoTrades] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)
    sip_total: int = 0
    sip_matched: int = 0
    sip_unchecked: int = 0
    sip_flags: list[SipFlag] = field(default_factory=list)


def units_check(session: Session) -> tuple[list[Mismatch], list[NoTrades]]:
    mismatches: list[Mismatch] = []
    no_trades: list[NoTrades] = []
    accounts = list(
        session.scalars(
            select(Account).where(Account.tracking == "holdings", Account.archived.is_(False))
        )
    )
    for acc in accounts:
        as_of = session.scalar(select(func.max(Holding.as_of)).where(Holding.account_id == acc.id))
        txns = list(
            session.scalars(select(InvestmentTxn).where(InvestmentTxn.account_id == acc.id))
        )
        held: dict[int, int] = defaultdict(int)
        if as_of is not None:
            for h in session.scalars(
                select(Holding).where(Holding.account_id == acc.id, Holding.as_of == as_of)
            ):
                held[h.instrument_id] += h.units_e6
        traded: dict[int, int] = defaultdict(int)
        has_txns: set[int] = set()
        for t in txns:
            if (t.type or "").upper() not in UNIT_TYPES or t.units_e6 is None:
                continue
            has_txns.add(t.instrument_id)
            if as_of is None or t.txn_date <= as_of:
                traded[t.instrument_id] += t.units_e6
        ids = set(held) | has_txns
        insts = {i.id: i for i in session.scalars(select(Instrument).where(Instrument.id.in_(ids)))}
        for iid in sorted(ids):
            inst = insts.get(iid)
            if inst is None or inst.kind == "nps":
                continue
            if iid not in has_txns:
                if held.get(iid, 0) > 0:
                    no_trades.append(NoTrades(acc.id, iid, inst.name, inst.kind))
                continue
            hu, tu = held.get(iid, 0), traded.get(iid, 0)
            if as_of is None or abs(hu - tu) <= TOLERANCE_E6:
                continue
            if tu < hu:
                hint = (
                    "a bonus, a split or a year of trades missing?"
                    if inst.kind == "equity"
                    else "purchases missing: a detailed CAS since inception fills them in."
                )
            else:
                hint = "a sale or transfer missing from the statement, or a newer one to come?"
            mismatches.append(
                Mismatch(
                    acc.id,
                    acc.name,
                    iid,
                    inst.name,
                    inst.kind,
                    as_of.isoformat(),
                    e6_str(hu, 3) or "0",
                    e6_str(tu, 3) or "0",
                    hint,
                )
            )
    return mismatches, no_trades


def sip_check(session: Session) -> tuple[int, int, int, list[SipFlag]]:
    """(debits, matched, not checkable yet, flagged)."""
    cat_ids = list(session.scalars(select(Category.id).where(Category.name == SIP_CATEGORY)))
    if not cat_ids:
        return 0, 0, 0, []
    debits = list(
        session.scalars(
            select(Transaction)
            .join(Account, Account.id == Transaction.account_id)
            .where(
                Transaction.category_id.in_(cat_ids),
                Transaction.amount_paise < 0,
                Account.is_demo.is_(False),
            )
            .order_by(Transaction.posted_on, Transaction.id)
        )
    )
    buys = list(
        session.scalars(
            select(InvestmentTxn)
            .where(InvestmentTxn.type.in_(("PURCHASE", "PURCHASE_SIP")))
            .order_by(InvestmentTxn.txn_date, InvestmentTxn.id)
        )
    )
    if not debits:
        return 0, 0, 0, []
    first = buys[0].txn_date if buys else None
    # Fund data reaches as far as the newest detailed statement (or the newest purchase).
    newest_cas = session.scalar(select(func.max(CasImport.period_end)).where(CasImport.txns > 0))
    last = max([d for d in (newest_cas, buys[-1].txn_date if buys else None) if d], default=None)
    used: set[int] = set()
    by_date: dict[date, list[InvestmentTxn]] = defaultdict(list)
    for b in buys:
        by_date[b.txn_date].append(b)
    matched = unchecked = 0
    flags: list[SipFlag] = []
    for d in debits:
        want = -d.amount_paise
        if first is None or last is None or d.posted_on < first - timedelta(days=SIP_WINDOW_DAYS):
            unchecked += 1
            continue
        tol = max(200, want // 500)  # ₹2, or 0.2% (stamp duty is 0.005%)
        hit: list[InvestmentTxn] | None = None
        for k in range(SIP_WINDOW_DAYS + 1):
            day = by_date.get(d.posted_on + timedelta(days=k), [])
            free = [b for b in day if b.id not in used]
            one = next((b for b in free if abs(abs(b.amount_paise or 0) - want) <= tol), None)
            if one is not None:
                hit = [one]
                break
            if len(free) > 1 and abs(sum(abs(b.amount_paise or 0) for b in free) - want) <= tol:
                hit = free
                break
        if hit:
            used.update(b.id for b in hit)
            matched += 1
        elif d.posted_on > last - timedelta(days=SIP_WINDOW_DAYS):
            unchecked += 1  # the statement that would show it may not have come yet
        else:
            flags.append(
                SipFlag(
                    d.id,
                    d.posted_on.isoformat(),
                    want,
                    "No fund purchase for this amount within 10 days.",
                )
            )
    return len(debits), matched, unchecked, flags


def run(session: Session, res: lots.Result | None = None) -> Checks:
    """Run every check and keep the result for Needs you and the Tax page. Commits."""
    out = Checks(at=datetime.now(UTC).isoformat(timespec="seconds"))
    out.mismatches, out.no_trades = units_check(session)
    if res is not None:
        names = dict(session.execute(select(Instrument.id, Instrument.name)).tuples().all())
        out.issues = [
            {
                "kind": i.kind,
                "account_id": i.account_id,
                "instrument_id": i.instrument_id,
                "name": names.get(i.instrument_id, ""),
                "on": i.on.isoformat() if i.on != date.min else None,
                "text": i.text,
            }
            for i in res.issues
        ][:200]
    out.sip_total, out.sip_matched, out.sip_unchecked, out.sip_flags = sip_check(session)
    payload = json.dumps(asdict(out))
    row = session.get(AppMeta, KEY)
    if row is None:
        session.add(AppMeta(name=KEY, value=payload))
    else:
        row.value = payload
    session.commit()
    return out


def recall(session: Session) -> Checks | None:
    row = session.get(AppMeta, KEY)
    if row is None:
        return None
    try:
        data = json.loads(row.value)
        return Checks(
            at=data.get("at", ""),
            mismatches=[Mismatch(**m) for m in data.get("mismatches", [])],
            no_trades=[NoTrades(**n) for n in data.get("no_trades", [])],
            issues=data.get("issues", []),
            sip_total=data.get("sip_total", 0),
            sip_matched=data.get("sip_matched", 0),
            sip_unchecked=data.get("sip_unchecked", 0),
            sip_flags=[SipFlag(**f) for f in data.get("sip_flags", [])],
        )
    except (ValueError, TypeError):
        return None


def needs_you(session: Session) -> list[tuple[str, str, str]]:
    """(kind, title, href) for the Home page's Needs you."""
    c = recall(session)
    if c is None:
        return []
    out: list[tuple[str, str, str]] = []
    for m in c.mismatches[:4]:
        out.append(
            (
                "tax_units",
                f"{m.name}: {m.account} shows {m.held}, trades add up to {m.traded}",
                "/tax#checks",
            )
        )
    if len(c.mismatches) > 4:
        out.append(
            ("tax_units", f"{len(c.mismatches) - 4} more holdings don't add up", "/tax#checks")
        )
    if c.sip_flags:
        n = len(c.sip_flags)
        out.append(
            ("tax_sip", f"{n} SIP debit{'s' if n != 1 else ''} with no fund units", "/tax#checks")
        )
    return out
