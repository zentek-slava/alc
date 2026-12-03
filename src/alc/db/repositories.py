"""PostgreSQL implementations of the ports in alc.ports."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, null, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from alc.db.models import (
    AppUserRow,
    AuditLogRow,
    ComponentStatusRow,
    FeedbackCaseRow,
    InboundMailRow,
    LlmUsageRow,
    LoginAttemptRow,
)
from alc.domain import Category, Classification, FetchedMail, InboundMail

INSERT_CHUNK = 500
# Language-model usage rows are kept this long (review 18): over a year of cost history.
LLM_USAGE_RETENTION = timedelta(days=400)


def _to_domain(row: InboundMailRow) -> InboundMail:
    return InboundMail(
        id=row.id,
        graph_id=row.graph_id,
        internet_message_id=row.internet_message_id,
        graph_conversation_id=row.graph_conversation_id,
        sender_address=row.sender_address,
        sender_name=row.sender_name,
        subject=row.subject,
        body_text=row.body_text,
        received_at=row.received_at,
        category=Category(row.category) if row.category else None,
        category_confidence=row.category_confidence,
        category_reason=row.category_reason,
        classified_at=row.classified_at,
        created_at=row.created_at,
        classify_attempts=row.classify_attempts,
        conversation_id=row.conversation_id,
        agent_attempts=row.agent_attempts,
        agent_handled_at=row.agent_handled_at,
        simulated=row.simulated,
        follows_conversation_id=row.follows_conversation_id,
        load_test=row.load_test,
    )


class SqlMailStore:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    async def latest_received_at(self) -> datetime | None:
        async with self._sessions() as s:
            return await s.scalar(select(func.max(InboundMailRow.received_at)))

    async def insert_new(self, mails: Sequence[FetchedMail]) -> list[uuid.UUID]:
        if not mails:
            return []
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
            }
            for m in mails
        ]
        new_ids: list[uuid.UUID] = []
        async with self._sessions.begin() as s:
            for start in range(0, len(values), INSERT_CHUNK):
                stmt = (
                    insert(InboundMailRow)
                    .values(values[start : start + INSERT_CHUNK])
                    .on_conflict_do_nothing(index_elements=["internet_message_id"])
                    .returning(InboundMailRow.id)
                )
                new_ids.extend((await s.execute(stmt)).scalars())
        return new_ids

    async def get(self, mail_id: uuid.UUID) -> InboundMail | None:
        async with self._sessions() as s:
            row = await s.get(InboundMailRow, mail_id)
            return _to_domain(row) if row else None

    async def list_recent(self, limit: int = 100) -> list[InboundMail]:
        async with self._sessions() as s:
            rows = await s.scalars(
                select(InboundMailRow).order_by(InboundMailRow.received_at.desc()).limit(limit)
            )
            return [_to_domain(r) for r in rows]

    async def unclassified_ids(self) -> list[uuid.UUID]:
        async with self._sessions() as s:
            rows = await s.scalars(
                select(InboundMailRow.id)
                .where(InboundMailRow.category.is_(None))
                .order_by(InboundMailRow.received_at)
            )
            return list(rows)

    @staticmethod
    def _claimable(max_attempts: int, stale_after: timedelta):
        return (
            InboundMailRow.category.is_(None),
            # A reply attached to a Conversation is not categorised (alc.agent).
            InboundMailRow.conversation_id.is_(None),
            InboundMailRow.classify_attempts < max_attempts,
            or_(
                InboundMailRow.claimed_at.is_(None),
                InboundMailRow.claimed_at < func.now() - stale_after,
            ),
        )

    async def claim(
        self, mail_id: uuid.UUID, max_attempts: int, stale_after: timedelta
    ) -> InboundMail | None:
        # One statement: concurrent claims serialise on the row lock, and the loser's
        # re-checked WHERE no longer matches.
        stmt = (
            update(InboundMailRow)
            .where(InboundMailRow.id == mail_id, *self._claimable(max_attempts, stale_after))
            .values(
                claimed_at=func.now(),
                classify_attempts=InboundMailRow.classify_attempts + 1,
            )
            .returning(InboundMailRow)
        )
        async with self._sessions.begin() as s:
            row = (await s.execute(stmt)).scalar_one_or_none()
            return _to_domain(row) if row else None

    async def release(self, mail_id: uuid.UUID, claim_ttl: timedelta, retry_in: timedelta) -> None:
        # claimed_at is set back so that the claim goes stale exactly `retry_in` from now.
        async with self._sessions.begin() as s:
            await s.execute(
                update(InboundMailRow)
                .where(InboundMailRow.id == mail_id, InboundMailRow.category.is_(None))
                .values(claimed_at=func.now() - claim_ttl + retry_in)
            )

    async def defer(self, mail_id: uuid.UUID, claim_ttl: timedelta, retry_in: timedelta) -> None:
        """Give back a claim's attempt and keep the mail out of the sweep for `retry_in`
        (the daily language-model budget is used up: not the mail's fault)."""
        async with self._sessions.begin() as s:
            await s.execute(
                update(InboundMailRow)
                .where(InboundMailRow.id == mail_id, InboundMailRow.category.is_(None))
                .values(
                    claimed_at=func.now() - claim_ttl + retry_in,
                    classify_attempts=func.greatest(InboundMailRow.classify_attempts - 1, 0),
                )
            )

    async def recoverable(
        self, max_attempts: int, min_age: timedelta, stale_after: timedelta, limit: int = 500
    ) -> list[tuple[uuid.UUID, int]]:
        async with self._sessions() as s:
            rows = await s.execute(
                select(InboundMailRow.id, InboundMailRow.classify_attempts)
                .where(
                    *self._claimable(max_attempts, stale_after),
                    InboundMailRow.created_at < func.now() - min_age,
                )
                .order_by(InboundMailRow.received_at)
                .limit(limit)
            )
            return [(mail_id, attempts) for mail_id, attempts in rows]

    async def count_exhausted(self, max_attempts: int) -> int:
        async with self._sessions() as s:
            return (
                await s.scalar(
                    select(func.count())
                    .select_from(InboundMailRow)
                    .where(
                        InboundMailRow.category.is_(None),
                        InboundMailRow.conversation_id.is_(None),
                        InboundMailRow.classify_attempts >= max_attempts,
                    )
                )
                or 0
            )

    async def store_classification(
        self, mail_id: uuid.UUID, classification: Classification, at: datetime
    ) -> bool:
        async with self._sessions.begin() as s:
            result = await s.execute(
                update(InboundMailRow)
                .where(InboundMailRow.id == mail_id, InboundMailRow.category.is_(None))
                .values(
                    category=classification.category.value,
                    category_confidence=classification.confidence,
                    category_reason=classification.reason,
                    classified_at=at,
                    claimed_at=None,
                )
            )
            if result.rowcount == 0:
                return False
            s.add(
                AuditLogRow(
                    actor="agent",
                    action="classify",
                    subject_type="inbound_mail",
                    subject_id=str(mail_id),
                    detail={
                        "category": classification.category.value,
                        "confidence": classification.confidence,
                    },
                )
            )
            return True


class SqlAuditLog:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    async def record(
        self,
        actor: str,
        action: str,
        subject_type: str | None = None,
        subject_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        async with self._sessions.begin() as s:
            s.add(
                AuditLogRow(
                    actor=actor,
                    action=action,
                    subject_type=subject_type,
                    subject_id=subject_id,
                    detail=detail or {},
                )
            )


@dataclass(frozen=True)
class StoredUser:
    username: str
    password_hash: str


class SqlUserStore:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    async def get(self, username: str) -> StoredUser | None:
        async with self._sessions() as s:
            row = await s.scalar(select(AppUserRow).where(AppUserRow.username == username))
            return StoredUser(row.username, row.password_hash) if row else None

    async def count(self) -> int:
        async with self._sessions() as s:
            return await s.scalar(select(func.count()).select_from(AppUserRow)) or 0

    async def create(self, username: str, password_hash: str) -> None:
        async with self._sessions.begin() as s:
            s.add(AppUserRow(username=username, password_hash=password_hash))

    async def set_password_hash(self, username: str, password_hash: str) -> None:
        async with self._sessions.begin() as s:
            await s.execute(
                update(AppUserRow)
                .where(AppUserRow.username == username)
                .values(password_hash=password_hash)
            )


@dataclass(frozen=True)
class StatusRow:
    component: str
    instance: str
    state: str
    detail: str
    last_ok_at: datetime | None
    updated_at: datetime


class SqlStatusStore:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    async def report(
        self, component: str, instance: str, state: str, detail: str = "", ok: bool = True
    ) -> None:
        now = func.now()
        values: dict[str, Any] = {
            "component": component,
            "instance": instance,
            "state": state,
            "detail": detail,
            "updated_at": now,
        }
        if ok:
            values["last_ok_at"] = now
        stmt = insert(ComponentStatusRow).values(values)
        set_ = {k: stmt.excluded[k] for k in values if k not in ("component", "instance")}
        stmt = stmt.on_conflict_do_update(index_elements=["component", "instance"], set_=set_)
        async with self._sessions.begin() as s:
            await s.execute(stmt)

    async def snapshot(self) -> tuple[datetime, list[StatusRow]]:
        """Database time and every status row (compare against DB time, not pod clocks)."""
        async with self._sessions() as s:
            now = await s.scalar(select(func.now()))
            rows = await s.scalars(select(ComponentStatusRow))
            return now, [
                StatusRow(r.component, r.instance, r.state, r.detail, r.last_ok_at, r.updated_at)
                for r in rows
            ]


class SqlMaintenance:
    """Retention jobs (checklist A3), run by the scheduler."""

    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    async def purge_inbound_mail(
        self, retention_days: int, conversation_max_age_days: int | None = None
    ) -> int:
        """Delete what holds mail or Sender data past the retention window; audit counts.

        Conversations without activity for the window go first, with their Inbound
        Mails, Order Draft, Agent Replies, Outbound Requests and checkpoint thread; then
        Inbound Mails outside any Conversation received before the window. A Feedback
        Case still waiting for pseudonymisation after PENDING_MAX_AGE is blocked and its
        raw input cleared here too, so that never depends on a worker running (F2).
        """
        # Imported here: alc.db.conversations imports this module.
        from alc.db.conversations import purge_conversations
        from alc.feedback import PENDING_MAX_AGE

        async with self._sessions.begin() as s:
            conversations = await purge_conversations(s, retention_days, conversation_max_age_days)
            blocked = list(
                await s.scalars(
                    update(FeedbackCaseRow)
                    .where(
                        FeedbackCaseRow.pseudonymisation == "pending",
                        FeedbackCaseRow.created_at < func.now() - PENDING_MAX_AGE,
                    )
                    .values(
                        pseudonymisation="blocked",
                        blocked_reason="pending_too_long",
                        pending_expected=null(),  # SQL NULL, not a JSON null
                        pending_note=None,
                        claimed_at=None,
                    )
                    .returning(FeedbackCaseRow.id)
                )
            )
            for case_id in blocked:
                s.add(
                    AuditLogRow(
                        actor="scheduler",
                        action="feedback_case_blocked",
                        subject_type="feedback_case",
                        subject_id=str(case_id),
                        detail={"reason": "pending_too_long"},
                    )
                )
            result = await s.execute(
                delete(InboundMailRow).where(
                    InboundMailRow.conversation_id.is_(None),
                    InboundMailRow.received_at < func.now() - timedelta(days=retention_days),
                )
            )
            deleted = result.rowcount or 0
            # Language-model usage rows (ids and token counts only) go after 400 days.
            usage = await s.execute(
                delete(LlmUsageRow).where(LlmUsageRow.at < func.now() - LLM_USAGE_RETENTION)
            )
            s.add(
                AuditLogRow(
                    actor="scheduler",
                    action="retention_purge",
                    subject_type="inbound_mail",
                    detail={
                        "deleted": deleted,
                        "conversations_deleted": len(conversations),
                        "llm_usage_deleted": usage.rowcount or 0,
                        "feedback_cases_blocked": len(blocked),
                        "retention_days": retention_days,
                    },
                )
            )
            return deleted

    async def _delete_older(self, column, older_than: timedelta) -> int:
        async with self._sessions.begin() as s:
            result = await s.execute(delete(column.class_).where(column < func.now() - older_than))
            return result.rowcount or 0

    async def prune_llm_usage(self, older_than: timedelta | None = None) -> int:
        """Language-model usage rows older than LLM_USAGE_RETENTION (part of the
        retention purge above; callable on its own)."""
        return await self._delete_older(LlmUsageRow.at, older_than or LLM_USAGE_RETENTION)

    async def prune_audit_log(self, older_than: timedelta) -> int:
        return await self._delete_older(AuditLogRow.at, older_than)

    async def prune_component_status(self, older_than: timedelta) -> int:
        """Status rows of pods that no longer exist."""
        return await self._delete_older(ComponentStatusRow.updated_at, older_than)

    async def prune_login_attempts(self, older_than: timedelta) -> int:
        return await self._delete_older(LoginAttemptRow.at, older_than)


class SqlLoginThrottle:
    """Failed sign-ins per key (keyed hashes; see alc.web.throttle)."""

    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    async def failures(self, keys: Sequence[str], window: timedelta) -> int:
        """The highest number of failures recorded for any of `keys` within `window`."""
        async with self._sessions() as s:
            counts = await s.scalars(
                select(func.count())
                .select_from(LoginAttemptRow)
                .where(
                    LoginAttemptRow.key.in_(list(keys)), LoginAttemptRow.at > func.now() - window
                )
                .group_by(LoginAttemptRow.key)
            )
            return max(counts, default=0)

    async def record_failure(self, keys: Sequence[str]) -> None:
        async with self._sessions.begin() as s:
            s.add_all([LoginAttemptRow(key=key) for key in keys])

    async def clear(self, key: str) -> None:
        async with self._sessions.begin() as s:
            await s.execute(delete(LoginAttemptRow).where(LoginAttemptRow.key == key))


async def ping(sessions: async_sessionmaker) -> None:
    async with sessions() as s:
        await s.execute(text("SELECT 1"))
