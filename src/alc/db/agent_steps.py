"""The step log as the Agent page reads it (alc.agent.inspect.AgentInspector)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from alc.agent.inspect import ConversationRef, StepRecord
from alc.db.models import AgentStepRow, ConversationRow, OrderDraftRow
from alc.domain.orders import FINAL_STATES, DraftState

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
