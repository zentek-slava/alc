"""PostgreSQL side of the scaling proof: burst mail and the scaling history.

Burst mail is synthetic (alc.domain.burst) and marked `load_test` and `simulated`; the
audit log records who sent or removed a burst and how many mails, never their text.
Scaling samples hold counts only and are kept for 24 hours.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Integer, case, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from alc.db.models import AuditLogRow, ComponentStatusRow, InboundMailRow, ScalingSampleRow
from alc.domain import FetchedMail
from alc.runtime import STOPPED, STOPPING
from alc.status import components as c
from alc.status.derive import HEARTBEAT_FRESH

SAMPLE_RETENTION = timedelta(hours=24)


@dataclass(frozen=True)
class BurstStats:
    total: int
    classified: int
    unclassified: int
    # mails claimed more often than the queue's max_deliver (should stay 0)
    over_limit: int
    # mails that ended up in a Conversation (must stay 0)
    in_conversation: int
    max_attempts: int


class SqlBurstMail:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    async def insert(self, mails: Sequence[FetchedMail], actor: str) -> list[uuid.UUID]:
        values = [
            {
                "id": uuid.uuid4(),
                "graph_id": m.graph_id,
                "internet_message_id": m.internet_message_id,
                "graph_conversation_id": m.graph_conversation_id,
                "sender_address": m.sender_address,
                "sender_name": m.sender_name,
                "subject": m.subject,
                "body_text": m.body_text,
                "received_at": m.received_at,
                "simulated": True,
                "load_test": True,
            }
            for m in mails
        ]
        if not values:
            return []
        async with self._sessions.begin() as s:
            ids = list(
                (
                    await s.execute(
                        insert(InboundMailRow)
                        .values(values)
                        .on_conflict_do_nothing(index_elements=["internet_message_id"])
                        .returning(InboundMailRow.id)
                    )
                ).scalars()
            )
            s.add(
                AuditLogRow(
                    actor=actor,
                    action="burst_mail_sent",
                    subject_type="inbound_mail",
                    detail={"count": len(ids)},
                )
            )
        return ids

    async def remove(self, actor: str) -> int:
        async with self._sessions.begin() as s:
            result = await s.execute(delete(InboundMailRow).where(InboundMailRow.load_test))
            deleted = result.rowcount or 0
            s.add(
                AuditLogRow(
                    actor=actor,
                    action="burst_mail_removed",
                    subject_type="inbound_mail",
                    detail={"deleted": deleted},
                )
            )
        return deleted

    async def count(self) -> int:
        async with self._sessions() as s:
            return (
                await s.scalar(
                    select(func.count()).select_from(InboundMailRow).where(InboundMailRow.load_test)
                )
                or 0
            )

    async def stats(self, max_deliver: int) -> BurstStats:
        def n(condition):
            return func.coalesce(func.sum(case((condition, 1), else_=0)), 0).cast(Integer)

        m = InboundMailRow
        async with self._sessions() as s:
            row = (
                await s.execute(
                    select(
                        func.count(),
                        n(m.category.is_not(None)),
                        n(m.category.is_(None)),
                        n(m.classify_attempts > max_deliver),
                        n(m.conversation_id.is_not(None)),
                        func.coalesce(func.max(m.classify_attempts), 0),
                    ).where(m.load_test)
                )
            ).one()
        return BurstStats(*(int(v) for v in row))


@dataclass(frozen=True)
class ScalingSample:
    at: datetime
    queue_depth: int | None
    workers: int


class SqlScalingSamples:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    async def record(self, queue_depth: int | None) -> int:
        """Store one sample (now, queue depth, running workers); drop old ones.

        Running workers are the worker heartbeats of the last 30 s, without those that
        are stopping or stopped. Returns that count."""
        status = ComponentStatusRow
        async with self._sessions.begin() as s:
            workers = (
                await s.scalar(
                    select(func.count())
                    .select_from(status)
                    .where(
                        status.component == c.WORKER,
                        status.updated_at > func.now() - HEARTBEAT_FRESH,
                        status.detail.not_in([STOPPING, STOPPED]),
                    )
                )
                or 0
            )
            await s.execute(
                insert(ScalingSampleRow)
                .values(at=func.now(), queue_depth=queue_depth, workers=workers)
                .on_conflict_do_nothing(index_elements=["at"])
            )
            await s.execute(
                delete(ScalingSampleRow).where(ScalingSampleRow.at < func.now() - SAMPLE_RETENTION)
            )
        return workers

    async def recent(self, window: timedelta) -> list[ScalingSample]:
        async with self._sessions() as s:
            rows = await s.execute(
                select(ScalingSampleRow)
                .where(ScalingSampleRow.at > func.now() - window)
                .order_by(ScalingSampleRow.at)
            )
            return [ScalingSample(r.at, r.queue_depth, r.workers) for (r,) in rows]
