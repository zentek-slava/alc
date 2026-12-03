"""PostgreSQL Conversations, Order Drafts, Agent Replies and Outbound Requests.

Every Draft State change, Agent Reply and Outbound Request writes an audit row in the
same transaction, with ids and states only (checklist A7, B3).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, exists, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import aliased

from alc.db.models import (
    AgentReplyRow,
    AgentStepRow,
    AuditLogRow,
    ConversationRow,
    InboundMailRow,
    OrderDraftRow,
    OutboundRequestRow,
)
from alc.db.repositories import _to_domain as _mail_to_domain
from alc.domain import Category, InboundMail
from alc.domain.orders import (
    FINAL_STATES,
    NEEDS_A_PERSON,
    SUMMARY_REPLY_KINDS,
    TIMER_REPLY_KINDS,
    AgentReply,
    Conversation,
    DraftIsFinal,
    DraftState,
    OrderDraft,
    OutboundMode,
    OutboundRequest,
    OutboundState,
    OutboundTarget,
    ReplyKind,
    ReplyState,
    new_thread_token,
)
from alc.domain.timers import WAITING_STATES

_DRAFT_FIELDS = {f.name for f in fields(OrderDraft)} - {"id", "conversation_id", "state"}
INBOX_VIEWS = ("all", "needs-person", "waiting", "confirmed")
_FINAL_VALUES = {s.value for s in FINAL_STATES}


def _conversation(row: ConversationRow) -> Conversation:
    return Conversation(row.id, row.thread_token, row.created_at, row.last_activity_at)


def _draft(row: OrderDraftRow) -> OrderDraft:
    return OrderDraft(
        id=row.id,
        conversation_id=row.conversation_id,
        state=DraftState(row.state),
        **{name: getattr(row, name) for name in _DRAFT_FIELDS},
    )


def _reply(row: AgentReplyRow) -> AgentReply:
    return AgentReply(
        id=row.id,
        conversation_id=row.conversation_id,
        inbound_mail_id=row.inbound_mail_id,
        kind=ReplyKind(row.kind),
        intended_recipient=row.intended_recipient,
        actual_recipient=row.actual_recipient,
        subject=row.subject,
        body_text=row.body_text,
        provider_message_id=row.provider_message_id,
        state=ReplyState(row.state),
        created_at=row.created_at,
        summary_hash=row.summary_hash,
    )


def _outbound(row: OutboundRequestRow, conversation_id, token) -> OutboundRequest:
    return OutboundRequest(
        id=row.id,
        order_draft_id=row.order_draft_id,
        conversation_id=conversation_id,
        thread_token=token,
        target=OutboundTarget(row.target),
        mode=OutboundMode(row.mode),
        payload=row.payload,
        created_at=row.created_at,
        external_id=row.external_id,
        state=OutboundState(row.state),
        attempts=row.attempts,
        next_attempt_at=row.next_attempt_at,
        last_error=row.last_error,
    )


def unconfirmed_wait(conversation_id):
    """The Order Draft is not final and waits on a reply that may not have left: the
    Conversation's latest reply is `unconfirmed` (review 7). A person checks whether
    the Sender got it. `OrderDraftRow` must be in the query, joined to the Conversation."""
    latest = (
        select(AgentReplyRow.state)
        .where(AgentReplyRow.conversation_id == conversation_id)
        .order_by(AgentReplyRow.created_at.desc(), AgentReplyRow.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    return and_(
        OrderDraftRow.state.not_in([s.value for s in FINAL_STATES]),
        latest == ReplyState.UNCONFIRMED.value,
    )


def needs_a_person(conversation_id):
    """The one definition of the Inbox's "Needs a person": the Order Draft is Handed to
    Human or Stalled, or it waits on an unconfirmed reply. The view's rows, its summary
    and the navigation tree's count all use it. Failed or unconfirmed Salesforce Cases
    belong to Stalled Order Drafts and are covered by the state. NULL without a draft."""
    return or_(
        OrderDraftRow.state.in_([s.value for s in NEEDS_A_PERSON]),
        unconfirmed_wait(conversation_id),
    )


def _audit(actor: str, action: str, subject_type: str, subject_id, detail: dict) -> AuditLogRow:
    return AuditLogRow(
        actor=actor,
        action=action,
        subject_type=subject_type,
        subject_id=str(subject_id),
        detail=detail,
    )


def _event(row: AuditLogRow) -> ConversationEvent:
    kind = "stalled" if row.action == "draft_state" else row.action
    return ConversationEvent(row.at, kind, dict(row.detail or {}))


def _outbound_audit(actor: str, row: OutboundRequestRow, action: str = "outbound_request"):
    return _audit(
        actor,
        action,
        "outbound_request",
        row.id,
        {
            "order_draft_id": str(row.order_draft_id),
            "target": row.target,
            "mode": row.mode,
            "state": row.state,
            "attempts": row.attempts,
        },
    )


@dataclass(frozen=True)
class InboxRow:
    mail: InboundMail
    draft_state: DraftState | None
    thread_token: str | None
    follows_token: str | None = None  # the finished Conversation this mail follows
    needs_a_person: bool = False  # listed under "Needs a person" (needs_a_person below)


@dataclass(frozen=True)
class ConversationEvent:
    """Something that happened to a Conversation besides its mails, from the audit log:
    `stalled` (the Order Draft became Stalled) or `time_skipped` (dev tool)."""

    at: datetime
    kind: str
    detail: dict


@dataclass(frozen=True)
class ConversationView:
    conversation: Conversation
    draft: OrderDraft
    mails: list[InboundMail]
    replies: list[AgentReply]
    outbound: list[OutboundRequest]
    events: list[ConversationEvent] = field(default_factory=list)


@dataclass(frozen=True)
class SentReplyRow:
    reply: AgentReply
    thread_token: str


def _sender_query(conversation_id: uuid.UUID):
    return (
        select(InboundMailRow.sender_address)
        .where(InboundMailRow.conversation_id == conversation_id)
        .order_by(InboundMailRow.simulated, InboundMailRow.received_at, InboundMailRow.created_at)
        .limit(1)
    )


def _final_write(name: str, current: Any, new: Any) -> bool:
    """Whether writing `new` changes a final draft. Writing what it holds, and clearing
    `awaiting_since` (a final draft never waits), are no change. The end-reply path
    writes nothing after the transition: what an end needs (confirmed_at,
    handed_over_reason, awaiting_since) goes in the same update as its Draft State."""
    if name == "awaiting_since" and new is None:
        return False
    return new != current


class SqlConversationStore:
    def __init__(self, sessions: async_sessionmaker, classify_max_attempts: int = 5) -> None:
        self._sessions = sessions
        # CLASSIFY_MAX_ATTEMPTS: a token mail with no attempt left is no longer pending.
        self._classify_max_attempts = classify_max_attempts

    # --- the worker's side ---------------------------------------------------------

    async def by_token(self, token: str) -> Conversation | None:
        async with self._sessions() as s:
            row = await s.scalar(
                select(ConversationRow).where(ConversationRow.thread_token == token)
            )
            return _conversation(row) if row else None

    async def get(self, conversation_id: uuid.UUID) -> Conversation | None:
        async with self._sessions() as s:
            row = await s.get(ConversationRow, conversation_id)
            return _conversation(row) if row else None

    async def attach_mail(self, mail_id: uuid.UUID, conversation_id: uuid.UUID) -> bool:
        """Attach a reply to its Conversation (only an unattached, uncategorised mail, and
        only while the Order Draft is not final). The draft row is locked first, so an
        attach and the timer pass's stall (which checks for pending mail under the same
        lock) cannot both happen: a mail never lands on a draft that just ended."""
        async with self._sessions.begin() as s:
            state = await s.scalar(
                select(OrderDraftRow.state)
                .where(OrderDraftRow.conversation_id == conversation_id)
                .with_for_update()
            )
            if state is None or state in _FINAL_VALUES:
                return False
            result = await s.execute(
                update(InboundMailRow)
                .where(
                    InboundMailRow.id == mail_id,
                    InboundMailRow.conversation_id.is_(None),
                    InboundMailRow.category.is_(None),
                )
                .values(conversation_id=conversation_id)
            )
            if not result.rowcount:
                return False
            await s.execute(
                update(ConversationRow)
                .where(ConversationRow.id == conversation_id)
                .values(last_activity_at=func.now())
            )
            s.add(
                _audit(
                    "agent",
                    "mail_attached",
                    "conversation",
                    conversation_id,
                    {"inbound_mail_id": str(mail_id)},
                )
            )
            return True

    async def start_for_mail(self, mail_id: uuid.UUID) -> Conversation | None:
        """Start the Conversation and Order Draft of a New Order Request (idempotent)."""
        for _ in range(5):  # a thread-token collision is retried with a new token
            try:
                async with self._sessions.begin() as s:
                    mail = await s.get(InboundMailRow, mail_id, with_for_update=True)
                    if mail is None:
                        return None
                    if mail.conversation_id is not None:
                        row = await s.get(ConversationRow, mail.conversation_id)
                        return _conversation(row)
                    conversation = ConversationRow(id=uuid.uuid4(), thread_token=new_thread_token())
                    s.add(conversation)
                    await s.flush()
                    draft = OrderDraftRow(
                        id=uuid.uuid4(),
                        conversation_id=conversation.id,
                        state=DraftState.RESOLVING_CUSTOMER.value,
                    )
                    s.add(draft)
                    mail.conversation_id = conversation.id
                    s.add(
                        _audit(
                            "agent",
                            "conversation_started",
                            "conversation",
                            conversation.id,
                            {"inbound_mail_id": str(mail_id)},
                        )
                    )
                    s.add(
                        _audit(
                            "agent",
                            "draft_state",
                            "order_draft",
                            draft.id,
                            {"from": None, "to": DraftState.RESOLVING_CUSTOMER.value},
                        )
                    )
                    await s.flush()
                    await s.refresh(conversation)
                    return _conversation(conversation)
            except IntegrityError:
                continue
        raise RuntimeError("could not allocate a thread token")

    async def draft(self, conversation_id: uuid.UUID) -> OrderDraft:
        async with self._sessions() as s:
            row = await s.scalar(
                select(OrderDraftRow).where(OrderDraftRow.conversation_id == conversation_id)
            )
            return _draft(row)

    async def sender_address(self, conversation_id: uuid.UUID) -> str | None:
        """The Sender: the address of the Conversation's first real Inbound Mail (of its
        first simulated one only when it has no real one)."""
        async with self._sessions() as s:
            return await s.scalar(_sender_query(conversation_id))

    async def update_draft(
        self,
        draft_id: uuid.UUID,
        *,
        state: DraftState | None = None,
        actor: str = "agent",
        **values,
    ) -> OrderDraft:
        unknown = set(values) - _DRAFT_FIELDS
        if unknown:
            raise ValueError(f"unknown Order Draft fields: {sorted(unknown)}")
        async with self._sessions.begin() as s:
            row = await s.get(OrderDraftRow, draft_id, with_for_update=True)
            if row.state in _FINAL_VALUES and (
                (state is not None and state.value != row.state)
                or any(_final_write(name, getattr(row, name), v) for name, v in values.items())
            ):
                # A final draft is never changed (its Draft State nor any field); nothing
                # is written or audited. The database refuses it too (migration 0016).
                raise DraftIsFinal(row.state)
            for name, value in values.items():
                setattr(row, name, value)
            changed = state is not None and row.state != state.value
            if changed:
                s.add(
                    _audit(
                        actor,
                        "draft_state",
                        "order_draft",
                        draft_id,
                        {"from": row.state, "to": state.value},
                    )
                )
                row.state = state.value
            row.updated_at = func.now()
            # A finished draft is no new activity: retention counts from when it ended.
            if changed or row.state not in _FINAL_VALUES:
                await s.execute(
                    update(ConversationRow)
                    .where(ConversationRow.id == row.conversation_id)
                    .values(last_activity_at=func.now())
                )
            await s.flush()
            await s.refresh(row)
            return _draft(row)

    async def record_step(self, conversation_id: uuid.UUID, **values) -> None:
        """Add a row to the step log (alc.agent.graph._record_step)."""
        async with self._sessions.begin() as s:
            s.add(AgentStepRow(conversation_id=conversation_id, **values))

    async def reply_count(
        self,
        conversation_id: uuid.UUID,
        kind: ReplyKind,
        *,
        exclude_mail: uuid.UUID | None = None,
        summary_hash: str | None = None,
    ) -> int:
        """Agent Replies of a kind in the Conversation (the loop's round counters)."""
        stmt = select(func.count()).where(
            AgentReplyRow.conversation_id == conversation_id, AgentReplyRow.kind == kind.value
        )
        if exclude_mail is not None:
            stmt = stmt.where(
                or_(
                    AgentReplyRow.inbound_mail_id.is_(None),
                    AgentReplyRow.inbound_mail_id != exclude_mail,
                )
            )
        if summary_hash is not None:
            stmt = stmt.where(AgentReplyRow.summary_hash == summary_hash)
        async with self._sessions() as s:
            return await s.scalar(stmt) or 0

    async def summary_confirmable(
        self, conversation_id: uuid.UUID, summary_hash: str, before
    ) -> bool:
        """Whether a summary of exactly these fields left (`sent`) before `before`: the
        confirmation request, or the timer pass's reminder or re-sent summary, which
        show the same summary."""
        async with self._sessions() as s:
            found = await s.scalar(
                select(AgentReplyRow.id)
                .where(
                    AgentReplyRow.conversation_id == conversation_id,
                    AgentReplyRow.kind.in_([k.value for k in SUMMARY_REPLY_KINDS]),
                    AgentReplyRow.state == ReplyState.SENT.value,
                    AgentReplyRow.summary_hash == summary_hash,
                    AgentReplyRow.created_at < before,
                )
                .limit(1)
            )
            return found is not None

    async def retry_reply(
        self,
        reply_id: uuid.UUID,
        *,
        subject: str,
        body_text: str,
        summary_hash: str | None = None,
    ) -> AgentReply | None:
        """Send a `failed` or `refused` reply again: the same row goes back to `sending`
        with today's text. None when it is in any other state."""
        async with self._sessions.begin() as s:
            row = await s.scalar(
                select(AgentReplyRow)
                .where(
                    AgentReplyRow.id == reply_id,
                    AgentReplyRow.state.in_([ReplyState.FAILED.value, ReplyState.REFUSED.value]),
                )
                .with_for_update()
            )
            if row is None:
                return None
            previous = row.state
            row.state = ReplyState.SENDING.value
            row.subject = subject
            row.body_text = body_text
            row.summary_hash = summary_hash
            row.actual_recipient = None
            row.provider_message_id = None
            row.created_at = func.now()
            s.add(
                _audit(
                    "agent",
                    "agent_reply_retry",
                    "agent_reply",
                    row.id,
                    {
                        "conversation_id": str(row.conversation_id),
                        "kind": row.kind,
                        "from": previous,
                    },
                )
            )
            await s.flush()
            await s.refresh(row)
            return _reply(row)

    async def mail_count(self, conversation_id: uuid.UUID) -> int:
        async with self._sessions() as s:
            return (
                await s.scalar(
                    select(func.count()).where(InboundMailRow.conversation_id == conversation_id)
                )
                or 0
            )

    async def participants(self, conversation_id: uuid.UUID) -> set[str]:
        """Addresses whose mail with the thread token counts as the Sender's reply: the
        Sender, and where its Agent Replies actually went (the test-mode redirect)."""
        async with self._sessions() as s:
            sender = await s.scalar(_sender_query(conversation_id))
            redirected = await s.scalars(
                select(AgentReplyRow.actual_recipient)
                .where(
                    AgentReplyRow.conversation_id == conversation_id,
                    AgentReplyRow.actual_recipient.is_not(None),
                )
                .distinct()
            )
            found = {sender, *redirected}
        return {a.strip().lower() for a in found if a}

    @staticmethod
    def _other_pending(conversation_id: uuid.UUID, mail_id: uuid.UUID):
        """Other attached mails of the Conversation not handled yet, and this mail's
        received time (a scalar subquery)."""
        this = (
            select(InboundMailRow.received_at).where(InboundMailRow.id == mail_id).scalar_subquery()
        )
        pending = and_(
            InboundMailRow.conversation_id == conversation_id,
            InboundMailRow.id != mail_id,
            InboundMailRow.agent_handled_at.is_(None),
        )
        return this, pending

    async def later_mail_pending(self, conversation_id: uuid.UUID, mail_id: uuid.UUID) -> bool:
        """Whether a mail of this Conversation received after `mail_id` is attached and
        not processed yet (it has the last word; alc.agent.graph)."""
        this, pending = self._other_pending(conversation_id, mail_id)
        async with self._sessions() as s:
            return bool(
                await s.scalar(select(exists().where(pending, InboundMailRow.received_at > this)))
            )

    async def earlier_mail_pending(
        self, conversation_id: uuid.UUID, mail_id: uuid.UUID, max_attempts: int
    ) -> bool:
        """Whether a mail of this Conversation received before `mail_id` is still to be
        processed (attempts left): mails are taken in received order."""
        this, pending = self._other_pending(conversation_id, mail_id)
        async with self._sessions() as s:
            return bool(
                await s.scalar(
                    select(
                        exists().where(
                            pending,
                            InboundMailRow.received_at < this,
                            InboundMailRow.agent_attempts < max_attempts,
                        )
                    )
                )
            )

    async def detach_follow_up(self, mail_id: uuid.UUID, conversation_id: uuid.UUID) -> bool:
        """A Sender reply attached to a Conversation whose graph ended before taking it
        in: detached and linked as "follows", so the worker classifies it like a new
        mail. Only an uncategorised, unhandled reply of this Conversation (audited)."""
        async with self._sessions.begin() as s:
            result = await s.execute(
                update(InboundMailRow)
                .where(
                    InboundMailRow.id == mail_id,
                    InboundMailRow.conversation_id == conversation_id,
                    InboundMailRow.category.is_(None),
                    InboundMailRow.agent_handled_at.is_(None),
                )
                .values(
                    conversation_id=None,
                    follows_conversation_id=conversation_id,
                    agent_claimed_at=None,
                )
            )
            if not result.rowcount:
                return False
            s.add(
                _audit(
                    "agent",
                    "mail_detached",
                    "conversation",
                    conversation_id,
                    {"inbound_mail_id": str(mail_id)},
                )
            )
            return True

    async def link_follow_up(self, mail_id: uuid.UUID, conversation_id: uuid.UUID) -> bool:
        """Link a new mail to the finished Conversation whose token it carries (once)."""
        async with self._sessions.begin() as s:
            result = await s.execute(
                update(InboundMailRow)
                .where(
                    InboundMailRow.id == mail_id,
                    InboundMailRow.follows_conversation_id.is_(None),
                    InboundMailRow.conversation_id.is_(None),
                )
                .values(follows_conversation_id=conversation_id)
            )
            if not result.rowcount:
                return False
            s.add(
                _audit(
                    "agent",
                    "mail_follows",
                    "conversation",
                    conversation_id,
                    {"inbound_mail_id": str(mail_id)},
                )
            )
            return True

    async def record_token_mismatch(self, mail_id: uuid.UUID, conversation_id: uuid.UUID) -> None:
        """A valid thread token from an address outside the Conversation (ids only)."""
        async with self._sessions.begin() as s:
            s.add(
                _audit(
                    "agent",
                    "token_sender_mismatch",
                    "conversation",
                    conversation_id,
                    {"inbound_mail_id": str(mail_id)},
                )
            )

    async def reply_exists(self, inbound_mail_id: uuid.UUID, kind: ReplyKind) -> bool:
        async with self._sessions() as s:
            found = await s.scalar(
                select(AgentReplyRow.id).where(
                    AgentReplyRow.inbound_mail_id == inbound_mail_id,
                    AgentReplyRow.kind == kind.value,
                )
            )
            return found is not None

    async def record_reply(
        self,
        conversation_id: uuid.UUID,
        inbound_mail_id: uuid.UUID | None,
        kind: ReplyKind,
        *,
        state: ReplyState,
        intended_recipient: str | None,
        actual_recipient: str | None,
        subject: str,
        body_text: str,
        provider_message_id: str | None,
        summary_hash: str | None = None,
        actor: str = "agent",
    ) -> AgentReply | None:
        try:
            async with self._sessions.begin() as s:
                row = AgentReplyRow(
                    id=uuid.uuid4(),
                    conversation_id=conversation_id,
                    inbound_mail_id=inbound_mail_id,
                    kind=kind.value,
                    state=state.value,
                    intended_recipient=intended_recipient,
                    actual_recipient=actual_recipient,
                    subject=subject,
                    body_text=body_text,
                    provider_message_id=provider_message_id,
                    summary_hash=summary_hash,
                )
                s.add(row)
                s.add(
                    _audit(
                        actor,
                        "agent_reply",
                        "agent_reply",
                        row.id,
                        {
                            "conversation_id": str(conversation_id),
                            "kind": kind.value,
                            "state": state.value,
                        },
                    )
                )
                await s.flush()
                await s.refresh(row)
                return _reply(row)
        except IntegrityError:
            return None  # already recorded for this mail

    async def reply_for(self, inbound_mail_id: uuid.UUID, kind: ReplyKind) -> AgentReply | None:
        async with self._sessions() as s:
            row = await s.scalar(
                select(AgentReplyRow).where(
                    AgentReplyRow.inbound_mail_id == inbound_mail_id,
                    AgentReplyRow.kind == kind.value,
                )
            )
            return _reply(row) if row is not None else None

    async def finish_reply(
        self,
        reply_id: uuid.UUID,
        *,
        state: ReplyState,
        actual_recipient: str | None,
        subject: str,
        body_text: str,
        provider_message_id: str | None,
        actor: str = "agent",
    ) -> None:
        """Record the provider's outcome for a reply recorded as `sending`."""
        await self._settle_reply(
            reply_id,
            "agent_reply",
            actor,
            state=state.value,
            actual_recipient=actual_recipient,
            subject=subject,
            body_text=body_text,
            provider_message_id=provider_message_id,
        )

    async def mark_reply_unconfirmed(self, reply_id: uuid.UUID, actor: str = "agent") -> None:
        """A retry found the reply still `sending`: it may have left; it is not re-sent."""
        await self._settle_reply(
            reply_id, "agent_reply_unconfirmed", actor, state=ReplyState.UNCONFIRMED.value
        )

    async def _settle_reply(
        self, reply_id: uuid.UUID, action: str, actor: str = "agent", **values
    ) -> None:
        async with self._sessions.begin() as s:
            row = await s.scalar(
                select(AgentReplyRow)
                .where(
                    AgentReplyRow.id == reply_id,
                    AgentReplyRow.state == ReplyState.SENDING.value,
                )
                .with_for_update()
            )
            if row is None:
                return
            for name, value in values.items():
                setattr(row, name, value)
            s.add(
                _audit(
                    actor,
                    action,
                    "agent_reply",
                    row.id,
                    {
                        "conversation_id": str(row.conversation_id),
                        "kind": row.kind,
                        "state": row.state,
                    },
                )
            )

    async def record_outbound(
        self,
        draft_id: uuid.UUID,
        target: OutboundTarget,
        mode: OutboundMode,
        payload: dict[str, Any],
        *,
        external_id: str | None = None,
        actor: str = "agent",
    ) -> bool:
        """Record one Outbound Request per Order Draft and target. False if it exists."""
        try:
            async with self._sessions.begin() as s:
                row = OutboundRequestRow(
                    id=uuid.uuid4(),
                    order_draft_id=draft_id,
                    target=target.value,
                    mode=mode.value,
                    payload=payload,
                    external_id=external_id,
                )
                s.add(row)
                s.add(
                    _audit(
                        actor,
                        "outbound_request",
                        "outbound_request",
                        row.id,
                        {
                            "order_draft_id": str(draft_id),
                            "target": target.value,
                            "mode": mode.value,
                        },
                    )
                )
            return True
        except IntegrityError:
            return False

    async def claim_agent(
        self, mail_id: uuid.UUID, max_attempts: int, stale_after: timedelta
    ) -> InboundMail | None:
        stmt = (
            update(InboundMailRow)
            .where(
                InboundMailRow.id == mail_id,
                InboundMailRow.conversation_id.is_not(None),
                InboundMailRow.agent_handled_at.is_(None),
                InboundMailRow.agent_attempts < max_attempts,
                or_(
                    InboundMailRow.agent_claimed_at.is_(None),
                    InboundMailRow.agent_claimed_at < func.now() - stale_after,
                ),
            )
            .values(agent_claimed_at=func.now(), agent_attempts=InboundMailRow.agent_attempts + 1)
            .returning(InboundMailRow)
        )
        async with self._sessions.begin() as s:
            row = (await s.execute(stmt)).scalar_one_or_none()
            return _mail_to_domain(row) if row else None

    async def release_agent(
        self, mail_id: uuid.UUID, claim_ttl: timedelta, retry_in: timedelta
    ) -> None:
        async with self._sessions.begin() as s:
            await s.execute(
                update(InboundMailRow)
                .where(InboundMailRow.id == mail_id, InboundMailRow.agent_handled_at.is_(None))
                .values(agent_claimed_at=func.now() - claim_ttl + retry_in)
            )

    async def defer_agent(
        self, mail_id: uuid.UUID, claim_ttl: timedelta, retry_in: timedelta
    ) -> None:
        """Give back the attempt and keep the mail away from the sweep for `retry_in`
        (the daily language-model budget is used up)."""
        async with self._sessions.begin() as s:
            await s.execute(
                update(InboundMailRow)
                .where(InboundMailRow.id == mail_id, InboundMailRow.agent_handled_at.is_(None))
                .values(
                    agent_claimed_at=func.now() - claim_ttl + retry_in,
                    agent_attempts=func.greatest(InboundMailRow.agent_attempts - 1, 0),
                )
            )

    async def mark_handled(self, mail_id: uuid.UUID) -> None:
        async with self._sessions.begin() as s:
            await s.execute(
                update(InboundMailRow)
                .where(InboundMailRow.id == mail_id)
                .values(agent_handled_at=func.now(), agent_claimed_at=None)
            )

    @asynccontextmanager
    async def lock(self, conversation_id: uuid.UUID) -> AsyncIterator[bool]:
        """Per-Conversation advisory lock held on one connection; yields False if taken."""
        engine = self._sessions.kw["bind"]
        async with engine.connect() as conn:
            key = text("SELECT pg_try_advisory_lock(hashtextextended(:id, 7))")
            got = bool(await conn.scalar(key, {"id": str(conversation_id)}))
            await conn.commit()
            try:
                yield got
            finally:
                if got:
                    await conn.execute(
                        text("SELECT pg_advisory_unlock(hashtextextended(:id, 7))"),
                        {"id": str(conversation_id)},
                    )
                    await conn.commit()

    async def recoverable_agent_work(
        self,
        max_attempts: int,
        min_age: timedelta,
        stale_after: timedelta,
        start_max_age: timedelta,
        limit: int = 200,
    ) -> list[tuple[uuid.UUID, str]]:
        """Mails the Order Draft loop still has to handle, with a de-duplication suffix:
        replies and requests in a Conversation not handled yet, and New Order Requests
        (received within `start_max_age`) that have no Conversation yet."""
        async with self._sessions() as s:
            pending = await s.execute(
                select(InboundMailRow.id, InboundMailRow.agent_attempts)
                .where(
                    InboundMailRow.conversation_id.is_not(None),
                    InboundMailRow.agent_handled_at.is_(None),
                    InboundMailRow.agent_attempts < max_attempts,
                    or_(
                        InboundMailRow.agent_claimed_at.is_(None),
                        InboundMailRow.agent_claimed_at < func.now() - stale_after,
                    ),
                    InboundMailRow.created_at < func.now() - min_age,
                )
                .order_by(InboundMailRow.received_at)
                .limit(limit)
            )
            unstarted = await s.scalars(
                select(InboundMailRow.id)
                .where(
                    InboundMailRow.category == Category.NEW_ORDER_REQUEST.value,
                    InboundMailRow.conversation_id.is_(None),
                    # burst mail never starts a Conversation (alc.worker)
                    InboundMailRow.load_test.is_(False),
                    InboundMailRow.received_at > func.now() - start_max_age,
                    InboundMailRow.classified_at < func.now() - min_age,
                )
                .order_by(InboundMailRow.received_at)
                .limit(limit)
            )
            return [(i, f"a{n}") for i, n in pending] + [(i, "start") for i in unstarted]

    # --- the web's side ----------------------------------------------------------------

    async def unconfirmed_waits(self) -> int:
        """Conversations waiting on a reply that may not have left (Needs a person)."""
        async with self._sessions() as s:
            return await s.scalar(
                select(func.count())
                .select_from(OrderDraftRow)
                .where(unconfirmed_wait(OrderDraftRow.conversation_id))
            )

    async def inbox(self, view: str = "all", limit: int = 200) -> list[InboxRow]:
        followed = aliased(ConversationRow)
        needs = needs_a_person(ConversationRow.id)
        stmt = (
            select(
                InboundMailRow,
                OrderDraftRow.state,
                ConversationRow.thread_token,
                followed.thread_token,
                func.coalesce(needs, False),
            )
            .outerjoin(ConversationRow, ConversationRow.id == InboundMailRow.conversation_id)
            .outerjoin(OrderDraftRow, OrderDraftRow.conversation_id == ConversationRow.id)
            .outerjoin(followed, followed.id == InboundMailRow.follows_conversation_id)
            .order_by(InboundMailRow.received_at.desc())
            .limit(limit)
        )
        if view == "needs-person":
            stmt = stmt.where(needs)
        elif view == "waiting":
            stmt = stmt.where(
                OrderDraftRow.awaiting_since.is_not(None),
                OrderDraftRow.state.not_in([s.value for s in (*FINAL_STATES, DraftState.STALLED)]),
            )
        elif view == "confirmed":
            stmt = stmt.where(OrderDraftRow.state == DraftState.CONFIRMED.value)
        elif view == "conversations":  # the navigation tree's "Conversations"
            stmt = stmt.where(InboundMailRow.conversation_id.is_not(None))
        elif view.startswith("state-"):  # one Draft State, e.g. "state-awaiting-confirmation"
            stmt = stmt.where(func.lower(func.replace(OrderDraftRow.state, " ", "-")) == view[6:])
        async with self._sessions() as s:
            rows = await s.execute(stmt)
            return [
                InboxRow(
                    _mail_to_domain(mail),
                    DraftState(state) if state else None,
                    token,
                    follows,
                    bool(needs_person),
                )
                for mail, state, token, follows, needs_person in rows
            ]

    async def view(self, conversation_id: uuid.UUID) -> ConversationView | None:
        async with self._sessions() as s:
            conversation = await s.get(ConversationRow, conversation_id)
            if conversation is None:
                return None
            draft = await s.scalar(
                select(OrderDraftRow).where(OrderDraftRow.conversation_id == conversation_id)
            )
            mails = await s.scalars(
                select(InboundMailRow)
                .where(InboundMailRow.conversation_id == conversation_id)
                .order_by(InboundMailRow.received_at)
            )
            replies = await s.scalars(
                select(AgentReplyRow)
                .where(AgentReplyRow.conversation_id == conversation_id)
                .order_by(AgentReplyRow.created_at)
            )
            outbound = await s.scalars(
                select(OutboundRequestRow)
                .where(OutboundRequestRow.order_draft_id == draft.id)
                .order_by(OutboundRequestRow.created_at)
            )
            events = await s.scalars(
                select(AuditLogRow)
                .where(
                    or_(
                        and_(
                            AuditLogRow.subject_type == "order_draft",
                            AuditLogRow.subject_id == str(draft.id),
                            AuditLogRow.action == "draft_state",
                            AuditLogRow.detail["to"].astext == DraftState.STALLED.value,
                        ),
                        and_(
                            AuditLogRow.subject_type == "conversation",
                            AuditLogRow.subject_id == str(conversation_id),
                            AuditLogRow.action == "time_skipped",
                        ),
                    )
                )
                .order_by(AuditLogRow.at, AuditLogRow.id)
            )
            return ConversationView(
                conversation=_conversation(conversation),
                draft=_draft(draft),
                mails=[_mail_to_domain(m) for m in mails],
                replies=[_reply(r) for r in replies],
                outbound=[
                    _outbound(o, conversation.id, conversation.thread_token) for o in outbound
                ],
                events=[_event(e) for e in events],
            )

    async def outbound_requests(
        self, target: OutboundTarget | None = None, limit: int = 200
    ) -> list[OutboundRequest]:
        stmt = (
            select(OutboundRequestRow, ConversationRow.id, ConversationRow.thread_token)
            .join(OrderDraftRow, OrderDraftRow.id == OutboundRequestRow.order_draft_id)
            .join(ConversationRow, ConversationRow.id == OrderDraftRow.conversation_id)
            .order_by(OutboundRequestRow.created_at.desc())
            .limit(limit)
        )
        if target is not None:
            stmt = stmt.where(OutboundRequestRow.target == target.value)
        async with self._sessions() as s:
            return [_outbound(o, cid, token) for o, cid, token in await s.execute(stmt)]

    async def agent_replies(self, limit: int = 200) -> list[SentReplyRow]:
        stmt = (
            select(AgentReplyRow, ConversationRow.thread_token)
            .join(ConversationRow, ConversationRow.id == AgentReplyRow.conversation_id)
            .order_by(AgentReplyRow.created_at.desc())
            .limit(limit)
        )
        async with self._sessions() as s:
            return [SentReplyRow(_reply(r), token) for r, token in await s.execute(stmt)]

    async def outbound_counts(self) -> dict[str, int]:
        async with self._sessions() as s:
            rows = await s.execute(
                select(OutboundRequestRow.target, func.count()).group_by(OutboundRequestRow.target)
            )
            return {target: n for target, n in rows}

    async def add_simulated_reply(
        self, conversation_id: uuid.UUID, body_text: str, actor: str
    ) -> uuid.UUID | None:
        """A synthetic Inbound Mail in this Conversation (dev tool), marked simulated."""
        async with self._sessions.begin() as s:
            conversation = await s.get(ConversationRow, conversation_id)
            if conversation is None:
                return None
            sender = await s.scalar(_sender_query(conversation_id))
            mail_id = uuid.uuid4()
            s.add(
                InboundMailRow(
                    id=mail_id,
                    graph_id=f"simulated-{mail_id}",
                    internet_message_id=f"<simulated-{mail_id}@alc.invalid>",
                    sender_address=sender,
                    sender_name=None,
                    subject=f"Re: [{conversation.thread_token}] Simulated Sender reply",
                    body_text=body_text,
                    received_at=func.now(),
                    conversation_id=conversation_id,
                    simulated=True,
                )
            )
            draft_state = await s.scalar(
                select(OrderDraftRow.state).where(OrderDraftRow.conversation_id == conversation_id)
            )
            if draft_state not in _FINAL_VALUES:
                conversation.last_activity_at = func.now()
            s.add(
                _audit(
                    actor,
                    "simulated_sender_reply",
                    "conversation",
                    conversation_id,
                    {"inbound_mail_id": str(mail_id), "simulated": True},
                )
            )
            return mail_id

    async def salesforce_counts(self) -> dict[str, int]:
        """Salesforce Outbound Requests (Cases): stubbed (recorded only), real (created),
        and those that need a person or are still being tried: failed (no attempt
        left), unconfirmed, retrying."""
        async with self._sessions() as s:
            rows = await s.execute(
                select(
                    OutboundRequestRow.mode,
                    OutboundRequestRow.state,
                    OutboundRequestRow.next_attempt_at.is_not(None),
                    func.count(),
                )
                .where(OutboundRequestRow.target == OutboundTarget.SALESFORCE.value)
                .group_by(
                    OutboundRequestRow.mode,
                    OutboundRequestRow.state,
                    OutboundRequestRow.next_attempt_at.is_not(None),
                )
            )
            counts = {mode.value: 0 for mode in OutboundMode}
            counts.update(failed=0, unconfirmed=0, retrying=0)
            for mode, state, retrying, n in rows:
                if mode == OutboundMode.STUBBED.value:
                    counts["stubbed"] += n
                elif state == OutboundState.SENT.value:
                    counts["real"] += n
                elif state == OutboundState.UNCONFIRMED.value:
                    counts["unconfirmed"] += n
                elif state == OutboundState.FAILED.value:
                    counts["retrying" if retrying else "failed"] += n
            return counts

    # --- timers (alc.timers) -------------------------------------------------------------

    async def timer_candidates(
        self, reminder_before: datetime, stall_before: datetime, limit: int = 200
    ) -> list[uuid.UUID]:
        """Conversations whose waiting draft is due something now: Stalled (waiting since
        before `stall_before`), or its one day-3 mail (waiting since before
        `reminder_before`, the agent answered a mail, and no day-3 mail of this waiting
        period has settled yet). A draft already reminded is not picked again until it
        is due to stall, so reminded drafts never fill the batch and starve the others
        (S5). One found with its day-3 mail still `sending` is picked (it becomes
        `unconfirmed`). Oldest wait first."""
        answer = aliased(AgentReplyRow)
        timer_reply = aliased(AgentReplyRow)
        waited_on = (
            select(answer.inbound_mail_id)
            .where(
                answer.conversation_id == OrderDraftRow.conversation_id,
                answer.inbound_mail_id.is_not(None),
                answer.kind.not_in([k.value for k in TIMER_REPLY_KINDS]),
            )
            .order_by(answer.created_at.desc())
            .limit(1)
            .correlate(OrderDraftRow)
            .scalar_subquery()
        )
        reminded = exists().where(
            timer_reply.inbound_mail_id == waited_on,
            timer_reply.kind.in_([k.value for k in TIMER_REPLY_KINDS]),
            timer_reply.state != ReplyState.SENDING.value,
        )
        stmt = (
            select(OrderDraftRow.conversation_id)
            .where(
                OrderDraftRow.state.in_([st.value for st in WAITING_STATES]),
                OrderDraftRow.awaiting_since <= reminder_before,
                or_(
                    OrderDraftRow.awaiting_since <= stall_before,
                    and_(waited_on.is_not(None), ~reminded),
                ),
            )
            .order_by(OrderDraftRow.awaiting_since, OrderDraftRow.updated_at)
            .limit(limit)
        )
        async with self._sessions() as s:
            return list(await s.scalars(stmt))

    async def case_candidates(self, now: datetime, limit: int = 200) -> list[uuid.UUID]:
        """Stalled drafts whose Case is not recorded yet, is due to be tried again, or
        was found mid-call. A query of its own, so waiting drafts never crowd it out."""
        case = OutboundRequestRow
        has_case = exists().where(
            case.order_draft_id == OrderDraftRow.id,
            case.target == OutboundTarget.SALESFORCE.value,
        )
        case_due = exists().where(
            case.order_draft_id == OrderDraftRow.id,
            case.target == OutboundTarget.SALESFORCE.value,
            or_(
                case.state == OutboundState.SENDING.value,
                and_(case.state == OutboundState.FAILED.value, case.next_attempt_at <= now),
            ),
        )
        stmt = (
            select(OrderDraftRow.conversation_id)
            .where(
                OrderDraftRow.state == DraftState.STALLED.value,
                or_(~has_case, case_due),
            )
            .order_by(OrderDraftRow.updated_at)
            .limit(limit)
        )
        async with self._sessions() as s:
            return list(await s.scalars(stmt))

    async def waited_on_mail(self, conversation_id: uuid.UUID) -> uuid.UUID | None:
        """The Inbound Mail the agent last answered (outside the timer pass's own mails):
        the waiting period belongs to it, and so does its one day-3 mail."""
        async with self._sessions() as s:
            return await s.scalar(
                select(AgentReplyRow.inbound_mail_id)
                .where(
                    AgentReplyRow.conversation_id == conversation_id,
                    AgentReplyRow.inbound_mail_id.is_not(None),
                    AgentReplyRow.kind.not_in([k.value for k in TIMER_REPLY_KINDS]),
                )
                .order_by(AgentReplyRow.created_at.desc())
                .limit(1)
            )

    def _pending_mail(self, conversation_id):
        """A Sender mail the worker has not got to yet: attached but not handled (queued,
        being retried, paused by the daily budget), or not attached yet but carrying the
        Conversation's thread token (not categorised, not linked as "follows") with a
        classify attempt left. One whose attempts are used up is never taken again by
        the worker or the sweep, so it would hold the reminder, the stall and the Case
        forever (S9); a person sees it as Unclassified. Burst mail (`load_test`) never
        counts: it is never attached to a Conversation."""
        token = (
            select(ConversationRow.thread_token)
            .where(ConversationRow.id == conversation_id)
            .scalar_subquery()
        )
        return exists().where(
            or_(
                and_(
                    InboundMailRow.conversation_id == conversation_id,
                    InboundMailRow.agent_handled_at.is_(None),
                ),
                and_(
                    InboundMailRow.conversation_id.is_(None),
                    InboundMailRow.category.is_(None),
                    InboundMailRow.follows_conversation_id.is_(None),
                    InboundMailRow.load_test.is_(False),
                    InboundMailRow.classify_attempts < self._classify_max_attempts,
                    InboundMailRow.subject.ilike(func.concat("%[", token, "]%")),
                ),
            )
        )

    async def sender_mail_pending(self, conversation_id: uuid.UUID) -> bool:
        """Whether the wait is not the Sender's: their mail is in, the worker has not
        handled it yet. The timer pass then leaves the Conversation alone."""
        async with self._sessions() as s:
            return bool(await s.scalar(select(self._pending_mail(conversation_id))))

    async def stall(
        self, draft_id: uuid.UUID, waiting_before: datetime, actor: str = "scheduler"
    ) -> DraftState | None:
        """Set a draft that has waited since before `waiting_before` to Stalled, with its
        audit row. Returns the Draft State it stalled in, or None if it no longer waits
        that long (answered meanwhile, a Sender mail pending, or already Stalled). The
        draft row is locked first, as attach_mail does."""
        async with self._sessions.begin() as s:
            row = await s.scalar(
                select(OrderDraftRow)
                .where(
                    OrderDraftRow.id == draft_id,
                    OrderDraftRow.state.in_([st.value for st in WAITING_STATES]),
                    OrderDraftRow.awaiting_since <= waiting_before,
                )
                .with_for_update()
            )
            if row is None:
                return None
            if await s.scalar(select(self._pending_mail(row.conversation_id))):
                return None
            previous = DraftState(row.state)
            row.state = DraftState.STALLED.value
            row.awaiting_since = None
            row.updated_at = func.now()
            await s.execute(
                update(ConversationRow)
                .where(ConversationRow.id == row.conversation_id)
                .values(last_activity_at=func.now())
            )
            s.add(
                _audit(
                    actor,
                    "draft_state",
                    "order_draft",
                    draft_id,
                    {"from": previous.value, "to": DraftState.STALLED.value},
                )
            )
            return previous

    async def stalled_from(self, draft_id: uuid.UUID) -> DraftState | None:
        """The Draft State a Stalled draft stalled in (from its audit row)."""
        async with self._sessions() as s:
            value = await s.scalar(
                select(AuditLogRow.detail["from"].astext)
                .where(
                    AuditLogRow.subject_type == "order_draft",
                    AuditLogRow.subject_id == str(draft_id),
                    AuditLogRow.action == "draft_state",
                    AuditLogRow.detail["to"].astext == DraftState.STALLED.value,
                )
                .order_by(AuditLogRow.id.desc())
                .limit(1)
            )
            return DraftState(value) if value else None

    async def outbound_exists(self, draft_id: uuid.UUID, target: OutboundTarget) -> bool:
        async with self._sessions() as s:
            found = await s.scalar(
                select(OutboundRequestRow.id).where(
                    OutboundRequestRow.order_draft_id == draft_id,
                    OutboundRequestRow.target == target.value,
                )
            )
            return found is not None

    async def outbound_for(
        self, draft_id: uuid.UUID, target: OutboundTarget
    ) -> OutboundRequest | None:
        async with self._sessions() as s:
            row = (
                await s.execute(
                    select(OutboundRequestRow, OrderDraftRow.conversation_id, ConversationRow)
                    .join(OrderDraftRow, OrderDraftRow.id == OutboundRequestRow.order_draft_id)
                    .join(ConversationRow, ConversationRow.id == OrderDraftRow.conversation_id)
                    .where(
                        OutboundRequestRow.order_draft_id == draft_id,
                        OutboundRequestRow.target == target.value,
                    )
                )
            ).first()
            if row is None:
                return None
            request, conversation_id, conversation = row
            return _outbound(request, conversation_id, conversation.thread_token)

    async def begin_outbound(
        self, draft_id: uuid.UUID, target: OutboundTarget, payload: dict[str, Any], *, actor: str
    ) -> OutboundRequest | None:
        """Record a Real request as `sending` (attempt 1) before it is made. None if one
        exists for this draft and target already."""
        try:
            async with self._sessions.begin() as s:
                row = OutboundRequestRow(
                    id=uuid.uuid4(),
                    order_draft_id=draft_id,
                    target=target.value,
                    mode=OutboundMode.REAL.value,
                    payload=payload,
                    state=OutboundState.SENDING.value,
                    attempts=1,
                )
                s.add(row)
                s.add(_outbound_audit(actor, row))
        except IntegrityError:
            return None
        return await self.outbound_for(draft_id, target)

    async def retry_outbound(
        self, request_id: uuid.UUID, payload: dict[str, Any], *, actor: str
    ) -> OutboundRequest | None:
        """A `failed` request goes back to `sending` for its next attempt. None when it is
        in any other state (taken by another pass)."""
        async with self._sessions.begin() as s:
            row = await s.scalar(
                select(OutboundRequestRow)
                .where(
                    OutboundRequestRow.id == request_id,
                    OutboundRequestRow.state == OutboundState.FAILED.value,
                )
                .with_for_update()
            )
            if row is None:
                return None
            row.state = OutboundState.SENDING.value
            row.mode = OutboundMode.REAL.value
            row.payload = payload
            row.attempts = row.attempts + 1
            row.next_attempt_at = None
            s.add(_outbound_audit(actor, row, "outbound_request_retry"))
            draft_id, target = row.order_draft_id, OutboundTarget(row.target)
        return await self.outbound_for(draft_id, target)

    async def settle_outbound(
        self,
        request_id: uuid.UUID,
        *,
        state: OutboundState,
        actor: str,
        mode: OutboundMode | None = None,
        **values,
    ) -> None:
        """The outcome of a request recorded as `sending` (sent, failed, unconfirmed, or
        recorded when the switch went off)."""
        async with self._sessions.begin() as s:
            row = await s.scalar(
                select(OutboundRequestRow)
                .where(
                    OutboundRequestRow.id == request_id,
                    OutboundRequestRow.state == OutboundState.SENDING.value,
                )
                .with_for_update()
            )
            if row is None:
                return
            row.state = state.value
            if mode is not None:
                row.mode = mode.value
            for name, value in values.items():
                setattr(row, name, value)
            s.add(_outbound_audit(actor, row))

    async def skip_time(self, conversation_id: uuid.UUID, days: int, actor: str) -> str:
        """Dev tool: move the Conversation's waiting clock `days` into the past (not the
        system clock). Returns "skipped", "not_waiting" or "not_found"."""
        async with self._sessions.begin() as s:
            draft = await s.scalar(
                select(OrderDraftRow)
                .where(OrderDraftRow.conversation_id == conversation_id)
                .with_for_update()
            )
            if draft is None:
                return "not_found"
            waiting = draft.state in [st.value for st in WAITING_STATES]
            if not waiting or draft.awaiting_since is None:
                return "not_waiting"
            draft.awaiting_since = draft.awaiting_since - timedelta(days=days)
            s.add(
                _audit(
                    actor,
                    "time_skipped",
                    "conversation",
                    conversation_id,
                    {"order_draft_id": str(draft.id), "days": days, "simulated": True},
                )
            )
            return "skipped"

    async def latest_time_skip(self, within: timedelta = timedelta(hours=1)) -> int:
        """The id of the newest "Skip time" audit row of the last hour (0 if none): the
        scheduler runs its timer pass right away when it changes."""
        async with self._sessions() as s:
            return (
                await s.scalar(
                    select(func.max(AuditLogRow.id)).where(
                        AuditLogRow.at > func.now() - within,
                        AuditLogRow.action == "time_skipped",
                    )
                )
                or 0
            )


async def purge_conversations(s, retention_days: int, max_age_days: int | None = None) -> list[str]:
    """Delete Conversations without activity for `retention_days`, and any Conversation
    started more than `max_age_days` ago however active it still is (a cap, so a thread
    kept alive by mail cannot keep its data forever). Their mails, Order Draft, Agent
    Replies and Outbound Requests go with them, and their LangGraph checkpoint threads
    (as does every checkpoint thread without a Conversation). Returns the purged ids.
    Runs inside the caller's transaction."""
    expired = ConversationRow.last_activity_at < func.now() - timedelta(days=retention_days)
    if max_age_days is not None:
        expired = or_(
            expired, ConversationRow.created_at < func.now() - timedelta(days=max_age_days)
        )
    result = await s.execute(delete(ConversationRow).where(expired).returning(ConversationRow.id))
    ids = [str(i) for i in result.scalars()]
    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
        # The purged threads, and any thread whose Conversation is gone already (a
        # checkpoint written after its Conversation was purged): orphans hold mail-
        # derived state no other purge reaches.
        await s.execute(
            text(
                f"DELETE FROM {table} t WHERE t.thread_id = ANY(:ids) "  # noqa: S608 - fixed names
                "OR NOT EXISTS (SELECT 1 FROM conversation c WHERE c.id::text = t.thread_id)"
            ),
            {"ids": ids},
        )
    return ids


__all__ = [
    "INBOX_VIEWS",
    "ConversationEvent",
    "ConversationView",
    "InboxRow",
    "SentReplyRow",
    "SqlConversationStore",
    "purge_conversations",
]
