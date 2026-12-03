"""The step log as the Agent page reads it (alc.agent.inspect.AgentInspector)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from alc.agent.inspect import (
    ConversationRef,
    KnowledgeUsed,
    ReplySent,
    RunEvent,
    StepRecord,
    StepUsage,
    case_event,
    skip_event,
)
from alc.db.llm_usage import SqlUsageStore
from alc.db.models import (
    AgentReplyRow,
    AgentStepRow,
    AuditLogRow,
    ConversationRow,
    KnowledgeEntryVersionRow,
    KnowledgeUseRow,
    OrderDraftRow,
    OutboundRequestRow,
)
from alc.domain.orders import (
    FINAL_STATES,
    DraftState,
    OutboundMode,
    OutboundState,
    OutboundTarget,
)

_ENDED = [s.value for s in (*FINAL_STATES, DraftState.STALLED)]


def _record(row: AgentStepRow) -> StepRecord:
    return StepRecord(
        conversation_id=row.conversation_id,
        run_id=row.run_id,
        node=row.node,
        outcome=row.outcome,
        next=row.next,
        trigger=row.trigger,
        started_at=row.started_at,
        finished_at=row.finished_at,
        draft=row.draft or {},
        id=row.id,
        step_key=row.step_key,
    )


def _ref(conversation: ConversationRow, draft: OrderDraftRow) -> ConversationRef:
    return ConversationRef(
        id=conversation.id,
        thread_token=conversation.thread_token,
        state=DraftState(draft.state),
        last_activity_at=conversation.last_activity_at,
        handed_over_reason=draft.handed_over_reason,
        awaiting_since=draft.awaiting_since,
    )


def _joined():
    return select(ConversationRow, OrderDraftRow).join(
        OrderDraftRow, OrderDraftRow.conversation_id == ConversationRow.id
    )


class SqlAgentLog:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    async def conversation(self, conversation_id: uuid.UUID) -> ConversationRef | None:
        async with self._sessions() as s:
            row = (await s.execute(_joined().where(ConversationRow.id == conversation_id))).first()
            return _ref(*row) if row else None

    async def steps(self, conversation_id: uuid.UUID) -> list[StepRecord]:
        async with self._sessions() as s:
            rows = await s.scalars(
                select(AgentStepRow)
                .where(AgentStepRow.conversation_id == conversation_id)
                .order_by(AgentStepRow.id)
            )
            return [_record(r) for r in rows]

    async def step_usage(
        self, conversation_id: uuid.UUID
    ) -> tuple[dict[uuid.UUID, StepUsage], StepUsage]:
        """Language-model tokens and estimated cost per agent step, and the total."""
        usage = await SqlUsageStore(self._sessions).for_conversation(conversation_id)
        by_step = {
            key: StepUsage(c.tokens, c.cost_usd, c.calls, c.unpriced_calls)
            for key, c in usage.by_step.items()
        }
        t = usage.total
        return by_step, StepUsage(t.tokens, t.cost_usd, t.calls, t.unpriced_calls)

    async def step_knowledge(
        self, conversation_id: uuid.UUID
    ) -> dict[uuid.UUID, list[KnowledgeUsed]]:
        """The Knowledge Entry versions (title at that version) given to each step's calls."""
        keys = select(AgentStepRow.step_key).where(
            AgentStepRow.conversation_id == conversation_id, AgentStepRow.step_key.is_not(None)
        )
        async with self._sessions() as s:
            rows = await s.execute(
                select(
                    KnowledgeUseRow.agent_step_key,
                    KnowledgeEntryVersionRow.title,
                    KnowledgeUseRow.entry_version,
                )
                .join(
                    KnowledgeEntryVersionRow,
                    (KnowledgeEntryVersionRow.entry_id == KnowledgeUseRow.entry_id)
                    & (KnowledgeEntryVersionRow.version == KnowledgeUseRow.entry_version),
                )
                .where(KnowledgeUseRow.agent_step_key.in_(keys))
                .order_by(KnowledgeUseRow.id)
            )
            out: dict[uuid.UUID, list[KnowledgeUsed]] = {}
            for key, title, version in rows:
                item = KnowledgeUsed(title, version)
                if item not in out.setdefault(key, []):
                    out[key].append(item)
            return out

    async def events(self, conversation_id: uuid.UUID) -> list[RunEvent]:
        """Markers for the run: "Skip time" uses (audit log) and the Salesforce Case."""
        async with self._sessions() as s:
            skips = await s.scalars(
                select(AuditLogRow)
                .where(
                    AuditLogRow.subject_type == "conversation",
                    AuditLogRow.subject_id == str(conversation_id),
                    AuditLogRow.action == "time_skipped",
                )
                .order_by(AuditLogRow.at, AuditLogRow.id)
            )
            out = [skip_event(a.at, (a.detail or {}).get("days", "?")) for a in skips]
            cases = await s.scalars(
                select(OutboundRequestRow)
                .join(OrderDraftRow, OrderDraftRow.id == OutboundRequestRow.order_draft_id)
                .where(
                    OrderDraftRow.conversation_id == conversation_id,
                    OutboundRequestRow.target == OutboundTarget.SALESFORCE.value,
                )
            )
            out += [
                case_event(
                    c.created_at,
                    mode=OutboundMode(c.mode),
                    state=OutboundState(c.state),
                    external_id=c.external_id,
                    attempts=c.attempts,
                    last_error=c.last_error,
                    next_attempt_at=c.next_attempt_at,
                )
                for c in cases
            ]
            return out

    async def replies(self, conversation_id: uuid.UUID) -> list[ReplySent]:
        """The Conversation's Agent Replies: when, which kind, the send state. No text."""
        async with self._sessions() as s:
            rows = await s.execute(
                select(AgentReplyRow.created_at, AgentReplyRow.kind, AgentReplyRow.state)
                .where(AgentReplyRow.conversation_id == conversation_id)
                .order_by(AgentReplyRow.created_at)
            )
            return [ReplySent(at, kind, state) for at, kind, state in rows]

    async def end_state_counts(self) -> dict[str, int]:
        async with self._sessions() as s:
            rows = await s.execute(
                select(OrderDraftRow.state, func.count())
                .where(OrderDraftRow.state.in_(_ENDED))
                .group_by(OrderDraftRow.state)
            )
            return {state: n for state, n in rows}

    async def active(self) -> list[tuple[ConversationRef, StepRecord | None]]:
        """Conversations still in the loop, each with its last step (if logged)."""
        last = (
            select(AgentStepRow.conversation_id, func.max(AgentStepRow.id).label("last_id"))
            .group_by(AgentStepRow.conversation_id)
            .subquery()
        )
        async with self._sessions() as s:
            rows = await s.execute(
                select(ConversationRow, OrderDraftRow, AgentStepRow)
                .join(OrderDraftRow, OrderDraftRow.conversation_id == ConversationRow.id)
                .outerjoin(last, last.c.conversation_id == ConversationRow.id)
                .outerjoin(AgentStepRow, AgentStepRow.id == last.c.last_id)
                .where(OrderDraftRow.state.not_in(_ENDED))
            )
            return [(_ref(c, d), _record(step) if step else None) for c, d, step in rows]

    async def finished_since(self, since: datetime, limit: int = 200) -> list[StepRecord]:
        async with self._sessions() as s:
            rows = await s.scalars(
                select(AgentStepRow)
                .where(AgentStepRow.finished_at > since, AgentStepRow.outcome == "done")
                .order_by(AgentStepRow.id)
                .limit(limit)
            )
            return [_record(r) for r in rows]

    async def recent(self, limit: int = 20) -> list[ConversationRef]:
        async with self._sessions() as s:
            rows = await s.execute(
                _joined().order_by(ConversationRow.last_activity_at.desc()).limit(limit)
            )
            return [_ref(c, d) for c, d in rows]
