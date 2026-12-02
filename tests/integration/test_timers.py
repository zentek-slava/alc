"""Timers against real PostgreSQL: candidates, one reminder per waiting period under two
schedulers, conditional stalling, Salesforce Outbound Requests, Skip time and the
retention purge. Mail sending and Salesforce are fakes. All data is invented."""

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select, update

from alc.db.conversations import SqlConversationStore
from alc.db.models import (
    AgentReplyRow,
    AuditLogRow,
    ConversationRow,
    InboundMailRow,
    OrderDraftRow,
    OutboundRequestRow,
)
from alc.db.repositories import SqlMaintenance
from alc.domain.orders import DraftState, OutboundMode, OutboundTarget, ReplyKind, ReplyState
from alc.domain.timers import TimerPolicy
from alc.timers import Timers
from tests.fakes import FakeCaseCreator, FakeMailSender
from tests.integration.test_conversations import started

SENDER = "disponent1@beispiel-gmbh.example"


async def waiting(sessions, n=1, state=DraftState.AWAITING_CONFIRMATION, since=None):
    store, mail_id, conversation = await started(sessions, n=n, sender_address=SENDER)
    await store.mark_handled(mail_id)
    draft = await store.draft(conversation.id)
    await store.update_draft(
        draft.id,
        state=state,
        customer_number="1000001",
        customer_name="Beispiel Bau GmbH",
        location_name="Lager Nord",
        container="Absetzmulde 7 cbm",
        action="tauschen",
        quantity=1,
        requested_date=date(2026, 12, 8),
        awaiting_since=since or datetime.now(UTC),
    )
    await store.record_reply(
        conversation.id,
        mail_id,
        ReplyKind.CONFIRMATION_REQUEST,
        state=ReplyState.SENT,
        intended_recipient=SENDER,
        actual_recipient="allowed@example.test",
        subject=f"[{conversation.thread_token}] Bitte bestätigen Sie Ihren Auftrag",
        body_text="Guten Tag, ...",
        provider_message_id="m",
    )
    return store, mail_id, conversation


def timers(store, clock=None, switch_on=False, sender=None, cases=None):
    return Timers(
        store=store,
        sender=sender or FakeMailSender(),
        cases=cases or FakeCaseCreator(enabled=switch_on),
        policy=TimerPolicy(),
        clock=clock or (lambda: datetime.now(UTC)),
    )


async def test_candidates_are_long_waiting_drafts_and_stalled_ones_without_a_case(sessions):
    now = datetime.now(UTC)
    store, _, old = await waiting(sessions, 1, since=now - timedelta(days=4))
    await waiting(sessions, 2, since=now - timedelta(days=1))
    assert await store.timer_candidates(now - timedelta(days=3)) == [old.id]
    draft = await store.draft(old.id)
    assert await store.stall(draft.id, now - timedelta(days=7)) is None  # not long enough
    assert await store.stall(draft.id, now) == DraftState.AWAITING_CONFIRMATION
    assert await store.stall(draft.id, now) is None  # once
    assert await store.stalled_from(draft.id) == DraftState.AWAITING_CONFIRMATION
    assert await store.timer_candidates(now - timedelta(days=3)) == [old.id]
    await store.record_outbound(
        draft.id, OutboundTarget.SALESFORCE, OutboundMode.STUBBED, {"Subject": "x"}
    )
    assert await store.timer_candidates(now - timedelta(days=3)) == []


async def test_two_schedulers_send_one_reminder_per_waiting_period(sessions):
    store, mail_id, conversation = await waiting(
        sessions, since=datetime.now(UTC) - timedelta(days=3, minutes=1)
    )
    sender = FakeMailSender()
    a, b = timers(store, sender=sender), timers(SqlConversationStore(sessions), sender=sender)
    await asyncio.gather(a.run_once(), b.run_once())
    await asyncio.gather(a.run_once(), b.run_once())
    assert len(sender.sent) == 1
    async with sessions() as s:
        (reminder,) = await s.scalars(
            select(AgentReplyRow).where(AgentReplyRow.kind == ReplyKind.REMINDER.value)
        )
    assert reminder.inbound_mail_id == mail_id
    assert reminder.subject.startswith(f"[{conversation.thread_token}] Erinnerung")
    assert await store.waited_on_mail(conversation.id) == mail_id  # reminders do not count


async def test_stalled_records_one_salesforce_request_with_its_case_id(sessions):
    store, _, conversation = await waiting(
        sessions, since=datetime.now(UTC) - timedelta(days=7, minutes=1)
    )
    cases = FakeCaseCreator(enabled=True)
    one, two = timers(store, cases=cases), timers(SqlConversationStore(sessions), cases=cases)
    await asyncio.gather(one.run_once(), two.run_once())
    await one.run_once()
    assert len(cases.payloads) == 1
    (request,) = await store.outbound_requests(OutboundTarget.SALESFORCE)
    assert request.mode == OutboundMode.REAL and request.external_id == "500TEST00000000001"
    assert request.thread_token == conversation.thread_token
    assert await store.salesforce_counts() == {"stubbed": 0, "real": 1}
    view = await store.view(conversation.id)
    assert view.draft.state == DraftState.STALLED and view.draft.awaiting_since is None
    (event,) = view.events
    assert event.kind == "stalled" and event.detail["from"] == "Awaiting Confirmation"
    async with sessions() as s:
        audit = list(await s.scalars(select(AuditLogRow).order_by(AuditLogRow.id)))
    stalled = [r for r in audit if r.action == "draft_state" and r.detail["to"] == "Stalled"]
    assert [r.actor for r in stalled] == ["scheduler"]
    (outbound,) = [r for r in audit if r.action == "outbound_request"]
    assert outbound.actor == "scheduler"
    assert outbound.detail == {
        "order_draft_id": str(view.draft.id),
        "target": "salesforce",
        "mode": "real",
    }
    for r in audit:  # ids and states only
        assert SENDER not in str(r.detail) and "Beispiel" not in str(r.detail)


async def test_a_late_sender_answer_waiting_for_the_worker_suppresses_the_timers(sessions):
    store, _, conversation = await waiting(sessions, since=datetime.now(UTC) - timedelta(days=8))
    async with sessions.begin() as s:
        s.add(
            InboundMailRow(
                graph_id="g-late",
                internet_message_id="<late@beispiel-gmbh.example>",
                sender_address=SENDER,
                subject=f"AW: [{conversation.thread_token}]",
                received_at=func.now(),
                conversation_id=conversation.id,
            )
        )
    sender = FakeMailSender()
    report = await timers(store, sender=sender).run_once()
    assert (report.reminded, report.stalled) == (0, 0) and sender.sent == []


async def test_skip_time_moves_only_the_waiting_clock_and_is_audited(sessions):
    store, _, conversation = await waiting(sessions)
    before_draft = await store.draft(conversation.id)
    before_conv = await store.get(conversation.id)
    assert await store.latest_time_skip() == 0
    assert await store.skip_time(conversation.id, 3, "admin") == "skipped"
    after = await store.draft(conversation.id)
    assert before_draft.awaiting_since - after.awaiting_since == timedelta(days=3)
    assert (await store.get(conversation.id)).last_activity_at == before_conv.last_activity_at
    assert await store.latest_time_skip() > 0
    (event,) = (await store.view(conversation.id)).events
    assert event.kind == "time_skipped" and event.detail["simulated"] is True
    async with sessions() as s:
        row = await s.scalar(select(AuditLogRow).where(AuditLogRow.action == "time_skipped"))
    assert row.actor == "admin" and row.detail["days"] == 3

    report = await timers(store).run_once()  # the system clock did not move
    assert report.reminded == 1
    assert await store.skip_time(conversation.id, 7, "admin") == "skipped"
    assert (await timers(store).run_once()).stalled == 1
    assert await store.skip_time(conversation.id, 1, "admin") == "not_waiting"

    assert await store.skip_time(uuid.uuid4(), 1, "admin") == "not_found"


async def test_retention_purge_covers_reminders_and_salesforce_requests(sessions):
    store, _, conversation = await waiting(
        sessions, since=datetime.now(UTC) - timedelta(days=3, minutes=1)
    )
    await timers(store).run_once()
    await store.skip_time(conversation.id, 7, "admin")
    await timers(store).run_once()
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(OutboundRequestRow)) == 1
        kinds = set(await s.scalars(select(AgentReplyRow.kind)))
    assert kinds == {"confirmation_request", "reminder"}

    maintenance = SqlMaintenance(sessions)
    await maintenance.purge_inbound_mail(90)  # recent: kept
    assert await store.get(conversation.id) is not None
    async with sessions.begin() as s:
        await s.execute(
            update(ConversationRow)
            .where(ConversationRow.id == conversation.id)
            .values(last_activity_at=func.now() - timedelta(days=91))
        )
    await maintenance.purge_inbound_mail(90)
    async with sessions() as s:
        for table in (
            ConversationRow,
            OrderDraftRow,
            InboundMailRow,
            AgentReplyRow,
            OutboundRequestRow,
        ):
            assert await s.scalar(select(func.count()).select_from(table)) == 0, table
