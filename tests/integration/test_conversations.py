"""Conversations, Order Drafts and the agent graph against real PostgreSQL, including
the LangGraph Postgres checkpointer. All data is invented."""

import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError

from alc.agent.checkpoint import open_pooled_checkpointer
from alc.agent.graph import AgentDeps, OrderDraftSteps, build_graph
from alc.agent.inspect import AgentInspector
from alc.agent.service import ConversationAgent
from alc.db.agent_steps import SqlAgentLog
from alc.db.conversations import SqlConversationStore
from alc.db.directory import SqlLocationDirectory
from alc.db.models import AuditLogRow, ConversationRow, InboundMailRow, OrderDraftRow
from alc.db.repositories import SqlMailStore, SqlMaintenance, SqlStatusStore
from alc.domain import Category, Classification
from alc.domain.orders import (
    FINAL_STATES,
    DraftIsFinal,
    DraftState,
    OutboundMode,
    OutboundTarget,
    ReplyKind,
    ReplyState,
)
from alc.queue import Ack
from tests.fakes import (
    BASE_TIME,
    FakeAgentModel,
    FakeMailSender,
    FakeOrderHistory,
    FakeZentekConnect,
    fetched_mail,
)
from tests.test_agent_loop import CLEAR
from tests.test_orders_domain import entry


async def started(sessions, n=1, **mail):
    mails = SqlMailStore(sessions)
    (mail_id,) = await mails.insert_new([fetched_mail(n, **mail)])
    await mails.store_classification(
        mail_id,
        Classification(Category.NEW_ORDER_REQUEST, 0.9, "Order."),
        BASE_TIME,
    )
    store = SqlConversationStore(sessions)
    return store, mail_id, await store.start_for_mail(mail_id)


async def test_start_is_idempotent_and_audited_with_ids_only(sessions):
    store, mail_id, conversation = await started(sessions)
    again = await store.start_for_mail(mail_id)
    assert again.id == conversation.id
    assert conversation.thread_token.startswith("ALC-")
    assert (await store.by_token(conversation.thread_token)).id == conversation.id
    draft = await store.draft(conversation.id)
    assert draft.state == DraftState.RESOLVING_CUSTOMER

    await store.update_draft(draft.id, state=DraftState.COLLECTING_DETAILS, action="tauschen")
    await store.update_draft(draft.id, state=DraftState.COLLECTING_DETAILS, quantity=2)
    async with sessions() as s:
        rows = list(await s.scalars(select(AuditLogRow).order_by(AuditLogRow.id)))
    transitions = [r.detail for r in rows if r.action == "draft_state"]
    assert transitions == [
        {"from": None, "to": "Resolving Customer"},
        {"from": "Resolving Customer", "to": "Collecting Details"},
    ]
    for r in rows:  # ids, counts and states only
        assert "beispiel" not in str(r.detail).lower()


async def test_replies_and_outbound_requests_are_recorded_once(sessions):
    store, mail_id, conversation = await started(sessions)
    values = dict(
        state=ReplyState.SENT,
        intended_recipient="disponent1@beispiel-gmbh.example",
        actual_recipient="allowed@example.test",
        subject="s",
        body_text="b",
        provider_message_id="m",
    )
    assert await store.record_reply(conversation.id, mail_id, ReplyKind.DETAILS, **values)
    assert await store.record_reply(conversation.id, mail_id, ReplyKind.DETAILS, **values) is None
    assert await store.reply_exists(mail_id, ReplyKind.DETAILS)
    draft = await store.draft(conversation.id)
    payload = {"Type": "CreateOrder"}
    assert await store.record_outbound(
        draft.id, OutboundTarget.MYNATURE, OutboundMode.STUBBED, payload
    )
    assert not await store.record_outbound(
        draft.id, OutboundTarget.MYNATURE, OutboundMode.STUBBED, payload
    )
    (request,) = await store.outbound_requests()
    assert request.thread_token == conversation.thread_token and request.payload == payload
    assert await store.outbound_counts() == {"mynature": 1}
    (sent,) = await store.agent_replies()
    assert sent.reply.kind == ReplyKind.DETAILS


async def test_a_sending_reply_gets_its_outcome_or_becomes_unconfirmed(sessions):
    store, mail_id, conversation = await started(sessions)
    values = dict(
        intended_recipient="disponent1@beispiel-gmbh.example",
        actual_recipient=None,
        subject="s",
        body_text="b",
        provider_message_id=None,
    )
    row = await store.record_reply(
        conversation.id, mail_id, ReplyKind.DETAILS, state=ReplyState.SENDING, **values
    )
    assert row.state == ReplyState.SENDING
    found = await store.reply_for(mail_id, ReplyKind.DETAILS)
    assert found.id == row.id and found.state == ReplyState.SENDING
    await store.finish_reply(
        row.id,
        state=ReplyState.SENT,
        actual_recipient="allowed@example.test",
        subject="s2",
        body_text="banner + b",
        provider_message_id="m",
    )
    done = await store.reply_for(mail_id, ReplyKind.DETAILS)
    assert done.state == ReplyState.SENT and done.actual_recipient == "allowed@example.test"
    await store.mark_reply_unconfirmed(row.id)  # only a `sending` row changes
    assert (await store.reply_for(mail_id, ReplyKind.DETAILS)).state == ReplyState.SENT

    other = await store.record_reply(
        conversation.id, mail_id, ReplyKind.CLARIFICATION, state=ReplyState.SENDING, **values
    )
    await store.mark_reply_unconfirmed(other.id)
    assert (await store.reply_for(mail_id, ReplyKind.CLARIFICATION)).state == (
        ReplyState.UNCONFIRMED
    )
    async with sessions() as s:
        actions = [r.action for r in await s.scalars(select(AuditLogRow))]
    assert "agent_reply_unconfirmed" in actions


async def test_attach_only_unattached_unclassified_mail(sessions):
    store, mail_id, conversation = await started(sessions)
    mails = SqlMailStore(sessions)
    (reply,) = await mails.insert_new([fetched_mail(2, subject="AW: x")])
    assert await store.attach_mail(reply, conversation.id)
    assert not await store.attach_mail(reply, conversation.id)
    assert not await store.attach_mail(mail_id, conversation.id)  # classified already
    # An attached reply is never picked up for classification.
    assert reply not in [i for i, _ in await mails.recoverable(5, timedelta(0), timedelta(0))]


async def test_lock_is_exclusive_per_conversation(sessions):
    store, _, conversation = await started(sessions)
    async with store.lock(conversation.id) as first:
        async with store.lock(conversation.id) as second:
            assert first and not second
    async with store.lock(conversation.id) as again:
        assert again


async def test_inbox_views_and_simulated_reply(sessions):
    store, _, conversation = await started(sessions)
    draft = await store.draft(conversation.id)
    await store.update_draft(draft.id, state=DraftState.HANDED_TO_HUMAN)
    assert len(await store.inbox("needs-person")) == 1
    assert await store.inbox("confirmed") == []
    mail_id = await store.add_simulated_reply(conversation.id, "Ja, bitte.", actor="admin")
    view = await store.view(conversation.id)
    simulated = [m for m in view.mails if m.simulated]
    assert [m.id for m in simulated] == [mail_id]
    assert simulated[0].sender_address == "disponent1@beispiel-gmbh.example"
    assert await store.sender_address(conversation.id) == "disponent1@beispiel-gmbh.example"


async def test_recoverable_agent_work(sessions):
    store, mail_id, _ = await started(sessions)
    mails = SqlMailStore(sessions)
    (unstarted,) = await mails.insert_new([fetched_mail(5)])
    await mails.store_classification(
        unstarted,
        Classification(Category.NEW_ORDER_REQUEST, 0.9, "Order."),
        BASE_TIME,
    )
    async with sessions.begin() as s:
        await s.execute(
            update(InboundMailRow).values(
                created_at=func.now() - timedelta(hours=1),
                classified_at=func.now() - timedelta(hours=1),
                received_at=func.now() - timedelta(hours=2),
            )
        )
    rows = await store.recoverable_agent_work(
        5, timedelta(minutes=2), timedelta(minutes=5), timedelta(days=7)
    )
    assert (mail_id, "a0") in rows and (unstarted, "start") in rows
    rows = await store.recoverable_agent_work(
        5, timedelta(minutes=2), timedelta(minutes=5), timedelta(hours=1)
    )
    assert (unstarted, "start") not in rows  # too old to start now


async def test_retention_purges_inactive_conversations_with_their_checkpoints(sessions):
    store, mail_id, conversation = await started(sessions)
    async with sessions.begin() as s:
        await s.execute(
            text(
                "INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id, checkpoint, "
                "metadata) VALUES (:t, '', 'c1', '{}', '{}')"
            ),
            {"t": str(conversation.id)},
        )
        await s.execute(
            update(ConversationRow).values(last_activity_at=func.now() - timedelta(days=91))
        )
    await store.record_step(
        conversation.id,
        run_id=uuid.uuid4(),
        node="extract",
        outcome="done",
        next="resolve",
        trigger="new_mail",
        started_at=BASE_TIME,
        finished_at=BASE_TIME,
        draft={"state": "Resolving Customer"},
    )
    await SqlMaintenance(sessions).purge_inbound_mail(90)
    assert await store.get(conversation.id) is None
    assert await SqlAgentLog(sessions).steps(conversation.id) == []
    assert await SqlAgentLog(sessions).conversation(conversation.id) is None
    assert await SqlMailStore(sessions).get(mail_id) is None
    async with sessions() as s:
        left = await s.scalar(text("SELECT count(*) FROM checkpoints"))
    assert left == 0


async def test_retention_purges_checkpoint_threads_without_a_conversation(sessions):
    """A checkpoint thread whose Conversation is gone (written after its purge, or left
    by an interrupted delete) is deleted by the next purge; a live thread stays."""
    _, _, live = await started(sessions)
    orphan = str(uuid.uuid4())
    async with sessions.begin() as s:
        for thread in (str(live.id), orphan):
            await s.execute(
                text(
                    "INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id, "
                    "checkpoint, metadata) VALUES (:t, '', 'c1', '{}', '{}')"
                ),
                {"t": thread},
            )
            await s.execute(
                text(
                    "INSERT INTO checkpoint_writes (thread_id, checkpoint_ns, checkpoint_id, "
                    "task_id, idx, channel, type, blob) "
                    "VALUES (:t, '', 'c1', 'w', 0, 'ch', 'json', '')"
                ),
                {"t": thread},
            )
            await s.execute(
                text(
                    "INSERT INTO checkpoint_blobs (thread_id, checkpoint_ns, channel, version, "
                    "type, blob) VALUES (:t, '', 'ch', '1', 'json', '')"
                ),
                {"t": thread},
            )
    await SqlMaintenance(sessions).purge_inbound_mail(90)
    async with sessions() as s:
        for table in ("checkpoints", "checkpoint_writes", "checkpoint_blobs"):
            threads = list(await s.scalars(text(f"SELECT thread_id FROM {table}")))  # noqa: S608
            assert threads == [str(live.id)], table


async def test_the_graph_runs_on_the_postgres_checkpointer(sessions, migrated):
    store, mail_id, conversation = await started(sessions, subject="Auftrag")
    mails = SqlMailStore(sessions)
    directory = SqlLocationDirectory(sessions)
    await directory.upsert([entry("900001", last_order_date=date(2026, 11, 20))], BASE_TIME)
    model = FakeAgentModel()
    model.extractions["Auftrag"] = CLEAR
    sender = FakeMailSender()
    async with open_pooled_checkpointer(migrated.database_url) as checkpointer:
        steps = OrderDraftSteps(
            AgentDeps(
                store=store,
                mails=mails,
                directory=directory,
                history=FakeOrderHistory([]),
                model=model,
                sender=sender,
                zentek=FakeZentekConnect(),
                status=SqlStatusStore(sessions),
            )
        )
        agent_graph = build_graph(steps, checkpointer)
        agent = ConversationAgent(store=store, mails=mails, graph=agent_graph, status=None)
        assert await agent.advance(mail_id) == Ack()
        assert (await store.draft(conversation.id)).state == DraftState.AWAITING_CONFIRMATION
        assert await agent.advance(mail_id) == Ack()  # redelivered: nothing more

        (reply_id,) = await mails.insert_new(
            [fetched_mail(2, subject="AW: ja", received_at=datetime.now(UTC), body_text="Ja.")]
        )
        await store.attach_mail(reply_id, conversation.id)
        model.intents.append("confirm")
        assert await agent.advance(reply_id) == Ack()

        # the Agent page reads the step log and the checkpoint history
        log = SqlAgentLog(sessions)
        run = await AgentInspector(log, agent_graph).run(conversation.id)
        assert run.source == "checkpoints" and run.current == "Confirmed"
        assert run.steps[0].trigger == "New Inbound Mail"
        assert [s.node for s in run.steps][-2:] == ["interpret", "finalise"]
        records = await log.steps(conversation.id)
        assert records[-1].next == "Confirmed" and records[-1].draft["state"] == "Confirmed"
        assert (await log.end_state_counts())["Confirmed"] >= 1
        assert any(c.id == conversation.id for c in await log.recent())
        assert all(c.id != conversation.id for c, _ in await log.active())
        assert await log.finished_since(BASE_TIME - timedelta(days=3650))

    view = await store.view(conversation.id)
    assert view.draft.state == DraftState.CONFIRMED
    assert [r.kind for r in view.replies] == [ReplyKind.CONFIRMATION_REQUEST, ReplyKind.CONFIRMED]
    assert [o.target for o in view.outbound] == [OutboundTarget.MYNATURE]
    assert len(sender.sent) == 2
    async with sessions() as s:
        threads = await s.scalar(text("SELECT count(DISTINCT thread_id) FROM checkpoints"))
    assert threads == 1


# --- review findings: summary validity, participants, follow-ups, retention ---------------


def _reply_values(**over):
    values = dict(
        state=ReplyState.SENDING,
        intended_recipient="disponent1@beispiel-gmbh.example",
        actual_recipient=None,
        subject="s",
        body_text="b",
        provider_message_id=None,
    )
    values.update(over)
    return values


async def test_a_summary_counts_only_when_sent_before_the_answer_with_the_same_fields(sessions):
    store, mail_id, conversation = await started(sessions)
    row = await store.record_reply(
        conversation.id,
        mail_id,
        ReplyKind.CONFIRMATION_REQUEST,
        **_reply_values(summary_hash="h1"),
    )
    later = datetime.now(UTC) + timedelta(minutes=5)
    assert not await store.summary_confirmable(conversation.id, "h1", later)  # still sending
    await store.finish_reply(
        row.id,
        state=ReplyState.FAILED,
        actual_recipient="allowed@example.test",
        subject="s",
        body_text="b",
        provider_message_id=None,
    )
    assert not await store.summary_confirmable(conversation.id, "h1", later)
    again = await store.retry_reply(row.id, subject="s2", body_text="b2", summary_hash="h2")
    assert again.id == row.id and again.state == ReplyState.SENDING
    assert await store.retry_reply(row.id, subject="x", body_text="x") is None  # not failed
    await store.finish_reply(
        row.id,
        state=ReplyState.SENT,
        actual_recipient="Allowed@Example.test",
        subject="s2",
        body_text="b2",
        provider_message_id="m",
    )
    assert await store.summary_confirmable(conversation.id, "h2", later)
    assert not await store.summary_confirmable(conversation.id, "h1", later)  # outdated
    earlier = datetime.now(UTC) - timedelta(minutes=5)
    assert not await store.summary_confirmable(conversation.id, "h2", earlier)
    assert await store.reply_count(conversation.id, ReplyKind.CONFIRMATION_REQUEST) == 1
    assert (
        await store.reply_count(
            conversation.id, ReplyKind.CONFIRMATION_REQUEST, exclude_mail=mail_id
        )
        == 0
    )
    assert (
        await store.reply_count(conversation.id, ReplyKind.CONFIRMATION_REQUEST, summary_hash="h2")
        == 1
    )
    assert await store.participants(conversation.id) == {
        "disponent1@beispiel-gmbh.example",
        "allowed@example.test",
    }
    assert await store.mail_count(conversation.id) == 1
    async with sessions() as s:
        actions = list(await s.scalars(select(AuditLogRow.action).order_by(AuditLogRow.id)))
    assert "agent_reply_retry" in actions


async def test_follow_up_link_and_token_mismatch_are_recorded_with_ids_only(sessions):
    store, _, conversation = await started(sessions, n=31)
    mails = SqlMailStore(sessions)
    (mail_id,) = await mails.insert_new([fetched_mail(32)])
    assert await store.link_follow_up(mail_id, conversation.id)
    assert not await store.link_follow_up(mail_id, conversation.id)  # once
    assert (await mails.get(mail_id)).follows_conversation_id == conversation.id
    await store.record_token_mismatch(mail_id, conversation.id)
    async with sessions() as s:
        rows = list(
            await s.scalars(
                select(AuditLogRow).where(
                    AuditLogRow.action.in_(["mail_follows", "token_sender_mismatch"])
                )
            )
        )
    assert {r.action for r in rows} == {"mail_follows", "token_sender_mismatch"}
    for r in rows:
        assert conversation.thread_token not in str(r.detail)
        assert "beispiel" not in str(r.detail)
    rows = await store.inbox()
    (row,) = [r for r in rows if r.mail.id == mail_id]
    assert row.follows_token == conversation.thread_token


async def test_a_finished_conversation_does_not_stay_alive_and_old_ones_go(sessions):
    store, _, conversation = await started(sessions, n=41)
    draft = await store.draft(conversation.id)
    await store.update_draft(draft.id, state=DraftState.DECLINED)
    async with sessions.begin() as s:
        await s.execute(
            update(ConversationRow)
            .where(ConversationRow.id == conversation.id)
            .values(last_activity_at=func.now() - timedelta(days=10))
        )
    await store.update_draft(draft.id, notes=None)  # no new activity for a final draft
    assert (await store.get(conversation.id)).last_activity_at < datetime.now(UTC) - timedelta(
        days=9
    )

    _, _, busy = await started(sessions, n=42)
    async with sessions.begin() as s:
        await s.execute(
            update(ConversationRow)
            .where(ConversationRow.id == busy.id)
            .values(created_at=func.now() - timedelta(days=200))
        )
    await SqlMaintenance(sessions).purge_inbound_mail(90, conversation_max_age_days=180)
    assert await store.get(busy.id) is None  # active, but older than the cap
    assert await store.get(conversation.id) is not None


# --- review findings 1 and 2: final states kept, replies taken in received order ----------


async def _audit_count(sessions) -> int:
    async with sessions() as s:
        return await s.scalar(select(func.count()).select_from(AuditLogRow))


async def test_no_final_draft_state_is_ever_left(sessions):
    for n, final in enumerate(FINAL_STATES, start=60):
        store, _, conversation = await started(sessions, n=n)
        draft = await store.draft(conversation.id)
        await store.update_draft(draft.id, state=final)
        audits = await _audit_count(sessions)
        for target in DraftState:
            if target == final:
                continue
            with pytest.raises(DraftIsFinal):
                await store.update_draft(draft.id, state=target)
            # The database refuses it too, whatever writes it.
            with pytest.raises(DBAPIError, match="final"):
                async with sessions.begin() as s:
                    await s.execute(
                        update(OrderDraftRow)
                        .where(OrderDraftRow.id == draft.id)
                        .values(state=target.value)
                    )
        assert (await store.draft(conversation.id)).state == final
        assert await _audit_count(sessions) == audits  # nothing audited
        # No other field of a final draft changes either, in code and in the database;
        # writing what it already holds, and clearing awaiting_since, are no change.
        before = await store.draft(conversation.id)
        for field, value in (
            ("handed_over_reason", "processing_failed"),
            ("customer_name", "Umgeschrieben GmbH"),
            ("requested_date", date(2027, 1, 4)),
            ("awaiting_since", datetime.now(UTC)),
        ):
            with pytest.raises(DraftIsFinal):
                await store.update_draft(draft.id, **{field: value})
            with pytest.raises(DBAPIError, match="final"):
                async with sessions.begin() as s:
                    await s.execute(
                        update(OrderDraftRow)
                        .where(OrderDraftRow.id == draft.id)
                        .values(**{field: value})
                    )
        await store.update_draft(draft.id, state=final, awaiting_since=None)
        await store.update_draft(draft.id, handed_over_reason=before.handed_over_reason)
        after = await store.draft(conversation.id)
        assert replace(after, updated_at=before.updated_at) == before


async def test_pending_mails_are_seen_in_received_order_and_detached_once(sessions):
    store, first, conversation = await started(sessions, n=70)
    mails = SqlMailStore(sessions)
    async with sessions.begin() as s:  # the request itself was taken in
        await s.execute(
            update(InboundMailRow)
            .where(InboundMailRow.id == first)
            .values(agent_handled_at=func.now())
        )
    (b,) = await mails.insert_new([fetched_mail(71, minutes=10, subject="AW: ja")])
    (c,) = await mails.insert_new([fetched_mail(72, minutes=20, subject="AW: doch nicht")])
    await store.attach_mail(b, conversation.id)
    await store.attach_mail(c, conversation.id)

    assert await store.later_mail_pending(conversation.id, b)
    assert not await store.later_mail_pending(conversation.id, c)
    assert await store.earlier_mail_pending(conversation.id, c, 3)
    assert not await store.earlier_mail_pending(conversation.id, b, 3)
    # An earlier mail out of attempts no longer holds the later one back.
    async with sessions.begin() as s:
        await s.execute(
            update(InboundMailRow).where(InboundMailRow.id == b).values(agent_attempts=3)
        )
    assert not await store.earlier_mail_pending(conversation.id, c, 3)

    assert await store.detach_follow_up(c, conversation.id)
    assert not await store.detach_follow_up(c, conversation.id)  # once
    row = await mails.get(c)
    assert row.conversation_id is None and row.follows_conversation_id == conversation.id
    assert not await store.later_mail_pending(conversation.id, b)
    async with sessions() as s:
        detached = (
            await s.scalars(select(AuditLogRow).where(AuditLogRow.action == "mail_detached"))
        ).all()
    assert [a.detail for a in detached] == [{"inbound_mail_id": str(c)}]


async def test_a_wait_on_an_unconfirmed_reply_needs_a_person(sessions):
    store, mail_id, conversation = await started(sessions, n=80)
    draft = await store.draft(conversation.id)
    await store.update_draft(
        draft.id, state=DraftState.AWAITING_CONFIRMATION, awaiting_since=BASE_TIME
    )
    before = await store.unconfirmed_waits()
    reply = await store.record_reply(
        conversation.id,
        mail_id,
        ReplyKind.CLARIFICATION,
        state=ReplyState.SENDING,
        intended_recipient="disponent80@beispiel-gmbh.example",
        actual_recipient=None,
        subject="x",
        body_text="y",
        provider_message_id=None,
    )
    needs = {r.mail.id for r in await store.inbox("needs-person")}
    assert mail_id not in needs
    await store.mark_reply_unconfirmed(reply.id)
    assert await store.unconfirmed_waits() == before + 1
    assert mail_id in {r.mail.id for r in await store.inbox("needs-person")}
    # Once the draft is final, the wait is over (Handed to Human is listed anyway).
    await store.update_draft(draft.id, state=DraftState.DECLINED)
    assert await store.unconfirmed_waits() == before
    assert mail_id not in {r.mail.id for r in await store.inbox("needs-person")}
