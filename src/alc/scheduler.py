"""Scheduler: timed background jobs.

- Sweep (every 2 minutes): republishes Unclassified Inbound Mails that nobody is working
  on, so a mail whose queue message was lost (publish failure, max_deliver reached, a
  killed worker) is retried, at most `classify_max_attempts` times in total.
- Retention (on start, then daily; checklist A3): deletes Inbound Mails received more
  than RETENTION_DAYS ago, old audit rows, stale component status rows and old login
  attempts.

Run with `python -m alc.scheduler`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta

from alc.logging import get_logger
from alc.ports import MailStore, Maintenance, Publisher
from alc.queue import dedup_id
from alc.status import components as c
from alc.worker import CLAIM_TTL

log = get_logger(__name__)

SWEEP_EVERY = 120  # seconds
# Younger mails are still on their first trip through the queue.
SWEEP_MIN_AGE = timedelta(minutes=2)
SWEEP_BATCH = 500
PURGE_EVERY = 24 * 3600  # seconds
AUDIT_RETENTION = timedelta(days=400)
STATUS_RETENTION = timedelta(days=1)
LOGIN_ATTEMPT_RETENTION = timedelta(days=1)
TICK_SECONDS = 10


class Scheduler:
    def __init__(
        self,
        *,
        store: MailStore,
        maintenance: Maintenance,
        publisher: Callable[[], Awaitable[Publisher | None]],
        max_attempts: int,
        retention_days: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._maintenance = maintenance
        self._publisher = publisher
        self._max_attempts = max_attempts
        self._retention_days = retention_days
        self._clock = clock
        self._next_sweep = 0.0
        self._next_purge = 0.0

    async def sweep(self) -> int:
        """Republish recoverable Unclassified mails. Returns how many were published."""
        publisher = await self._publisher()
        if publisher is None:
            log.warning("sweep_skipped", reason="queue unreachable")
            return 0
        rows = await self._store.recoverable(
            self._max_attempts, SWEEP_MIN_AGE, CLAIM_TTL, SWEEP_BATCH
        )
        published = 0
        for mail_id, attempts in rows:
            try:
                await publisher.publish_mail(mail_id, dedup_id=dedup_id(mail_id, attempts))
            except Exception as exc:
                log.warning(
                    "sweep_publish_failed", inbound_mail_id=str(mail_id), error=type(exc).__name__
                )
                break  # the rest waits for the next sweep
            published += 1
        if rows:
            log.info("sweep_completed", found=len(rows), republished=published)
        return published

    async def purge(self) -> None:
        m = self._maintenance
        deleted = await m.purge_inbound_mail(self._retention_days)
        audit = await m.prune_audit_log(AUDIT_RETENTION)
        status = await m.prune_component_status(STATUS_RETENTION)
        attempts = await m.prune_login_attempts(LOGIN_ATTEMPT_RETENTION)
        log.info(
            "retention_completed",
            inbound_mail_deleted=deleted,
            audit_rows_deleted=audit,
            status_rows_deleted=status,
            login_attempts_deleted=attempts,
            retention_days=self._retention_days,
        )

    async def run_due(self) -> None:
        """Run every job whose time has come. A failing job is logged and retried later."""
        now = self._clock()
        if now >= self._next_purge:
            self._next_purge = now + PURGE_EVERY
            try:
                await self.purge()
            except Exception as exc:
                self._next_purge = now + SWEEP_EVERY  # try again soon
                log.error("retention_failed", error=type(exc).__name__)
        if now >= self._next_sweep:
            self._next_sweep = now + SWEEP_EVERY
            try:
                await self.sweep()
            except Exception as exc:
                log.error("sweep_failed", error=type(exc).__name__)


async def _run() -> None:
    from alc import liveness
    from alc.config import get_settings
    from alc.db.repositories import SqlMailStore, SqlMaintenance, SqlStatusStore
    from alc.db.session import make_engine, make_sessionmaker
    from alc.runtime import instance_name, run_heartbeat, stop_event
    from alc.status.collect import LazyQueue

    settings = get_settings()
    stop = stop_event()
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    status = SqlStatusStore(sessions)
    queue = LazyQueue(settings.nats_url)
    alive = settings.liveness_file
    liveness.touch(alive)
    heartbeat = asyncio.create_task(run_heartbeat(status, c.SCHEDULER, instance_name(), stop))
    scheduler = Scheduler(
        store=SqlMailStore(sessions),
        maintenance=SqlMaintenance(sessions),
        publisher=queue.get,
        max_attempts=settings.classify_max_attempts,
        retention_days=settings.retention_days,
    )
    try:
        while not stop.is_set():
            liveness.touch(alive)
            await scheduler.run_due()
            try:
                await asyncio.wait_for(stop.wait(), timeout=TICK_SECONDS)
            except TimeoutError:
                pass
    finally:
        stop.set()
        await heartbeat
        await queue.close()
        await engine.dispose()
        log.info("scheduler_stopped")


def main() -> None:
    from alc.logging import configure_logging

    configure_logging("scheduler")
    asyncio.run(_run())


if __name__ == "__main__":
    main()
