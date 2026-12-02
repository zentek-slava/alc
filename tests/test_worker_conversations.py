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
from tests.test_agent_loop import CLEAR, Harness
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
    (reply_id,) = await h.mails.insert_new([fetched_mail(50, subject=subject)])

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
    (reply_id,) = await h.mails.insert_new([fetched_mail(50, subject=subject)])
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
