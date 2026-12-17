"""FIFO lots: the first units bought are the first sold, per demat account per share and per
folio per fund.

`run` is plain arithmetic over a list of transactions, so it can be tested without a database.
`rebuild` runs it over everything hisaab knows and rewrites `capital_gains` in full; it's small
(thousands of rows) and never edited by hand, so rebuilding is simpler than patching.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from hisaab.ledger.dates import add_months
from hisaab.models import CapitalGain, Instrument, InvestmentTxn
from hisaab.tax import classes, rules

IN_TYPES = frozenset({"PURCHASE", "PURCHASE_SIP", "SWITCH_IN", "DIVIDEND_REINVEST", "BUY", "BONUS"})
OUT_TYPES = frozenset({"REDEMPTION", "SWITCH_OUT", "SELL"})
MERGER_OUT = frozenset({"SWITCH_OUT_MERGER", "MERGER_OUT"})
MERGER_IN = frozenset({"SWITCH_IN_MERGER", "MERGER_IN"})
SPLIT = "SPLIT"
STAMP = "STAMP_DUTY_TAX"
REVERSAL = "REVERSAL"
# Rows that move money but not units, or nothing at all: left out of lots.
NO_LOTS = frozenset(
    {"DIVIDEND_PAYOUT", "STT_TAX", "TDS_TAX", "MISC", "SEGREGATION", "UNKNOWN", STAMP}
)

Key = tuple[int, int, str]  # account, instrument, folio


@dataclass
class TxnIn:
    id: int
    account_id: int
    instrument_id: int
    folio: str
    on: date
    type: str
    units_e6: int
    amount_paise: int = 0  # positive: paid for units in, or received for units out
    charges_paise: int = 0
    stt_paise: int = 0

    @property
    def key(self) -> Key:
        return (self.account_id, self.instrument_id, self.folio)


@dataclass
class OpenLot:
    account_id: int
    instrument_id: int
    folio: str
    buy_txn_id: int | None
    buy_date: date | None
    units_e6: int
    cost_paise: int
    note: str | None = None


@dataclass
class ClosedLot:
    account_id: int
    instrument_id: int
    folio: str
    sell_txn_id: int
    buy_txn_id: int | None
    units_e6: int
    buy_date: date | None
    sell_date: date
    cost_paise: int
    sale_paise: int
    charges_paise: int
    stt_paise: int
    gain_paise: int
    holding_days: int | None
    term: str
    tax_class: str
    tax_year: str
    rules_version: str
    note: str | None = None


@dataclass
class Issue:
    kind: str  # intraday | no_purchase | merger | unknown_type
    account_id: int
    instrument_id: int
    folio: str
    on: date
    text: str


@dataclass
class Result:
    closed: list[ClosedLot] = field(default_factory=list)
    open: list[OpenLot] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)


def _share(total: int, part: int, whole: int) -> int:
    """`total` × part / whole, rounded half up, in whole paise."""
    if whole == 0:
        return 0
    return (2 * total * part + whole) // (2 * whole)


def term_of(tax_class: str, buy: date | None, sell: date) -> tuple[str, str, str]:
    """(short | long, the class the lot is taxed as, rules version) for a sale."""
    lot_class = classes.class_for_lot(tax_class, buy)
    cg = rules.for_sale(sell).cg_for(sell)
    rule = cg.by_class[lot_class]
    if buy is None or rule.months is None:
        return "short", lot_class, cg.version
    return ("long" if sell > add_months(buy, rule.months) else "short"), lot_class, cg.version


def long_term_on(tax_class: str, buy: date | None, today: date) -> date | None:
    """The first day a sale of this lot would be long term; None if it never will be."""
    if buy is None:
        return None
    lot_class = classes.class_for_lot(tax_class, buy)
    rule = rules.for_sale(today).cg_for(today).by_class[lot_class]
    if rule.months is None:
        return None
    return add_months(buy, rule.months) + timedelta(days=1)


def _order(t: TxnIn) -> tuple[date, int, int]:
    # On one day: units in before units out, so a same-day buy can be sold the same day.
    # A merger's units out come before its units in, so the lots can move across.
    if t.type in MERGER_OUT:
        rank = 0
    elif t.type in IN_TYPES or t.type in MERGER_IN or t.units_e6 > 0:
        rank = 1
    else:
        rank = 2
    return (t.on, rank, t.id)


def _intraday(txns: list[TxnIn]) -> tuple[list[TxnIn], list[Issue]]:
    """Shares bought and sold on the same day in one account are intraday: business income,
    not capital gains. Those units are taken out of both sides and reported."""
    by_day: dict[tuple[Key, date], list[TxnIn]] = defaultdict(list)
    for t in txns:
        if t.type in ("BUY", "SELL"):
            by_day[(t.key, t.on)].append(t)
    issues: list[Issue] = []
    trimmed: dict[int, TxnIn | None] = {}
    for (key, on), rows in by_day.items():
        bought = sum(t.units_e6 for t in rows if t.type == "BUY")
        sold = -sum(t.units_e6 for t in rows if t.type == "SELL")
        both = min(bought, sold)
        if both <= 0:
            continue
        issues.append(
            Issue(
                "intraday",
                key[0],
                key[1],
                key[2],
                on,
                "Bought and sold the same day: intraday trading is business income, left out.",
            )
        )
        for side in ("BUY", "SELL"):
            left = both
            for t in sorted((r for r in rows if r.type == side), key=lambda r: r.id):
                units = abs(t.units_e6)
                take = min(units, left)
                left -= take
                if take == units:
                    trimmed[t.id] = None
                elif take:
                    keep = units - take
                    trimmed[t.id] = replace(
                        t,
                        units_e6=keep if side == "BUY" else -keep,
                        amount_paise=_share(t.amount_paise, keep, units),
                        charges_paise=_share(t.charges_paise, keep, units),
                        stt_paise=_share(t.stt_paise, keep, units),
                    )
    out = []
    for t in txns:
        if t.id in trimmed:
            kept = trimmed[t.id]
            if kept is not None:
                out.append(kept)
        else:
            out.append(t)
    return out, issues


def run(txns: list[TxnIn], tax_classes: dict[int, str]) -> Result:
    """FIFO over every account's rows. `tax_classes` maps instrument id → tax class."""
    res = Result()
    txns, res.issues = _intraday(list(txns))
    lots: dict[Key, list[OpenLot]] = defaultdict(list)
    # Units a scheme merger took out of one scheme, waiting for the scheme they went into.
    merging: dict[tuple[int, str], list[OpenLot]] = {}
    for t in sorted(txns, key=_order):
        key = t.key
        own = lots[key]
        if t.type == STAMP:
            # Stamp duty on a fund purchase is part of its cost.
            if own and own[-1].buy_date == t.on:
                own[-1].cost_paise += abs(t.amount_paise)
            continue
        if t.type in NO_LOTS or t.units_e6 == 0:
            continue
        if t.type == SPLIT:
            held = sum(lot.units_e6 for lot in own)
            if held <= 0:
                continue
            new_total = held + t.units_e6
            left = new_total
            for i, lot in enumerate(own):
                scaled = left if i == len(own) - 1 else _share(lot.units_e6, new_total, held)
                left -= scaled
                lot.units_e6 = scaled
            continue
        if t.type in MERGER_OUT:
            taken = _take(own, abs(t.units_e6))
            merging[(t.account_id, t.folio)] = merging.get((t.account_id, t.folio), []) + taken
            continue
        if t.type in MERGER_IN:
            pool = merging.pop((t.account_id, t.folio), None)
            if pool is None:
                # The other half isn't in the same folio: try the account.
                k2 = next((k for k in merging if k[0] == t.account_id), None)
                pool = merging.pop(k2) if k2 is not None else None
            if not pool:
                res.issues.append(
                    Issue("merger", *key, t.on, "Merged in without the scheme it came from.")
                )
                own.append(_lot(t, note="merged in; original cost not found"))
                continue
            before = sum(lot.units_e6 for lot in pool)
            left = t.units_e6
            for i, lot in enumerate(pool):
                units = left if i == len(pool) - 1 else _share(lot.units_e6, t.units_e6, before)
                left -= units
                own.append(
                    OpenLot(
                        t.account_id,
                        t.instrument_id,
                        t.folio,
                        lot.buy_txn_id,
                        lot.buy_date,
                        units,
                        lot.cost_paise,
                        lot.note,
                    )
                )
            continue
        if t.type in IN_TYPES or (t.type == REVERSAL and t.units_e6 > 0):
            own.append(_lot(t, note="bonus" if t.type == "BONUS" else None))
            continue
        if t.type == REVERSAL and t.units_e6 < 0:
            # A purchase taken back: the newest lot shrinks, no gain or loss.
            _take(own, -t.units_e6, newest_first=True)
            continue
        if t.type in OUT_TYPES or t.units_e6 < 0:
            if t.type not in OUT_TYPES:
                res.issues.append(
                    Issue("unknown_type", *key, t.on, f"Units out as “{t.type}”, read as a sale.")
                )
            res.closed += _sell(t, own, tax_classes.get(t.instrument_id, "unlisted_other"), res)
            continue
        res.issues.append(
            Issue("unknown_type", *key, t.on, f"Units in as “{t.type}”, read as a purchase.")
        )
        own.append(_lot(t))
    for own in lots.values():
        res.open += [lot for lot in own if lot.units_e6 > 0]
    for pool in merging.values():
        for lot in pool:
            res.issues.append(
                Issue(
                    "merger",
                    lot.account_id,
                    lot.instrument_id,
                    lot.folio,
                    lot.buy_date or date.min,
                    "Merged out, but the scheme it went into isn't in your statements.",
                )
            )
    return res


def _lot(t: TxnIn, note: str | None = None) -> OpenLot:
    cost = 0 if t.type == "BONUS" else abs(t.amount_paise) + t.charges_paise
    return OpenLot(t.account_id, t.instrument_id, t.folio, t.id, t.on, abs(t.units_e6), cost, note)


def _take(own: list[OpenLot], units: int, newest_first: bool = False) -> list[OpenLot]:
    """Take `units` out of the lots (oldest first), splitting the last one. Returns the pieces."""
    out: list[OpenLot] = []
    order = list(reversed(own)) if newest_first else list(own)
    for lot in order:
        if units <= 0:
            break
        take = min(lot.units_e6, units)
        cost = _share(lot.cost_paise, take, lot.units_e6)
        out.append(replace(lot, units_e6=take, cost_paise=cost))
        lot.units_e6 -= take
        lot.cost_paise -= cost
        units -= take
    own[:] = [lot for lot in own if lot.units_e6 > 0]
    return out


def _sell(t: TxnIn, own: list[OpenLot], tax_class: str, res: Result) -> list[ClosedLot]:
    sold = abs(t.units_e6)
    sale_total = abs(t.amount_paise)
    pieces = _take(own, sold)
    missing = sold - sum(p.units_e6 for p in pieces)
    if missing > 0:
        res.issues.append(
            Issue(
                "no_purchase",
                t.account_id,
                t.instrument_id,
                t.folio,
                t.on,
                "Sold more than the purchases hisaab knows of: an earlier tradebook or a bonus "
                "is missing.",
            )
        )
        pieces.append(
            OpenLot(
                t.account_id, t.instrument_id, t.folio, None, None, missing, 0, "no purchase found"
            )
        )
    out: list[ClosedLot] = []
    used_sale = used_charges = used_stt = 0
    for i, p in enumerate(pieces):
        last = i == len(pieces) - 1
        sale = sale_total - used_sale if last else _share(sale_total, p.units_e6, sold)
        charges = (
            t.charges_paise - used_charges if last else _share(t.charges_paise, p.units_e6, sold)
        )
        stt = t.stt_paise - used_stt if last else _share(t.stt_paise, p.units_e6, sold)
        used_sale, used_charges, used_stt = used_sale + sale, used_charges + charges, used_stt + stt
        term, lot_class, version = term_of(tax_class, p.buy_date, t.on)
        out.append(
            ClosedLot(
                account_id=t.account_id,
                instrument_id=t.instrument_id,
                folio=t.folio,
                sell_txn_id=t.id,
                buy_txn_id=p.buy_txn_id,
                units_e6=p.units_e6,
                buy_date=p.buy_date,
                sell_date=t.on,
                cost_paise=p.cost_paise,
                sale_paise=sale,
                charges_paise=charges,
                stt_paise=stt,
                gain_paise=sale - charges - p.cost_paise,
                holding_days=(t.on - p.buy_date).days if p.buy_date else None,
                term=term,
                tax_class=lot_class,
                tax_year=rules.year_of(t.on),
                rules_version=version,
                note=p.note,
            )
        )
    return out


# --- the database side ----------------------------------------------------------------------


def txn_in(t: InvestmentTxn) -> TxnIn:
    units = t.units_e6 or 0
    amount = abs(t.amount_paise or 0)
    return TxnIn(
        id=t.id,
        account_id=t.account_id,
        instrument_id=t.instrument_id,
        folio=t.folio,
        on=t.txn_date,
        type=(t.type or "").upper(),
        units_e6=units,
        amount_paise=amount,
        charges_paise=t.charges_paise or 0,
        stt_paise=t.stt_paise or 0,
    )


def load(session: Session) -> tuple[list[TxnIn], dict[int, str]]:
    insts = list(session.scalars(select(Instrument)))
    classes.refresh(insts)
    tax_classes = {i.id: classes.class_of(i) for i in insts}
    txns = [txn_in(t) for t in session.scalars(select(InvestmentTxn))]
    return txns, tax_classes


def compute(session: Session) -> Result:
    txns, tax_classes = load(session)
    return run(txns, tax_classes)


def rebuild(session: Session) -> Result:
    """Rewrite every closed lot from the transactions. Commits."""
    res = compute(session)
    session.execute(delete(CapitalGain))
    session.add_all(
        CapitalGain(
            account_id=c.account_id,
            instrument_id=c.instrument_id,
            folio=c.folio,
            sell_txn_id=c.sell_txn_id,
            buy_txn_id=c.buy_txn_id,
            units_e6=c.units_e6,
            buy_date=c.buy_date,
            sell_date=c.sell_date,
            cost_paise=c.cost_paise,
            sale_paise=c.sale_paise,
            charges_paise=c.charges_paise,
            stt_paise=c.stt_paise,
            gain_paise=c.gain_paise,
            holding_days=c.holding_days,
            term=c.term,
            tax_class=c.tax_class,
            tax_year=c.tax_year,
            rules_version=c.rules_version,
            note=c.note,
        )
        for c in res.closed
    )
    session.commit()
    return res
