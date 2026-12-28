"""Stdlib-only UTC backup scheduler thread (zero external dependencies)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import logging
import threading
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from hub.config.settings import Settings
from hub.db.models.backup import BackupSchedule, BackupScheduleKind
from hub.db.session import OrmSession

if TYPE_CHECKING:
    from hub.backups.service import BackupCoordinator

logger = logging.getLogger(__name__)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_next_run_at(
    schedule_kind: str,
    *,
    interval_hours: int | None = None,
    time_utc: str | None = None,
    day_of_week: int | None = None,
    after_utc: datetime | None = None,
) -> datetime:
    """Compute the next strictly-future UTC fire time.

    ``day_of_week`` follows Python's ``datetime.weekday()`` convention: ``0=Monday..6=Sunday``.
    """
    base = _ensure_utc(datetime.now(timezone.utc) if after_utc is None else after_utc)

    if schedule_kind == BackupScheduleKind.INTERVAL_HOURS.value:
        if interval_hours is None or interval_hours < 1:
            raise ValueError("interval_hours must be >= 1.")
        return base + timedelta(hours=interval_hours)

    if not time_utc or len(time_utc) != 5 or time_utc[2] != ":":
        raise ValueError("time_utc must match HH:MM.")
    hour = int(time_utc[:2])
    minute = int(time_utc[3:])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("time_utc hours/minutes out of range.")

    candidate = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if schedule_kind == BackupScheduleKind.DAILY_UTC.value:
        if candidate <= base:
            candidate += timedelta(days=1)
        return candidate

    if schedule_kind == BackupScheduleKind.WEEKLY_UTC.value:
        if day_of_week is None or not (0 <= day_of_week <= 6):
            raise ValueError("day_of_week must be 0..6 (0=Monday..6=Sunday).")
        days_ahead = (day_of_week - candidate.weekday()) % 7
        candidate += timedelta(days=days_ahead)
        if candidate <= base:
            candidate += timedelta(days=7)
        return candidate

    raise ValueError(f"Unsupported schedule_kind: {schedule_kind!r}.")


class BackupScheduler:
    """In-process polling thread dispatching due UTC backup schedules."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[OrmSession],
        coordinator: BackupCoordinator,
        settings: Settings,
        poll_s: float | None = None,
        stop_event: threading.Event | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._coordinator = coordinator
        self._settings = settings
        self._poll_s = float(settings.backup_scheduler_poll_s if poll_s is None else poll_s)
        self._stop_event = threading.Event() if stop_event is None else stop_event
        self._clock = (lambda: datetime.now(timezone.utc)) if clock is None else clock
        self._thread: threading.Thread | None = None

    def _advance_overdue_schedules(self) -> None:
        """Advance overdue schedules forward on startup to prevent missed-run bursts."""
        now = _ensure_utc(self._clock())
        with self._session_factory() as db:
            rows = list(
                db.scalars(
                    select(BackupSchedule).where(BackupSchedule.enabled.is_(True))
                ).all()
            )
            changed = False
            for row in rows:
                if row.next_run_at is None or _ensure_utc(row.next_run_at) <= now:
                    row.next_run_at = compute_next_run_at(
                        row.schedule_kind,
                        interval_hours=row.interval_hours,
                        time_utc=row.time_utc,
                        day_of_week=row.day_of_week,
                        after_utc=now,
                    )
                    changed = True
            if changed:
                db.commit()

    def run_due_once(self) -> int:
        """Find enabled due schedules, advance ``next_run_at`` BEFORE dispatch, and run them."""
        now = _ensure_utc(self._clock())
        due_ids: list[str] = []
        with self._session_factory() as db:
            rows = list(
                db.scalars(
                    select(BackupSchedule).where(
                        BackupSchedule.enabled.is_(True),
                        BackupSchedule.next_run_at.is_not(None),
                        BackupSchedule.next_run_at <= now,
                    )
                ).all()
            )
            for row in rows:
                # Advance next_run_at BEFORE dispatching so failures never spin in a tight loop.
                row.next_run_at = compute_next_run_at(
                    row.schedule_kind,
                    interval_hours=row.interval_hours,
                    time_utc=row.time_utc,
                    day_of_week=row.day_of_week,
                    after_utc=now,
                )
                due_ids.append(row.id)
            if due_ids:
                db.commit()

        dispatched = 0
        for sched_id in due_ids:
            try:
                self._coordinator.dispatch_scheduled_backup(sched_id)
                dispatched += 1
            except Exception:
                logger.exception("Scheduled backup dispatch failed (schedule_id=%s).", sched_id)
        return dispatched

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_due_once()
            except Exception:
                logger.exception("Backup scheduler poll iteration failed.")
            self._stop_event.wait(self._poll_s)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._advance_overdue_schedules()
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="hub-backup-scheduler",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None
