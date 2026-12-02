"""Language-model usage, the daily budget and the limit setting against real PostgreSQL
(issue #12). All data is invented."""

from __future__ import annotations

import asyncio
import random
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import delete, select, update

from alc.adapters.llm import metered
from alc.agent.graph import draft_snapshot
from alc.db.agent_steps import SqlAgentLog
from alc.db.knowledge import SqlKnowledgeStore
from alc.db.llm_usage import SqlAppSettings, SqlUsageStore
from alc.db.models import AuditLogRow, ConversationRow, InboundMailRow, LlmUsageRow
from alc.db.repositories import SqlMailStore, SqlStatusStore
from alc.domain import Category, Classification
from alc.domain.knowledge import AppliesTo, validate_entry
from alc.llm_prices import DEFAULT_PRICES
from alc.llm_usage import (
    BUDGET_RETRY,
    LIMIT_KEY,
    BudgetExceeded,
    CostService,
    LlmMeter,
    Purpose,
    attributed,
    berlin_day_start,
)
from alc.queue import Ack
from alc.worker import Worker
from tests.fakes import fetched_mail
from tests.integration.test_conversations import started


def row(at: datetime, cost: str | None, tokens=(1000, 100), purpose="classification", **links):
    return dict(
        at=at,
        purpose=purpose,
        model="gpt-5.4",
        input_tokens=tokens[0],
        cached_input_tokens=0,
        output_tokens=tokens[1],
        estimated_cost_usd=Decimal(cost) if cost is not None else None,
        outcome="ok",
        **links,
    )


async def test_every_total_equals_the_sum_of_its_rows(sessions):
    usage = SqlUsageStore(sessions)
    _, _, conversation = await started(sessions)
    _, _, other = await started(sessions, n=2)
    now = datetime.now(UTC)
    rng = random.Random(12)  # noqa: S311 - reproducible test data
    rows = []
    for _ in range(120):
        at = now - timedelta(days=rng.uniform(0, 45))
        cost = None if rng.random() < 0.05 else f"{rng.uniform(0, 0.05):.6f}"
        link = rng.choice([{}, {"conversation_id": conversation.id}, {"conversation_id": other.id}])
        r = row(at, cost, (rng.randint(0, 9000), rng.randint(0, 900)),
                rng.choice([p.value for p in Purpose]), **link)  # fmt: skip
        rows.append(r)
        await usage.record(**r)

    summary = await usage.summary(now)

    def total(selected):
        return sum((r["estimated_cost_usd"] or Decimal(0) for r in selected), Decimal(0))

    def tokens(selected):
        return sum(r["input_tokens"] + r["output_tokens"] for r in selected)

    start = berlin_day_start(now)
    for spend, since in (
        (summary.today, start),
        (summary.last_7_days, berlin_day_start(now, 6)),
        (summary.last_30_days, berlin_day_start(now, 29)),
        (summary.total, datetime.min.replace(tzinfo=UTC)),
    ):
        chosen = [r for r in rows if r["at"] >= since]
        assert spend.cost_usd == total(chosen)
        assert spend.tokens == tokens(chosen)
        assert spend.calls == len(chosen)
        assert spend.unpriced_calls == sum(1 for r in chosen if r["estimated_cost_usd"] is None)
    assert summary.since == min(r["at"] for r in rows)
    assert len(summary.days) == 14
    assert sum((d.spend.cost_usd for d in summary.days), Decimal(0)) == total(
        [r for r in rows if r["at"] >= berlin_day_start(now, 13)]
    )
    assert sum((s.cost_usd for s in summary.by_purpose.values()), Decimal(0)) == (
        summary.last_30_days.cost_usd
    )
    per = {
        cid: total([r for r in rows if r.get("conversation_id") == cid])
        for cid in (conversation.id, other.id)
    }
    assert summary.conversations == 2
    assert summary.average_per_conversation == (sum(per.values()) / 2).quantize(Decimal("0.000001"))
    top = max(per, key=per.get)
    assert summary.most_expensive.conversation_id == top
    assert summary.most_expensive.cost_usd == per[top]
    assert summary.most_expensive.thread_token.startswith("ALC-")


async def test_two_workers_overshoot_by_at_most_one_call_each(sessions):
    settings = SqlAppSettings(sessions)
    await settings.set(LIMIT_KEY, "0.05", "admin", previous="5.00")
    usage = SqlUsageStore(sessions)
    calls = 0

    async def call():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return type("Result", (), {"usage": {"prompt_tokens": 4000, "completion_tokens": 0}})()

    async def worker() -> int:
        meter = LlmMeter(usage=usage, settings=settings, prices=DEFAULT_PRICES)
        made = 0
        while True:
            try:
                await metered(meter, Purpose.CLASSIFICATION, "gpt-5.4", call)  # $0.01 each
            except BudgetExceeded:
                return made
            made += 1

    made = await asyncio.gather(worker(), worker())
    spent = (await usage.spend_since(berlin_day_start(datetime.now(UTC)))).cost_usd
    assert sum(made) == calls
    assert Decimal("0.05") <= spent <= Decimal("0.05") + 2 * Decimal("0.01")


async def test_a_limit_change_is_audited_with_who_from_and_to(sessions):
    settings = SqlAppSettings(sessions)
    costs = CostService(usage=SqlUsageStore(sessions), settings=settings, prices=DEFAULT_PRICES)
    await costs.set_limit("0.01", "admin")
    await costs.set_limit("5", "operator")
    async with sessions() as s:
        audit = (
            await s.scalars(
                select(AuditLogRow)
                .where(AuditLogRow.action == "app_setting_changed")
                .order_by(AuditLogRow.id)
            )
        ).all()
    assert [(a.actor, a.detail) for a in audit] == [
        ("admin", {"key": LIMIT_KEY, "from": "5.00", "to": "0.01"}),
        ("operator", {"key": LIMIT_KEY, "from": "0.01", "to": "5.00"}),
    ]
    overview = await costs.overview()
    assert overview.state.budget.limit_usd == Decimal("5.00")
    assert [c["actor"] for c in overview.changes] == ["operator", "admin"]


class MeteredClassifier:
    """A classifier whose call goes through the real guard and usage record."""

    configured = True

    def __init__(self, meter):
        self.meter = meter

    async def classify(self, subject, body_text, knowledge=None):
        async def call():
            return type("Result", (), {"usage": {"prompt_tokens": 800, "completion_tokens": 40}})()

        await metered(self.meter, Purpose.CLASSIFICATION, "gpt-5.4", call)
        return Classification(Category.NEW_ORDER_REQUEST, 0.9, "Order.")


async def test_a_tiny_limit_pauses_classification_without_losing_or_failing_mail(sessions):
    mails = SqlMailStore(sessions)
    settings = SqlAppSettings(sessions)
    usage = SqlUsageStore(sessions)
    meter = LlmMeter(usage=usage, settings=settings, prices=DEFAULT_PRICES, cache_seconds=0)
    await usage.record(**row(datetime.now(UTC), "0.020000"))
    await settings.set(LIMIT_KEY, "0.01", "admin", previous="5.00")
    (mail_id,) = await mails.insert_new([fetched_mail(1)])
    worker = Worker(
        store=mails,
        classifier=MeteredClassifier(meter),
        status=SqlStatusStore(sessions),
        instance="worker-test",
        max_attempts=2,
    )
    for _ in range(3):
        async with sessions.begin() as s:  # as if the hold had passed
            await s.execute(
                update(InboundMailRow).where(InboundMailRow.id == mail_id).values(claimed_at=None)
            )
        assert await worker.handle(mail_id, delivery=1) == Ack()
    mail = await mails.get(mail_id)
    assert mail.category is None and mail.classify_attempts == 0
    # held for BUDGET_RETRY: the sweep leaves it alone until then, and it is not "exhausted"
    assert await mails.recoverable(2, timedelta(0), timedelta(minutes=10)) == []
    assert await mails.count_exhausted(2) == 0
    async with sessions() as s:
        claimed = await s.scalar(
            select(InboundMailRow.claimed_at).where(InboundMailRow.id == mail_id)
        )
    assert claimed > datetime.now(UTC) - timedelta(minutes=10) + BUDGET_RETRY - timedelta(minutes=1)

    await settings.set(LIMIT_KEY, "5.00", "admin")
    async with sessions.begin() as s:
        await s.execute(
            update(InboundMailRow).where(InboundMailRow.id == mail_id).values(claimed_at=None)
        )
    assert await worker.handle(mail_id, delivery=1) == Ack()
    assert (await mails.get(mail_id)).category is Category.NEW_ORDER_REQUEST


async def test_deferring_agent_work_gives_back_the_attempt(sessions):
    store, mail_id, _ = await started(sessions)
    assert (await store.claim_agent(mail_id, 3, timedelta(minutes=10))).agent_attempts == 1
    await store.defer_agent(mail_id, timedelta(minutes=10), BUDGET_RETRY)
    async with sessions() as s:
        attempts, claimed = (
            await s.execute(
                select(InboundMailRow.agent_attempts, InboundMailRow.agent_claimed_at).where(
                    InboundMailRow.id == mail_id
                )
            )
        ).one()
    assert attempts == 0 and claimed is not None
    pending = await store.recoverable_agent_work(
        3, timedelta(0), timedelta(minutes=10), timedelta(days=7)
    )
    assert mail_id not in [m for m, _ in pending]


async def test_cost_and_knowledge_per_step_and_rows_outlive_their_mail(sessions):
    store, mail_id, conversation = await started(sessions)
    usage = SqlUsageStore(sessions)
    knowledge = SqlKnowledgeStore(sessions)
    draft, _ = validate_entry("Hof B", "Tor 7 heißt Hof B.", "definition", "all")
    entry_id = await knowledge.create_entry(draft, "admin")
    entry = await knowledge.get_entry(entry_id)
    key = uuid.uuid4()
    now = datetime.now(UTC)
    await store.record_step(
        conversation.id, run_id=uuid.uuid4(), node="extract", outcome="done", next="resolve",
        trigger="new_mail", started_at=now, finished_at=now,
        draft=draft_snapshot(await store.draft(conversation.id)), step_key=key,
    )  # fmt: skip
    with attributed(conversation_id=conversation.id, inbound_mail_id=mail_id, agent_step_key=key):
        await knowledge.record_use(mail_id, AppliesTo.EXTRACTION, [entry])
        meter = LlmMeter(usage=usage, settings=SqlAppSettings(sessions), prices=DEFAULT_PRICES)
        await meter.record(Purpose.EXTRACTION, "gpt-5.4", input_tokens=2000, output_tokens=200)
    with attributed(inbound_mail_id=mail_id):  # the classification, before the Conversation
        await meter.record(Purpose.CLASSIFICATION, "gpt-5.4", input_tokens=800, output_tokens=40)

    log = SqlAgentLog(sessions)
    by_step, total = await log.step_usage(conversation.id)
    assert by_step[key].tokens == 2200 and by_step[key].cost_usd == Decimal("0.008000")
    assert total.calls == 2 and total.tokens == 3040
    used = await log.step_knowledge(conversation.id)
    assert [(k.title, k.version) for k in used[key]] == [("Hof B", 1)]
    steps = await log.steps(conversation.id)
    assert steps[-1].step_key == key

    # the retention purge deletes mail and Conversation; cost rows stay, links nulled
    async with sessions.begin() as s:
        await s.execute(delete(InboundMailRow).where(InboundMailRow.id == mail_id))
        await s.execute(delete(ConversationRow).where(ConversationRow.id == conversation.id))
    async with sessions() as s:
        left = (await s.execute(select(LlmUsageRow))).scalars().all()
    assert len(left) == 2
    assert all(r.conversation_id is None and r.inbound_mail_id is None for r in left)
    assert {r.agent_step_key for r in left} == {key, None}
    summary = await usage.summary(datetime.now(UTC))
    assert summary.total.calls == 2 and summary.conversations == 0


# --- review 18: Berlin calendar days, and old rows go --------------------------------------


async def test_windows_are_berlin_calendar_days_across_a_clock_change(sessions):
    """Summer time ended on 2026-10-25. Seven Berlin days before 2026-10-27 start at
    2026-10-21 00:00 CEST (22:00 UTC the day before), not 24 hours after it."""
    usage = SqlUsageStore(sessions)
    now = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)
    inside = datetime(2026, 10, 20, 22, 30, tzinfo=UTC)  # 00:30 on 21 Oct in Berlin
    outside = datetime(2026, 10, 20, 21, 30, tzinfo=UTC)  # 23:30 on 20 Oct in Berlin
    await usage.record(**row(inside, "0.010000"))
    await usage.record(**row(outside, "0.020000"))

    summary = await usage.summary(now)

    assert summary.last_7_days.cost_usd == Decimal("0.010000")
    assert summary.last_30_days.cost_usd == Decimal("0.030000")
    days = {d.day.isoformat(): d.spend.cost_usd for d in summary.days}
    assert days["2026-10-21"] == Decimal("0.010000")
    assert days["2026-10-20"] == Decimal("0.020000")


async def test_the_retention_purge_removes_usage_rows_older_than_400_days(sessions):
    from alc.db.repositories import SqlMaintenance

    usage = SqlUsageStore(sessions)
    now = datetime.now(UTC)
    await usage.record(**row(now - timedelta(days=401), "0.010000"))
    await usage.record(**row(now - timedelta(days=399), "0.020000"))

    await SqlMaintenance(sessions).purge_inbound_mail(90)

    async with sessions() as s:
        kept = (await s.scalars(select(LlmUsageRow.estimated_cost_usd))).all()
        audit = await s.scalar(
            select(AuditLogRow.detail)
            .where(AuditLogRow.action == "retention_purge")
            .order_by(AuditLogRow.at.desc())
        )
    assert kept == [Decimal("0.020000")]
    assert audit["llm_usage_deleted"] == 1
    assert await SqlMaintenance(sessions).prune_llm_usage() == 0
