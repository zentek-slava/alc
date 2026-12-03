"""Counts for the navigation tree: how many Inbound Mails per Inbox view, Conversations
per Draft State, Outbound Requests, Agent Replies, Knowledge Entries, open Knowledge
Proposals and open Feedback Cases. Numbers only; five small aggregate queries, read
through alc.web.nav.CachedCounts so they do not run on every page view."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from alc.db.conversations import needs_a_person
from alc.db.models import (
    AgentReplyRow,
    FeedbackCaseRow,
    InboundMailRow,
    KnowledgeEntryRow,
    KnowledgeProposalRow,
    OrderDraftRow,
    OutboundRequestRow,
)
from alc.domain.orders import FINAL_STATES, DraftState

_ENDED = [s.value for s in (*FINAL_STATES, DraftState.STALLED)]


class SqlNavCounts:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    async def counts(self) -> dict[str, int]:
        state = OrderDraftRow.state
        inbox = (
            select(
                func.count(InboundMailRow.id),
                # the Inbox's own "Needs a person" rule, shared with its list
                func.count().filter(needs_a_person(OrderDraftRow.conversation_id)),
                # the Inbox's own "waiting" rule (alc.db.conversations.inbox)
                func.count().filter(
                    OrderDraftRow.awaiting_since.is_not(None), state.not_in(_ENDED)
                ),
                func.count().filter(state == DraftState.CONFIRMED.value),
            )
            .select_from(InboundMailRow)
            .outerjoin(
                OrderDraftRow, OrderDraftRow.conversation_id == InboundMailRow.conversation_id
            )
        )
        out: dict[str, int] = {}
        async with self._sessions() as s:
            total, needs, waiting, confirmed = (await s.execute(inbox)).one()
            out.update(
                {
                    "inbox.all": total,
                    "inbox.needs-person": needs,
                    "inbox.waiting": waiting,
                    "inbox.confirmed": confirmed,
                }
            )
            by_state = dict((await s.execute(select(state, func.count()).group_by(state))).all())
            for draft_state in DraftState:
                slug = draft_state.value.lower().replace(" ", "-")
                out[f"conversations.{slug}"] = by_state.get(draft_state.value, 0)
            out["conversations.all"] = sum(by_state.values())
            out["conversations.active"] = sum(n for k, n in by_state.items() if k not in _ENDED)
            requests = await s.scalar(select(func.count()).select_from(OutboundRequestRow)) or 0
            replies = await s.scalar(select(func.count()).select_from(AgentReplyRow)) or 0
            out.update(
                {
                    "outbox.requests": requests,
                    "outbox.replies": replies,
                    "outbox.all": requests + replies,
                }
            )
            entries = (
                await s.scalar(
                    select(func.count())
                    .select_from(KnowledgeEntryRow)
                    .where(KnowledgeEntryRow.status == "active")
                )
                or 0
            )
            proposals = (
                await s.scalar(
                    select(func.count())
                    .select_from(KnowledgeProposalRow)
                    .where(KnowledgeProposalRow.status == "open")
                )
                or 0
            )
            out.update(
                {
                    "knowledge.entries": entries,
                    "knowledge.proposals": proposals,
                    "knowledge.all": entries + proposals,
                }
            )
            out["feedback.open"] = (
                await s.scalar(
                    select(func.count())
                    .select_from(FeedbackCaseRow)
                    .where(FeedbackCaseRow.status == "open")
                )
                or 0
            )
        return out
