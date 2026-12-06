"""Running a broker connection: build its client from the secret store, fetch holdings, and write
them as today's holdings on the right account.

Which account? Your monthly CDSL/NSDL CAS already made one for this demat ("Demat · ZERODHA…").
A broker sync adds a newer day to that same account, so nothing is counted twice: the newest day
is what the account holds now, and older statements are its history.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from hisaab.invest import cas
from hisaab.invest.brokers.base import (
    KINDS,
    BrokerError,
    BrokerHolding,
    Http,
    identity_of,
)
from hisaab.invest.brokers.base import Session as BrokerSession
from hisaab.invest.brokers.groww import GrowwClient
from hisaab.invest.brokers.http import read_only
from hisaab.invest.brokers.kite import KiteClient
from hisaab.invest.importer import upsert_instrument, upsert_price
from hisaab.invest.num import to_e6, value_paise
from hisaab.invest.valuation import latest_holdings
from hisaab.models import (
    Account,
    BrokerConnection,
    Holding,
    Instrument,
    Price,
    Secret,
    as_utc,
)
from hisaab.secretstore import SecretBox, delete_secret, get_secret, put_secret

log = logging.getLogger("hisaab.brokers")


def secret_name(conn_id: int, what: str) -> str:
    return f"broker.{conn_id}.{what}"


def has_secrets(session: Session, conn: BrokerConnection) -> dict[str, bool]:
    names = [*KINDS[conn.kind].secrets, "access_token"]
    present = set(
        session.scalars(
            select(Secret.name).where(Secret.name.in_([secret_name(conn.id, n) for n in names]))
        )
    )
    return {n: secret_name(conn.id, n) in present for n in names}


def delete_secrets(session: Session, conn_id: int) -> None:
    for what in ("api_secret", "api_key", "totp_seed", "access_token"):
        delete_secret(session, secret_name(conn_id, what))


def config_of(conn: BrokerConnection) -> dict[str, Any]:
    try:
        cfg = json.loads(conn.config or "{}")
    except ValueError:
        return {}
    return cfg if isinstance(cfg, dict) else {}


def load_session(session: Session, box: SecretBox, conn: BrokerConnection) -> BrokerSession | None:
    raw = get_secret(session, box, secret_name(conn.id, "access_token"))
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return BrokerSession(token=str(data["token"]), expires_at=str(data["expires_at"]))
    except (ValueError, KeyError, TypeError):
        return None


def save_session(
    session: Session, box: SecretBox, conn: BrokerConnection, s: BrokerSession
) -> None:
    put_secret(
        session,
        box,
        secret_name(conn.id, "access_token"),
        json.dumps({"token": s.token, "expires_at": s.expires_at}),
    )
    conn.session_expires_at = datetime.fromisoformat(s.expires_at)
    session.commit()


def session_valid(conn: BrokerConnection, now: datetime | None = None) -> bool:
    exp = as_utc(conn.session_expires_at)
    return exp is not None and exp > (now or datetime.now(UTC))


# --- linking a connection to an account -------------------------------------------------------


def _candidates(session: Session, conn: BrokerConnection) -> list[Account]:
    patterns = KINDS[conn.kind].institution_patterns
    taken = set(
        session.scalars(
            select(BrokerConnection.account_id).where(
                BrokerConnection.id != conn.id, BrokerConnection.account_id.is_not(None)
            )
        )
    )
    out = []
    for a in session.scalars(
        select(Account).where(
            Account.tracking == "holdings",
            Account.archived.is_(False),
            Account.external_key.like("demat:%"),
        )
    ):
        inst = (a.institution or "").upper()
        if a.id not in taken and any(p in inst for p in patterns):
            out.append(a)
    return out


def account_for(session: Session, conn: BrokerConnection) -> Account:
    """The account this connection writes into, linking or creating one the first time."""
    if conn.account_id is not None:
        acc = session.get(Account, conn.account_id)
        if acc is not None:
            if acc.archived:
                acc.archived = False
            return acc
    found = _candidates(session, conn)
    if len(found) == 1:
        conn.account_id = found[0].id
        if conn.needs == "link":
            conn.needs = None
        return found[0]
    label = KINDS[conn.kind].label
    key = f"broker:{conn.identity or conn.id}"
    acc = session.scalar(select(Account).where(Account.external_key == key))
    if acc is None:
        acc = Account(
            name=f"Demat · {label}"[:100],
            kind="investment",
            tracking="holdings",
            institution=label,
            external_key=key,
        )
        session.add(acc)
        session.flush()
    conn.account_id = acc.id
    if len(found) > 1:
        conn.needs = "link"  # more than one demat could be this broker's: ask
    return acc


def adopt_for_cas(session: Session, acc: cas.CasAccount) -> Account | None:
    """A CAS found a demat account hisaab doesn't know yet. If a broker connection already made
    an account for the same depository participant, that's the one: take it over, so the CAS
    and the broker don't count the same shares twice."""
    if acc.kind != "demat":
        return None
    inst = (acc.institution or "").upper()
    matches = []
    for conn in session.scalars(
        select(BrokerConnection).where(BrokerConnection.account_id.is_not(None))
    ):
        if conn.kind not in KINDS or not any(
            p in inst for p in KINDS[conn.kind].institution_patterns
        ):
            continue
        a = session.get(Account, conn.account_id)
        if a is not None and (a.external_key or "").startswith("broker:"):
            matches.append(a)
    if len(matches) != 1:
        return None
    found = matches[0]
    found.external_key = acc.key
    found.name, found.institution, found.mask = acc.name, acc.institution, acc.mask
    return found


def relink(session: Session, conn: BrokerConnection, account_id: int) -> Account:
    """Point a connection at another account. If the old one was made by the broker, its
    history moves across (for days the new one doesn't have) and the old one goes, so its
    values aren't counted twice."""
    target = session.get(Account, account_id)
    if target is None or target.tracking != "holdings":
        raise ValueError("Pick an investment account that holds shares or funds.")
    old = session.get(Account, conn.account_id) if conn.account_id else None
    conn.account_id = target.id
    if conn.needs == "link":
        conn.needs = None
    if old is not None and old.id != target.id and (old.external_key or "").startswith("broker:"):
        have = set(session.scalars(select(Holding.as_of).where(Holding.account_id == target.id)))
        moving = (
            set(session.scalars(select(Holding.as_of).where(Holding.account_id == old.id))) - have
        )
        if moving:
            session.execute(
                update(Holding)
                .where(Holding.account_id == old.id, Holding.as_of.in_(moving))
                .values(account_id=target.id)
                .execution_options(synchronize_session=False)
            )
        session.flush()
        session.delete(old)
    session.commit()
    return target


# --- writing holdings -------------------------------------------------------------------------


@dataclass
class BrokerResult:
    holdings: int = 0
    carried_mf: int = 0
    warnings: list[str] = field(default_factory=list)

    def text(self) -> str:
        parts = [f"{self.holdings} holdings"]
        if self.carried_mf:
            parts.append(f"{self.carried_mf} funds kept from the last statement")
        return " · ".join(parts)


def _previous_weekday(on: date) -> date:
    d = on - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def apply_holdings(
    session: Session,
    account: Account,
    items: list[BrokerHolding],
    today: date,
    *,
    includes_mf: bool = True,
) -> BrokerResult:
    """Replace the account's holdings for today with what the broker says.

    Funds held in the demat (Kite's Coin, say) belong to this account: the CDSL/NSDL CAS lists
    them here too, and they're separate units from any CAMS/KFintech folios of the same fund.
    When the broker's answer doesn't cover funds (Groww's API has none; Kite with funds turned
    off), the account's funds from its previous day are carried forward rather than dropped.
    """
    res = BrokerResult()
    if not items:
        # Could be a sold-out demat, could be a broker hiccup. Changing nothing is the safe
        # answer; the next CAS will show the truth.
        res.warnings.append("The broker listed no holdings, so nothing was changed.")
        return res
    carry: list[Holding] = []
    if not includes_mf:
        before = latest_holdings(session, account.id, today - timedelta(days=1))
        kinds = {
            i.id: i.kind
            for i in session.scalars(
                select(Instrument).where(Instrument.id.in_([h.instrument_id for h in before]))
            )
        }
        carry = [h for h in before if kinds.get(h.instrument_id) == "mf"]
    session.execute(delete(Holding).where(Holding.account_id == account.id, Holding.as_of == today))
    merged: dict[int, Holding] = {}
    for b in items:
        if b.kind == "mf" and not includes_mf:
            continue
        inst = upsert_instrument(
            session,
            cas.CasHolding(
                isin=b.isin,
                name=b.name,
                kind=b.kind,
                asset_class=cas.asset_class_of(b.kind, None, b.name),
                units=b.units,
                price=b.last_price or Decimal(0),
                value=Decimal(0),
                symbol=b.symbol,
            ),
        )
        units = to_e6(b.units) or 0
        price = to_e6(b.last_price) if b.last_price else None
        if price:
            upsert_price(
                session, inst.id, b.price_date or _previous_weekday(today), price, "broker"
            )
        else:
            # No price from the broker: the latest market price we have, else what you paid.
            p = session.scalar(
                select(Price)
                .where(Price.instrument_id == inst.id, Price.price_date <= today)
                .order_by(Price.price_date.desc())
                .limit(1)
            )
            price = p.price_e6 if p else (to_e6(b.avg_price) or 0)
        cost = value_paise(units, to_e6(b.avg_price) or 0) if b.avg_price else None
        if inst.id in merged:  # the same ISIN twice (e.g. NSE and BSE lines): add them up
            m = merged[inst.id]
            m.units_e6 += units
            m.value_paise = value_paise(m.units_e6, m.price_e6)
            m.cost_paise = None if m.cost_paise is None or cost is None else m.cost_paise + cost
            continue
        merged[inst.id] = Holding(
            account_id=account.id,
            instrument_id=inst.id,
            folio="",
            as_of=today,
            units_e6=units,
            price_e6=price,
            value_paise=value_paise(units, price),
            cost_paise=cost,
            document_id=None,
            source="broker",
        )
    for h in carry:
        if h.instrument_id in merged:
            continue
        # Units as last known; the value follows the latest NAV, like the broker's own rows.
        merged[h.instrument_id] = Holding(
            account_id=account.id,
            instrument_id=h.instrument_id,
            folio=h.folio,
            as_of=today,
            units_e6=h.units_e6,
            price_e6=h.price_e6,
            value_paise=h.value_paise,
            cost_paise=h.cost_paise,
            document_id=h.document_id,
            source="broker",
        )
        res.carried_mf += 1
    session.add_all(merged.values())
    res.holdings = len(merged) - res.carried_mf
    return res


# --- running one connection -------------------------------------------------------------------


def build_client(
    session: Session, box: SecretBox | None, conn: BrokerConnection, http: Http | None
) -> KiteClient | GrowwClient:
    if box is None:
        raise BrokerError("HISAAB_SECRET_KEY isn't set, so saved keys can't be read.")
    cfg = config_of(conn)
    if conn.kind == "kite":
        api_key = str(cfg.get("api_key") or "")
        if not api_key:
            raise BrokerError("Add the Kite app's API key.", needs="secret")
        s = load_session(session, box, conn)
        if s is None or not session_valid(conn):
            raise BrokerError("Log in to Kite to refresh your holdings.", needs="login")
        return KiteClient(read_only(http, "Kite"), api_key, s)
    if conn.kind == "groww":
        groww_key = get_secret(session, box, secret_name(conn.id, "api_key"))
        seed = get_secret(session, box, secret_name(conn.id, "totp_seed"))
        if not groww_key or not seed:
            raise BrokerError("Add the Groww API key and TOTP key.", needs="secret")
        return GrowwClient(
            read_only(http, "Groww"), groww_key, seed, load_session(session, box, conn)
        )
    raise BrokerError("Unknown broker.")


def sync_connection(
    session: Session,
    box: SecretBox | None,
    conn: BrokerConnection,
    today: date,
    http: Http | None = None,
) -> BrokerResult:
    """Fetch and write one connection's holdings. Records the outcome on the connection.
    Raises BrokerError (already recorded) when it couldn't."""
    now = datetime.now(UTC)
    conn.last_run_at = now
    session.commit()
    failure: BrokerError | None = None
    try:
        client = build_client(session, box, conn, http)
        want_mf = bool(config_of(conn).get("include_mf", True))
        items = client.holdings(include_mf=want_mf)
        includes_mf = want_mf and client.reports_mf
        if isinstance(client, GrowwClient) and client.new_session and client.session and box:
            save_session(session, box, conn, client.session)
        if conn.identity is None:
            conn.identity = identity_of(conn.kind, client.client_id())
        account = account_for(session, conn)
        res = apply_holdings(session, account, items, today, includes_mf=includes_mf)
        res.warnings.extend(client.warnings)
    except BrokerError as exc:
        failure = exc
    except Exception as exc:  # noqa: BLE001 - recorded; the sync carries on
        session.rollback()
        log.error("Broker connection %s failed (%s)", conn.id, type(exc).__name__)
        failure = BrokerError(
            f"Something went wrong ({type(exc).__name__}). The server log has details."
        )
    if failure is not None:
        session.rollback()
        conn = session.get(BrokerConnection, conn.id) or conn
        conn.last_error = str(failure)[:500]
        if failure.needs:
            conn.needs = failure.needs
        if failure.needs == "login":
            conn.session_expires_at = None
        conn.last_summary = None
        session.commit()
        raise failure
    conn.last_ok_at = now
    conn.last_error = None
    if conn.needs in ("login", "secret", "subscription"):
        conn.needs = None
    conn.last_summary = res.text()[:300]
    session.commit()
    return res


def count(session: Session) -> int:
    return int(session.scalar(select(func.count(BrokerConnection.id))) or 0)
