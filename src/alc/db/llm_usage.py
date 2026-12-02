"""PostgreSQL language-model usage (llm_usage) and UI settings (app_setting)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Date, case, cast, func, literal_column, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from alc.db.models import (
    AgentStepRow,
    AppSettingRow,
    AuditLogRow,
    ConversationRow,
    InboundMailRow,
    LlmUsageRow,
)
from alc.llm_usage import Spend, berlin_day_start

_TOKENS = LlmUsageRow.input_tokens + LlmUsageRow.output_tokens
_UNPRICED = case(
    ((LlmUsageRow.estimated_cost_usd.is_(None)) & (LlmUsageRow.outcome == "ok"), 1), else_=0
)
_BERLIN_DAY = cast(func.timezone("Europe/Berlin", LlmUsageRow.at), Date)


def _spend(row) -> Spend:
    cost, tokens, calls, unpriced = row
    return Spend(
        cost_usd=Decimal(cost or 0), tokens=int(tokens or 0), calls=int(calls or 0),
        unpriced_calls=int(unpriced or 0),
    )  # fmt: skip


_SPEND_COLUMNS = (
    func.coalesce(func.sum(LlmUsageRow.estimated_cost_usd), 0),
    func.coalesce(func.sum(_TOKENS), 0),
    func.count(LlmUsageRow.id),
    func.coalesce(func.sum(_UNPRICED), 0),
)


@dataclass(frozen=True)
class DaySpend:
    day: date
    spend: Spend


@dataclass(frozen=True)
class ConversationCost:
    conversation_id: uuid.UUID
    thread_token: str | None
    cost_usd: Decimal
    tokens: int


@dataclass(frozen=True)
class UsageSummary:
    today: Spend
    last_7_days: Spend
    last_30_days: Spend
    total: Spend
    since: datetime | None  # the first recorded call
    days: list[DaySpend]  # the last 14 Berlin days, oldest first, gaps filled
    by_purpose: dict[str, Spend]  # last 30 days
    conversations: int = 0  # Conversations with recorded calls
    average_per_conversation: Decimal | None = None
    most_expensive: ConversationCost | None = None


@dataclass(frozen=True)
class StepCost:
    tokens: int = 0
    cost_usd: Decimal = Decimal(0)
    calls: int = 0
    unpriced_calls: int = 0


@dataclass(frozen=True)
class ConversationUsage:
    by_step: dict[uuid.UUID, StepCost] = field(default_factory=dict)
    total: Spend = field(default_factory=Spend)


class SqlUsageStore:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    async def record(self, **values: Any) -> None:
        async with self._sessions.begin() as s:
            s.add(LlmUsageRow(**values))

    async def spend_since(self, since: datetime) -> Spend:
        async with self._sessions() as s:
            row = (await s.execute(select(*_SPEND_COLUMNS).where(LlmUsageRow.at >= since))).one()
            return _spend(row)

    async def summary(self, now: datetime, days: int = 14) -> UsageSummary:
        today_start = berlin_day_start(now)
        async with self._sessions() as s:

            async def spend(*where) -> Spend:
                return _spend((await s.execute(select(*_SPEND_COLUMNS).where(*where))).one())

            # Windows of Berlin calendar days (today and the days before it).
            month_start = berlin_day_start(now, 29)
            today = await spend(LlmUsageRow.at >= today_start)
            week = await spend(LlmUsageRow.at >= berlin_day_start(now, 6))
            month = await spend(LlmUsageRow.at >= month_start)
            total = await spend()
            since = await s.scalar(select(func.min(LlmUsageRow.at)))
            first_day = berlin_day_start(now, days - 1)
            rows = await s.execute(
                select(_BERLIN_DAY, *_SPEND_COLUMNS)
                .where(LlmUsageRow.at >= first_day)
                .group_by(_BERLIN_DAY)
            )
            per_day = {d: _spend(rest) for d, *rest in rows}
            purposes = await s.execute(
                select(LlmUsageRow.purpose, *_SPEND_COLUMNS)
                .where(LlmUsageRow.at >= month_start)
                .group_by(LlmUsageRow.purpose)
            )
            by_purpose = {p: _spend(rest) for p, *rest in purposes}
            per_conversation = (
                select(
                    LlmUsageRow.conversation_id.label("cid"),
                    func.coalesce(func.sum(LlmUsageRow.estimated_cost_usd), 0).label("cost"),
                    func.coalesce(func.sum(_TOKENS), 0).label("tokens"),
                )
                .where(LlmUsageRow.conversation_id.is_not(None))
                .group_by(LlmUsageRow.conversation_id)
                .subquery()
            )
            count, average = (
                await s.execute(select(func.count(), func.avg(per_conversation.c.cost)))
            ).one()
            top = (
                await s.execute(
                    select(
                        per_conversation.c.cid,
                        ConversationRow.thread_token,
                        per_conversation.c.cost,
                        per_conversation.c.tokens,
                    )
                    .outerjoin(ConversationRow, ConversationRow.id == per_conversation.c.cid)
                    .order_by(per_conversation.c.cost.desc(), per_conversation.c.tokens.desc())
                    .limit(1)
                )
            ).first()
        first = berlin_date(now) - timedelta(days=days - 1)
        filled = [
            DaySpend(first + timedelta(days=i), per_day.get(first + timedelta(days=i), Spend()))
            for i in range(days)
        ]
        return UsageSummary(
            today=today,
            last_7_days=week,
            last_30_days=month,
            total=total,
            since=since,
            days=filled,
            by_purpose=by_purpose,
            conversations=int(count or 0),
            average_per_conversation=(
                Decimal(average).quantize(Decimal("0.000001")) if average is not None else None
            ),
            most_expensive=(
                ConversationCost(top[0], top[1], Decimal(top[2]), int(top[3])) if top else None
            ),
        )

    async def for_conversation(self, conversation_id: uuid.UUID) -> ConversationUsage:
        """Per agent step, and the Conversation's total (its mails' categorisation
        included, which happens before the Conversation exists)."""
        mails = select(InboundMailRow.id).where(InboundMailRow.conversation_id == conversation_id)
        mine = or_(
            LlmUsageRow.conversation_id == conversation_id,
            LlmUsageRow.inbound_mail_id.in_(mails),
        )
        async with self._sessions() as s:
            total = _spend((await s.execute(select(*_SPEND_COLUMNS).where(mine))).one())
            rows = await s.execute(
                select(LlmUsageRow.agent_step_key, *_SPEND_COLUMNS)
                .where(mine, LlmUsageRow.agent_step_key.is_not(None))
                .group_by(LlmUsageRow.agent_step_key)
            )
            by_step = {
                key: StepCost(int(tokens), Decimal(cost), int(calls), int(unpriced))
                for key, cost, tokens, calls, unpriced in rows
            }
        return ConversationUsage(by_step=by_step, total=total)

    async def steps_with_keys(self, conversation_id: uuid.UUID) -> list[uuid.UUID]:
        async with self._sessions() as s:
            rows = await s.scalars(
                select(AgentStepRow.step_key).where(
                    AgentStepRow.conversation_id == conversation_id,
                    AgentStepRow.step_key.is_not(None),
                )
            )
            return list(rows)


def berlin_date(now: datetime) -> date:
    from alc.domain.orders import berlin_date as _berlin_date

    return _berlin_date(now)


class SqlAppSettings:
    """UI-changed settings; every change is audited with who, from and to."""

    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    async def get_many(self, keys: Sequence[str]) -> dict[str, Any]:
        async with self._sessions() as s:
            rows = await s.execute(
                select(AppSettingRow.key, AppSettingRow.value).where(AppSettingRow.key.in_(keys))
            )
            return {k: v for k, v in rows}

    async def changes(self, limit: int = 5) -> list[dict[str, Any]]:
        """The latest audited changes, newest first."""
        async with self._sessions() as s:
            rows = await s.scalars(
                select(AuditLogRow)
                .where(AuditLogRow.action == "app_setting_changed")
                .order_by(AuditLogRow.id.desc())
                .limit(limit)
            )
            return [
                {
                    "actor": r.actor,
                    "at": r.at,
                    "key": (r.detail or {}).get("key"),
                    "from": (r.detail or {}).get("from"),
                    "to": (r.detail or {}).get("to"),
                }
                for r in rows
            ]

    async def set(self, key: str, value: Any, actor: str, previous: Any = None) -> None:
        """Store `value` and write an audit row {key, from, to}; `previous` is the value
        the person saw (the effective default when nothing was stored yet)."""
        async with self._sessions.begin() as s:
            stored = await s.scalar(
                select(AppSettingRow.value).where(AppSettingRow.key == key).with_for_update()
            )
            before = stored if stored is not None else previous
            stmt = insert(AppSettingRow).values(
                key=key, value=value, updated_by=actor, updated_at=func.now()
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["key"],
                set_={
                    "value": stmt.excluded.value,
                    "updated_by": stmt.excluded.updated_by,
                    "updated_at": literal_column("now()"),
                },
            )
            await s.execute(stmt)
            s.add(
                AuditLogRow(
                    actor=actor,
                    action="app_setting_changed",
                    subject_type="app_setting",
                    subject_id=key,
                    detail={"key": key, "from": before, "to": value},
                )
            )
