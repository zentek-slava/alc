"""NATS JetStream queue for Inbound Mail ids (contract: stream ALC, consumer `worker`).

Messages carry only the Inbound Mail id; no mail content goes through the queue.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from nats.aio.client import Client as NATS
from nats.aio.msg import Msg
from nats.js import JetStreamContext
from nats.js.api import (
    AckPolicy,
    ConsumerConfig,
    DeliverPolicy,
    RetentionPolicy,
    StorageType,
    StreamConfig,
)
from nats.js.errors import NotFoundError

from alc.logging import get_logger

log = get_logger(__name__)

STREAM = "ALC"
SUBJECT = "alc.mail.inbound"
CONSUMER = "worker"
# Background jobs (alc.jobs: Feedback Case pseudonymisation, Benchmark runs) share the
# stream under their own subjects and consumer; their messages carry only a job id.
JOB_SUBJECTS = "alc.job.>"
# ack_wait must stay comfortably above the worst-case time to handle one message:
# one classify call is at most LLM_TIMEOUT_SECONDS (45 s) x (1 + LLM_MAX_RETRIES (1))
# = 90 s (alc.adapters.llm), plus database round trips and the SDK's retry back-off.
# 180 s leaves about 90 s of margin; below the call time a slow but healthy call would
# be redelivered to a second worker while the first is still waiting for the answer.
ACK_WAIT_SECONDS = 180
MAX_DELIVER = 5
# A handler that runs long (an agent run: several model calls, order-history and
# Zentek Connect lookups) tells JetStream it is still working, so the message is not
# redelivered to a second worker after ack_wait (N8). Each beat also touches the
# liveness file (the consume loop's `on_tick`), so a long healthy run is not restarted
# by the probe (liveness.maxAgeSeconds, 300 s) (S7). Bounded: a handler stuck for
# longer than PROGRESS_MAX_SECONDS is left to ack_wait and the liveness probe.
PROGRESS_EVERY_SECONDS = 60.0
PROGRESS_MAX_SECONDS = 15 * 60.0
# Redelivery delays after a handler exception (e.g. a database outage), by delivery
# number. 10 + 30 + 60 + 120 s spreads the five deliveries over about four minutes;
# after the last one the scheduler's sweep republishes the mail (alc.scheduler).
HANDLER_BACKOFF_SECONDS = (10, 30, 60, 120)
FETCH_TIMEOUT_SECONDS = 5
DUPLICATE_WINDOW_SECONDS = 120.0
MAX_AGE_SECONDS = 7 * 24 * 3600.0
CONNECT_TIMEOUT_SECONDS = 5.0
CONNECT_BACKOFF_SECONDS = (1, 2, 5, 10, 30)
# Shutdown must finish well inside the pod's termination grace period.
DRAIN_TIMEOUT_SECONDS = 5
# On SIGTERM (a scale-down, a rollout) the message in hand may finish for this long;
# then its handler is cancelled and the message nak'ed, so another worker takes it at
# once instead of after ack_wait. WORKER_TERMINATION_GRACE_SECONDS is the minimum the
# chart gives the worker pod (worker.terminationGracePeriodSeconds, tests/test_infra_scaling).
SHUTDOWN_GRACE_SECONDS = 25.0
SHUTDOWN_NAK_DELAY_SECONDS = 1.0
WORKER_TERMINATION_GRACE_SECONDS = 60


@dataclass(frozen=True)
class Ack:
    """Settle the message: done (classified, or deliberately left Unclassified)."""


@dataclass(frozen=True)
class Nak:
    """Ask for redelivery after `delay` seconds."""

    delay: float


Outcome = Ack | Nak


@dataclass(frozen=True)
class QueueDepth:
    pending: int
    ack_pending: int

    @property
    def total(self) -> int:
        return self.pending + self.ack_pending


def dedup_id(mail_id: uuid.UUID, attempts: int) -> str:
    """JetStream de-duplication id (Nats-Msg-Id): one per mail and attempt count.

    Within the 2-minute duplicate window a second publish of the same attempt is dropped,
    while a retry after a failed attempt (count + 1) is a new message.
    """
    return f"{mail_id}:{attempts}"


def stream_config() -> StreamConfig:
    return StreamConfig(
        name=STREAM,
        subjects=[SUBJECT, JOB_SUBJECTS],
        retention=RetentionPolicy.WORK_QUEUE,
        storage=StorageType.FILE,
        duplicate_window=DUPLICATE_WINDOW_SECONDS,
        # A message nobody settles (e.g. after max_deliver) does not stay forever; the
        # mail itself is safe in the database and the scheduler's sweep republishes it.
        max_age=MAX_AGE_SECONDS,
    )


def consumer_config(
    ack_wait: float = ACK_WAIT_SECONDS, max_deliver: int = MAX_DELIVER
) -> ConsumerConfig:
    return ConsumerConfig(
        durable_name=CONSUMER,
        ack_policy=AckPolicy.EXPLICIT,
        ack_wait=ack_wait,
        max_deliver=max_deliver,
        deliver_policy=DeliverPolicy.ALL,
        filter_subject=SUBJECT,
    )


def _differs(current, wanted, fields: tuple[str, ...]) -> list[str]:
    return [f for f in fields if getattr(current, f, None) != getattr(wanted, f)]


async def ensure_stream_and_consumer(
    js: JetStreamContext, consumer: ConsumerConfig | None = None
) -> None:
    """Create the stream and durable consumer, or update them when their config differs."""
    stream = stream_config()
    try:
        info = await js.stream_info(STREAM)
    except NotFoundError:
        await js.add_stream(stream)
        log.info("stream_created", stream=STREAM)
    else:
        changed = _differs(
            info.config, stream, ("subjects", "duplicate_window", "max_age", "storage")
        )
        if changed:
            await js.update_stream(stream)
            log.info("stream_updated", stream=STREAM, fields=changed)

    wanted = consumer or consumer_config()
    try:
        cinfo = await js.consumer_info(STREAM, CONSUMER)
    except NotFoundError:
        await js.add_consumer(STREAM, wanted)
        log.info("consumer_created", stream=STREAM, consumer=CONSUMER)
    else:
        changed = _differs(cinfo.config, wanted, ("ack_wait", "max_deliver", "filter_subject"))
        if changed:
            # Creating a durable consumer again with an editable field changed updates it.
            await js.add_consumer(STREAM, wanted)
            log.info("consumer_updated", stream=STREAM, consumer=CONSUMER, fields=changed)

    # The background jobs' consumer (alc.jobs): created by every client, so the worker's
    # scaler (a second KEDA trigger) finds it even before any worker has run.
    from alc.jobs import ensure_consumer as ensure_jobs_consumer

    await ensure_jobs_consumer(js)


Handler = Callable[[uuid.UUID, int], Awaitable[Outcome]]


class JetStreamQueue:
    def __init__(
        self, url: str, ack_wait: float = ACK_WAIT_SECONDS, max_deliver: int = MAX_DELIVER
    ) -> None:
        self._url = url
        self._consumer = consumer_config(ack_wait, max_deliver)
        self._max_deliver = max_deliver
        self._nc: NATS | None = None
        self._js: JetStreamContext | None = None

    async def connect(self, connect_timeout: float = CONNECT_TIMEOUT_SECONDS) -> None:
        """One bounded connection attempt; raises on failure.

        nats-py retries the *initial* connect forever when max_reconnect_attempts is -1,
        so the attempt is capped here; once connected, reconnects are unlimited.
        """
        nc = NATS()
        try:
            async with asyncio.timeout(connect_timeout * 2):
                await nc.connect(
                    self._url,
                    connect_timeout=connect_timeout,
                    max_reconnect_attempts=-1,
                    reconnect_time_wait=2,
                    drain_timeout=DRAIN_TIMEOUT_SECONDS,
                    name="alc",
                )
                js = nc.jetstream()
                await ensure_stream_and_consumer(js, self._consumer)
        except BaseException:
            with contextlib.suppress(Exception):
                await nc.close()
            raise
        self._nc, self._js = nc, js

    async def connect_with_retry(
        self,
        stop: asyncio.Event,
        on_waiting: Callable[[int], None] | None = None,
        backoff: tuple[float, ...] = CONNECT_BACKOFF_SECONDS,
    ) -> bool:
        """Connect, retrying with back-off until connected (True) or `stop` is set (False).

        Each attempt is bounded and raced against `stop`, so SIGTERM ends the wait at once.
        """
        attempt = 0
        while not stop.is_set():
            attempt += 1
            connecting = asyncio.ensure_future(self.connect())
            stopping = asyncio.ensure_future(stop.wait())
            done, _ = await asyncio.wait({connecting, stopping}, return_when="FIRST_COMPLETED")
            stopping.cancel()
            if connecting not in done:
                connecting.cancel()
                with contextlib.suppress(BaseException):
                    await connecting
                return False
            try:
                connecting.result()
                return True
            except Exception as exc:
                log.warning("queue_connect_failed", attempt=attempt, error=type(exc).__name__)
            if on_waiting is not None:
                on_waiting(attempt)
            delay = backoff[min(attempt, len(backoff)) - 1]
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=delay)
        return False

    @property
    def connected(self) -> bool:
        return self._nc is not None and self._nc.is_connected

    async def close(self) -> None:
        nc, self._nc, self._js = self._nc, None, None
        if nc is None or nc.is_closed:
            return
        try:
            await nc.drain()
        except Exception as exc:
            log.warning("queue_drain_failed", error=type(exc).__name__)
            with contextlib.suppress(Exception):
                await nc.close()

    def _jetstream(self) -> JetStreamContext:
        if self._js is None:
            raise RuntimeError("queue not connected")
        return self._js

    def jetstream(self) -> JetStreamContext:
        """The JetStream context, for alc.jobs (raises while not connected)."""
        return self._jetstream()

    async def publish_mail(self, mail_id: uuid.UUID, dedup_id: str | None = None) -> None:
        headers = {"Nats-Msg-Id": dedup_id} if dedup_id else None
        await self._jetstream().publish(SUBJECT, str(mail_id).encode(), headers=headers)

    async def republish(self, msg: Msg) -> None:
        """Publish a fresh copy of a handed-back message, so a graceful hand-back does not
        use up one of its deliveries (MAX_DELIVER counts failures only). The copy's
        de-duplication id comes from the original's stream sequence: handing the same
        message back twice yields one copy."""
        seq = msg.metadata.sequence.stream
        await self._jetstream().publish(
            msg.subject, msg.data, headers={"Nats-Msg-Id": f"handback:{msg.subject}:{seq}"}
        )

    async def depth(self) -> QueueDepth:
        info = await self._jetstream().consumer_info(STREAM, CONSUMER)
        return QueueDepth(pending=info.num_pending or 0, ack_pending=info.num_ack_pending or 0)

    async def redelivered(self) -> int:
        """Messages the consumer has delivered more than once so far (for the scaling proof)."""
        info = await self._jetstream().consumer_info(STREAM, CONSUMER)
        return info.num_redelivered or 0

    async def consume(
        self, handler: Handler, stop: asyncio.Event, on_tick: Callable[[], None] | None = None
    ) -> None:
        """Pull one message at a time and settle it from the handler's outcome.

        `on_tick` runs once per loop turn (at least every FETCH_TIMEOUT_SECONDS while idle)
        and with every in-progress beat of a long handler (at most PROGRESS_MAX_SECONDS);
        the worker uses it to touch its liveness file, so a hung loop gets restarted.
        """
        sub = await self._jetstream().pull_subscribe(SUBJECT, durable=CONSUMER, stream=STREAM)
        try:
            while not stop.is_set():
                if on_tick is not None:
                    on_tick()
                try:
                    msgs = await sub.fetch(1, timeout=FETCH_TIMEOUT_SECONDS)
                except TimeoutError:
                    continue
                except Exception as exc:
                    log.warning("fetch_failed", error=type(exc).__name__)
                    await asyncio.sleep(1)
                    continue
                for msg in msgs:
                    await _settle_or_hand_back(
                        msg,
                        handler,
                        stop,
                        max_deliver=self._max_deliver,
                        on_progress=on_tick,
                        republish=self.republish,
                    )
        finally:
            # An open pull subscription makes drain() wait for its full timeout.
            with contextlib.suppress(Exception):
                await sub.unsubscribe()


async def _keep_in_progress(msg: Msg, on_progress: Callable[[], None] | None = None) -> None:
    waited = 0.0
    while waited < PROGRESS_MAX_SECONDS:
        await asyncio.sleep(PROGRESS_EVERY_SECONDS)
        waited += PROGRESS_EVERY_SECONDS
        if on_progress is not None:
            on_progress()
        try:
            await msg.in_progress()
        except Exception as exc:  # best effort; ack_wait still applies
            log.warning("in_progress_failed", error=type(exc).__name__)


async def _settle_or_hand_back(
    msg: Msg,
    handler: Handler,
    stop: asyncio.Event,
    grace: float = SHUTDOWN_GRACE_SECONDS,
    max_deliver: int = MAX_DELIVER,
    on_progress: Callable[[], None] | None = None,
    republish: Callable[[Msg], Awaitable[None]] | None = None,
) -> None:
    """Settle `msg` from its handler; if `stop` is set meanwhile, wait at most `grace`
    seconds for the handler, then cancel it and hand the message back for prompt
    redelivery: as a fresh copy (`republish`, then the original is acked), so the
    hand-back does not count as one of its deliveries, or by nak when that fails."""
    settling = asyncio.ensure_future(_settle(msg, handler, max_deliver, on_progress))
    stopping = asyncio.ensure_future(stop.wait())
    try:
        done, _ = await asyncio.wait({settling, stopping}, return_when="FIRST_COMPLETED")
        if settling not in done:
            done, _ = await asyncio.wait({settling}, timeout=grace)
        if settling in done:
            settling.result()
            return
        settling.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await settling
        log.warning("shutdown_handed_back", grace=grace, delivery=msg.metadata.num_delivered)
        if republish is not None:
            try:
                await republish(msg)
                await msg.ack()
                return
            except Exception as exc:  # the nak below still hands it back
                log.warning("hand_back_republish_failed", error=type(exc).__name__)
        with contextlib.suppress(Exception):
            await msg.nak(delay=SHUTDOWN_NAK_DELAY_SECONDS)
    finally:
        stopping.cancel()


async def _settle(
    msg: Msg,
    handler: Handler,
    max_deliver: int = MAX_DELIVER,
    on_progress: Callable[[], None] | None = None,
) -> None:
    try:
        mail_id = uuid.UUID(msg.data.decode())
    except ValueError:
        log.error("invalid_queue_message", subject=msg.subject)
        await msg.term()
        return
    delivery = msg.metadata.num_delivered or 1
    last = delivery >= max_deliver
    beat = asyncio.create_task(_keep_in_progress(msg, on_progress))
    try:
        outcome = await handler(mail_id, delivery)
    except Exception as exc:
        if last:
            # JetStream would not redeliver anyway; terminate so the message does not
            # linger, and leave the mail to the scheduler's sweep.
            log.error(
                "handler_failed_giving_up",
                inbound_mail_id=str(mail_id),
                delivery=delivery,
                error=type(exc).__name__,
            )
            await msg.term()
            return
        delay = HANDLER_BACKOFF_SECONDS[min(delivery, len(HANDLER_BACKOFF_SECONDS)) - 1]
        log.error(
            "handler_failed",
            inbound_mail_id=str(mail_id),
            delivery=delivery,
            retry_in=delay,
            error=type(exc).__name__,
        )
        await msg.nak(delay=delay)
        return
    finally:
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beat
    if isinstance(outcome, Nak):
        if last:
            log.warning("max_deliver_reached", inbound_mail_id=str(mail_id), delivery=delivery)
            await msg.term()
            return
        await msg.nak(delay=outcome.delay)
    else:
        await msg.ack()
