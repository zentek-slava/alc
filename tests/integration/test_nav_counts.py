"""The navigation tree's counts and the Inbox views it links to, against real PostgreSQL.
All data is invented."""

from datetime import UTC, datetime

from alc.db.nav import SqlNavCounts
from alc.db.repositories import SqlMailStore
from alc.domain.orders import (
    DraftState,
    OutboundMode,
    OutboundState,
    OutboundTarget,
    ReplyKind,
    ReplyState,
)
from alc.web.nav import STATE_VIEWS, CachedCounts, build_nav
from tests.fakes import fetched_mail
from tests.integration.test_conversations import started


async def conversation_in(sessions, n, state, **draft):
    store, mail_id, conversation = await started(sessions, n)
    d = await store.draft(conversation.id)
    await store.update_draft(d.id, state=state, **draft)
    return store, mail_id, conversation, d


async def test_an_empty_database_counts_zero_everywhere(sessions):
    counts = await SqlNavCounts(sessions).counts()
    assert counts["inbox.all"] == 0 and counts["conversations.all"] == 0
    assert all(n == 0 for n in counts.values())
    # every count the tree shows is provided
    assert set(build_nav("/inbox", {}, None, dev_tools=True).count_keys) <= set(counts)


async def test_counts_follow_the_inbox_views_and_the_draft_states(sessions):
    now = datetime.now(UTC)
    store, mail_1, waiting, _ = await conversation_in(
        sessions, 1, DraftState.AWAITING_CONFIRMATION, awaiting_since=now
    )
    _, _, _, confirmed = await conversation_in(sessions, 2, DraftState.CONFIRMED)
    await conversation_in(sessions, 3, DraftState.HANDED_TO_HUMAN)
    await conversation_in(sessions, 4, DraftState.STALLED, awaiting_since=now)
    # a Sender reply in the waiting Conversation, and one mail outside any Conversation
    mails = SqlMailStore(sessions)
    (reply_id,) = await mails.insert_new([fetched_mail(5)])
    assert await store.attach_mail(reply_id, waiting.id)
    await mails.insert_new([fetched_mail(6)])
    await store.record_outbound(
        confirmed.id, OutboundTarget.MYNATURE, OutboundMode.STUBBED, {"a": 1}
    )
    await store.record_reply(
        waiting.id,
        mail_1,
        ReplyKind.CONFIRMATION_REQUEST,
        state=ReplyState.SENT,
        intended_recipient="sender@kunde.example",
        actual_recipient="test@zentek.example",
        subject="Zusammenfassung",
        body_text="Bitte bestätigen.",
        provider_message_id="m-1",
    )

    counts = await SqlNavCounts(sessions).counts()
    assert counts["inbox.all"] == 6
    # each count equals the number of rows its Inbox view lists
    for view, key in (
        ("needs-person", "inbox.needs-person"),
        ("waiting", "inbox.waiting"),
        ("confirmed", "inbox.confirmed"),
    ):
        assert counts[key] == len(await store.inbox(view)), view
    assert counts["inbox.needs-person"] == 2 and counts["inbox.waiting"] == 2
    assert counts["conversations.all"] == 4 and counts["conversations.active"] == 1
    assert counts["conversations.awaiting-confirmation"] == 1
    assert counts["conversations.stalled"] == 1 and counts["conversations.declined"] == 0
    assert (
        counts["outbox.requests"] == 1
        and counts["outbox.replies"] == 1
        and counts["outbox.all"] == 2
    )
    assert counts["knowledge.all"] == 0 and counts["feedback.open"] == 0

    # the tree's Conversations views
    assert len(await store.inbox("conversations")) == 5
    assert [r.draft_state for r in await store.inbox("state-stalled")] == [DraftState.STALLED]
    assert (
        len(await store.inbox("state-awaiting-confirmation")) == 2
    )  # both mails of that Conversation
    for view, state in STATE_VIEWS.items():
        assert all(r.draft_state == state for r in await store.inbox(view)), view
    assert await store.inbox("state-declined") == []


async def reply(store, conversation, state, kind=ReplyKind.CLARIFICATION):
    await store.record_reply(
        conversation.id,
        None,
        kind,
        state=state,
        intended_recipient="sender@kunde.example",
        actual_recipient=None,
        subject="Rückfrage",
        body_text="Bitte ergänzen.",
        provider_message_id=None,
    )


async def test_the_needs_a_person_count_is_the_number_of_rows_the_view_lists(sessions):
    """Every kind of row "Needs a person" lists is counted, and nothing else."""
    now = datetime.now(UTC)
    # Handed to Human after a reply that could not be sent
    store, _, handed, _ = await conversation_in(sessions, 1, DraftState.HANDED_TO_HUMAN)
    await reply(store, handed, ReplyState.FAILED)
    # Stalled, its Salesforce Case failed for good / cut off while being created
    for n, state in ((2, OutboundState.FAILED), (3, OutboundState.UNCONFIRMED)):
        _, _, _, stalled = await conversation_in(sessions, n, DraftState.STALLED)
        request = await store.begin_outbound(
            stalled.id, OutboundTarget.SALESFORCE, {}, actor="test"
        )
        await store.settle_outbound(request.id, state=state, actor="test")
    # waiting on an unconfirmed reply, with a Sender reply in the same Conversation
    _, _, unconfirmed, _ = await conversation_in(
        sessions, 4, DraftState.AWAITING_CONFIRMATION, awaiting_since=now
    )
    await reply(store, unconfirmed, ReplyState.UNCONFIRMED)
    mails = SqlMailStore(sessions)
    (sender_reply,) = await mails.insert_new([fetched_mail(5)])
    assert await store.attach_mail(sender_reply, unconfirmed.id)
    # Stalled and also waiting on an unconfirmed reply: listed once per mail
    _, _, both, _ = await conversation_in(sessions, 6, DraftState.STALLED)
    await reply(store, both, ReplyState.UNCONFIRMED)
    # not listed: a later reply went out; the draft is Confirmed; a plain wait; no draft
    _, _, resent, _ = await conversation_in(
        sessions, 7, DraftState.COLLECTING_DETAILS, awaiting_since=now
    )
    await reply(store, resent, ReplyState.UNCONFIRMED)
    await reply(store, resent, ReplyState.SENT, ReplyKind.DETAILS)
    _, _, confirmed, _ = await conversation_in(sessions, 8, DraftState.CONFIRMED)
    await reply(store, confirmed, ReplyState.UNCONFIRMED)
    _, _, plain, _ = await conversation_in(
        sessions, 9, DraftState.AWAITING_CONFIRMATION, awaiting_since=now
    )
    await reply(store, plain, ReplyState.SENT)
    await mails.insert_new([fetched_mail(10)])

    listed = await store.inbox("needs-person")
    assert len(listed) == 6
    assert (await SqlNavCounts(sessions).counts())["inbox.needs-person"] == 6
    # the list's own summary counts the rows marked as needing a person
    assert all(r.needs_a_person for r in listed)
    assert sum(r.needs_a_person for r in await store.inbox("all")) == 6


async def test_the_cache_reads_the_real_store_once(sessions):
    cache = CachedCounts(SqlNavCounts(sessions).counts)
    first = await cache.get()
    await SqlMailStore(sessions).insert_new([fetched_mail(9)])
    assert (await cache.get()).get("inbox.all") == first.get("inbox.all") == 0  # still cached
