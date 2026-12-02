"""Background jobs in the worker: Feedback Case pseudonymisation and Benchmark runs.

The web queues a job by publishing its id on `alc.job.feedback` or `alc.job.benchmark`
(stream ALC, durable consumer `jobs`), so the web itself never needs model access. The
database is the source of truth: a job is claimed there (a Benchmark run only while no
other run is in progress), so a duplicate or lost message costs nothing. A message is
acked when it is received; every worker also sweeps for jobs nobody finished (a pending
case or queued run older than SWEEP_AFTER, a run whose heartbeat stopped) and takes them
over. Messages carry only an id, never content.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from datetime import timedelta

from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy
from nats.js.errors import NotFoundError

from alc.logging import get_logger

log = get_logger(__name__)

STREAM = "ALC"
FEEDBACK_SUBJECT = "alc.job.feedback"
BENCHMARK_SUBJECT = "alc.job.benchmark"
CONSUMER = "jobs"
FETCH_TIMEOUT_SECONDS = 5
SWEEP_EVERY_SECONDS = 30
SWEEP_AFTER = timedelta(seconds=60)


def consumer_config() -> ConsumerConfig:
    return ConsumerConfig(
        durable_name=CONSUMER,
        ack_policy=AckPolicy.EXPLICIT,
        ack_wait=60,
        max_deliver=3,
        deliver_policy=DeliverPolicy.ALL,
        filter_subject="alc.job.>",
    )


async def ensure_consumer(js) -> None:
    try:
        await js.consumer_info(STREAM, CONSUMER)
    except NotFoundError:
        await js.add_consumer(STREAM, consumer_config())
        log.info("consumer_created", stream=STREAM, consumer=CONSUMER)


async def publish_job(queue, subject: str, job_id: uuid.UUID) -> None:
    """Queue a job; `queue` is a connected alc.queue.JetStreamQueue."""
    await queue.jetstream().publish(
        subject, str(job_id).encode(), headers={"Nats-Msg-Id": f"{subject}:{job_id}"}
    )


class Jobs:
    def __init__(self, *, builder, feedback, execute_run) -> None:
        self._builder = builder  # alc.feedback.CaseBuilder
        self._feedback = feedback  # alc.db.feedback.SqlFeedbackStore
        self._execute_run = execute_run  # async (run_id | None) -> run id | None

    async def handle(self, subject: str, job_id: uuid.UUID) -> None:
        if subject == FEEDBACK_SUBJECT:
            outcome = await self._builder.process(job_id)
            log.info("feedback_job", feedback_case_id=str(job_id), outcome=outcome)
        elif subject == BENCHMARK_SUBJECT:
            done = await self._execute_run(job_id)
            if done is None:
                log.info("benchmark_job_deferred", run_id=str(job_id))
        else:
            log.warning("unknown_job", subject=subject)

    async def sweep(self) -> None:
        from alc.feedback import PENDING_MAX_AGE

        for case_id in await self._feedback.pending_case_ids(SWEEP_AFTER):
            await self.handle(FEEDBACK_SUBJECT, case_id)
        for case_id in await self._feedback.pending_case_ids(PENDING_MAX_AGE):
            await self._feedback.block_case(case_id, "pending_too_long")
        if await self._feedback.stale_runs(SWEEP_AFTER):
            await self._execute_run(None)

    async def run(self, queue, stop: asyncio.Event) -> None:
        """The worker's job loop (beside the mail loop) until `stop` is set."""
        while not stop.is_set():
            try:
                await self._consume(queue, stop)
            except Exception as exc:
                log.error("job_loop_failed", error=type(exc).__name__)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=10)

    async def _consume(self, queue, stop: asyncio.Event) -> None:
        js = queue.jetstream()
        await ensure_consumer(js)
        sub = await js.pull_subscribe("alc.job.>", durable=CONSUMER, stream=STREAM)
        loop = asyncio.get_running_loop()
        next_sweep = loop.time() + SWEEP_EVERY_SECONDS
        try:
            while not stop.is_set():
                if loop.time() >= next_sweep:
                    next_sweep = loop.time() + SWEEP_EVERY_SECONDS
                    try:
                        await self.sweep()
                    except Exception as exc:
                        log.warning("job_sweep_failed", error=type(exc).__name__)
                try:
                    msgs = await sub.fetch(1, timeout=FETCH_TIMEOUT_SECONDS)
                except TimeoutError:
                    continue
                except Exception as exc:
                    log.warning("job_fetch_failed", error=type(exc).__name__)
                    await asyncio.sleep(1)
                    continue
                for msg in msgs:
                    with contextlib.suppress(Exception):
                        await msg.ack()
                    try:
                        job_id = uuid.UUID(msg.data.decode())
                    except ValueError:
                        log.error("invalid_job_message", subject=msg.subject)
                        continue
                    try:
                        await self.handle(msg.subject, job_id)
                    except Exception as exc:  # the sweep retries it
                        log.error("job_failed", subject=msg.subject, error=type(exc).__name__)
        finally:
            with contextlib.suppress(Exception):
                await sub.unsubscribe()


def build_jobs(*, sessions, settings) -> Jobs:
    """The production wiring (worker): stores, model adapters and knowledge retrieval."""
    from alc.adapters.embeddings import OpenAIEmbedder
    from alc.adapters.llm import OpenAIAgentModel, OpenAIClassifier
    from alc.adapters.spans import OpenAISpanFinder
    from alc.benchmark import prompt_version
    from alc.benchmark.runner import execute_run
    from alc.db.conversations import SqlConversationStore
    from alc.db.directory import SqlLocationDirectory
    from alc.db.feedback import SqlFeedbackStore
    from alc.db.knowledge import SqlKnowledgeStore
    from alc.db.repositories import SqlMailStore
    from alc.feedback import CaseBuilder

    feedback = SqlFeedbackStore(sessions)
    knowledge = SqlKnowledgeStore(sessions)
    model = OpenAIAgentModel.from_settings(settings)
    classifier = OpenAIClassifier.from_settings(settings)
    embedder = OpenAIEmbedder.from_settings(settings)
    builder = CaseBuilder(
        feedback=feedback,
        mails=SqlMailStore(sessions),
        conversations=SqlConversationStore(sessions),
        directory=SqlLocationDirectory(sessions),
        knowledge=knowledge,
        spans=OpenAISpanFinder(model),
        prompt_version=prompt_version(),
    )

    async def run(run_id):
        return await execute_run(
            run_id,
            feedback=feedback,
            knowledge_store=knowledge,
            embedder=embedder,
            classifier=classifier,
            model=model,
        )

    return Jobs(builder=builder, feedback=feedback, execute_run=run)
