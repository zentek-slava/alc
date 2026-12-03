"""Sending one Agent Reply at most once: record it, hand it over, record the outcome.

Used by the Order Draft loop (alc.agent.graph) and by the scheduler's timer pass
(alc.timers), so every Agent Reply follows the same record-before-send rule:

- The reply is recorded as `sending` before it is handed to the mail adapter (whose
  allowlist guard applies, ADR-0004) and gets the provider's outcome afterwards.
- A later run that finds it still `sending` (the process stopped in between) cannot know
  whether it left, so it is never sent again: it becomes `unconfirmed`. So does a reply
  whose request was cut off after it may have left (the adapter answers `unconfirmed`
  for a read or write timeout or a dropped connection; only a failed connection is
  `failed`).
- A reply that `failed` or was `refused` did not leave. The agent sends it again on its
  next attempt (same row, `retry_failed=True`); the timer pass does not (its reminder
  is a courtesy and the failure stays visible).
- One reply of a kind per answered Inbound Mail (the database's unique index), so a
  redelivered mail or a second scheduler cannot send it twice.
"""

from __future__ import annotations

import uuid

from alc.adapters.sendgrid import OutgoingReply
from alc.domain.orders import ReplyKind, ReplyState
from alc.domain.replies import ReplyDraft
from alc.logging import get_logger

log = get_logger(__name__)


async def send_reply_once(
    store,
    sender,
    conversation_id: uuid.UUID,
    mail_id: uuid.UUID,
    draft: ReplyDraft,
    *,
    summary_hash: str | None = None,
    retry_failed: bool = True,
    actor: str = "agent",
) -> ReplyState:
    """Send `draft` answering `mail_id`, at most once per kind. Returns its state."""
    kind = ReplyKind(draft.kind)
    existing = await store.reply_for(mail_id, kind)
    row = None
    if existing is not None:
        if existing.state == ReplyState.SENDING:
            await store.mark_reply_unconfirmed(existing.id, actor=actor)
            log.warning(
                "agent_reply_unconfirmed", conversation_id=str(conversation_id), kind=kind.value
            )
            return ReplyState.UNCONFIRMED
        retryable = existing.state in (ReplyState.FAILED, ReplyState.REFUSED)
        if not retryable or not retry_failed:
            log.info("agent_reply_exists", conversation_id=str(conversation_id), kind=kind.value)
            return existing.state
        row = await store.retry_reply(
            existing.id, subject=draft.subject, body_text=draft.body, summary_hash=summary_hash
        )
        if row is None:  # settled meanwhile by another run
            return (await store.reply_for(mail_id, kind)).state
    intended = await store.sender_address(conversation_id)
    if row is None:
        row = await store.record_reply(
            conversation_id,
            mail_id,
            kind,
            state=ReplyState.SENDING,
            intended_recipient=intended,
            actual_recipient=None,
            subject=draft.subject,
            body_text=draft.body,
            provider_message_id=None,
            summary_hash=summary_hash,
            actor=actor,
        )
        if row is None:  # recorded meanwhile by another run
            return (await store.reply_for(mail_id, kind)).state
    result = await sender.send(OutgoingReply(intended, draft.subject, draft.body))
    await store.finish_reply(
        row.id,
        state=ReplyState(result.state),
        actual_recipient=result.actual_recipient,
        subject=result.subject,
        body_text=result.body_text,
        provider_message_id=result.provider_message_id,
        actor=actor,
    )
    log.info(
        "agent_reply", conversation_id=str(conversation_id), kind=kind.value, state=result.state
    )
    return ReplyState(result.state)
