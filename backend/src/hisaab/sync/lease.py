"""A lease in the database, so only one sync runs at a time: the server's scheduler, a
`hisaab sync` from cron, or another machine sharing the same Postgres or MySQL.

Both ways in are single statements, so they're atomic on every database we support: an INSERT
(fails if someone holds the row), or an UPDATE that only takes the row over when it has expired.
A holder that crashes simply lets the lease expire.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, insert, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from hisaab.models import Lock

SYNC = "sync"
TTL = timedelta(minutes=30)


def _now() -> datetime:
    return datetime.now(UTC)


def acquire(
    factory: sessionmaker[Session],
    name: str,
    owner: str,
    ttl: timedelta = TTL,
    now: datetime | None = None,
) -> bool:
    now = now or _now()
    with factory() as s:
        try:
            s.execute(
                insert(Lock).values(name=name, owner=owner, acquired_at=now, expires_at=now + ttl)
            )
            s.commit()
            return True
        except (IntegrityError, OperationalError):
            s.rollback()
        res = s.execute(
            update(Lock)
            .where(Lock.name == name, (Lock.expires_at < now) | (Lock.owner == owner))
            .values(owner=owner, acquired_at=now, expires_at=now + ttl)
            .execution_options(synchronize_session=False)
        )
        s.commit()
        return bool(res.rowcount == 1)  # type: ignore[attr-defined]


def renew(
    factory: sessionmaker[Session],
    name: str,
    owner: str,
    ttl: timedelta = TTL,
    now: datetime | None = None,
) -> bool:
    now = now or _now()
    with factory() as s:
        res = s.execute(
            update(Lock)
            .where(Lock.name == name, Lock.owner == owner)
            .values(expires_at=now + ttl)
            .execution_options(synchronize_session=False)
        )
        s.commit()
        return bool(res.rowcount == 1)  # type: ignore[attr-defined]


def release(factory: sessionmaker[Session], name: str, owner: str) -> None:
    with factory() as s:
        s.execute(
            delete(Lock)
            .where(Lock.name == name, Lock.owner == owner)
            .execution_options(synchronize_session=False)
        )
        s.commit()


def holder(factory: sessionmaker[Session], name: str, now: datetime | None = None) -> str | None:
    """Who holds the lease right now, if anyone."""
    from hisaab.models import as_utc

    now = now or _now()
    with factory() as s:
        row = s.get(Lock, name)
        if row is None:
            return None
        exp = as_utc(row.expires_at)
        return row.owner if exp is not None and exp >= now else None
