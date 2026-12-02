"""Advances a Conversation's Order Draft loop for one Inbound Mail.

Called by the worker for every mail that belongs to a Conversation (the New Order
Request that started it, and every Sender reply attached by its thread token). Under a
per-Conversation advisory lock it claims the mail (one attempt counted per claim), runs
the graph until it parks or ends, and marks the mail handled. A mail already handled
(a redelivery) is acked without running anything, so no reply is sent twice.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta

from langgraph.types import Command

from alc.adapters.llm import LLMError, LLMUnavailable
from alc.agent.graph import RUN_ID, RUN_TRIGGER, ReplyNotSent
from alc.domain.orders import FINAL_STATES, DraftState, HandOverReason
from alc.llm_usage import BUDGET_RETRY, BudgetExceeded
from alc.logging import get_logger
from alc.queue import Ack, Nak, Outcome
from alc.status import components as c

log = get_logger(__name__)

BACKOFF_SECONDS = (10, 30, 60, 120)
BUSY_RETRY_SECONDS = 5
CLAIM_TTL = timedelta(minutes=5)
RELEASE_LEAD = timedelta(seconds=1)


def thread_config(conversation_id: uuid.UUID) -> dict:
    return {"configurable": {"thread_id": str(conversation_id)}}


class ConversationAgent:
    def __init__(
        self,
        *,
        store,
        mails,
        graph,
        status,
        max_attempts: int = 5,
        claim_ttl: timedelta = CLAIM_TTL,
        steps=None,
    ) -> None:
        self._steps = steps  # OrderDraftSteps: tells the Sender when the agent gives up
        self._store = store
        self._mails = mails
        self._graph = graph
        self._status = status
        self._max_attempts = max_attempts
        self._claim_ttl = claim_ttl

    async def advance(self, mail_id: uuid.UUID) -> Outcome:
        mail = await self._mails.get(mail_id)
        if mail is None or mail.conversation_id is None or mail.agent_handled_at is not None:
            return Ack()
        conversation_id = mail.conversation_id
        async with self._store.lock(conversation_id) as locked:
            if not locked:
                log.info("conversation_busy", conversation_id=str(conversation_id))
                return Nak(delay=BUSY_RETRY_SECONDS)
            claimed = await self._store.claim_agent(mail_id, self._max_attempts, self._claim_ttl)
            if claimed is None:
                current = await self._mails.get(mail_id)
                if (
                    current is not None
                    and current.agent_handled_at is None
                    and current.agent_attempts >= self._max_attempts
                ):
                    # Every attempt ended without reaching the handler below (the worker
                    # was killed each time): flag the draft instead of leaving it silent.
                    return await self._give_up(
                        conversation_id, mail_id, current.agent_attempts, None
                    )
                log.info("agent_claim_skipped", inbound_mail_id=str(mail_id))
                return Ack()
            RUN_ID.set(uuid.uuid4())
            RUN_TRIGGER.set(
                "retry"
                if claimed.agent_attempts > 1
                else ("simulated_reply" if mail.simulated else "sender_reply")
            )
            try:
                await self._run(conversation_id, mail_id)
            except (KeyboardInterrupt, SystemExit, asyncio.CancelledError):
                # Shutting down: free the claim for the next worker, then stop.
                await self._store.release_agent(mail_id, self._claim_ttl, timedelta(0))
                raise
            except BudgetExceeded:
                # The daily budget is used up: no attempt is counted, nothing is flagged;
                # the sweep brings the mail back and the run continues where it stopped.
                await self._store.defer_agent(mail_id, self._claim_ttl, BUDGET_RETRY)
                log.info("agent_paused", inbound_mail_id=str(mail_id), reason="budget")
                return Ack()
            except Exception as exc:
                if isinstance(exc, LLMUnavailable):
                    await self._status.report(
                        c.OPENAI, c.SINGLETON, "offline", f"Last call failed ({exc})", ok=False
                    )
                elif not isinstance(exc, LLMError | ReplyNotSent):
                    log.warning(
                        "agent_run_failed",
                        inbound_mail_id=str(mail_id),
                        error=type(exc).__name__,
                    )
                return await self._retry_later(
                    conversation_id, mail_id, claimed.agent_attempts, exc
                )
            await self._store.mark_handled(mail_id)
            return Ack()

    async def _run(self, conversation_id: uuid.UUID, mail_id: uuid.UUID) -> None:
        config = thread_config(conversation_id)
        mail = str(mail_id)
        for _ in range(3):
            snapshot = await self._graph.aget_state(config)
            if not snapshot.values:
                if (await self._store.draft(conversation_id)).state in FINAL_STATES:
                    log.info("conversation_finished", conversation_id=str(conversation_id))
                    return
                if RUN_TRIGGER.get() != "retry":
                    RUN_TRIGGER.set("new_mail")
                state = {
                    "conversation_id": str(conversation_id),
                    "mail_id": mail,
                    "hints": {},
                    "consumed": [mail],
                }
                await self._graph.ainvoke(state, config)
                return
            consumed = snapshot.values.get("consumed", [])
            if not snapshot.next:
                log.info("conversation_finished", conversation_id=str(conversation_id))
                return
            if snapshot.interrupts:
                if mail in consumed:
                    return  # taken in already; the graph parked again since
                if (await self._store.draft(conversation_id)).state in FINAL_STATES:
                    # Ended outside the graph (given up): nothing to resume.
                    log.info("conversation_finished", conversation_id=str(conversation_id))
                    return
                await self._graph.ainvoke(Command(resume={"mail_id": mail}), config)
                return
            # An earlier run stopped between nodes or inside one (a crash): finish it
            # first, even when the Draft State is final already, so a reply that was not
            # sent yet (e.g. the confirmation after Confirmed) still goes out (S6).
            trigger = RUN_TRIGGER.set("retry")
            await self._graph.ainvoke(None, config)
            RUN_TRIGGER.reset(trigger)

    async def _retry_later(
        self, conversation_id: uuid.UUID, mail_id: uuid.UUID, attempt: int, exc: Exception
    ) -> Outcome:
        if attempt >= self._max_attempts:
            return await self._give_up(conversation_id, mail_id, attempt, exc)
        delay = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS)) - 1]
        retry_in = max(timedelta(0), timedelta(seconds=delay) - RELEASE_LEAD)
        await self._store.release_agent(mail_id, self._claim_ttl, retry_in)
        log.warning(
            "agent_step_failed",
            inbound_mail_id=str(mail_id),
            retry_in=delay,
            kind=type(exc).__name__,
        )
        return Nak(delay=delay)

    async def _give_up(
        self,
        conversation_id: uuid.UUID,
        mail_id: uuid.UUID,
        attempt: int,
        exc: Exception | None,
    ) -> Outcome:
        """After the last attempt the Order Draft goes to a person (S7), whatever failed."""
        if isinstance(exc, LLMError):
            why, notify = HandOverReason.MODEL_UNAVAILABLE, False
        else:
            why = HandOverReason.PROCESSING_FAILED
            # No reply when sending replies is the thing that keeps failing.
            notify = self._steps is not None and not isinstance(exc, ReplyNotSent)
        if self._steps is not None:
            await self._steps.give_up(conversation_id, mail_id, why, notify)
        else:
            draft = await self._store.draft(conversation_id)
            if draft.state not in FINAL_STATES:
                await self._store.update_draft(
                    draft.id,
                    state=DraftState.HANDED_TO_HUMAN,
                    awaiting_since=None,
                    handed_over_reason=why.value,
                )
        await self._store.mark_handled(mail_id)
        log.error(
            "agent_gave_up",
            inbound_mail_id=str(mail_id),
            attempts=attempt,
            reason=why.value,
            kind=type(exc).__name__ if exc else "attempts_used_up",
        )
        return Ack()
