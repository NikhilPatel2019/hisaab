from __future__ import annotations

import contextlib
import threading
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete

from hisaab.db import make_engine, make_sessionmaker
from hisaab.models import Lock
from hisaab.sync import lease


def _factory(db_url: str):  # type: ignore[no-untyped-def]
    f = make_sessionmaker(make_engine(db_url))
    with f() as s:
        s.execute(delete(Lock))
        s.commit()
    return f


def test_one_holder_at_a_time_and_expiry_hands_it_over(db_url: str) -> None:
    f = _factory(db_url)
    t0 = datetime(2026, 12, 5, 21, 0, tzinfo=UTC)
    assert lease.acquire(f, "sync", "server:a", now=t0)
    assert not lease.acquire(f, "sync", "cli:b", now=t0 + timedelta(minutes=5))
    assert lease.holder(f, "sync", now=t0 + timedelta(minutes=5)) == "server:a"
    # The holder renews; the other still can't get in.
    assert lease.renew(f, "sync", "server:a", now=t0 + timedelta(minutes=20))
    assert not lease.acquire(f, "sync", "cli:b", now=t0 + timedelta(minutes=40))
    # Someone else can't release or renew it.
    lease.release(f, "sync", "cli:b")
    assert not lease.renew(f, "sync", "cli:b")
    assert lease.holder(f, "sync", now=t0 + timedelta(minutes=40)) == "server:a"
    # After it expires (the holder crashed), it's taken over.
    assert lease.acquire(f, "sync", "cli:b", now=t0 + timedelta(minutes=51))
    assert not lease.renew(f, "sync", "server:a", now=t0 + timedelta(minutes=52))
    lease.release(f, "sync", "cli:b")
    assert lease.holder(f, "sync") is None
    assert lease.acquire(f, "sync", "server:a")
    lease.release(f, "sync", "server:a")


def test_racing_threads_exactly_one_wins(db_url: str) -> None:
    f = _factory(db_url)
    wins: list[str] = []
    barrier = threading.Barrier(4)

    def go(name: str) -> None:
        barrier.wait()
        # SQLite may say "database is locked": that's a loss, not a win.
        with contextlib.suppress(Exception):
            if lease.acquire(f, "race", name):
                wins.append(name)

    threads = [threading.Thread(target=go, args=(f"t{i}",)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wins) == 1
    lease.release(f, "race", wins[0])
