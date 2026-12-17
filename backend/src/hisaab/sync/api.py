"""HTTP API for the nightly sync and broker connections."""

from __future__ import annotations

import contextlib
import hmac
import json
import re
import secrets
import time
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from hisaab.api import require_user, secret_box
from hisaab.db import get_session
from hisaab.docs.api import RunnerState, optional_box, runner_of
from hisaab.invest.brokers import kite as kite_mod
from hisaab.invest.brokers import service as brokers
from hisaab.invest.brokers.base import KINDS, BrokerError, identity_of
from hisaab.invest.brokers.http import read_only
from hisaab.invest.brokers.totp import TotpError, normalise_seed
from hisaab.ledger.api import _Patch
from hisaab.models import BROKER_KINDS, Account, BrokerConnection, SyncRun, as_utc
from hisaab.secretstore import SecretBox, put_secret
from hisaab.sync import orchestrator
from hisaab.sync.scheduler import Scheduler

sync_router = APIRouter(prefix="/api/sync", dependencies=[Depends(require_user)])
brokers_router = APIRouter(prefix="/api/brokers", dependencies=[Depends(require_user)])
# The Kite login comes back here from Zerodha's page; it checks the session cookie itself.
brokers_public = APIRouter(prefix="/api/brokers")

Db = Annotated[Session, Depends(get_session)]
Box = Annotated[SecretBox, Depends(secret_box)]
BrokerKind = Literal["kite", "groww"]
assert set(BrokerKind.__args__) == set(BROKER_KINDS)  # type: ignore[attr-defined]
Needs = Literal["login", "secret", "link", "subscription"]

CALLBACK_PATH = "/api/brokers/kite/callback"
LOGIN_WINDOW = 600  # seconds a "Log in to Kite" stays valid
_KITE_KEY = re.compile(r"^[A-Za-z0-9]{6,64}$")


# --- sync status ------------------------------------------------------------------------------


class StepOut(BaseModel):
    step: str
    status: Literal["ok", "warn", "error", "skipped", "needs_you"]
    text: str
    secs: float


class SyncRunOut(BaseModel):
    id: int
    trigger: str
    full: bool  # every step for every connection: counts as tonight's sync
    status: Literal["running", "ok", "partial", "failed", "skipped"]
    started_at: datetime
    finished_at: datetime | None
    summary: str | None
    steps: list[StepOut]


class NeedItem(BaseModel):
    kind: Literal[
        "login",
        "secret",
        "link",
        "subscription",
        "failed_run",
        "statement_mismatch",
        "statement_needs_account",
        "statement_ambiguous",
        "statement_scan",
        "statement_differs",
        "tax_units",
        "tax_sip",
    ]
    title: str
    href: str
    broker_id: int | None = None


class SyncStatus(BaseModel):
    enabled: bool
    time: str
    timezone: str
    next_run_at: datetime | None
    running: bool
    current: str | None
    last_run: SyncRunOut | None
    last_full_run_at: datetime | None
    needs_you: list[NeedItem]


def _run_out(r: SyncRun) -> SyncRunOut:
    try:
        steps = json.loads(r.steps or "[]")
    except ValueError:
        steps = []
    return SyncRunOut(
        id=r.id,
        trigger=r.trigger,
        full=bool(r.full),
        status=r.status,  # type: ignore[arg-type]
        started_at=as_utc(r.started_at),  # type: ignore[arg-type]
        finished_at=as_utc(r.finished_at),
        summary=r.summary,
        steps=[StepOut(**s) for s in steps if isinstance(s, dict)],
    )


NEED_TEXT = {
    "login": "{name}: log in to refresh your holdings",
    "secret": "{name}: the saved keys stopped working",
    "link": "{name}: choose which demat account it is",
    "subscription": "{name}: the broker's API subscription isn't active",
}


def needs_you(db: Session) -> list[NeedItem]:
    out = [
        NeedItem(
            kind=c.needs,  # type: ignore[arg-type]
            title=NEED_TEXT[c.needs].format(name=c.name),
            href="/settings#brokers",
            broker_id=c.id,
        )
        for c in db.scalars(
            select(BrokerConnection)
            .where(BrokerConnection.enabled.is_(True), BrokerConnection.needs.is_not(None))
            .order_by(BrokerConnection.id)
        )
        if c.needs in NEED_TEXT
    ]
    from hisaab.statements.api import needs_you as statement_needs

    out.extend(
        NeedItem(kind=kind, title=title, href=href)  # type: ignore[arg-type]
        for kind, title, href in statement_needs(db)
    )
    from hisaab.tax.checks import needs_you as tax_needs

    out.extend(
        NeedItem(kind=kind, title=title, href=href)  # type: ignore[arg-type]
        for kind, title, href in tax_needs(db)
    )
    last = orchestrator.last_run(db, full_only=True)
    if last is not None and last.status in ("failed", "partial"):
        out.append(
            NeedItem(
                kind="failed_run",
                title=f"Last sync: {last.summary or 'something failed'}",
                href="/settings#sync",
            )
        )
    return out


@sync_router.get("")
def sync_status(request: Request, db: Db) -> SyncStatus:
    settings = request.app.state.settings
    runner = runner_of(request)
    last = db.scalar(select(SyncRun).order_by(SyncRun.id.desc()).limit(1))
    next_run = None
    if settings.sync_enabled:
        sched = Scheduler(settings.sync_time, settings.timezone, lambda _k: False, lambda: None)
        next_run = sched.next_run(datetime.now(UTC))
    return SyncStatus(
        enabled=settings.sync_enabled,
        time=settings.sync_time,
        timezone=settings.timezone,
        next_run_at=next_run,
        running=runner.running,
        current=runner.current,
        last_run=_run_out(last) if last else None,
        last_full_run_at=orchestrator.started_at(orchestrator.last_run(db, full_only=True)),
        needs_you=needs_you(db),
    )


@sync_router.get("/runs")
def sync_runs(db: Db, limit: int = Query(default=20, ge=1, le=200)) -> list[SyncRunOut]:
    rows = db.scalars(select(SyncRun).order_by(SyncRun.id.desc()).limit(limit))
    return [_run_out(r) for r in rows]


def _state(request: Request) -> RunnerState:
    r = runner_of(request)
    return RunnerState(running=r.running, current=r.current, started_at=r.started_at)


def _start_sync(request: Request, label: str, wait: bool, **kwargs: Any) -> RunnerState:
    runner = runner_of(request)
    make_ctx = request.app.state.make_sync_ctx
    started = runner.start_job(
        label,
        lambda: orchestrator.run(make_ctx(), progress=runner.set_current, **kwargs),
        wait=wait,
    )
    if not started:
        raise HTTPException(status.HTTP_409_CONFLICT, "A sync is already running.")
    return _state(request)


@sync_router.post("/run", status_code=status.HTTP_202_ACCEPTED)
def sync_run(request: Request, wait: bool = False) -> RunnerState:
    """Run the whole sync now, the same as tonight's."""
    return _start_sync(request, "Syncing", wait, trigger="manual")


# --- broker connections -----------------------------------------------------------------------


class BrokerKindOut(BaseModel):
    kind: BrokerKind
    label: str
    unattended: bool
    cost_note: str
    secrets: list[str]
    config_fields: list[str]


class BrokerOut(BaseModel):
    id: int
    kind: BrokerKind
    name: str
    enabled: bool
    account_id: int | None
    account_name: str | None
    config: dict[str, Any]
    has: dict[str, bool]
    session_valid_until: datetime | None
    needs: Needs | None
    redirect_url: str | None
    last_run_at: datetime | None
    last_ok_at: datetime | None
    last_error: str | None
    last_summary: str | None


class BrokerIn(BaseModel):
    kind: BrokerKind
    name: str = Field(min_length=1, max_length=100)
    config: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, str] = Field(
        default_factory=dict, description="api_secret (Kite); api_key and totp_seed (Groww)"
    )
    enabled: bool = True


class BrokerPatch(_Patch):
    not_null = ("name", "config", "enabled", "account_id")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    config: dict[str, Any] | None = None
    secrets: dict[str, str] | None = None
    enabled: bool | None = None
    account_id: int | None = None


class KiteLogin(BaseModel):
    login_url: str
    redirect_url: str


def redirect_url(request: Request) -> str:
    base = request.app.state.settings.public_url or str(request.base_url)
    return base.rstrip("/") + CALLBACK_PATH


def clean_config(kind: str, raw: dict[str, Any]) -> dict[str, Any]:
    if kind == "kite":
        key = str(raw.get("api_key") or "").strip()
        if not _KITE_KEY.match(key):
            raise ValueError("Paste the API key from your Kite Connect app (letters and digits).")
        return {"api_key": key, "include_mf": bool(raw.get("include_mf", True))}
    return {}


def clean_secrets(kind: str, raw: dict[str, str]) -> dict[str, str]:
    allowed = KINDS[kind].secrets
    out: dict[str, str] = {}
    for name, value in raw.items():
        if name not in allowed:
            raise ValueError(f"{KINDS[kind].label} doesn't use a “{name[:30]}”.")
        value = value.strip()
        if not value:
            continue
        if len(value) > 8000:
            raise ValueError("That value is too long.")
        if name == "totp_seed":
            try:
                value = normalise_seed(value)
            except TotpError as exc:
                raise ValueError(str(exc)) from None
        elif re.search(r"\s", value):
            raise ValueError("Keys don't contain spaces. Copy it again.")
        out[name] = value
    return out


def _out(request: Request, db: Session, c: BrokerConnection) -> BrokerOut:
    acc = db.get(Account, c.account_id) if c.account_id else None
    return BrokerOut(
        id=c.id,
        kind=c.kind,  # type: ignore[arg-type]
        name=c.name,
        enabled=c.enabled,
        account_id=acc.id if acc else None,
        account_name=acc.name if acc else None,
        config=brokers.config_of(c),
        has=brokers.has_secrets(db, c),
        session_valid_until=as_utc(c.session_expires_at) if brokers.session_valid(c) else None,
        needs=c.needs,  # type: ignore[arg-type]
        redirect_url=redirect_url(request) if c.kind == "kite" else None,
        last_run_at=as_utc(c.last_run_at),
        last_ok_at=as_utc(c.last_ok_at),
        last_error=c.last_error,
        last_summary=c.last_summary,
    )


def _conn(db: Session, broker_id: int) -> BrokerConnection:
    c = db.get(BrokerConnection, broker_id)
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No broker connection with id {broker_id}.")
    return c


def _save_secrets(db: Session, box: SecretBox, c: BrokerConnection, values: dict[str, str]) -> None:
    for name, value in values.items():
        put_secret(db, box, brokers.secret_name(c.id, name), value)
    if values:
        # New keys: whatever went wrong with the old ones may be fixed now.
        if c.needs in ("secret", "subscription"):
            c.needs = None
        if c.kind == "groww":  # a token made with the old key may belong to another account
            from hisaab.secretstore import delete_secret

            delete_secret(db, brokers.secret_name(c.id, "access_token"))
            c.session_expires_at = None
            c.identity = None


@brokers_router.get("/kinds")
def broker_kinds() -> list[BrokerKindOut]:
    return [
        BrokerKindOut(
            kind=k.kind,  # type: ignore[arg-type]
            label=k.label,
            unattended=k.unattended,
            cost_note=k.cost_note,
            secrets=list(k.secrets),
            config_fields=list(k.config_fields),
        )
        for k in KINDS.values()
    ]


@brokers_router.get("")
def list_brokers(request: Request, db: Db) -> list[BrokerOut]:
    rows = db.scalars(select(BrokerConnection).order_by(BrokerConnection.id))
    return [_out(request, db, c) for c in rows]


@brokers_router.post("", status_code=status.HTTP_201_CREATED)
def create_broker(request: Request, db: Db, box: Box, body: BrokerIn) -> BrokerOut:
    try:
        cfg = clean_config(body.kind, body.config)
        values = clean_secrets(body.kind, body.secrets)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None
    c = BrokerConnection(
        kind=body.kind,
        name=body.name.strip(),
        config=json.dumps(cfg),
        enabled=body.enabled,
        needs="login" if body.kind == "kite" else None,
    )
    db.add(c)
    db.flush()
    _save_secrets(db, box, c, values)
    if body.kind == "groww" and any(n not in values for n in KINDS[body.kind].secrets):
        c.needs = "secret"
    db.commit()
    return _out(request, db, c)


@brokers_router.patch("/{broker_id}")
def patch_broker(request: Request, db: Db, broker_id: int, body: BrokerPatch) -> BrokerOut:
    c = _conn(db, broker_id)
    fields = body.model_fields_set
    try:
        if "config" in fields and body.config is not None:
            old = brokers.config_of(c)
            new = clean_config(c.kind, {**old, **body.config})
            if c.kind == "kite" and new.get("api_key") != old.get("api_key"):
                # Another Kite app: the old token was made for the old one.
                from hisaab.secretstore import delete_secret

                delete_secret(db, brokers.secret_name(c.id, "access_token"))
                c.session_expires_at, c.needs = None, "login"
            c.config = json.dumps(new)
        if "secrets" in fields and body.secrets:
            _save_secrets(db, secret_box(request), c, clean_secrets(c.kind, body.secrets))
        if "account_id" in fields and body.account_id is not None:
            brokers.relink(db, c, body.account_id)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None
    if "name" in fields and body.name:
        c.name = body.name.strip()
    if "enabled" in fields and body.enabled is not None:
        c.enabled = body.enabled
    db.commit()
    return _out(request, db, c)


@brokers_router.delete("/{broker_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_broker(db: Db, broker_id: int) -> None:
    """Forget the connection and its keys. The account and its history stay."""
    c = _conn(db, broker_id)
    brokers.delete_secrets(db, c.id)
    db.delete(c)
    db.commit()


@brokers_router.post("/{broker_id}/run", status_code=status.HTTP_202_ACCEPTED)
def run_broker(request: Request, db: Db, broker_id: int, wait: bool = False) -> RunnerState:
    c = _conn(db, broker_id)
    return _start_sync(
        request,
        f"Asking {c.name}",
        wait,
        trigger="manual",
        steps=("brokers", "prices", "revalue"),
        broker_ids=[c.id],
    )


@brokers_router.post("/{broker_id}/kite/login")
def kite_login(request: Request, db: Db, broker_id: int) -> KiteLogin:
    """Start Zerodha's login. Your browser goes to Kite and comes back to the callback."""
    c = _conn(db, broker_id)
    if c.kind != "kite":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "That isn't a Kite connection.")
    api_key = str(brokers.config_of(c).get("api_key") or "")
    if not api_key:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Add the Kite API key first.")
    state = secrets.token_urlsafe(32)
    request.session["kite_login"] = {"s": state, "id": c.id, "exp": int(time.time()) + LOGIN_WINDOW}
    return KiteLogin(
        login_url=kite_mod.login_url(api_key, state), redirect_url=redirect_url(request)
    )


def _back(result: str, reason: str | None = None) -> RedirectResponse:
    q = f"kite={result}" + (f"&reason={reason}" if reason else "")
    return RedirectResponse(f"/settings?{q}#brokers", status_code=status.HTTP_303_SEE_OTHER)


@brokers_public.get("/kite/callback", include_in_schema=False)
def kite_callback(
    request: Request,
    db: Db,
    request_token: str | None = None,
    status_: Annotated[str | None, Query(alias="status")] = None,
    state: str | None = None,
) -> RedirectResponse:
    if not request.session.get("auth"):
        return _back("error", "logged_out")
    pending = request.session.pop("kite_login", None)  # single use, whatever happens next
    if (
        not isinstance(pending, dict)
        or not state
        or not hmac.compare_digest(str(pending.get("s", "")), state)
        or int(pending.get("exp", 0)) < time.time()
    ):
        return _back("error", "state")
    if (
        status_ != "success"
        or not request_token
        or not re.fullmatch(r"[A-Za-z0-9]{8,128}", request_token)
    ):
        return _back("error", "denied")
    c = db.get(BrokerConnection, int(pending.get("id", 0)))
    box = optional_box(request)
    if c is None or c.kind != "kite" or box is None:
        return _back("error", "state")
    api_key = str(brokers.config_of(c).get("api_key") or "")
    from hisaab.secretstore import get_secret

    api_secret = get_secret(db, box, brokers.secret_name(c.id, "api_secret"))
    if not api_key or not api_secret:
        c.needs = "secret"
        db.commit()
        return _back("error", "secret")
    try:
        session, user = kite_mod.exchange(
            read_only(request.app.state.broker_http, "Kite"), api_key, api_secret, request_token
        )
    except BrokerError as exc:
        c.last_error = str(exc)[:500]
        db.commit()
        return _back("error", "exchange")
    ident = identity_of("kite", user)
    if c.identity is not None and c.identity != ident:
        c.last_error = "That was a different Zerodha account from the one this connection reads."
        db.commit()
        return _back("error", "other_account")
    c.identity = ident
    c.needs = None if c.needs in ("login", "secret") else c.needs
    c.last_error = None
    brokers.save_session(db, box, c, session)
    # If a sync is already running, tonight's run will use the new token.
    with contextlib.suppress(HTTPException):
        _start_sync(
            request,
            f"Asking {c.name}",
            False,
            trigger="login",
            steps=("brokers", "prices", "revalue"),
            broker_ids=[c.id],
        )
    return _back("ok")
