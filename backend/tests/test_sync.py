from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from hisaab import cli
from hisaab.config import Settings
from hisaab.models import SyncRun
from hisaab.sync import lease, orchestrator
from hisaab.sync.scheduler import Scheduler, parse_hhmm

from .conftest import CSRF


def ctx_of(c: TestClient) -> orchestrator.SyncContext:
    ctx: orchestrator.SyncContext = c.app.state.make_sync_ctx()  # type: ignore[attr-defined]
    return ctx


def test_a_run_does_every_step_in_order_and_one_failure_stops_nothing(
    logged_in: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = logged_in
    # A folder connection that's missing on disk: the postbox step fails, the rest go on.
    r = c.post(
        "/api/connectors",
        json={"kind": "folder", "name": "Scans", "config": {"path": str(tmp_path / "gone")}},
        headers=CSRF,
    )
    assert r.status_code == 201

    calls: list[str] = []
    real_prices = orchestrator._prices

    def prices(ctx: orchestrator.SyncContext) -> orchestrator.StepResult:
        calls.append("prices")
        raise RuntimeError("boom")

    monkeypatch.setattr(orchestrator, "_prices", prices)
    seen: list[str] = []
    res = orchestrator.run(ctx_of(c), trigger="manual", progress=seen.append)
    assert [s.step for s in res.steps] == list(orchestrator.STEPS)
    by = {s.step: s for s in res.steps}
    assert by["postbox"].status == "error" and "Scans" in by["postbox"].text
    assert by["brokers"].status == "skipped"
    assert by["prices"].status == "error" and "RuntimeError" in by["prices"].text
    assert by["revalue"].status == "ok"
    assert calls == ["prices"]
    assert seen == [orchestrator.STEP_LABELS[s] for s in orchestrator.STEPS]
    assert res.status == "partial"
    assert "Failed: postbox, prices" in res.summary
    monkeypatch.setattr(orchestrator, "_prices", real_prices)

    with c.app.state.sessionmaker() as s:  # type: ignore[attr-defined]
        row = s.get(SyncRun, res.id)
        assert row.status == "partial" and row.finished_at is not None
        assert [x["step"] for x in json.loads(row.steps)] == list(orchestrator.STEPS)
        assert lease.holder(c.app.state.sessionmaker, lease.SYNC) is None  # type: ignore[attr-defined]

    status = c.get("/api/sync").json()
    assert status["last_run"]["id"] == res.id
    assert status["needs_you"][-1]["kind"] == "failed_run"
    assert c.get("/api/sync/runs?limit=5").json()[0]["status"] == "partial"


def test_a_second_sync_is_turned_away_while_one_runs(logged_in: TestClient) -> None:
    c = logged_in
    factory = c.app.state.sessionmaker  # type: ignore[attr-defined]
    assert lease.acquire(factory, lease.SYNC, "cli:other")
    res = orchestrator.run(ctx_of(c), trigger="schedule")
    assert res.status == "skipped" and res.steps == []
    lease.release(factory, lease.SYNC, "cli:other")
    res = orchestrator.run(ctx_of(c), trigger="schedule", steps=("revalue",))
    assert res.status == "ok"


def test_postbox_sync_now_is_recorded_as_a_run(logged_in: TestClient, tmp_path: Path) -> None:
    c = logged_in
    folder = tmp_path / "in"
    folder.mkdir()
    r = c.post(
        "/api/connectors",
        json={"kind": "folder", "name": "In", "config": {"path": str(folder)}},
        headers=CSRF,
    )
    assert c.post("/api/connectors/run?wait=true", headers=CSRF).status_code == 202
    run = c.get("/api/sync").json()["last_run"]
    assert run["trigger"] == "postbox"
    assert [s["step"] for s in run["steps"]] == ["postbox", "cas"]
    assert c.get("/api/connectors").json()[0]["last_ok_at"] is not None
    assert r.status_code == 201


def test_interrupted_runs_are_closed_on_start(logged_in: TestClient) -> None:
    c = logged_in
    factory = c.app.state.sessionmaker  # type: ignore[attr-defined]
    with factory() as s:
        s.add(SyncRun(trigger="schedule", status="running", owner="server:gone", steps="[]"))
        s.commit()
    assert orchestrator.close_interrupted(factory) == 1
    with factory() as s:
        row = s.scalar(select(SyncRun))
        assert row.status == "failed" and "Interrupted" in (row.summary or "")


def test_old_runs_are_pruned(logged_in: TestClient) -> None:
    factory = logged_in.app.state.sessionmaker  # type: ignore[attr-defined]
    with factory() as s:
        s.add_all(SyncRun(trigger="manual", status="ok", owner="t", steps="[]") for _ in range(12))
        s.commit()
        orchestrator.prune(s, keep=5)
        assert len(s.scalars(select(SyncRun)).all()) == 5


# --- the schedule -----------------------------------------------------------------------------


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.runs: list[tuple[str, datetime]] = []
        self.busy = False

    def trigger(self, kind: str) -> bool:
        if self.busy:
            return False
        self.runs.append((kind, self.now))
        return True

    def last(self) -> datetime | None:
        return self.runs[-1][1] if self.runs else None


def test_scheduler_runs_once_a_night_at_the_set_time() -> None:
    # 02:30 IST is 21:00 UTC the day before.
    clock = Clock(datetime(2026, 12, 5, 20, 0, tzinfo=UTC))
    s = Scheduler("02:30", "Asia/Kolkata", clock.trigger, clock.last, clock=lambda: clock.now)
    clock.runs.append(("schedule", datetime(2026, 12, 4, 21, 0, tzinfo=UTC)))  # last night
    s._first = False
    assert not s.tick(clock.now)
    assert s.next_run(clock.now) == datetime(2026, 12, 5, 21, 0, tzinfo=UTC)
    clock.now = datetime(2026, 12, 5, 21, 0, 30, tzinfo=UTC)
    assert s.tick(clock.now)
    assert clock.runs[-1][0] == "schedule"
    clock.now += timedelta(minutes=1)
    assert not s.tick(clock.now)  # once
    assert s.next_run(clock.now) == datetime(2026, 12, 6, 21, 0, tzinfo=UTC)


def test_scheduler_catches_up_after_sleeping_through_it_and_retries_when_busy() -> None:
    clock = Clock(datetime(2026, 12, 6, 3, 15, tzinfo=UTC))  # 08:45 IST, laptop just woke
    clock.runs.append(("schedule", datetime(2026, 12, 4, 21, 0, tzinfo=UTC)))  # two nights ago
    s = Scheduler("02:30", "Asia/Kolkata", clock.trigger, clock.last, clock=lambda: clock.now)
    clock.busy = True
    assert not s.tick(clock.now)  # something else is running: try again next tick
    clock.busy = False
    assert s.tick(clock.now)
    assert clock.runs[-1][0] == "catchup"
    assert not s.tick(clock.now + timedelta(minutes=1))


def test_scheduler_never_run_before_catches_up_once() -> None:
    clock = Clock(datetime(2026, 12, 6, 3, 15, tzinfo=UTC))
    s = Scheduler("02:30", "Asia/Kolkata", clock.trigger, lambda: None, clock=lambda: clock.now)
    assert s.tick(clock.now)
    # The run was turned away by the lease (so no row counts); don't hammer it every minute.
    assert not s.tick(clock.now + timedelta(minutes=1))
    assert len(clock.runs) == 1


def test_scheduler_thread_starts_and_stops() -> None:
    clock = Clock(datetime(2026, 12, 6, 3, 15, tzinfo=UTC))
    s = Scheduler(
        "02:30", "Asia/Kolkata", clock.trigger, clock.last, startup_delay=0, clock=lambda: clock.now
    )
    s.start()
    for _ in range(100):
        if clock.runs:
            break
        import time

        time.sleep(0.02)
    s.stop()
    assert not s.alive
    assert clock.runs and clock.runs[0][0] == "catchup"


def test_sync_time_is_checked(tmp_path: Path) -> None:
    assert parse_hhmm("2:05").hour == 2
    with pytest.raises(ValueError):
        Settings(_env_file=None, sync_time="25:99")  # type: ignore[call-arg]
    assert Settings(_env_file=None, sync_time="1:5").sync_time == "01:05"  # type: ignore[call-arg]


def test_app_starts_the_scheduler_only_when_enabled(settings: Settings) -> None:
    from hisaab.main import create_app

    on = settings.model_copy(update={"sync_enabled": True, "sync_startup_delay": 3600})
    app = create_app(on)
    with TestClient(app):
        assert app.state.scheduler is not None and app.state.scheduler.alive
    assert not app.state.scheduler.alive
    app.state.engine.dispose()
    app = create_app(settings)
    with TestClient(app):
        assert app.state.scheduler is None
    app.state.engine.dispose()


def test_status_shows_the_next_run(logged_in: TestClient) -> None:
    c = logged_in
    c.app.state.settings = c.app.state.settings.model_copy(update={"sync_enabled": True})  # type: ignore[attr-defined]
    st = c.get("/api/sync").json()
    assert st["enabled"] and st["time"] == "02:30" and st["next_run_at"]
    assert c.post("/api/sync/run?wait=true", headers=CSRF).status_code == 202
    assert c.get("/api/sync").json()["last_full_run_at"] is not None


# --- command line -----------------------------------------------------------------------------


def test_cli_sync_runs_and_reports_and_waits_its_turn(
    settings: Settings,
    logged_in: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    assert cli.main(["sync", "--only", "revalue"]) == 0
    out = capsys.readouterr().out
    assert "revalue" in out and "Everything synced." in out
    assert cli.main(["sync", "--only", "nonsense"]) == 2

    factory = logged_in.app.state.sessionmaker  # type: ignore[attr-defined]
    assert lease.acquire(factory, lease.SYNC, "server:busy")
    assert cli.main(["sync"]) == cli.EXIT_BUSY
    assert "already running" in capsys.readouterr().err
    lease.release(factory, lease.SYNC, "server:busy")

    assert cli.main(["sync", "--status"]) == 0
    out = capsys.readouterr().out
    assert "Last run" in out and "nightly sync is off" in out


def test_cli_sync_exit_code_when_a_step_fails(
    settings: Settings, logged_in: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    def boom(ctx: Any) -> Any:
        raise RuntimeError("x")

    monkeypatch.setattr(orchestrator, "_revalue", boom)
    assert cli.main(["sync", "--only", "revalue"]) == 1
