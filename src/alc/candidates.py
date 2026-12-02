"""Records which Customers and Locations the agent saw for a Conversation.

A Feedback Case about Customer Resolution names the right Customer and Location from
the candidates the agent saw, and its Benchmark replay serves directory lookups from a
snapshot of exactly those. The Order Draft loop itself is unchanged: the worker wraps
the Location directory and the agent, and every search result and looked-up Location
during one agent turn is recorded for that turn's Conversation (ids and the score only,
deleted with the Conversation). Recording never blocks the agent.
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar

from alc.logging import get_logger

log = get_logger(__name__)

current_conversation: ContextVar[uuid.UUID | None] = ContextVar(
    "alc_current_conversation", default=None
)


class RecordingDirectory:
    """A LocationDirectory that also records what the agent saw (see module docstring)."""

    def __init__(self, inner, feedback) -> None:
        self._inner = inner
        self._feedback = feedback

    def __getattr__(self, name: str):
        return getattr(self._inner, name)

    async def _record(self, seen) -> None:
        conversation_id = current_conversation.get()
        if conversation_id is None:
            return
        try:
            await self._feedback.record_candidates(conversation_id, seen)
        except Exception as exc:  # informational only
            log.warning("candidates_not_recorded", error=type(exc).__name__)

    async def search(self, *args, **kwargs):
        candidates = await self._inner.search(*args, **kwargs)
        await self._record([(c.customer_number, c.location_id, c.score) for c in candidates])
        return candidates

    async def location_entries(self, customer_number, location_id):
        entries = await self._inner.location_entries(customer_number, location_id)
        if entries:
            await self._record([(customer_number, location_id, None)])
        return entries


class RecordingAgent:
    """Runs the agent's turn for a mail with that mail's Conversation as the current one."""

    def __init__(self, inner, mails) -> None:
        self._inner = inner
        self._mails = mails

    async def advance(self, mail_id: uuid.UUID):
        mail = await self._mails.get(mail_id)
        token = current_conversation.set(mail.conversation_id if mail else None)
        try:
            return await self._inner.advance(mail_id)
        finally:
            current_conversation.reset(token)
