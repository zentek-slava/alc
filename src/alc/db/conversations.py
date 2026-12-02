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
    AgentReply,
    Conversation,
    DraftState,
    OrderDraft,
    OutboundMode,
    OutboundRequest,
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


@dataclass(frozen=True)
class InboxRow:
    mail: InboundMail
    draft_state: DraftState | None
    thread_token: str | None
    follows_token: str | None = None  # the finished Conversation this mail follows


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


class SqlConversationStore:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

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
        """Attach a reply to its Conversation (only an unattached, uncategorised mail)."""
        async with self._sessions.begin() as s:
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
        """Whether a summary of exactly these fields left (`sent`) before `before`."""
        async with self._sessions() as s:
            found = await s.scalar(
                select(AgentReplyRow.id)
                .where(
                    AgentReplyRow.conversation_id == conversation_id,
                    AgentReplyRow.kind == ReplyKind.CONFIRMATION_REQUEST.value,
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
                        "agent",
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
    ) -> None:
        """Record the provider's outcome for a reply recorded as `sending`."""
        await self._settle_reply(
            reply_id,
            "agent_reply",
            state=state.value,
            actual_recipient=actual_recipient,
            subject=subject,
            body_text=body_text,
            provider_message_id=provider_message_id,
        )

    async def mark_reply_unconfirmed(self, reply_id: uuid.UUID) -> None:
        """A retry found the reply still `sending`: it may have left; it is not re-sent."""
        await self._settle_reply(
            reply_id, "agent_reply_unconfirmed", state=ReplyState.UNCONFIRMED.value
        )

    async def _settle_reply(self, reply_id: uuid.UUID, action: str, **values) -> None:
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
                    "agent",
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
                    InboundMailRow.received_at > func.now() - start_max_age,
                    InboundMailRow.classified_at < func.now() - min_age,
                )
                .order_by(InboundMailRow.received_at)
                .limit(limit)
            )
            return [(i, f"a{n}") for i, n in pending] + [(i, "start") for i in unstarted]

    # --- the web's side ----------------------------------------------------------------

    async def inbox(self, view: str = "all", limit: int = 200) -> list[InboxRow]:
        followed = aliased(ConversationRow)
        stmt = (
            select(
                InboundMailRow,
                OrderDraftRow.state,
                ConversationRow.thread_token,
                followed.thread_token,
            )
            .outerjoin(ConversationRow, ConversationRow.id == InboundMailRow.conversation_id)
            .outerjoin(OrderDraftRow, OrderDraftRow.conversation_id == ConversationRow.id)
            .outerjoin(followed, followed.id == InboundMailRow.follows_conversation_id)
            .order_by(InboundMailRow.received_at.desc())
            .limit(limit)
        )
        if view == "needs-person":
            stmt = stmt.where(OrderDraftRow.state.in_([s.value for s in NEEDS_A_PERSON]))
        elif view == "waiting":
            stmt = stmt.where(
                OrderDraftRow.awaiting_since.is_not(None),
                OrderDraftRow.state.not_in([s.value for s in (*FINAL_STATES, DraftState.STALLED)]),
            )
        elif view == "confirmed":
            stmt = stmt.where(OrderDraftRow.state == DraftState.CONFIRMED.value)
        async with self._sessions() as s:
            rows = await s.execute(stmt)
            return [
                InboxRow(
                    _mail_to_domain(mail), DraftState(state) if state else None, token, follows
                )
                for mail, state, token, follows in rows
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
        """Salesforce Outbound Requests (Cases) by mode: stubbed and real."""
        async with self._sessions() as s:
            rows = await s.execute(
                select(OutboundRequestRow.mode, func.count())
                .where(OutboundRequestRow.target == OutboundTarget.SALESFORCE.value)
                .group_by(OutboundRequestRow.mode)
            )
            counts = {mode.value: 0 for mode in OutboundMode}
            counts.update({mode: n for mode, n in rows})
            return counts

    # --- timers (alc.timers) -------------------------------------------------------------

    async def timer_candidates(self, waiting_before: datetime, limit: int = 200) -> list[uuid.UUID]:
        """Conversations the timer pass looks at: drafts waiting for the Sender since
        before `waiting_before`, and Stalled drafts whose Case is not recorded yet."""
        no_case = ~exists().where(
            OutboundRequestRow.order_draft_id == OrderDraftRow.id,
            OutboundRequestRow.target == OutboundTarget.SALESFORCE.value,
        )
        stmt = (
            select(OrderDraftRow.conversation_id)
            .where(
                or_(
                    and_(
                        OrderDraftRow.state.in_([st.value for st in WAITING_STATES]),
                        OrderDraftRow.awaiting_since <= waiting_before,
                    ),
                    and_(OrderDraftRow.state == DraftState.STALLED.value, no_case),
                )
            )
            .order_by(OrderDraftRow.awaiting_since.nulls_last(), OrderDraftRow.updated_at)
            .limit(limit)
        )
        async with self._sessions() as s:
            return list(await s.scalars(stmt))

    async def waited_on_mail(self, conversation_id: uuid.UUID) -> uuid.UUID | None:
        """The Inbound Mail the agent last answered (outside reminders): the waiting
        period belongs to it, and so does its one reminder."""
        async with self._sessions() as s:
            return await s.scalar(
                select(AgentReplyRow.inbound_mail_id)
                .where(
                    AgentReplyRow.conversation_id == conversation_id,
                    AgentReplyRow.inbound_mail_id.is_not(None),
                    AgentReplyRow.kind != ReplyKind.REMINDER.value,
                )
                .order_by(AgentReplyRow.created_at.desc())
                .limit(1)
            )

    async def has_unhandled_mail(self, conversation_id: uuid.UUID) -> bool:
        """Whether a mail in the Conversation still waits for the agent (the Sender has
        answered; the worker is about to resume the draft)."""
        async with self._sessions() as s:
            found = await s.scalar(
                select(InboundMailRow.id)
                .where(
                    InboundMailRow.conversation_id == conversation_id,
                    InboundMailRow.agent_handled_at.is_(None),
                )
                .limit(1)
            )
            return found is not None

    async def stall(
        self, draft_id: uuid.UUID, waiting_before: datetime, actor: str = "scheduler"
    ) -> DraftState | None:
        """Set a draft that has waited since before `waiting_before` to Stalled, with its
        audit row. Returns the Draft State it stalled in, or None if it no longer waits
        that long (answered meanwhile, or already Stalled)."""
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
    Replies and Outbound Requests go with them, and their LangGraph checkpoint threads.
    Returns the purged ids. Runs inside the caller's transaction."""
    expired = ConversationRow.last_activity_at < func.now() - timedelta(days=retention_days)
    if max_age_days is not None:
        expired = or_(
            expired, ConversationRow.created_at < func.now() - timedelta(days=max_age_days)
        )
    result = await s.execute(delete(ConversationRow).where(expired).returning(ConversationRow.id))
    ids = [str(i) for i in result.scalars()]
    if ids:
        for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            await s.execute(
                text(f"DELETE FROM {table} WHERE thread_id = ANY(:ids)"),  # noqa: S608 - fixed names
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
