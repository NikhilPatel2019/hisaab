"""Runs the sync every night at HISAAB_SYNC_TIME, inside the server. No cron needed.

If the server was off or the laptop asleep when a run was due, it catches up shortly after it
starts. `tick()` holds all the logic, so tests drive it with a fake clock and no thread.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

log = logging.getLogger("hisaab.sync")

# If a started run was turned away (another sync held the lease: cron, another machine), try
# again this often, this many times, until a whole run has happened since the due time.
RETRY_EVERY = timedelta(minutes=15)
MAX_TRIES = 12


def parse_hhmm(value: str) -> time:
    try:
        hh, mm = value.strip().split(":")
        return time(int(hh), int(mm))
    except (ValueError, TypeError) as exc:
        raise ValueError("HISAAB_SYNC_TIME should look like 02:30 (24-hour clock).") from exc


class Scheduler:
    def __init__(
        self,
        at: str,
        timezone: str,
        trigger: Callable[[str], bool],
        last_run: Callable[[], datetime | None],
        *,
        startup_delay: float = 120,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """`trigger(kind)` starts a run ("schedule" or "catchup") and returns False if busy.
        `last_run()` is when the last scheduled run started (UTC), or None."""
        self.at = parse_hhmm(at)
        self.tz = ZoneInfo(timezone)
        self.trigger, self.last_run, self.clock = trigger, last_run, clock
        self.startup_delay = startup_delay
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._first = True
        self._attempted: datetime | None = None  # the due time we last started a run for
        self._tries = 0  # how many times we've started one for it
        self._last_try: datetime | None = None

    def due_before(self, now: datetime) -> datetime:
        """The most recent scheduled time at or before `now`, in UTC."""
        local = now.astimezone(self.tz)
        due = datetime.combine(local.date(), self.at, self.tz)
        if due > local:
            due = datetime.combine(local.date() - timedelta(days=1), self.at, self.tz)
        return due.astimezone(UTC)

    def next_run(self, now: datetime) -> datetime:
        return (self.due_before(now).astimezone(self.tz) + timedelta(days=1)).astimezone(UTC)

    def tick(self, now: datetime) -> bool:
        """Start a run if one is due and none has run since. Returns True if one started."""
        due = self.due_before(now)
        last = self.last_run()
        if last is not None and last >= due:
            self._first = False
            return False
        if self._attempted == due and (
            self._tries >= MAX_TRIES
            or (self._last_try is not None and now - self._last_try < RETRY_EVERY)
        ):
            return False
        # Within a few minutes of the due time it's the regular run; later, a catch-up.
        kind = "schedule" if now - due < timedelta(minutes=10) and not self._first else "catchup"
        started = self.trigger(kind)
        if started:
            self._first = False
            if self._attempted != due:
                self._attempted, self._tries = due, 0
            self._tries += 1
            self._last_try = now
            log.info("Started the %s sync", kind)
        return started

    def _loop(self) -> None:
        if self._stop.wait(self.startup_delay):
            return
        while not self._stop.is_set():
            now = self.clock()
            try:
                self.tick(now)
            except Exception:  # noqa: BLE001 - the scheduler must keep going
                log.error("Scheduler tick failed", exc_info=True)
            wait = (self.next_run(now) - now).total_seconds()
            self._stop.wait(max(5.0, min(60.0, wait)))

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="hisaab-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()
