"""Claims, bounded recovery, retention and login throttling against real PostgreSQL."""

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text, update

from alc.db.models import AuditLogRow, ComponentStatusRow, InboundMailRow, LoginAttemptRow
from alc.db.repositories import SqlLoginThrottle, SqlMailStore, SqlMaintenance, SqlStatusStore
from alc.domain import Category, Classification
from alc.worker import CLAIM_TTL, Worker
from tests.fakes import FakeClassifier, fetched_mail

TTL = timedelta(minutes=3)


async def _age(sessions, mail_id, *, created=None, claimed=None, received=None):
    values = {}
    if created is not None:
        values["created_at"] = func.now() - created
    if claimed is not None:
        values["claimed_at"] = func.now() - claimed
    if received is not None:
        values["received_at"] = func.now() - received
    async with sessions.begin() as s:
        await s.execute(update(InboundMailRow).where(InboundMailRow.id == mail_id).values(values))


async def test_claim_counts_attempts_and_is_exclusive(sessions):
    store = SqlMailStore(sessions)
    (mail_id,) = await store.insert_new([fetched_mail(1)])

    first = await store.claim(mail_id, 5, TTL)
    assert first is not None and first.classify_attempts == 1
    assert await store.claim(mail_id, 5, TTL) is None  # held by the first claim

    await store.release(mail_id, TTL, timedelta(0))  # free again at once
    second = await store.claim(mail_id, 5, TTL)
    assert second is not None and second.classify_attempts == 2


async def test_claim_respects_max_attempts_and_classified_mail(sessions):
    store = SqlMailStore(sessions)
    a, b = await store.insert_new([fetched_mail(1), fetched_mail(2)])
    for _ in range(2):
        assert await store.claim(a, 2, TTL) is not None
        await store.release(a, TTL, timedelta(0))
    assert await store.claim(a, 2, TTL) is None
    assert await store.count_exhausted(2) == 1

    await store.store_classification(
        b, Classification(Category.NOT_RELEVANT, 0.5, "Newsletter."), datetime.now(UTC)
    )
    assert await store.claim(b, 5, TTL) is None


async def test_release_keeps_the_claim_until_the_retry_is_due(sessions):
    store = SqlMailStore(sessions)
    (mail_id,) = await store.insert_new([fetched_mail(1)])
    await store.claim(mail_id, 5, TTL)
    await store.release(mail_id, TTL, timedelta(seconds=60))
    assert await store.claim(mail_id, 5, TTL) is None
    await _age(sessions, mail_id, claimed=TTL + timedelta(seconds=1))
    assert await store.claim(mail_id, 5, TTL) is not None


async def test_two_workers_racing_on_one_mail_make_exactly_one_llm_call(sessions):
    store = SqlMailStore(sessions)
    (mail_id,) = await store.insert_new([fetched_mail(1)])
    calls = []

    class SlowClassifier(FakeClassifier):
        async def classify(self, subject, body_text):
            calls.append(subject)
            await asyncio.sleep(0.3)
            return self.result

    def worker(name):
        return Worker(
            store=SqlMailStore(sessions),
            classifier=SlowClassifier(),
            status=SqlStatusStore(sessions),
            instance=name,
        )

    outcomes = await asyncio.gather(
        *(worker(f"w{i}").handle(mail_id, delivery=1) for i in range(4))
    )

    assert len(calls) == 1
    assert {type(o).__name__ for o in outcomes} == {"Ack"}
    mail = await store.get(mail_id)
    assert mail.category is Category.NEW_ORDER_REQUEST
    assert mail.classify_attempts == 1
    async with sessions() as s:
        audits = await s.scalar(
            select(func.count()).select_from(AuditLogRow).where(AuditLogRow.action == "classify")
        )
    assert audits == 1


async def test_recoverable_lists_only_mail_nobody_works_on(sessions):
    store = SqlMailStore(sessions)
    fresh, idle, claimed, stale, exhausted, done = await store.insert_new(
        [fetched_mail(n, minutes=n) for n in range(1, 7)]
    )
    for mail_id in (idle, claimed, stale, exhausted, done):
        await _age(sessions, mail_id, created=timedelta(minutes=10))
    await store.claim(claimed, 5, TTL)
    await store.claim(stale, 5, TTL)
    await _age(sessions, stale, claimed=timedelta(minutes=4))
    async with sessions.begin() as s:
        await s.execute(
            update(InboundMailRow).where(InboundMailRow.id == exhausted).values(classify_attempts=5)
        )
    await store.store_classification(
        done, Classification(Category.GENERAL_INQUIRY, 0.6, "A question."), datetime.now(UTC)
    )

    rows = await store.recoverable(5, timedelta(minutes=2), TTL)

    assert rows == [(idle, 0), (stale, 1)]
    assert fresh not in [r[0] for r in rows]


async def test_retention_purge_deletes_old_mail_and_audits_the_count_only(sessions):
    store = SqlMailStore(sessions)
    old, recent = await store.insert_new([fetched_mail(1), fetched_mail(2)])
    await _age(sessions, old, received=timedelta(days=91))
    await _age(sessions, recent, received=timedelta(days=89))

    deleted = await SqlMaintenance(sessions).purge_inbound_mail(90)

    assert deleted == 1
    assert await store.get(old) is None
    assert await store.get(recent) is not None
    async with sessions() as s:
        (row,) = list(
            await s.scalars(select(AuditLogRow).where(AuditLogRow.action == "retention_purge"))
        )
    assert row.actor == "scheduler"
    assert row.subject_type == "inbound_mail"
    assert row.subject_id is None
    assert row.detail == {
        "deleted": 1,
        "conversations_deleted": 0,
        "llm_usage_deleted": 0,
        "feedback_cases_blocked": 0,
        "retention_days": 90,
    }


async def test_prunes_old_audit_rows_stale_status_and_old_login_attempts(sessions):
    maintenance = SqlMaintenance(sessions)
    await SqlStatusStore(sessions).report("worker", "alc-worker-gone", "online", "Heartbeat")
    await SqlStatusStore(sessions).report("web", "alc-web-live", "online", "Heartbeat")
    async with sessions.begin() as s:
        s.add(AuditLogRow(actor="agent", action="classify", at=func.now() - timedelta(days=401)))
        s.add(AuditLogRow(actor="agent", action="classify", at=func.now() - timedelta(days=10)))
        s.add(LoginAttemptRow(key="k-old", at=func.now() - timedelta(days=2)))
        s.add(LoginAttemptRow(key="k-new", at=func.now()))
        await s.execute(
            update(ComponentStatusRow)
            .where(ComponentStatusRow.instance == "alc-worker-gone")
            .values(updated_at=func.now() - timedelta(days=2))
        )

    assert await maintenance.prune_audit_log(timedelta(days=400)) == 1
    assert await maintenance.prune_component_status(timedelta(days=1)) == 1
    assert await maintenance.prune_login_attempts(timedelta(days=1)) == 1
    async with sessions() as s:
        instances = set(await s.scalars(select(ComponentStatusRow.instance)))
        keys = set(await s.scalars(select(LoginAttemptRow.key)))
    assert instances == {"alc-web-live"}
    assert keys == {"k-new"}


async def test_login_throttle_counts_failures_per_key_in_the_window(sessions):
    throttle = SqlLoginThrottle(sessions)
    for _ in range(3):
        await throttle.record_failure(["user-a", "ip-1"])
    await throttle.record_failure(["user-b", "ip-1"])
    async with sessions.begin() as s:
        s.add(LoginAttemptRow(key="user-b", at=func.now() - timedelta(minutes=16)))

    assert await throttle.failures(["user-a", "ip-2"], timedelta(minutes=15)) == 3
    assert await throttle.failures(["user-b", "ip-9"], timedelta(minutes=15)) == 1
    assert await throttle.failures(["user-c", "ip-1"], timedelta(minutes=15)) == 4
    await throttle.clear("user-a")
    assert await throttle.failures(["user-a"], timedelta(minutes=15)) == 0


async def test_claim_ttl_matches_the_sweep_contract():
    assert timedelta(minutes=3) == CLAIM_TTL


async def test_inbound_mail_has_the_claim_columns(sessions):
    async with sessions() as s:
        cols = set(
            await s.scalars(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'inbound_mail'"
                )
            )
        )
        default = await s.scalar(
            text(
                "SELECT column_default FROM information_schema.columns "
                "WHERE table_name = 'inbound_mail' AND column_name = 'classify_attempts'"
            )
        )
    assert {"classify_attempts", "claimed_at"} <= cols
    assert default == "0"
