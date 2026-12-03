"""Poller: reads new Inbound Mails from the mailbox, stores them, queues them.

Run with `python -m alc.poller`.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from alc.adapters.graph import GraphError
from alc.domain import MAX_STORED_BODY_CHARS
from alc.domain.orders import is_own_agent_reply
from alc.logging import get_logger
from alc.ports import MailSource, MailStore, Publisher, StatusStore
from alc.queue import dedup_id
from alc.status import components as c

log = get_logger(__name__)

OVERLAP = timedelta(minutes=5)
# On start and every FULL_REREAD_EVERY-th cycle the poller re-reads the whole lookback
# window instead of starting at the watermark, so mail that re-enters the Inbox with an
# older receivedDateTime (moved back from another folder) is picked up. Inserts are
# idempotent (unique internetMessageId), so the re-read stores nothing twice.
FULL_REREAD_EVERY = 30


class Poller:
    def __init__(
        self,
        *,
        source: MailSource,
        store: MailStore,
        publisher: Publisher,
        status: StatusStore,
        instance: str,
        lookback_days: int = 3,
        mail_from: str = "",
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._source = source
        self._store = store
        self._publisher = publisher
        self._status = status
        self._instance = instance
        self._lookback = timedelta(days=lookback_days)
        self._clock = clock
        self._mail_from = mail_from
        self._unpublished: list[uuid.UUID] = []
        self._cycle = 0

    async def watermark(self) -> datetime:
        latest = await self._store.latest_received_at()
        if latest is None:
            return self._clock() - self._lookback
        return latest - OVERLAP

    async def _since(self) -> datetime:
        full = self._cycle % FULL_REREAD_EVERY == 0
        self._cycle += 1
        if full:
            return self._clock() - self._lookback
        return await self.watermark()

    async def poll_once(self) -> int:
        """One poll cycle. Returns the number of newly stored Inbound Mails."""
        since = await self._since()
        try:
            mails = await self._source.list_inbox_since(since)
        except GraphError as exc:
            log.warning("graph_poll_failed", error=str(exc))
            await self._status.report(c.GRAPH, c.SINGLETON, "offline", str(exc), ok=False)
            # mails stored in an earlier cycle still need their queue message
            await self._publish(self._unpublished)
            return 0
        cut_short = self._source.last_read_cut_short
        if cut_short:
            # A guard stopped the read early: visible as degraded, not silently healthy.
            await self._status.report(c.GRAPH, c.SINGLETON, "degraded", cut_short, ok=False)
        else:
            await self._status.report(
                c.GRAPH, c.SINGLETON, "online", f"Last read returned {len(mails)} mail(s)"
            )

        # Loop prevention: ALC's own Agent Replies are never stored or processed.
        own = [
            m for m in mails if is_own_agent_reply(m.sender_address, m.body_text, self._mail_from)
        ]
        if own:
            log.info("own_replies_ignored", count=len(own))
            mails = [m for m in mails if m not in own]

        # Ingestion cap: a body longer than MAX_STORED_BODY_CHARS is stored cut.
        too_long = sum(len(m.body_text) > MAX_STORED_BODY_CHARS for m in mails)
        if too_long:
            log.info("mail_body_capped", count=too_long)
        mails = [m.capped() for m in mails]

        # Commit first; only then publish (a crash in between is healed by the
        # scheduler's sweep, and JetStream de-duplicates by mail id and attempt count).
        new_ids = await self._store.insert_new(mails)
        log.info("poll_completed", fetched=len(mails), new=len(new_ids), since=since.isoformat())
        await self._publish(self._unpublished + new_ids)
        return len(new_ids)

    async def _publish(self, ids: list[uuid.UUID]) -> None:
        """Publish in order; stop at the first failure and keep the rest for next cycle."""
        for i, mail_id in enumerate(ids):
            try:
                await self._publisher.publish_mail(mail_id, dedup_id=dedup_id(mail_id, 0))
            except Exception as exc:
                log.warning(
                    "publish_failed",
                    inbound_mail_id=str(mail_id),
                    pending=len(ids) - i,
                    error=type(exc).__name__,
                )
                self._unpublished = ids[i:]
                return
        self._unpublished = []


async def _run() -> None:
    from alc import liveness
    from alc.adapters.graph import GraphMailSource
    from alc.config import get_settings
    from alc.db.repositories import SqlMailStore, SqlStatusStore
    from alc.db.session import make_engine, make_sessionmaker
    from alc.queue import JetStreamQueue
    from alc.runtime import WAITING_FOR_QUEUE, Health, instance_name, run_heartbeat, stop_event

    settings = get_settings()
    stop = stop_event()
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    status = SqlStatusStore(sessions)
    store = SqlMailStore(sessions)
    instance = instance_name()
    alive = settings.liveness_file
    liveness.touch(alive)

    health = Health("degraded", WAITING_FOR_QUEUE)
    heartbeat = asyncio.create_task(run_heartbeat(status, c.POLLER, instance, stop, health=health))
    queue = JetStreamQueue(settings.nats_url)
    source: GraphMailSource | None = None

    async def pause() -> None:
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.poll_interval_seconds)
        except TimeoutError:
            pass

    try:
        if not await queue.connect_with_retry(stop, on_waiting=lambda _: liveness.touch(alive)):
            return
        health.set("online", "Heartbeat")
        if not settings.graph_configured:
            log.warning("graph_not_configured")
            while not stop.is_set():
                liveness.touch(alive)
                try:
                    await status.report(c.GRAPH, c.SINGLETON, "offline", "not configured", ok=False)
                except Exception as exc:
                    log.warning("status_report_failed", error=type(exc).__name__)
                await pause()
            return
        source = GraphMailSource(
            tenant_id=settings.graph_tenant_id,
            client_id=settings.graph_client_id,
            client_secret=settings.graph_client_secret.get_secret_value(),
            mailbox=settings.graph_mailbox,
        )
        poller = Poller(
            source=source,
            store=store,
            publisher=queue,
            status=status,
            instance=instance,
            lookback_days=settings.poll_lookback_days,
            mail_from=settings.mail_from,
        )
        while not stop.is_set():
            liveness.touch(alive)
            try:
                await poller.poll_once()
            except Exception as exc:
                log.error("poll_cycle_failed", error=type(exc).__name__)
            await pause()
    finally:
        stop.set()
        await heartbeat
        if source is not None:
            await source.aclose()
        await queue.close()
        await engine.dispose()
        log.info("poller_stopped")


def main() -> None:
    from alc.logging import configure_logging

    configure_logging("poller")
    asyncio.run(_run())


if __name__ == "__main__":
    main()
