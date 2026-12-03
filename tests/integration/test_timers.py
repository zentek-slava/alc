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
from alc.domain.orders import (
    DraftState,
    OutboundMode,
    OutboundState,
    OutboundTarget,
    ReplyKind,
    ReplyState,
    summary_fingerprint,
)
from alc.domain.timers import TimerPolicy
from alc.timers import BATCH, Timers
from tests.fakes import FakeCaseCreator, FakeMailSender
from tests.integration.test_conversations import started

SENDER = "disponent1@beispiel-gmbh.example"


async def waiting(sessions, n=1, state=DraftState.AWAITING_CONFIRMATION, since=None):
    store, mail_id, conversation = await started(sessions, n=n, sender_address=SENDER)
    await store.mark_handled(mail_id)
    draft = await store.draft(conversation.id)
    draft = await store.update_draft(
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
        summary_hash=summary_fingerprint(draft),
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
    assert await store.timer_candidates(now - timedelta(days=3), now - timedelta(days=7)) == [
        old.id
    ]
    assert await store.case_candidates(now) == []
    draft = await store.draft(old.id)
    assert await store.stall(draft.id, now - timedelta(days=7)) is None  # not long enough
    assert await store.stall(draft.id, now) == DraftState.AWAITING_CONFIRMATION
    assert await store.stall(draft.id, now) is None  # once
    assert await store.stalled_from(draft.id) == DraftState.AWAITING_CONFIRMATION
    assert await store.timer_candidates(now - timedelta(days=3), now - timedelta(days=7)) == []
    assert await store.case_candidates(now) == [old.id]
    await store.record_outbound(
        draft.id, OutboundTarget.SALESFORCE, OutboundMode.STUBBED, {"Subject": "x"}
    )
    assert await store.case_candidates(now) == []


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
    assert request.state == OutboundState.SENT and request.attempts == 1
    assert await store.salesforce_counts() == {
        "stubbed": 0,
        "real": 1,
        "failed": 0,
        "unconfirmed": 0,
        "retrying": 0,
    }
    view = await store.view(conversation.id)
    assert view.draft.state == DraftState.STALLED and view.draft.awaiting_since is None
    (event,) = view.events
    assert event.kind == "stalled" and event.detail["from"] == "Awaiting Confirmation"
    async with sessions() as s:
        audit = list(await s.scalars(select(AuditLogRow).order_by(AuditLogRow.id)))
    stalled = [r for r in audit if r.action == "draft_state" and r.detail["to"] == "Stalled"]
    assert [r.actor for r in stalled] == ["scheduler"]
    recorded = [r for r in audit if r.action == "outbound_request"]
    assert [r.actor for r in recorded] == ["scheduler", "scheduler"]
    assert [r.detail["state"] for r in recorded] == ["sending", "sent"]  # intent, then outcome
    assert recorded[0].detail == {
        "order_draft_id": str(view.draft.id),
        "target": "salesforce",
        "mode": "real",
        "state": "sending",
        "attempts": 1,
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


async def test_a_token_mail_not_yet_attached_holds_the_stall(sessions):
    """The Sender answered, but the worker has not attached the mail yet (queue backlog):
    the wait is not the Sender's, so the draft is not stalled under it."""
    store, _, conversation = await waiting(sessions, since=datetime.now(UTC) - timedelta(days=8))
    async with sessions.begin() as s:
        s.add(
            InboundMailRow(
                graph_id="g-queued",
                internet_message_id="<queued@beispiel-gmbh.example>",
                sender_address=SENDER,
                subject=f"AW: [{conversation.thread_token.lower()}] Ja",
                received_at=func.now(),
            )
        )
    assert await store.sender_mail_pending(conversation.id)
    draft = await store.draft(conversation.id)
    assert await store.stall(draft.id, datetime.now(UTC)) is None
    async with sessions.begin() as s:  # classified meanwhile (another address): released
        await s.execute(
            update(InboundMailRow)
            .where(InboundMailRow.graph_id == "g-queued")
            .values(category="General Inquiry")
        )
    assert not await store.sender_mail_pending(conversation.id)
    assert await store.stall(draft.id, datetime.now(UTC)) == DraftState.AWAITING_CONFIRMATION


async def test_a_mail_is_never_attached_to_a_final_draft(sessions):
    store, _, conversation = await waiting(sessions, since=datetime.now(UTC) - timedelta(days=8))
    draft = await store.draft(conversation.id)
    assert await store.stall(draft.id, datetime.now(UTC)) == DraftState.AWAITING_CONFIRMATION
    async with sessions.begin() as s:
        late = InboundMailRow(
            graph_id="g-late-2",
            internet_message_id="<late2@beispiel-gmbh.example>",
            sender_address=SENDER,
            subject=f"AW: [{conversation.thread_token}] Ja",
            received_at=func.now(),
        )
        s.add(late)
    assert not await store.attach_mail(late.id, conversation.id)
    assert await store.link_follow_up(late.id, conversation.id)
    async with sessions() as s:
        row = await s.get(InboundMailRow, late.id)
    assert row.conversation_id is None and row.follows_conversation_id == conversation.id


async def test_a_case_is_recorded_before_the_call_and_settled_once(sessions):
    store, _, conversation = await waiting(sessions, since=datetime.now(UTC) - timedelta(days=8))
    draft = await store.draft(conversation.id)
    await store.stall(draft.id, datetime.now(UTC))
    now = datetime.now(UTC)
    payload = {"Subject": "[ALC TEST] x"}
    first = await store.begin_outbound(
        draft.id, OutboundTarget.SALESFORCE, payload, actor="scheduler"
    )
    assert (first.state, first.mode, first.attempts) == (
        OutboundState.SENDING,
        OutboundMode.REAL,
        1,
    )
    assert (
        await store.begin_outbound(draft.id, OutboundTarget.SALESFORCE, payload, actor="scheduler")
        is None
    )
    assert await store.case_candidates(now) == [conversation.id]  # found mid-call
    assert await store.retry_outbound(first.id, payload, actor="scheduler") is None  # not failed
    await store.settle_outbound(
        first.id,
        state=OutboundState.FAILED,
        last_error="HTTP 503",
        next_attempt_at=now + timedelta(minutes=10),
        actor="scheduler",
    )
    assert await store.case_candidates(now) == []  # not due yet
    assert await store.case_candidates(now + timedelta(minutes=11)) == [conversation.id]
    counts = await store.salesforce_counts()
    assert (counts["retrying"], counts["failed"]) == (1, 0)
    again = await store.retry_outbound(first.id, payload, actor="scheduler")
    assert (again.state, again.attempts, again.next_attempt_at) == (OutboundState.SENDING, 2, None)
    await store.settle_outbound(again.id, state=OutboundState.UNCONFIRMED, actor="scheduler")
    await store.settle_outbound(again.id, state=OutboundState.SENT, actor="scheduler")  # no-op
    (request,) = await store.outbound_requests(OutboundTarget.SALESFORCE)
    assert request.state == OutboundState.UNCONFIRMED and request.needs_a_person
    assert (await store.salesforce_counts())["unconfirmed"] == 1
    assert await store.case_candidates(now + timedelta(days=9)) == []


async def test_the_timer_pass_logs_reminder_and_stall_in_the_step_log(sessions):
    from alc.agent.inspect import AgentInspector
    from alc.db.agent_steps import SqlAgentLog

    store, _, conversation = await waiting(
        sessions, since=datetime.now(UTC) - timedelta(days=3, minutes=1)
    )
    await timers(store).run_once()
    await store.skip_time(conversation.id, 7, "admin")
    await timers(store).run_once()
    steps = await SqlAgentLog(sessions).steps(conversation.id)
    assert [(r.node, r.outcome, r.next, r.trigger) for r in steps] == [
        ("wait", "reminded", None, "timer"),
        ("wait", "done", "Stalled", "timer"),
    ]
    moved = await SqlAgentLog(sessions).finished_since(datetime.now(UTC) - timedelta(hours=1))
    assert [(r.node, r.next) for r in moved] == [("wait", "Stalled")]
    assert steps[0].draft["timer_reply"] == "sent"

    # the run's Agent Replies for the Agent page: kind and send state, in time order, no text
    replies = await SqlAgentLog(sessions).replies(conversation.id)
    assert replies and all(not hasattr(r, "body_text") for r in replies)
    assert [r.at for r in replies] == sorted(r.at for r in replies)
    assert ("reminder", "sent") in [(r.kind, r.state) for r in replies]

    events = await SqlAgentLog(sessions).events(conversation.id)
    assert [(e.kind, e.label, e.simulated) for e in events] == [
        ("time_skipped", "Skipped 7 days (simulated)", True),
        ("case", "Salesforce Case recorded (Stubbed, not sent)", False),
    ]
    # Only timer rows (this draft never ran the graph): no steps to put markers on.
    run = await AgentInspector(SqlAgentLog(sessions)).run(conversation.id)
    assert run.current == "Stalled" and run.source == "none"


async def test_stalled_is_set_once_and_never_left(sessions):
    """The timer pass stalls a waiting draft once; a second pass (or a second scheduler)
    finds nothing to do, and nothing (the store, a raw UPDATE, the timer) moves the draft
    out of Stalled: the store refuses it and the database trigger too. A burst mail with
    the thread token never holds the stall."""
    from sqlalchemy.exc import DBAPIError

    from alc.domain.orders import DraftIsFinal

    store, _, conversation = await waiting(sessions, since=datetime.now(UTC) - timedelta(days=8))
    async with sessions.begin() as s:
        s.add(
            InboundMailRow(
                graph_id="g-burst-token",
                internet_message_id="<burst-token@load-test.invalid>",
                sender_address=SENDER,
                subject=f"AW: [{conversation.thread_token}] Test",
                received_at=func.now(),
                load_test=True,
                simulated=True,
            )
        )
    assert not await store.sender_mail_pending(conversation.id)
    from alc.timers import TimerReport

    first, second = TimerReport(), TimerReport()
    await timers(store).handle(conversation.id, first)
    await timers(store).handle(conversation.id, second)
    assert first.stalled == 1 and second.stalled == 0
    draft = await store.draft(conversation.id)
    assert draft.state == DraftState.STALLED
    assert await store.stall(draft.id, datetime.now(UTC)) is None
    try:
        await store.update_draft(draft.id, state=DraftState.CONFIRMED)
        raise AssertionError("left Stalled")
    except DraftIsFinal:
        pass
    try:
        async with sessions.begin() as s:
            await s.execute(
                update(OrderDraftRow)
                .where(OrderDraftRow.id == draft.id)
                .values(state=DraftState.AWAITING_CONFIRMATION.value)
            )
        raise AssertionError("the trigger let the draft leave Stalled")
    except DBAPIError as exc:
        assert "is final" in str(exc.orig)
    async with sessions() as s:
        audits = (
            await s.scalars(
                select(AuditLogRow).where(
                    AuditLogRow.subject_id == str(draft.id), AuditLogRow.action == "draft_state"
                )
            )
        ).all()
    assert [a.detail["to"] for a in audits].count(DraftState.STALLED.value) == 1
    assert (await store.draft(conversation.id)).state == DraftState.STALLED


async def test_reminded_drafts_do_not_starve_later_ones_or_stalled_cases(sessions):
    """More drafts than one batch, all already reminded and not yet due to stall, keep
    neither a later draft's reminder nor a Stalled draft's Case waiting (S5)."""
    now = datetime.now(UTC)
    store = None
    for n in range(1, BATCH + 2):  # 201 drafts waiting 4 to 5 days
        store, _, _ = await waiting(sessions, n, since=now - timedelta(days=5, minutes=-n))
    _, _, stalled = await waiting(sessions, 900, since=now - timedelta(days=8))
    assert await store.stall((await store.draft(stalled.id)).id, now - timedelta(days=7))
    sender, cases = FakeMailSender(), FakeCaseCreator(enabled=True)
    t = timers(store, sender=sender, cases=cases)
    await t.run_once()  # the Case query is separate: the Stalled draft gets its Case now
    assert len(cases.payloads) == 1
    _, _, late = await waiting(sessions, 901, since=now - timedelta(days=3, hours=12))
    for _ in range(3):  # the reminded ones no longer fill the batch
        await t.run_once()
    async with sessions() as s:
        reminded = set(
            await s.scalars(
                select(AgentReplyRow.conversation_id).where(
                    AgentReplyRow.kind == ReplyKind.REMINDER.value
                )
            )
        )
    assert len(reminded) == BATCH + 2 and late.id in reminded
    assert len(sender.sent) == BATCH + 2  # one each, never a second
    due = await store.timer_candidates(now - timedelta(days=3), now - timedelta(days=7))
    assert due == []  # all reminded, none due to stall


async def test_a_token_mail_whose_classification_gave_up_no_longer_holds_the_timers(sessions):
    """A mail with the thread token that will never be categorised (its classify attempts
    are used up, so neither the worker nor the sweep takes it again) does not block the
    reminder, the stall and the Case forever (S9). With attempts left it still holds."""
    store, _, conversation = await waiting(sessions, since=datetime.now(UTC) - timedelta(days=30))
    async with sessions.begin() as s:
        s.add(
            InboundMailRow(
                graph_id="g-stuck",
                internet_message_id="<stuck@other.example>",
                sender_address="someone@other.example",
                subject=f"WG: [{conversation.thread_token}] Frage",
                received_at=func.now() - timedelta(days=20),
                classify_attempts=4,
            )
        )
    assert await store.sender_mail_pending(conversation.id)  # one attempt left
    async with sessions.begin() as s:
        await s.execute(
            update(InboundMailRow)
            .where(InboundMailRow.graph_id == "g-stuck")
            .values(classify_attempts=5)
        )
    assert not await store.sender_mail_pending(conversation.id)
    more = SqlConversationStore(sessions, classify_max_attempts=6)  # the configured maximum
    assert await more.sender_mail_pending(conversation.id)
    report = await timers(store, cases=FakeCaseCreator(enabled=True)).run_once()
    assert report.stalled == 1 and report.cases == {"created": 1}
    assert (await store.draft(conversation.id)).state == DraftState.STALLED
