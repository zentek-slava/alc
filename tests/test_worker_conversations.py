"""The worker's Conversation path: thread tokens, starting Conversations, loop prevention."""

from datetime import timedelta

from alc.domain import Category, Classification
from alc.domain.orders import DraftState, ReplyKind
from alc.poller import Poller
from alc.worker import Ack, Worker
from tests.fakes import (
    BASE_TIME,
    FakeClassifier,
    FakeMailSource,
    FakeMailStore,
    FakePublisher,
    FakeStatusStore,
    fetched_mail,
)
from tests.test_agent_loop import CLEAR, SENDER, Harness
from tests.test_orders_domain import entry


def worker_for(h: Harness, classifier=None) -> Worker:
    return Worker(
        store=h.mails,
        classifier=classifier or FakeClassifier(),
        status=h.status,
        instance="worker-test",
        conversations=h.store,
        agent=h.agent,
        clock=lambda: BASE_TIME + timedelta(hours=1),
    )


async def test_a_new_order_request_starts_a_conversation_and_the_agent():
    h = Harness()
    await h.known(entry("900001"))
    h.model.extractions["Bitte tauschen"] = CLEAR
    (mail_id,) = await h.mails.insert_new([fetched_mail(1, subject="Bitte tauschen")])

    assert await worker_for(h).handle(mail_id, 1) == Ack()

    mail = await h.mails.get(mail_id)
    assert mail.category == Category.NEW_ORDER_REQUEST and mail.conversation_id
    assert await h.state(await h.store.get(mail.conversation_id)) == (
        DraftState.AWAITING_CONFIRMATION
    )
    assert h.kinds() == [ReplyKind.CONFIRMATION_REQUEST]


async def test_other_categories_start_nothing():
    h = Harness()
    other = Classification(Category.NOT_RELEVANT, 0.9, "Newsletter.")
    (mail_id,) = await h.mails.insert_new([fetched_mail(1)])
    await worker_for(h, FakeClassifier(other)).handle(mail_id, 1)
    assert (await h.mails.get(mail_id)).conversation_id is None
    assert h.store.conversations == {}


async def test_a_reply_with_a_known_token_is_attached_not_classified():
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    h.model.intents.append("confirm")
    classifier = FakeClassifier()
    subject = f"AW: [{conversation.thread_token.lower()}] Bitte bestätigen"
    (reply_id,) = await h.mails.insert_new(
        [
            fetched_mail(
                50, minutes=50, subject=subject, sender_address=SENDER.upper(), body_text="Ja"
            )
        ]
    )

    assert await worker_for(h, classifier).handle(reply_id, 1) == Ack()

    assert classifier.calls == []
    reply = await h.mails.get(reply_id)
    assert reply.conversation_id == conversation.id and reply.category is None
    assert await h.state(conversation) == DraftState.CONFIRMED


async def test_an_unknown_or_forged_token_is_a_normal_new_mail():
    h = Harness()
    classifier = FakeClassifier(Classification(Category.NOT_RELEVANT, 0.9, "Unrelated."))
    (mail_id,) = await h.mails.insert_new(
        [fetched_mail(1, subject="AW: [ALC-ZZZZZZ] Bitte bestätigen")]
    )
    await worker_for(h, classifier).handle(mail_id, 1)
    assert len(classifier.calls) == 1
    assert (await h.mails.get(mail_id)).conversation_id is None


async def test_a_processed_reply_redelivered_is_acked_without_a_second_reply():
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    h.model.intents.append("confirm")
    subject = f"AW: [{conversation.thread_token}] ok"
    (reply_id,) = await h.mails.insert_new(
        [fetched_mail(50, minutes=50, subject=subject, sender_address=SENDER)]
    )
    worker = worker_for(h)
    await worker.handle(reply_id, 1)
    sent = len(h.sender.sent)
    assert await worker.handle(reply_id, 2) == Ack()
    assert len(h.sender.sent) == sent


async def test_an_old_new_order_request_does_not_start_a_conversation():
    h = Harness()
    (mail_id,) = await h.mails.insert_new([fetched_mail(1)])
    h.mails.set_category(mail_id, Category.NEW_ORDER_REQUEST)
    worker = Worker(
        store=h.mails,
        classifier=FakeClassifier(),
        status=h.status,
        instance="w",
        conversations=h.store,
        agent=h.agent,
        clock=lambda: BASE_TIME + timedelta(days=30),
    )
    assert await worker.handle(mail_id, 1) == Ack()
    assert h.store.conversations == {}


async def test_poller_ignores_mail_from_the_service_address_and_its_own_replies():
    store = FakeMailStore()
    mails = [
        fetched_mail(1),
        fetched_mail(2, sender_address="Service@ALC.example"),
        fetched_mail(
            3,
            sender_address="relay@other.example",
            body_text="[TEST MODE — this reply was redirected. Intended recipient: a@b.example]\n",
        ),
    ]
    poller = Poller(
        source=FakeMailSource(mails),
        store=store,
        publisher=FakePublisher(),
        status=FakeStatusStore(),
        instance="poller-test",
        mail_from="service@alc.example",
        clock=lambda: BASE_TIME,
    )
    assert await poller.poll_once() == 1
    assert [m.graph_id for m in await store.list_recent()] == ["graph-1"]


async def test_a_reply_from_another_address_is_not_attached():
    """S2: a valid token from someone who is not part of the Conversation is a new mail."""
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    h.model.intents.append("confirm")
    classifier = FakeClassifier(Classification(Category.GENERAL_INQUIRY, 0.8, "A question."))
    subject = f"AW: [{conversation.thread_token}] Ja"
    (mail_id,) = await h.mails.insert_new(
        [fetched_mail(60, minutes=60, subject=subject, sender_address="x@elsewhere.example")]
    )
    assert await worker_for(h, classifier).handle(mail_id, 1) == Ack()
    mail = await h.mails.get(mail_id)
    assert mail.conversation_id is None and mail.category == Category.GENERAL_INQUIRY
    assert await h.state(conversation) == DraftState.AWAITING_CONFIRMATION
    (audit,) = [a for a in h.store.audit if a["action"] == "token_sender_mismatch"]
    assert audit["detail"] == {"inbound_mail_id": str(mail_id)}
    assert conversation.thread_token not in str(audit)


async def test_a_reply_from_the_redirected_test_address_is_attached():
    """S2: in test mode the replies reach the allowlisted address, which may answer."""
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    h.model.intents.append("confirm")
    subject = f"AW: [{conversation.thread_token}] Ja"
    (mail_id,) = await h.mails.insert_new(
        [
            fetched_mail(
                61,
                minutes=61,
                subject=subject,
                sender_address="Allowed@Example.test",
                body_text="Ja, bitte so ausführen.",
            )
        ]
    )
    assert await worker_for(h).handle(mail_id, 1) == Ack()
    assert (await h.mails.get(mail_id)).conversation_id == conversation.id
    assert await h.state(conversation) == DraftState.CONFIRMED


async def test_mail_to_a_finished_conversation_is_classified_and_linked():
    """S1: a finished Conversation is never resumed; the mail is a new one that follows it."""
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    await h.reply(conversation, intent="confirm")
    assert await h.state(conversation) == DraftState.CONFIRMED
    sent = len(h.sender.sent)

    change = Classification(Category.ORDER_CHANGE_CANCELLATION, 0.9, "Cancels an order.")
    classifier = FakeClassifier(change)
    subject = f"AW: [{conversation.thread_token}] Bitte doch stornieren"
    (mail_id,) = await h.mails.insert_new(
        [fetched_mail(80, minutes=80, subject=subject, sender_address=SENDER)]
    )
    assert await worker_for(h, classifier).handle(mail_id, 1) == Ack()
    mail = await h.mails.get(mail_id)
    assert len(classifier.calls) == 1
    assert mail.category == Category.ORDER_CHANGE_CANCELLATION and mail.conversation_id is None
    assert mail.follows_conversation_id == conversation.id
    assert len(h.sender.sent) == sent and await h.state(conversation) == DraftState.CONFIRMED


async def test_a_new_request_in_a_finished_thread_starts_a_new_conversation():
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    await h.reply(conversation, intent="decline")
    subject = f"AW: [{conversation.thread_token}] Neuer Auftrag"
    h.model.extractions[subject] = CLEAR
    (mail_id,) = await h.mails.insert_new(
        [fetched_mail(81, minutes=81, subject=subject, sender_address=SENDER)]
    )
    assert await worker_for(h).handle(mail_id, 1) == Ack()
    mail = await h.mails.get(mail_id)
    assert mail.conversation_id not in (None, conversation.id)
    assert mail.follows_conversation_id == conversation.id
    assert await h.state(await h.store.get(mail.conversation_id)) == (
        DraftState.AWAITING_CONFIRMATION
    )


async def test_a_reply_racing_the_stall_is_classified_and_linked_not_attached():
    """The timer pass stalls the draft between the worker's check and its attach: the
    attach is refused (Stalled is final) and the mail is handled like any new mail."""
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    original = h.store.attach_mail

    async def stalled_first(mail_id, conversation_id):
        draft = await h.store.draft(conversation_id)
        await h.store.update_draft(draft.id, state=DraftState.STALLED, awaiting_since=None)
        return await original(mail_id, conversation_id)

    h.store.attach_mail = stalled_first
    classifier = FakeClassifier(Classification(Category.GENERAL_INQUIRY, 0.8, "A question."))
    subject = f"AW: [{conversation.thread_token}] Ja"
    (mail_id,) = await h.mails.insert_new(
        [fetched_mail(90, minutes=90, subject=subject, sender_address=SENDER)]
    )
    sent = len(h.sender.sent)
    assert await worker_for(h, classifier).handle(mail_id, 1) == Ack()
    mail = await h.mails.get(mail_id)
    assert mail.conversation_id is None and mail.category == Category.GENERAL_INQUIRY
    assert mail.follows_conversation_id == conversation.id
    assert mail.agent_handled_at is None  # not swallowed by the agent
    assert len(h.sender.sent) == sent and await h.state(conversation) == DraftState.STALLED
