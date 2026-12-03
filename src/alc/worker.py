"""Worker: assigns a Category to each queued Inbound Mail and runs the Order Draft loop.

A mail whose subject carries the thread token of a known, unfinished Conversation and
comes from its Sender (or from the address its Agent Replies were redirected to) is a
Sender reply: it is attached to that Conversation before (instead of) classification and
handed to the agent (alc.agent.service), which resumes the parked graph. An unknown or
forged token, a token from another address, or the token of a finished Conversation is
ignored for attaching: the mail is classified like any other (a finished Conversation's
token only links the mail to it as "follows"). A New Order Request starts a
Conversation and the agent's first run.

Stateless and safe to kill at any time (checklist B8). Before calling the LLM the worker
claims the mail in the database (one row update that also counts the attempt), so two
workers never classify the same mail and every mail gets at most `max_attempts` LLM
calls, however often its id is delivered. A message is acked only after the Category is
committed or the mail is deliberately left Unclassified. A delivery that cannot claim
the mail (classified already, claimed by another worker, attempts used up) is acked
without an LLM call. Mails whose messages were lost are republished by the scheduler's
sweep (alc.scheduler).

Burst mail (`load_test`, from the "Send a burst of test mail" developer tool) takes a
short path: it is claimed and categorised by a stand-in classifier that pauses a few
seconds instead of calling the language model (alc.domain.burst), and then acked. It
never starts a Conversation, sends an Agent Reply or creates an Outbound Request.

On SIGTERM (a scale-down) the queue lets the message in hand finish for a while and
otherwise cancels it and hands it back (alc.queue); a cancelled classification gives its
claim back at once, so another worker can take the redelivered message.

Run with `python -m alc.worker`.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from alc.adapters.llm import LLMError, LLMUnavailable
from alc.domain import Category
from alc.domain.knowledge import AppliesTo
from alc.domain.orders import FINAL_STATES, parse_thread_token
from alc.llm_usage import BUDGET_RETRY, BudgetExceeded, attributed
from alc.logging import get_logger
from alc.ports import Classifier, MailStore, StatusStore
from alc.queue import Ack, Nak, Outcome
from alc.status import components as c
from alc.status.refusals import report_refusal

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
        conversations=None,
        agent=None,
        start_max_age: timedelta = timedelta(days=7),
        knowledge=None,
        stand_in: Classifier | None = None,
    ) -> None:
        self._store = store
        self._classifier = classifier
        self._status = status
        self._instance = instance
        self._max_attempts = max_attempts
        self._claim_ttl = claim_ttl
        self._clock = clock
        self._conversations = conversations
        self._agent = agent
        self._start_max_age = start_max_age
        self._knowledge = knowledge  # alc.knowledge.KnowledgeBase, or None
        self._stand_in = stand_in

    async def handle(self, mail_id: uuid.UUID, delivery: int) -> Outcome:
        mail = await self._store.get(mail_id)
        if mail is not None and mail.load_test:
            # Burst mail never reaches a Conversation (not even by a thread token), the
            # received-order checks of the Order Draft loop, or the language model.
            if self._stand_in is None:
                log.info("burst_mail_skipped", inbound_mail_id=str(mail_id))
                return Ack()
            return await self._classify_burst(mail_id, delivery)
        if self._agent is not None:
            outcome = await self._conversation_step(mail_id)
            if outcome is not None:
                return outcome
        outcome = await self._classify(mail_id, delivery)
        if self._agent is not None and outcome == Ack():
            started = await self._conversation_step(mail_id)
            if started is not None:
                return started
        return outcome

    async def _conversation_step(self, mail_id: uuid.UUID) -> Outcome | None:
        """Agent work for this mail, or None when it needs classification first."""
        mail = await self._store.get(mail_id)
        if mail is None:
            return Ack()
        if mail.conversation_id is None and mail.category is None:
            token = parse_thread_token(mail.subject)
            conversation = await self._conversations.by_token(token) if token else None
            if conversation is None:
                return None
            if not await self._attachable(mail, conversation.id):
                return None
            if not await self._conversations.attach_mail(mail_id, conversation.id):
                mail = await self._store.get(mail_id)
                if mail.conversation_id is None:
                    # The draft ended (e.g. Stalled by the timer pass) after the check
                    # above: the mail is a new one that follows the Conversation.
                    await self._attachable(mail, conversation.id)
                    return None
            else:
                log.info("reply_attached", inbound_mail_id=str(mail_id))
            mail = await self._store.get(mail_id)
        if mail.conversation_id is None:
            fresh = mail.received_at > self._clock() - self._start_max_age
            if mail.category != Category.NEW_ORDER_REQUEST or not fresh:
                return None
            await self._conversations.start_for_mail(mail_id)
        return await self._agent.advance(mail_id)

    async def _attachable(self, mail, conversation_id: uuid.UUID) -> bool:
        """Whether a mail carrying this Conversation's thread token is its Sender's reply.

        A finished Conversation is never resumed (S1): the mail is classified like any
        other and only linked to it ("follows"). A token from an address that is neither
        the Conversation's Sender nor the address its Agent Replies actually went to
        (test-mode redirect) does not attach either (S2); that is audited, ids only.
        """
        draft = await self._conversations.draft(conversation_id)
        if draft.state in FINAL_STATES:
            await self._conversations.link_follow_up(mail.id, conversation_id)
            log.info(
                "mail_follows_finished_conversation",
                inbound_mail_id=str(mail.id),
                conversation_id=str(conversation_id),
            )
            return False
        allowed = await self._conversations.participants(conversation_id)
        sender = (mail.sender_address or "").strip().lower()
        if not sender or sender not in allowed:
            await self._conversations.record_token_mismatch(mail.id, conversation_id)
            log.warning(
                "token_sender_mismatch",
                inbound_mail_id=str(mail.id),
                conversation_id=str(conversation_id),
            )
            return False
        return True

    async def _classify(self, mail_id: uuid.UUID, delivery: int) -> Outcome:
        if not self._classifier.configured:
            reason = getattr(self._classifier, "not_configured_reason", None) or "not configured"
            if reason == "not configured":
                await self._status.report(
                    c.OPENAI, c.SINGLETON, "offline", "not configured", ok=False
                )
            else:  # configured, but refused (OPENAI_BASE_URL without https)
                await report_refusal(self._status, c.OPENAI, c.SINGLETON, reason)
            log.info("left_unclassified", inbound_mail_id=str(mail_id), reason=reason)
            return Ack()
        mail = await self._store.claim(mail_id, self._max_attempts, self._claim_ttl)
        if mail is None:
            log.info("claim_skipped", inbound_mail_id=str(mail_id), delivery=delivery)
            return Ack()
        attempt = mail.classify_attempts
        try:
            with attributed(inbound_mail_id=mail_id):
                if self._knowledge is None:
                    result = await self._classifier.classify(mail.subject, mail.body_text)
                else:
                    entries = await self._knowledge.for_mail(mail, AppliesTo.CLASSIFICATION)
                    result = await self._classifier.classify(
                        mail.subject, mail.body_text, knowledge=entries
                    )
        except BudgetExceeded:
            # Not the mail's fault: no attempt is counted; the sweep brings it back.
            await self._store.defer(mail_id, self._claim_ttl, BUDGET_RETRY)
            log.info("classification_paused", inbound_mail_id=str(mail_id), reason="budget")
            return Ack()
        except LLMUnavailable as exc:
            await self._status.report(
                c.OPENAI, c.SINGLETON, "offline", f"Last call failed ({exc})", ok=False
            )
            return await self._retry_later(mail_id, attempt, exc)
        except LLMError as exc:
            # The provider answered, but not usably for this mail: OpenAI stays online.
            await self._status.report(c.OPENAI, c.SINGLETON, "online", "Last call answered")
            return await self._retry_later(mail_id, attempt, exc)
        except BaseException:
            # Any other failure, or cancelled at shutdown: free the claim at once.
            with contextlib.suppress(Exception):
                await asyncio.shield(self._release(mail_id, timedelta(0)))
            raise
        # The paid-for answer is stored before anything else, so a shutdown cut-off that
        # lands now does not lose it; cut off while storing, the claim is given back.
        stored = await self._store_or_release(mail_id, result)
        await self._status.report(c.OPENAI, c.SINGLETON, "online", "Last call succeeded")
        log.info(
            "classified",
            inbound_mail_id=str(mail_id),
            category=result.category.value,
            confidence=result.confidence,
            attempt=attempt,
            stored=stored,
        )
        return Ack()

    async def _store_or_release(self, mail_id: uuid.UUID, result) -> bool:
        try:
            return await self._store.store_classification(mail_id, result, self._clock())
        except BaseException:
            # Cancelled at shutdown (or the database failed): free the claim at once.
            with contextlib.suppress(Exception):
                await asyncio.shield(self._release(mail_id, timedelta(0)))
            raise

    async def _classify_burst(self, mail_id: uuid.UUID, delivery: int) -> Outcome:
        """Burst mail: the stand-in decides the Category; nothing else happens."""
        assert self._stand_in is not None
        mail = await self._store.claim(mail_id, self._max_attempts, self._claim_ttl)
        if mail is None:
            log.info("claim_skipped", inbound_mail_id=str(mail_id), delivery=delivery)
            return Ack()
        try:
            result = await self._stand_in.classify(mail.subject, mail.body_text)
        except BaseException:
            # Cancelled (shutdown) or failed: free the claim for the redelivery.
            with contextlib.suppress(Exception):
                await asyncio.shield(self._release(mail_id, timedelta(0)))
            raise
        stored = await self._store_or_release(mail_id, result)
        log.info(
            "classified",
            inbound_mail_id=str(mail_id),
            category=result.category.value,
            load_test=True,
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
    from alc.adapters.embeddings import OpenAIEmbedder
    from alc.adapters.llm import OpenAIAgentModel, OpenAIClassifier, openai_problem
    from alc.adapters.order_history import HttpOrderHistory
    from alc.adapters.sendgrid import SendGridMailSender
    from alc.adapters.zentek_connect import ZentekConnectReader
    from alc.agent.checkpoint import open_pooled_checkpointer
    from alc.agent.graph import AgentDeps, OrderDraftSteps, build_graph
    from alc.agent.service import ConversationAgent
    from alc.config import get_settings
    from alc.db.conversations import SqlConversationStore
    from alc.db.directory import SqlLocationDirectory
    from alc.db.knowledge import SqlEmbeddingHealth, SqlKnowledgeStore
    from alc.db.llm_usage import SqlAppSettings, SqlUsageStore
    from alc.db.repositories import SqlMailStore, SqlStatusStore
    from alc.db.session import make_engine, make_sessionmaker
    from alc.domain.burst import StandInClassifier
    from alc.knowledge import KnowledgeBase
    from alc.llm_prices import load_prices
    from alc.llm_usage import LlmMeter
    from alc.queue import JetStreamQueue
    from alc.runtime import (
        STOPPED,
        STOPPING,
        WAITING_FOR_QUEUE,
        Health,
        instance_name,
        run_heartbeat,
        stop_event,
    )
    from alc.status.refusals import report_configuration, run_configuration_reports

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

    async def announce_stopping() -> None:
        await stop.wait()
        health.set("unknown", STOPPING)
        try:
            await status.report(c.WORKER, instance, "unknown", STOPPING, ok=False)
        except Exception as exc:  # informational only
            log.warning("stopping_report_failed", error=type(exc).__name__)

    announcer = asyncio.create_task(announce_stopping())
    queue = JetStreamQueue(settings.nats_url)
    mails = SqlMailStore(sessions)
    conversations = SqlConversationStore(sessions)
    meter = LlmMeter(
        usage=SqlUsageStore(sessions),
        settings=SqlAppSettings(sessions),
        prices=load_prices(settings.llm_prices_json),
    )
    history = HttpOrderHistory(
        url=settings.snowflake_api_url, api_key=settings.snowflake_api_key.get_secret_value()
    )
    sender = SendGridMailSender(
        api_key=settings.sendgrid_api_key.get_secret_value(),
        mail_from=settings.mail_from,
        allowlist=settings.mail_allowlist,
        reply_to=settings.graph_mailbox,
        status=status,
    )
    zentek = ZentekConnectReader(
        base_url=settings.zentek_connect_api_url,
        username=settings.zentek_connect_api_username,
        password=settings.zentek_connect_api_password.get_secret_value(),
        timeout_seconds=settings.zentek_connect_timeout_seconds,
    )
    knowledge = KnowledgeBase(
        store=SqlKnowledgeStore(sessions),
        embedder=OpenAIEmbedder.from_settings(settings, meter=meter),
        status=status,
        min_similarity=settings.knowledge_min_similarity,
        health=SqlEmbeddingHealth(sessions),
    )
    embedding = asyncio.create_task(knowledge.run_embedding(stop))
    jobs = None
    configuration = None
    try:
        if not await queue.connect_with_retry(stop, on_waiting=lambda _: liveness.touch(alive)):
            return
        # Configuration refusals (OPENAI_BASE_URL or Zentek Connect URL without https, a
        # SendGrid allowlist that refuses every reply), now and every hour, so they do
        # not expire from the Architecture page (alc.status.refusals).
        openai_reason = openai_problem(settings)
        configuration = asyncio.create_task(
            run_configuration_reports(
                stop,
                lambda: report_configuration(
                    status, openai_reason=openai_reason, sender=sender, zentek=zentek
                ),
            )
        )
        # Feedback Case pseudonymisation and Benchmark runs (alc.jobs), beside the mail loop.
        from alc.candidates import RecordingAgent, RecordingDirectory
        from alc.db.feedback import SqlFeedbackStore
        from alc.jobs import build_jobs

        jobs = asyncio.create_task(
            build_jobs(sessions=sessions, settings=settings, meter=meter, status=status).run(
                queue, stop
            )
        )
        async with open_pooled_checkpointer(settings.database_url) as checkpointer:
            steps = OrderDraftSteps(
                AgentDeps(
                    store=conversations,
                    mails=mails,
                    # records the Customers and Locations the agent saw (Feedback Cases)
                    directory=RecordingDirectory(
                        SqlLocationDirectory(sessions), SqlFeedbackStore(sessions)
                    ),
                    history=history,
                    model=OpenAIAgentModel.from_settings(settings, meter=meter),
                    sender=sender,
                    zentek=zentek,
                    status=status,
                    knowledge=knowledge,
                )
            )
            agent = RecordingAgent(
                ConversationAgent(
                    store=conversations,
                    mails=mails,
                    graph=build_graph(steps, checkpointer),
                    status=status,
                    max_attempts=settings.agent_max_attempts,
                    steps=steps,
                ),
                mails,
            )
            health.set("online", "Heartbeat")
            worker = Worker(
                store=mails,
                classifier=OpenAIClassifier.from_settings(settings, meter=meter),
                status=status,
                instance=instance,
                max_attempts=settings.classify_max_attempts,
                conversations=conversations,
                agent=agent,
                start_max_age=timedelta(days=settings.conversation_start_max_age_days),
                knowledge=knowledge,
                stand_in=StandInClassifier(
                    settings.burst_stand_in_min_seconds, settings.burst_stand_in_max_seconds
                ),
            )
            await queue.consume(worker.handle, stop, on_tick=lambda: liveness.touch(alive))
    finally:
        stop.set()
        await heartbeat
        await embedding
        await announcer
        if configuration is not None:
            await configuration
        if jobs is not None:
            jobs.cancel()  # a Benchmark run in progress goes back to queued for another worker
            with contextlib.suppress(BaseException):
                await jobs
        await queue.close()
        await history.aclose()
        await sender.aclose()
        await zentek.aclose()
        try:
            await status.report(c.WORKER, instance, "offline", STOPPED, ok=False)
        except Exception as exc:  # informational only
            log.warning("stopped_report_failed", error=type(exc).__name__)
        await engine.dispose()
        log.info("worker_stopped")


def main() -> None:
    from alc.logging import configure_logging

    configure_logging("worker")
    asyncio.run(_run())


if __name__ == "__main__":
    main()
