"""Background jobs in the worker: Feedback Case pseudonymisation and Benchmark runs.

The web queues a job by publishing its id on `alc.job.feedback` or `alc.job.benchmark`
(stream ALC, durable consumer `jobs`), so the web itself never needs model access. The
database is the source of truth: a job is claimed there (a Benchmark run only while no
other run is in progress), so a duplicate or lost message costs nothing. A message stays
unacked while its job runs (with `in_progress` heartbeats) and is acked when the job is
done: KEDA counts unacked messages as lag, so a running Benchmark keeps a worker even
with a floor of 0 (values.demo.yaml). A job cut off by shutdown hands its message back
(nak) and its work back in the database (a run goes back to `queued`, a case's claim is
freed, neither counting an attempt); a Benchmark message whose run cannot start yet
(another run is in progress) is nak'ed with a delay, not acked away. Hand-backs are
graceful, so the consumer has no max_deliver: the attempt counters in the database
(Feedback Case pseudonymisation_attempts, benchmark_run.attempts) bound a job that keeps
failing or killing its worker instead. Every worker also sweeps for jobs nobody finished
(a pending case or queued run older than SWEEP_AFTER, a run whose heartbeat stopped) and
takes them over. Messages carry only an id, never content. The consumer is created by
every queue client (alc.queue.ensure_stream_and_consumer), so the scaler finds it before
any worker ran.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from datetime import timedelta
from types import SimpleNamespace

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
ACK_WAIT_SECONDS = 90
PROGRESS_EVERY_SECONDS = 20.0  # well inside ack_wait
HAND_BACK_DELAY_SECONDS = 1.0
DEFER_SECONDS = 30.0  # a Benchmark run waiting for another run to finish is asked again
# No delivery limit (-1): graceful hand-backs and deferrals must not use deliveries up;
# the database's attempt counters bound a job that keeps failing (see the module doc).
MAX_DELIVER = -1


def consumer_config() -> ConsumerConfig:
    return ConsumerConfig(
        durable_name=CONSUMER,
        ack_policy=AckPolicy.EXPLICIT,
        ack_wait=ACK_WAIT_SECONDS,
        max_deliver=MAX_DELIVER,
        deliver_policy=DeliverPolicy.ALL,
        filter_subject="alc.job.>",
    )


async def ensure_consumer(js) -> None:
    wanted = consumer_config()
    try:
        info = await js.consumer_info(STREAM, CONSUMER)
    except NotFoundError:
        await js.add_consumer(STREAM, wanted)
        log.info("consumer_created", stream=STREAM, consumer=CONSUMER)
        return
    changed = [
        f for f in ("ack_wait", "max_deliver") if getattr(info.config, f) != getattr(wanted, f)
    ]
    if changed:
        await js.add_consumer(STREAM, wanted)  # an editable field changed: updated
        log.info("consumer_updated", stream=STREAM, consumer=CONSUMER, fields=changed)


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

    async def handle(self, subject: str, job_id: uuid.UUID) -> bool:
        """Run one job; True when it is deferred (its Benchmark run is still queued
        because another run is in progress), so its message must stay."""
        if subject == FEEDBACK_SUBJECT:
            outcome = await self._builder.process(job_id)
            log.info("feedback_job", feedback_case_id=str(job_id), outcome=outcome)
        elif subject == BENCHMARK_SUBJECT:
            done = await self._execute_run(job_id)
            if done is None:
                run = await self._feedback.get_run(job_id)
                if run is not None and run.state == "queued":
                    log.info("benchmark_job_deferred", run_id=str(job_id))
                    return True
        else:
            log.warning("unknown_job", subject=subject)
        return False

    async def settle(
        self,
        msg,
        progress_every: float = PROGRESS_EVERY_SECONDS,
        defer_seconds: float = DEFER_SECONDS,
    ) -> None:
        """Run the job of one message, keeping it in progress; ack when done, nak when
        cut off (shutdown) or deferred. A failed job is acked: the sweep retries it."""
        try:
            job_id = uuid.UUID(msg.data.decode())
        except ValueError:
            log.error("invalid_job_message", subject=msg.subject)
            with contextlib.suppress(Exception):
                await msg.ack()
            return

        async def beat() -> None:
            while True:
                await asyncio.sleep(progress_every)
                with contextlib.suppress(Exception):
                    await msg.in_progress()

        heartbeat = asyncio.create_task(beat())
        deferred = False
        try:
            deferred = await self.handle(msg.subject, job_id)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await asyncio.shield(msg.nak(delay=HAND_BACK_DELAY_SECONDS))
            raise
        except Exception as exc:  # the sweep retries it
            log.error("job_failed", subject=msg.subject, error=type(exc).__name__)
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
        with contextlib.suppress(Exception):
            if deferred:
                await msg.nak(delay=defer_seconds)
            else:
                await msg.ack()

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
                    await self.settle(msg)
        finally:
            with contextlib.suppress(Exception):
                await sub.unsubscribe()


def job_meter(sessions, settings):
    """An LlmMeter for a process outside the worker (the CLI in a pod)."""
    from alc.db.llm_usage import SqlAppSettings, SqlUsageStore
    from alc.llm_prices import load_prices
    from alc.llm_usage import LlmMeter

    return LlmMeter(
        usage=SqlUsageStore(sessions),
        settings=SqlAppSettings(sessions),
        prices=load_prices(settings.llm_prices_json),
    )


def benchmark_adapters(settings, meter):
    """The model adapters of a Benchmark replay: the deployment's, behind the daily
    budget and recorded with the purpose `benchmark` (embeddings included)."""
    from alc.adapters.embeddings import OpenAIEmbedder
    from alc.adapters.llm import OpenAIAgentModel, OpenAIClassifier
    from alc.llm_usage import Purpose

    as_benchmark = {"meter": meter, "recorded_as": Purpose.BENCHMARK}
    return SimpleNamespace(
        meter=meter,
        embedder=OpenAIEmbedder.from_settings(settings, **as_benchmark),
        classifier=OpenAIClassifier.from_settings(settings, **as_benchmark),
        model=OpenAIAgentModel.from_settings(settings, **as_benchmark),
    )


def build_jobs(*, sessions, settings, meter, status=None) -> Jobs:
    """The production wiring (worker): stores, metered model adapters and knowledge
    retrieval. `meter` is the worker's alc.llm_usage.LlmMeter: pseudonymisation and
    Benchmark calls are guarded by the daily budget and recorded under their purpose."""
    from alc.adapters.llm import OpenAIAgentModel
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
    bench = benchmark_adapters(settings, meter)
    builder = CaseBuilder(
        feedback=feedback,
        mails=SqlMailStore(sessions),
        conversations=SqlConversationStore(sessions),
        directory=SqlLocationDirectory(sessions),
        knowledge=knowledge,
        # Its calls are guarded, capped and recorded as Purpose.PSEUDONYMISATION.
        spans=OpenAISpanFinder(OpenAIAgentModel.from_settings(settings, meter=meter)),
        prompt_version=prompt_version(),
        status=status,
    )

    async def run(run_id):
        return await execute_run(
            run_id,
            feedback=feedback,
            knowledge_store=knowledge,
            embedder=bench.embedder,
            classifier=bench.classifier,
            model=bench.model,
            status=status,
        )

    jobs = Jobs(builder=builder, feedback=feedback, execute_run=run)
    jobs.benchmark_meter = bench.meter
    return jobs
