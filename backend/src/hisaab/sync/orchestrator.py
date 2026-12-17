"""One sync run: postbox → CAS → statements → categories → recurring → tax → brokers →
prices → revalue.

Every step is recorded. A step that fails doesn't stop the others: a mailbox being down is no
reason not to refresh prices. Only one run happens at a time, anywhere (see `lease`).
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from hisaab.docs.connectors import run_connector
from hisaab.docs.vault import Vault
from hisaab.invest import jobs as invest_jobs
from hisaab.invest import prices as prices_mod
from hisaab.invest.brokers import service as brokers
from hisaab.invest.brokers.base import KINDS, BrokerError
from hisaab.invest.brokers.base import Http as BrokerHttp
from hisaab.invest.valuation import revalue
from hisaab.ledger import recurring, rules
from hisaab.models import BrokerConnection, Connector, SyncRun, as_utc
from hisaab.secretstore import SecretBox
from hisaab.statements import importer as statements_importer
from hisaab.sync import lease

log = logging.getLogger("hisaab.sync")

STEPS = (
    "postbox",
    "cas",
    "statements",
    "categories",
    "recurring",
    "tax",
    "brokers",
    "prices",
    "revalue",
)
STEP_LABELS = {
    "postbox": "Fetching statements",
    "cas": "Reading new CAS",
    "statements": "Reading bank and card statements",
    "categories": "Sorting transactions",
    "recurring": "Checking recurring payments",
    "tax": "Reading trades and working out gains",
    "brokers": "Asking your brokers",
    "prices": "Fetching prices",
    "revalue": "Revaluing holdings",
}
KEEP_RUNS = 200


@dataclass
class SyncContext:
    factory: sessionmaker[Session]
    vault: Vault
    box: SecretBox | None
    timezone: str = "Asia/Kolkata"
    auto_import_cas: bool = True
    # Off: statements are still read and checked, but always wait for you to post them.
    auto_import_statements: bool = True
    # None means the real internet; tests put fakes here.
    price_http: prices_mod.Http | None = None
    broker_http: BrokerHttp | None = None

    def today(self) -> date:
        return datetime.now(ZoneInfo(self.timezone)).date()


@dataclass
class StepResult:
    step: str
    status: str  # ok | warn | error | skipped | needs_you
    text: str
    secs: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "status": self.status,
            "text": self.text[:300],
            "secs": round(self.secs, 1),
        }


@dataclass
class RunResult:
    id: int | None
    status: str
    steps: list[StepResult] = field(default_factory=list)
    summary: str = ""


def owner_id(kind: str) -> str:
    return f"{kind}:{socket.gethostname()[:20]}:{os.getpid()}:{uuid.uuid4().hex[:8]}"[:64]


# --- the steps --------------------------------------------------------------------------------


def _postbox(ctx: SyncContext, ids: list[int] | None) -> StepResult:
    with ctx.factory() as s:
        q = select(Connector).order_by(Connector.id)
        conns = [c for c in s.scalars(q) if (c.id in ids if ids is not None else c.enabled)]
        names = {c.id: c.name for c in conns}
    if not conns:
        return StepResult("postbox", "skipped", "No mail, Drive or folder connections.")
    added = waiting = 0
    failed: list[str] = []
    for cid, name in names.items():
        summary = run_connector(ctx.factory, ctx.vault, ctx.box, cid)
        if summary.errors:
            failed.append(name)
        added += summary.new
        waiting += summary.needs_password + summary.needs_review
    text = f"{added} new statements from {len(names) - len(failed)} of {len(names)} connections"
    if waiting:
        text += f" ({waiting} waiting for you in the Postbox)"
    if failed:
        return StepResult("postbox", "error", f"{text}. Failed: {', '.join(failed)}")
    return StepResult("postbox", "ok", text)


def _cas(ctx: SyncContext) -> StepResult:
    if not ctx.auto_import_cas:
        return StepResult("cas", "skipped", "Reading CAS automatically is turned off.")
    summary = invest_jobs.import_cas(ctx.factory, ctx.vault, ctx.box, ctx.today())
    if summary.failed:
        return StepResult("cas", "warn", summary.text())
    return StepResult("cas", "ok", summary.text())


def _statements(ctx: SyncContext) -> StepResult:
    with ctx.factory() as s:
        summary = statements_importer.import_pending(
            s, ctx.vault, ctx.box, auto_post=ctx.auto_import_statements
        )
    text = summary.text()
    if summary.needs_you:
        return StepResult("statements", "needs_you", text)
    if summary.failed:
        return StepResult("statements", "warn", text)
    return StepResult("statements", "ok", text)


def _categories(ctx: SyncContext) -> StepResult:
    """Rows not sorted yet (from any source) go through the rules; new transfer pairs are found.
    Rows sorted before are only re-checked when you re-run the rules yourself."""
    with ctx.factory() as s:
        res = rules.apply(s, own_name=rules.own_name_of(s, ctx.box), only_unsorted=True)
        s.commit()
    return StepResult("categories", "ok", res.text())


def _recurring(ctx: SyncContext) -> StepResult:
    """Confirmed series pick up new payments and late ones are flagged missed; then new
    suggestions are looked for. Dismissed ones stay dismissed."""
    with ctx.factory() as s:
        text = recurring.nightly(s, ctx.today())
    return StepResult("recurring", "ok", text)


def _tax(ctx: SyncContext) -> StepResult:
    """New tradebooks and contract notes become trades; lots and gains are rebuilt; units and
    SIPs are checked."""
    from hisaab.tax import jobs as tax_jobs

    with ctx.factory() as s:
        r = tax_jobs.refresh(s, ctx.vault, ctx.box)
    if r.needs_you:
        return StepResult("tax", "needs_you", r.text())
    if r.trades.failed:
        return StepResult("tax", "warn", r.text())
    return StepResult("tax", "ok", r.text())


def _brokers(ctx: SyncContext, ids: list[int] | None) -> StepResult:
    today = ctx.today()
    with ctx.factory() as s:
        conns = [
            c
            for c in s.scalars(select(BrokerConnection).order_by(BrokerConnection.id))
            if (c.id in ids if ids is not None else c.enabled)
        ]
        if not conns:
            return StepResult("brokers", "skipped", "No broker connections.")
        done: list[str] = []
        needs: list[str] = []
        failed: list[str] = []
        warnings: list[str] = []
        for conn in conns:
            name = conn.name
            if (
                conn.kind == "kite"
                and not brokers.session_valid(conn)
                and ids is None  # a run you started yourself still tries, and says why
            ):
                conn.needs = "login"
                s.commit()
                needs.append(f"{name}: log in to refresh")
                continue
            try:
                res = brokers.sync_connection(s, ctx.box, conn, today, ctx.broker_http)
            except BrokerError as exc:
                if exc.needs:
                    needs.append(f"{name}: {exc}")
                else:
                    failed.append(f"{name}: {exc}")
                continue
            done.append(f"{name}: {res.text()}")
            warnings.extend(f"{name}: {w}" for w in res.warnings)
    parts = done + needs + failed + warnings
    text = " · ".join(parts) or "Nothing to do."
    if failed:
        return StepResult("brokers", "error", text)
    if needs:
        return StepResult("brokers", "needs_you", text)
    if warnings:
        return StepResult("brokers", "warn", text)
    return StepResult("brokers", "ok", text)


def _prices(ctx: SyncContext) -> StepResult:
    res = invest_jobs.refresh_prices(ctx.factory, ctx.today(), ctx.price_http)
    if res.errors:
        return StepResult("prices", "error" if not res.updated else "warn", res.text())
    return StepResult("prices", "ok", res.text())


def _revalue(ctx: SyncContext) -> StepResult:
    with ctx.factory() as s:
        n = revalue(s, ctx.today())
    return StepResult("revalue", "ok", f"{n} account values updated")


# --- the run ----------------------------------------------------------------------------------


def _overall(steps: list[StepResult]) -> str:
    ran = [r for r in steps if r.status != "skipped"]
    errors = [r for r in ran if r.status == "error"]
    if ran and len(errors) == len(ran):
        return "failed"
    if errors:
        return "partial"
    return "ok"


def _summary(steps: list[StepResult]) -> str:
    bad = [r.step for r in steps if r.status == "error"]
    needs = [r.step for r in steps if r.status == "needs_you"]
    if not bad and not needs:
        return "Everything synced."
    parts = []
    if bad:
        parts.append("Failed: " + ", ".join(bad))
    if needs:
        parts.append("Needs you: " + ", ".join(needs))
    return ". ".join(parts) + "."


def run(
    ctx: SyncContext,
    *,
    trigger: str,
    steps: Iterable[str] = STEPS,
    connector_ids: list[int] | None = None,
    broker_ids: list[int] | None = None,
    progress: Callable[[str], None] | None = None,
    owner: str | None = None,
    heartbeat_every: float | None = None,
) -> RunResult:
    """Run the sync. Returns at once with status "skipped" if another sync holds the lease."""
    wanted = [s for s in STEPS if s in set(steps)]
    owner = owner or owner_id("cli" if trigger == "cli" else "server")
    full = set(wanted) == set(STEPS) and connector_ids is None and broker_ids is None
    now = datetime.now(UTC)
    if not lease.acquire(ctx.factory, lease.SYNC, owner):
        with ctx.factory() as s:
            row = SyncRun(
                trigger=trigger,
                status="skipped",
                started_at=now,
                finished_at=now,
                owner=owner,
                full=full,
                steps="[]",
                summary="Another sync was already running.",
            )
            s.add(row)
            s.commit()
            return RunResult(row.id, "skipped", [], row.summary or "")
    beat = Heartbeat(ctx.factory, owner, heartbeat_every)
    try:
        with ctx.factory() as s:
            row = SyncRun(trigger=trigger, status="running", started_at=now, owner=owner, full=full)
            row.steps = "[]"
            s.add(row)
            s.commit()
            run_id = row.id
        beat.start()
        results: list[StepResult] = []
        for step in wanted:
            # Between steps, make sure the lease is still ours: if a step outlived it and someone
            # else took over, carrying on would mean two syncs writing at once.
            if beat.lost or not lease.renew(ctx.factory, lease.SYNC, owner):
                beat.lost = True
                break
            if progress:
                progress(STEP_LABELS[step])
            t0 = time.monotonic()
            try:
                if step == "postbox":
                    r = _postbox(ctx, connector_ids)
                elif step == "cas":
                    r = _cas(ctx)
                elif step == "statements":
                    r = _statements(ctx)
                elif step == "categories":
                    r = _categories(ctx)
                elif step == "recurring":
                    r = _recurring(ctx)
                elif step == "tax":
                    r = _tax(ctx)
                elif step == "brokers":
                    r = _brokers(ctx, broker_ids)
                elif step == "prices":
                    r = _prices(ctx)
                else:
                    r = _revalue(ctx)
            except Exception as exc:  # noqa: BLE001 - one step failing mustn't stop the rest
                log.error("Sync step %s failed", step, exc_info=True)
                r = StepResult(
                    step, "error", f"Something went wrong ({type(exc).__name__}). See the log."
                )
            r.secs = time.monotonic() - t0
            results.append(r)
            with ctx.factory() as s:
                s.execute(
                    update(SyncRun)
                    .where(SyncRun.id == run_id)
                    .values(steps=json.dumps([x.as_dict() for x in results]))
                )
                s.commit()
        if beat.lost:
            status = "failed"
            summary = "Stopped early: another sync took over after this one ran too long."
            log.warning("Sync %s lost its lease and stopped", run_id)
        else:
            status, summary = _overall(results), _summary(results)
        with ctx.factory() as s:
            s.execute(
                update(SyncRun)
                .where(SyncRun.id == run_id)
                .values(status=status, finished_at=datetime.now(UTC), summary=summary[:300])
            )
            s.commit()
            prune(s)
        log.info("Sync %s (%s): %s", run_id, trigger, summary)
        return RunResult(run_id, status, results, summary)
    finally:
        beat.stop()
        lease.release(ctx.factory, lease.SYNC, owner)


class Heartbeat:
    """Renews the lease while a run is busy, so a long step (many mailboxes, a slow download)
    doesn't outlive it. If a renewal fails, the run stops at the next step boundary."""

    def __init__(
        self, factory: sessionmaker[Session], owner: str, every: float | None = None
    ) -> None:
        self.factory, self.owner = factory, owner
        self.every = every if every is not None else lease.TTL.total_seconds() / 3
        self.lost = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _loop(self) -> None:
        while not self._stop.wait(self.every):
            try:
                ok = lease.renew(self.factory, lease.SYNC, self.owner)
            except Exception:  # noqa: BLE001 - a database blip; the next beat tries again
                log.warning("Couldn't renew the sync lease", exc_info=True)
                continue
            if not ok:
                self.lost = True
                return

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="hisaab-lease", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)


KEEP_SKIPPED = 20


def prune(s: Session, keep: int = KEEP_RUNS) -> None:
    """Keep the newest `keep` real runs. "Skipped" rows (another sync was busy) are noise:
    only the newest few are kept, and they never push real history out."""
    for skipped, n in ((False, keep), (True, KEEP_SKIPPED)):
        kind = SyncRun.status == "skipped" if skipped else SyncRun.status != "skipped"
        cutoff = s.scalar(
            select(SyncRun.id).where(kind).order_by(SyncRun.id.desc()).offset(n).limit(1)
        )
        if cutoff is not None:
            s.execute(delete(SyncRun).where(kind, SyncRun.id <= cutoff))
    s.commit()


def close_interrupted(factory: sessionmaker[Session]) -> int:
    """Runs still marked "running" whose holder is gone (the server stopped mid-run)."""
    with factory() as s:
        live = lease.holder(factory, lease.SYNC)
        rows = list(s.scalars(select(SyncRun).where(SyncRun.status == "running")))
        n = 0
        for r in rows:
            if r.owner != live:
                r.status, r.finished_at = "failed", datetime.now(UTC)
                r.summary = "Interrupted: hisaab stopped during this run."
                n += 1
        s.commit()
        return n


def last_run(s: Session, *, full_only: bool = False) -> SyncRun | None:
    """The latest run that did something. `full_only`: only whole-sync runs (every step, every
    connection), the ones that count as "tonight's sync", whoever started them."""
    q = select(SyncRun).where(SyncRun.status != "skipped")
    if full_only:
        q = q.where(SyncRun.full.is_(True))
    return s.scalar(q.order_by(SyncRun.id.desc()).limit(1))


def started_at(r: SyncRun | None) -> datetime | None:
    return as_utc(r.started_at) if r is not None else None


def broker_kinds() -> list[str]:
    return list(KINDS)
