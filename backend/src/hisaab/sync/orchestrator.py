"""One sync run: postbox → CAS → brokers → prices → revalue.

Every step is recorded. A step that fails doesn't stop the others: a mailbox being down is no
reason not to refresh prices. Only one run happens at a time, anywhere (see `lease`).
"""

from __future__ import annotations

import json
import logging
import os
import socket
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
from hisaab.models import BrokerConnection, Connector, SyncRun, as_utc
from hisaab.secretstore import SecretBox
from hisaab.sync import lease

log = logging.getLogger("hisaab.sync")

STEPS = ("postbox", "cas", "brokers", "prices", "revalue")
STEP_LABELS = {
    "postbox": "Fetching statements",
    "cas": "Reading new CAS",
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
) -> RunResult:
    """Run the sync. Returns at once with status "skipped" if another sync holds the lease."""
    wanted = [s for s in STEPS if s in set(steps)]
    owner = owner or owner_id("cli" if trigger == "cli" else "server")
    now = datetime.now(UTC)
    if not lease.acquire(ctx.factory, lease.SYNC, owner):
        with ctx.factory() as s:
            row = SyncRun(
                trigger=trigger,
                status="skipped",
                started_at=now,
                finished_at=now,
                owner=owner,
                steps="[]",
                summary="Another sync was already running.",
            )
            s.add(row)
            s.commit()
            return RunResult(row.id, "skipped", [], row.summary or "")
    try:
        with ctx.factory() as s:
            row = SyncRun(trigger=trigger, status="running", started_at=now, owner=owner)
            row.steps = "[]"
            s.add(row)
            s.commit()
            run_id = row.id
        results: list[StepResult] = []
        for step in wanted:
            if progress:
                progress(STEP_LABELS[step])
            lease.renew(ctx.factory, lease.SYNC, owner)
            t0 = time.monotonic()
            try:
                if step == "postbox":
                    r = _postbox(ctx, connector_ids)
                elif step == "cas":
                    r = _cas(ctx)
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
        lease.release(ctx.factory, lease.SYNC, owner)


def prune(s: Session, keep: int = KEEP_RUNS) -> None:
    cutoff = s.scalar(select(SyncRun.id).order_by(SyncRun.id.desc()).offset(keep).limit(1))
    if cutoff is not None:
        s.execute(delete(SyncRun).where(SyncRun.id <= cutoff))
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


FULL_RUNS = ("schedule", "catchup", "cli", "manual")


def last_run(s: Session, *, full_only: bool = False) -> SyncRun | None:
    """The latest run that did something. `full_only`: only whole-sync runs, the ones that
    count as "tonight's sync" (not a Postbox fetch or a broker login)."""
    q = select(SyncRun).where(SyncRun.status != "skipped")
    if full_only:
        q = q.where(SyncRun.trigger.in_(FULL_RUNS))
    return s.scalar(q.order_by(SyncRun.id.desc()).limit(1))


def started_at(r: SyncRun | None) -> datetime | None:
    return as_utc(r.started_at) if r is not None else None


def broker_kinds() -> list[str]:
    return list(KINDS)
