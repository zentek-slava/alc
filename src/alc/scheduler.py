"""Scheduler: timed background jobs.

- Sweep (every 2 minutes): republishes Unclassified Inbound Mails that nobody is working
  on, so a mail whose queue message was lost (publish failure, max_deliver reached, a
  killed worker) is retried, at most `classify_max_attempts` times in total. The same
  pass republishes Order Draft loop work nobody is doing (a Sender reply or a request in
  a Conversation not handled yet, at most `agent_max_attempts` times) and starts
  Conversations for New Order Requests received within CONVERSATION_START_MAX_AGE_DAYS
  that have none (for example mail classified before the agent existed).
- Retention (on start, then daily; checklist A3): deletes Inbound Mails received more
  than RETENTION_DAYS ago, old audit rows, stale component status rows and old login
  attempts.
- Directory refresh (on start, then every DIRECTORY_REFRESH_EVERY_HOURS; ADR-0005): fills
  the Location directory from order history (alc.directory_refresh). It runs as a
  background task, so a long refresh does not hold up the sweep or the purge.
- Timers (every TIMER_EVERY_MINUTES, and right after someone used the "Skip time" dev
  tool): the reminder on day 3 of waiting for the Sender, and on day 7 the Order Draft
  becomes Stalled with a Salesforce Case behind the switch SALESFORCE_CASE_ENABLED
  (alc.timers, ADR-0004).
- Scaling sample (every 10 s): records the queue depth and the number of running workers
  for the Architecture page's scaling history (alc.db.scaling; kept 24 hours).

Run with `python -m alc.scheduler`.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta

from alc.agent.service import CLAIM_TTL as AGENT_CLAIM_TTL
from alc.logging import get_logger
from alc.ports import MailStore, Maintenance, Publisher
from alc.queue import DUPLICATE_WINDOW_SECONDS, dedup_id
from alc.status import components as c
from alc.worker import CLAIM_TTL

log = get_logger(__name__)

SWEEP_EVERY = 120  # seconds
# The sweep never relies on JetStream's duplicate window (alc.queue, 2 minutes) to drop
# a copy, so it republishes only mail whose message cannot still be on its way:
# - a mail younger than SWEEP_MIN_AGE (the window plus a minute, since the poller
#   publishes after it inserts) is still on its first trip;
# - a claim given back for a redelivery (a failed attempt naks its message and frees
#   the claim a second before JetStream redelivers it) counts as lost only once the
#   redelivery has had REDELIVERY_GRACE more. Without it the sweep added a second
#   message beside the redelivered one, and the next attempt ran early, past the
#   back-off (the claim still keeps two workers from one attempt).
# What it republishes carries `<mail id>:<attempts>` (or the agent's suffix), the id
# the lost message had, so two sweeps inside the window still yield one message.
SWEEP_MIN_AGE = timedelta(seconds=DUPLICATE_WINDOW_SECONDS + 60)
REDELIVERY_GRACE = timedelta(seconds=DUPLICATE_WINDOW_SECONDS)
SWEEP_BATCH = 500
PURGE_EVERY = 24 * 3600  # seconds
AUDIT_RETENTION = timedelta(days=400)
STATUS_RETENTION = timedelta(days=1)
LOGIN_ATTEMPT_RETENTION = timedelta(days=1)
TICK_SECONDS = 10
# A backstop around the whole timer pass (incl. its candidate queries and the nudge
# check): alc.timers keeps the pass inside PASS_BUDGET + HANDLE_TIMEOUT, this cuts it
# off anyway before the liveness probe (300 s) would restart the scheduler (S7).
TIMER_PASS_LIMIT = 210.0  # seconds
SAMPLE_EVERY = 10  # seconds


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
        conversations=None,
        agent_max_attempts: int = 5,
        start_max_age: timedelta = timedelta(days=7),
        conversation_max_age_days: int | None = None,
    ) -> None:
        self._store = store
        self._conversation_max_age_days = conversation_max_age_days
        self._conversations = conversations
        self._agent_max_attempts = agent_max_attempts
        self._start_max_age = start_max_age
        self._maintenance = maintenance
        self._publisher = publisher
        self._max_attempts = max_attempts
        self._retention_days = retention_days
        self._clock = clock
        self._next_sweep = 0.0
        self._next_purge = 0.0
        self._refresher = None
        self._refresh_every = 0.0
        self._next_refresh = 0.0
        self._refresh_task: asyncio.Task | None = None
        self._timers = None
        self._timers_every = 0.0
        self._next_timers = 0.0
        self._samples = None
        self._depth = None
        self._next_sample = 0.0

    def attach_timers(self, timers, every_seconds: float) -> None:
        """alc.timers.Timers: run every `every_seconds`, and at once when nudged."""
        self._timers = timers
        self._timers_every = every_seconds

    async def _run_timers_if_due(self, now: float) -> None:
        if self._timers is None:
            return
        try:
            async with asyncio.timeout(TIMER_PASS_LIMIT):
                nudged = await self._timers.nudged()
        except Exception as exc:
            log.warning("timer_nudge_check_failed", error=type(exc).__name__)
            nudged = False
        if now < self._next_timers and not nudged:
            return
        self._next_timers = now + self._timers_every
        try:
            async with asyncio.timeout(TIMER_PASS_LIMIT):
                await self._timers.run_once()
        except Exception as exc:
            self._next_timers = now + SWEEP_EVERY  # try again soon
            log.error("timers_failed", error=type(exc).__name__)

    def attach_scaling_samples(self, samples, depth: Callable[[], Awaitable]) -> None:
        """`samples.record(queue_depth)` every SAMPLE_EVERY; `depth()` gives a QueueDepth
        or None while the queue is unreachable."""
        self._samples = samples
        self._depth = depth

    async def sample(self) -> None:
        depth = await self._depth()
        await self._samples.record(depth.total if depth is not None else None)

    def attach_directory_refresh(self, refresher, every_seconds: float) -> None:
        self._refresher = refresher
        self._refresh_every = every_seconds

    async def _refresh(self) -> None:
        try:
            await self._refresher.run_once()
        except Exception as exc:
            log.error("directory_refresh_failed", error=type(exc).__name__)

    def _start_refresh_if_due(self, now: float) -> None:
        if self._refresher is None or now < self._next_refresh:
            return
        if self._refresh_task is not None and not self._refresh_task.done():
            return  # still running; it is started again once due after it finished
        self._next_refresh = now + self._refresh_every
        self._refresh_task = asyncio.create_task(self._refresh())

    async def wait_for_background(self) -> None:
        if self._refresh_task is not None:
            await self._refresh_task

    async def stop_background(self) -> None:
        if self._refresh_task is not None and not self._refresh_task.done():
            self._refresh_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._refresh_task

    async def sweep(self) -> int:
        """Republish recoverable Unclassified mails. Returns how many were published."""
        publisher = await self._publisher()
        if publisher is None:
            log.warning("sweep_skipped", reason="queue unreachable")
            return 0
        rows = [
            (mail_id, dedup_id(mail_id, attempts))
            for mail_id, attempts in await self._store.recoverable(
                self._max_attempts, SWEEP_MIN_AGE, CLAIM_TTL + REDELIVERY_GRACE, SWEEP_BATCH
            )
        ]
        if self._conversations is not None:
            rows += [
                (mail_id, f"{mail_id}:{suffix}")
                for mail_id, suffix in await self._conversations.recoverable_agent_work(
                    self._agent_max_attempts,
                    SWEEP_MIN_AGE,
                    AGENT_CLAIM_TTL + REDELIVERY_GRACE,
                    self._start_max_age,
                    SWEEP_BATCH,
                )
            ]
        published = 0
        for mail_id, message_id in rows:
            try:
                await publisher.publish_mail(mail_id, dedup_id=message_id)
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
        if self._conversation_max_age_days is None:
            deleted = await m.purge_inbound_mail(self._retention_days)
        else:
            deleted = await m.purge_inbound_mail(
                self._retention_days, self._conversation_max_age_days
            )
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
        self._start_refresh_if_due(now)
        if now >= self._next_purge:
            self._next_purge = now + PURGE_EVERY
            try:
                await self.purge()
            except Exception as exc:
                self._next_purge = now + SWEEP_EVERY  # try again soon
                log.error("retention_failed", error=type(exc).__name__)
        if self._samples is not None and now >= self._next_sample:
            self._next_sample = now + SAMPLE_EVERY
            try:
                await self.sample()
            except Exception as exc:
                log.warning("scaling_sample_failed", error=type(exc).__name__)
        if now >= self._next_sweep:
            self._next_sweep = now + SWEEP_EVERY
            try:
                await self.sweep()
            except Exception as exc:
                log.error("sweep_failed", error=type(exc).__name__)
        await self._run_timers_if_due(now)


async def _run() -> None:
    from alc import liveness
    from alc.adapters.order_history import HttpOrderHistory
    from alc.adapters.salesforce import SalesforceCaseCreator
    from alc.adapters.sendgrid import SendGridMailSender
    from alc.config import get_settings
    from alc.db.conversations import SqlConversationStore
    from alc.db.directory import SqlLocationDirectory
    from alc.db.repositories import SqlMailStore, SqlMaintenance, SqlStatusStore
    from alc.db.scaling import SqlScalingSamples
    from alc.db.session import make_engine, make_sessionmaker
    from alc.directory_refresh import DirectoryRefresher
    from alc.domain.timers import TimerPolicy
    from alc.runtime import instance_name, run_heartbeat, stop_event
    from alc.status.collect import LazyQueue
    from alc.timers import CaseSettings, Timers

    settings = get_settings()
    stop = stop_event()
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    status = SqlStatusStore(sessions)
    queue = LazyQueue(settings.nats_url)
    alive = settings.liveness_file
    liveness.touch(alive)
    heartbeat = asyncio.create_task(run_heartbeat(status, c.SCHEDULER, instance_name(), stop))
    conversations = SqlConversationStore(
        sessions, classify_max_attempts=settings.classify_max_attempts
    )
    scheduler = Scheduler(
        store=SqlMailStore(sessions),
        maintenance=SqlMaintenance(sessions),
        publisher=queue.get,
        max_attempts=settings.classify_max_attempts,
        retention_days=settings.retention_days,
        conversations=conversations,
        agent_max_attempts=settings.agent_max_attempts,
        start_max_age=timedelta(days=settings.conversation_start_max_age_days),
        conversation_max_age_days=settings.conversation_max_age_days,
    )
    scheduler.attach_scaling_samples(SqlScalingSamples(sessions), queue.depth)
    history = HttpOrderHistory(
        url=settings.snowflake_api_url,
        api_key=settings.snowflake_api_key.get_secret_value(),
    )
    scheduler.attach_directory_refresh(
        DirectoryRefresher(
            history=history,
            directory=SqlLocationDirectory(sessions),
            status=status,
            max_calls=settings.directory_refresh_max_calls,
            delay_seconds=settings.directory_refresh_delay_seconds,
            retries=settings.directory_refresh_retries,
        ),
        every_seconds=settings.directory_refresh_every_hours * 3600,
    )
    # The same mail adapter as the worker's, so the same allowlist guard (ADR-0004).
    sender = SendGridMailSender(
        api_key=settings.sendgrid_api_key.get_secret_value(),
        mail_from=settings.mail_from,
        allowlist=settings.mail_allowlist,
        reply_to=settings.graph_mailbox,
        status=status,
    )
    cases = SalesforceCaseCreator(
        enabled=settings.salesforce_case_enabled,
        base_url=settings.salesforce_url,
        client_id=settings.salesforce_client_id,
        client_secret=settings.salesforce_client_secret.get_secret_value(),
        allow_non_sandbox=settings.salesforce_allow_non_sandbox,
        status=status,
    )
    scheduler.attach_timers(
        Timers(
            store=conversations,
            sender=sender,
            cases=cases,
            policy=TimerPolicy.from_days(settings.reminder_after_days, settings.stall_after_days),
            case_settings=CaseSettings(
                record_type_id=settings.salesforce_case_record_type_id,
                owner_id=settings.salesforce_case_owner_id,
            ),
        ),
        every_seconds=settings.timer_every_minutes * 60,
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
        await scheduler.stop_background()
        await heartbeat
        await history.aclose()
        await sender.aclose()
        await cases.aclose()
        await queue.close()
        await engine.dispose()
        log.info("scheduler_stopped")


def main() -> None:
    from alc.logging import configure_logging

    configure_logging("scheduler")
    asyncio.run(_run())


if __name__ == "__main__":
    main()
