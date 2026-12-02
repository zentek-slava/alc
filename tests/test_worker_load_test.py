"""Burst mail (load_test) is categorised by the stand-in and goes no further.

It must never reach the language model, never start a Conversation, never send an Agent
Reply and never create an Outbound Request, whatever Category the stand-in finds.
"""

import asyncio
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from alc.domain import Category
from alc.domain.burst import STAND_IN_REASON, StandInClassifier, burst_mails
from alc.worker import Ack, Worker
from tests.fakes import BASE_TIME, FakeClassifier, FakeMailStore, FakeStatusStore
from tests.test_agent_loop import Harness


async def no_sleep(_seconds):
    return None


def stand_in() -> StandInClassifier:
    return StandInClassifier(min_seconds=2.0, max_seconds=4.0, sleep=no_sleep)


async def insert_burst(store: FakeMailStore, count: int, batch: str = "t") -> list[uuid.UUID]:
    mails = [m for m, _ in burst_mails(count, BASE_TIME + timedelta(minutes=5), batch=batch)]
    ids = await store.insert_new(mails)
    for mail_id in ids:
        store.rows[mail_id] = replace(store.rows[mail_id], load_test=True, simulated=True)
    return ids


def worker_for(h: Harness, model: FakeClassifier, standin=None) -> Worker:
    return Worker(
        store=h.mails,
        classifier=model,
        status=h.status,
        instance="worker-test",
        conversations=h.store,
        agent=h.agent,
        clock=lambda: BASE_TIME + timedelta(hours=1),
        stand_in=standin or stand_in(),
    )


async def test_burst_mail_is_categorised_by_the_stand_in_and_never_starts_a_conversation():
    h = Harness()
    model = FakeClassifier()  # would say New Order Request for everything
    ids = await insert_burst(h.mails, 10)  # two of each Category

    for mail_id in ids:
        assert await worker_for(h, model).handle(mail_id, 1) == Ack()

    assert model.calls == []  # zero language-model calls
    rows = [await h.mails.get(i) for i in ids]
    assert {r.category for r in rows} == set(Category)
    assert all(r.category_reason == STAND_IN_REASON for r in rows)
    assert all(r.conversation_id is None for r in rows)
    assert h.store.conversations == {}
    assert h.store.replies == []
    assert h.store.outbound == []
    assert h.sender.sent == []
    assert [a["action"] for a in h.mails.audit] == ["classify"] * 10
    # the OpenAI tile is not touched by burst mail
    assert h.status.last("openai") is None


async def test_burst_mail_is_categorised_even_when_the_language_model_is_not_configured():
    store = FakeMailStore()
    (mail_id,) = await insert_burst(store, 1)
    model = FakeClassifier(configured=False)
    worker = Worker(
        store=store,
        classifier=model,
        status=FakeStatusStore(),
        instance="w",
        stand_in=stand_in(),
    )
    assert await worker.handle(mail_id, 1) == Ack()
    assert store.rows[mail_id].category is Category.NEW_ORDER_REQUEST
    assert model.calls == []


async def test_a_redelivered_burst_mail_is_acked_without_another_pause():
    store = FakeMailStore()
    (mail_id,) = await insert_burst(store, 1)
    pauses: list[float] = []

    async def sleep(seconds):
        pauses.append(seconds)

    worker = Worker(
        store=store,
        classifier=FakeClassifier(),
        status=FakeStatusStore(),
        instance="w",
        stand_in=StandInClassifier(sleep=sleep),
    )
    assert await worker.handle(mail_id, 1) == Ack()
    assert await worker.handle(mail_id, 2) == Ack()
    assert len(pauses) == 1
    assert store.rows[mail_id].classify_attempts == 1


async def test_ordinary_mail_still_goes_to_the_language_model():
    h = Harness()
    model = FakeClassifier()
    from tests.fakes import fetched_mail

    (mail_id,) = await h.mails.insert_new([fetched_mail(1)])
    await worker_for(h, model).handle(mail_id, 1)
    assert len(model.calls) == 1


async def test_a_cancelled_classification_gives_its_claim_back():
    """SIGTERM during a slow classification: the queue cancels the handler; the claim is
    released at once so the redelivered message can be classified by another worker."""
    store = FakeMailStore()
    store.now = lambda: datetime.now(UTC)
    (mail_id,) = await insert_burst(store, 1)
    started = asyncio.Event()

    async def slow(_seconds):
        started.set()
        await asyncio.sleep(60)

    worker = Worker(
        store=store,
        classifier=FakeClassifier(),
        status=FakeStatusStore(),
        instance="w",
        stand_in=StandInClassifier(sleep=slow),
    )
    task = asyncio.create_task(worker.handle(mail_id, 1))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert store.released[mail_id] == timedelta(0)
    assert await store.claim(mail_id, 5, timedelta(minutes=3)) is not None


class _NoKnowledge:
    """A KnowledgeBase that fails the test when burst mail asks it for entries."""

    calls = 0

    async def for_mail(self, mail, step):
        _NoKnowledge.calls += 1
        raise AssertionError("burst mail must not retrieve Knowledge Entries")


class _OverBudgetClassifier(FakeClassifier):
    """The real classifier's meter would refuse every call: the budget is reached."""

    async def classify(self, subject, body, knowledge=None):
        from alc.llm_usage import BudgetExceeded

        raise BudgetExceeded("reached")


async def test_burst_mail_bypasses_knowledge_retrieval_and_the_budget_guard():
    h = Harness()
    ids = await insert_burst(h.mails, 5)
    worker = Worker(
        store=h.mails,
        classifier=_OverBudgetClassifier(),
        status=h.status,
        instance="w",
        conversations=h.store,
        agent=h.agent,
        clock=lambda: BASE_TIME + timedelta(hours=1),
        stand_in=stand_in(),
        knowledge=_NoKnowledge(),
    )
    for mail_id in ids:
        assert await worker.handle(mail_id, 1) == Ack()
    assert _NoKnowledge.calls == 0
    rows = [await h.mails.get(i) for i in ids]
    assert all(r.category is not None for r in rows)  # not deferred by the budget


async def test_burst_mail_with_a_thread_token_is_never_attached_and_never_delays_a_reply():
    """Burst mail bypasses the Order Draft loop's received-order and final-state logic:
    even a burst mail carrying an open Conversation's thread token and Sender stays
    detached, and the Sender's real reply is not held back by it."""
    from tests.test_agent_loop import CLEAR, SENDER
    from tests.test_orders_domain import entry

    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    draft = await h.store.draft(conversation.id)
    (burst_id,) = await insert_burst(h.mails, 1)
    h.mails.rows[burst_id] = replace(
        h.mails.rows[burst_id],
        subject=f"AW: [{conversation.thread_token}] Test",
        sender_address=SENDER,
        received_at=BASE_TIME,  # before any reply
    )
    model = FakeClassifier()
    assert await worker_for(h, model).handle(burst_id, 1) == Ack()
    burst = await h.mails.get(burst_id)
    assert burst.conversation_id is None and burst.follows_conversation_id is None
    assert model.calls == []
    assert (await h.store.draft(conversation.id)).state == draft.state

    # without a stand-in (not wired), burst mail is skipped, never classified
    worker = Worker(store=h.mails, classifier=model, status=h.status, instance="w")
    (other,) = await insert_burst(h.mails, 1, batch="u")
    assert await worker.handle(other, 1) == Ack()
    assert (await h.mails.get(other)).category is None and model.calls == []

    await h.reply(conversation, intent="confirm")
    assert (await h.store.draft(conversation.id)).state.value == "Confirmed"
