"""Burst mail and the scaling history against real PostgreSQL and NATS JetStream."""

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text

from alc.db.conversations import SqlConversationStore
from alc.db.models import AuditLogRow, ConversationRow, InboundMailRow, ScalingSampleRow
from alc.db.repositories import SqlMailStore, SqlStatusStore
from alc.db.scaling import SqlBurstMail, SqlScalingSamples
from alc.domain import Category
from alc.domain.burst import StandInClassifier, burst_mails
from alc.queue import JetStreamQueue, dedup_id
from alc.runtime import STOPPED, STOPPING
from alc.worker import Worker
from tests.fakes import FakeClassifier


async def no_sleep(_):
    return None


async def test_burst_is_stored_marked_audited_and_removed(sessions):
    burst = SqlBurstMail(sessions)
    now = datetime.now(UTC)
    ids = await burst.insert([m for m, _ in burst_mails(10, now)], actor="admin")
    assert len(ids) == 10
    assert await burst.count() == 10
    mail = await SqlMailStore(sessions).get(ids[0])
    assert mail.load_test and mail.simulated

    assert await burst.remove(actor="admin") == 10
    assert await burst.count() == 0
    async with sessions() as s:
        audit = (await s.scalars(select(AuditLogRow).order_by(AuditLogRow.id))).all()
    assert [(a.actor, a.action, a.detail) for a in audit] == [
        ("admin", "burst_mail_sent", {"count": 10}),
        ("admin", "burst_mail_removed", {"deleted": 10}),
    ]


async def test_removing_burst_mail_leaves_other_mail_alone(sessions):
    from tests.fakes import fetched_mail

    await SqlMailStore(sessions).insert_new([fetched_mail(1)])
    await SqlBurstMail(sessions).insert(
        [m for m, _ in burst_mails(3, datetime.now(UTC))], actor="cli"
    )
    assert await SqlBurstMail(sessions).remove(actor="cli") == 3
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(InboundMailRow)) == 1


async def test_a_burst_through_the_queue_is_categorised_without_the_model_or_a_conversation(
    nats_url, sessions
):
    queue = JetStreamQueue(nats_url)
    await queue.connect()
    burst = SqlBurstMail(sessions)
    ids = await burst.insert([m for m, _ in burst_mails(10, datetime.now(UTC))], actor="it")
    for mail_id in ids:
        await queue.publish_mail(mail_id, dedup_id=dedup_id(mail_id, 0))
    model = FakeClassifier()
    worker = Worker(
        store=SqlMailStore(sessions),
        classifier=model,
        status=SqlStatusStore(sessions),
        instance="worker-it",
        conversations=SqlConversationStore(sessions),
        agent=object(),  # must never be reached for burst mail
        stand_in=StandInClassifier(sleep=no_sleep),
    )
    stop = asyncio.Event()
    consumer = asyncio.create_task(queue.consume(worker.handle, stop))
    try:
        async with asyncio.timeout(30):
            while (await burst.stats(max_deliver=5)).unclassified:
                await asyncio.sleep(0.2)
    finally:
        stop.set()
        await consumer
        await queue.close()

    stats = await burst.stats(max_deliver=5)
    assert (stats.total, stats.classified, stats.over_limit, stats.in_conversation) == (
        10,
        10,
        0,
        0,
    )
    assert model.calls == []
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(ConversationRow)) == 0
        categories = set(await s.scalars(select(InboundMailRow.category)))
    assert categories == {c.value for c in Category}


async def test_the_sweep_does_not_try_to_start_conversations_for_burst_mail(sessions):
    burst = SqlBurstMail(sessions)
    (mail_id,) = await burst.insert([burst_mails(1, datetime.now(UTC))[0][0]], actor="it")
    async with sessions.begin() as s:
        await s.execute(
            text(
                "UPDATE inbound_mail SET category = 'New Order Request', "
                "classified_at = now() - interval '1 hour' WHERE id = :id"
            ),
            {"id": mail_id},
        )
    work = await SqlConversationStore(sessions).recoverable_agent_work(
        5, timedelta(minutes=2), timedelta(minutes=5), timedelta(days=7)
    )
    assert mail_id not in [i for i, _ in work]


async def test_scaling_samples_count_running_workers_and_are_pruned(sessions):
    status = SqlStatusStore(sessions)
    await status.report("worker", "alc-worker-a", "online", "Heartbeat")
    await status.report("worker", "alc-worker-b", "degraded", "Waiting for the queue")
    await status.report("worker", "alc-worker-c", "unknown", STOPPING)
    await status.report("worker", "alc-worker-d", "offline", STOPPED)
    await status.report("web", "alc-web-a", "online", "Heartbeat")
    samples = SqlScalingSamples(sessions)
    async with sessions.begin() as s:
        s.add(ScalingSampleRow(at=datetime.now(UTC) - timedelta(days=2), queue_depth=1, workers=1))

    assert await samples.record(queue_depth=7) == 2
    recent = await samples.recent(timedelta(minutes=10))
    assert [(r.queue_depth, r.workers) for r in recent] == [(7, 2)]
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(ScalingSampleRow)) == 1
        await s.execute(text("DELETE FROM scaling_sample"))
        await s.commit()
