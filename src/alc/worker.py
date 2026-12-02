"""Worker: assigns a Category to each queued Inbound Mail.

Stateless and safe to kill at any time (checklist B8). Before calling the LLM the worker
claims the mail in the database (one row update that also counts the attempt), so two
workers never classify the same mail and every mail gets at most `max_attempts` LLM
calls, however often its id is delivered. A message is acked only after the Category is
committed or the mail is deliberately left Unclassified. A delivery that cannot claim
the mail (classified already, claimed by another worker, attempts used up) is acked
without an LLM call. Mails whose messages were lost are republished by the scheduler's
sweep (alc.scheduler).

Run with `python -m alc.worker`.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from alc.adapters.llm import LLMError, LLMUnavailable
from alc.logging import get_logger
from alc.ports import Classifier, MailStore, StatusStore
from alc.queue import Ack, Nak, Outcome
from alc.status import components as c

log = get_logger(__name__)

# Redelivery delay after a failed attempt, by attempt number.
BACKOFF_SECONDS = (10, 30, 60, 120)
# A claim older than this is considered abandoned (its worker died). Keep it above the
# worst-case classify time (see alc.queue.ACK_WAIT_SECONDS).
CLAIM_TTL = timedelta(minutes=3)
# A failed claim becomes free this much before its nak delay ends, so the redelivery
# finds it claimable while the scheduler's sweep still leaves it alone.
RELEASE_LEAD = timedelta(seconds=1)


class Worker:
    def __init__(
        self,
        *,
        store: MailStore,
        classifier: Classifier,
        status: StatusStore,
        instance: str,
        max_attempts: int = 5,
        claim_ttl: timedelta = CLAIM_TTL,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._classifier = classifier
        self._status = status
        self._instance = instance
        self._max_attempts = max_attempts
        self._claim_ttl = claim_ttl
        self._clock = clock

    async def handle(self, mail_id: uuid.UUID, delivery: int) -> Outcome:
        if not self._classifier.configured:
            await self._status.report(c.OPENAI, c.SINGLETON, "offline", "not configured", ok=False)
            log.info("left_unclassified", inbound_mail_id=str(mail_id), reason="not configured")
            return Ack()
        mail = await self._store.claim(mail_id, self._max_attempts, self._claim_ttl)
        if mail is None:
            log.info("claim_skipped", inbound_mail_id=str(mail_id), delivery=delivery)
            return Ack()
        attempt = mail.classify_attempts
        try:
            result = await self._classifier.classify(mail.subject, mail.body_text)
        except LLMUnavailable as exc:
            await self._status.report(
                c.OPENAI, c.SINGLETON, "offline", f"Last call failed ({exc})", ok=False
            )
            return await self._retry_later(mail_id, attempt, exc)
        except LLMError as exc:
            # The provider answered, but not usably for this mail: OpenAI stays online.
            await self._status.report(c.OPENAI, c.SINGLETON, "online", "Last call answered")
            return await self._retry_later(mail_id, attempt, exc)
        except Exception:
            await self._release(mail_id, timedelta(0))
            raise
        await self._status.report(c.OPENAI, c.SINGLETON, "online", "Last call succeeded")
        stored = await self._store.store_classification(mail_id, result, self._clock())
        log.info(
            "classified",
            inbound_mail_id=str(mail_id),
            category=result.category.value,
            confidence=result.confidence,
            attempt=attempt,
            stored=stored,
        )
        return Ack()

    async def _retry_later(self, mail_id: uuid.UUID, attempt: int, exc: LLMError) -> Outcome:
        if attempt >= self._max_attempts:
            await self._release(mail_id, timedelta(0))
            log.error(
                "classification_gave_up",
                inbound_mail_id=str(mail_id),
                attempts=attempt,
                error=str(exc),
                kind=type(exc).__name__,
            )
            return Ack()
        delay = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS)) - 1]
        await self._release(mail_id, max(timedelta(0), timedelta(seconds=delay) - RELEASE_LEAD))
        log.warning(
            "classification_failed",
            inbound_mail_id=str(mail_id),
            attempt=attempt,
            retry_in=delay,
            error=str(exc),
            kind=type(exc).__name__,
        )
        return Nak(delay=delay)

    async def _release(self, mail_id: uuid.UUID, retry_in: timedelta) -> None:
        try:
            await self._store.release(mail_id, self._claim_ttl, retry_in)
        except Exception as exc:
            # The claim then simply expires after CLAIM_TTL.
            log.warning("release_failed", inbound_mail_id=str(mail_id), error=type(exc).__name__)


async def _run() -> None:
    from alc import liveness
    from alc.adapters.llm import OpenAIClassifier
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
    instance = instance_name()
    alive = settings.liveness_file
    liveness.touch(alive)

    health = Health("degraded", WAITING_FOR_QUEUE)
    heartbeat = asyncio.create_task(run_heartbeat(status, c.WORKER, instance, stop, health=health))
    queue = JetStreamQueue(settings.nats_url)
    try:
        if not await queue.connect_with_retry(stop, on_waiting=lambda _: liveness.touch(alive)):
            return
        health.set("online", "Heartbeat")
        worker = Worker(
            store=SqlMailStore(sessions),
            classifier=OpenAIClassifier.from_settings(settings),
            status=status,
            instance=instance,
            max_attempts=settings.classify_max_attempts,
        )
        await queue.consume(worker.handle, stop, on_tick=lambda: liveness.touch(alive))
    finally:
        stop.set()
        await heartbeat
        await queue.close()
        await engine.dispose()
        log.info("worker_stopped")


def main() -> None:
    from alc.logging import configure_logging

    configure_logging("worker")
    asyncio.run(_run())


if __name__ == "__main__":
    main()
