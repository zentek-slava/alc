from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from alc.auth import verify_password
from alc.db.models import AuditLogRow
from alc.db.repositories import SqlMailStore, SqlStatusStore, SqlUserStore, ping
from alc.domain import Category, Classification
from alc.poller import Poller
from tests.fakes import BASE_TIME, FakeMailSource, FakePublisher, fetched_mail


async def test_ping(sessions):
    await ping(sessions)


async def test_admin_is_seeded_once(sessions):
    users = SqlUserStore(sessions)
    assert await users.count() == 1
    admin = await users.get("admin")
    assert admin is not None
    assert verify_password(admin.password_hash, "test-only-password")


async def test_insert_new_is_unique_on_internet_message_id(sessions):
    store = SqlMailStore(sessions)
    first = await store.insert_new([fetched_mail(1), fetched_mail(2, minutes=3)])
    again = await store.insert_new([fetched_mail(1), fetched_mail(2), fetched_mail(3, minutes=5)])

    assert len(first) == 2
    assert len(again) == 1
    assert await store.latest_received_at() == BASE_TIME + timedelta(minutes=5)
    recent = await store.list_recent()
    assert [m.graph_id for m in recent] == ["graph-3", "graph-2", "graph-1"]


async def test_poller_against_real_database_is_idempotent(sessions):
    store, publisher = SqlMailStore(sessions), FakePublisher()
    source = FakeMailSource([fetched_mail(n, minutes=n) for n in range(1, 4)])

    for _ in range(2):  # second run simulates a restart
        poller = Poller(
            source=source,
            store=store,
            publisher=publisher,
            status=SqlStatusStore(sessions),
            instance="poller-it",
            clock=lambda: BASE_TIME + timedelta(hours=1),
        )
        await poller.poll_once()

    assert len(await store.list_recent()) == 3
    assert len(publisher.published) == 3


async def test_store_classification_writes_audit_row_once(sessions):
    store = SqlMailStore(sessions)
    (mail_id,) = await store.insert_new([fetched_mail(1)])
    result = Classification(Category.NEW_ORDER_REQUEST, 0.9, "The Sender orders a container.")
    at = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)

    assert await store.store_classification(mail_id, result, at) is True
    assert await store.store_classification(mail_id, result, at) is False

    mail = await store.get(mail_id)
    assert mail.category is Category.NEW_ORDER_REQUEST
    assert await store.unclassified_ids() == []
    async with sessions() as s:
        rows = list(await s.scalars(select(AuditLogRow).where(AuditLogRow.action == "classify")))
    assert len(rows) == 1
    assert rows[0].actor == "agent"
    assert rows[0].subject_id == str(mail_id)
    assert rows[0].detail == {"category": "New Order Request", "confidence": 0.9}


async def test_status_report_upserts_and_keeps_last_ok(sessions):
    status = SqlStatusStore(sessions)
    await status.report("graph", "-", "online", "ok")
    await status.report("graph", "-", "offline", "Token request failed (HTTP 401)", ok=False)

    now, rows = await status.snapshot()
    (row,) = [r for r in rows if r.component == "graph"]
    assert row.state == "offline"
    assert row.last_ok_at is not None
    assert row.updated_at <= now
