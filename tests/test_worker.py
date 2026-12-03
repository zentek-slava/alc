import uuid
from datetime import timedelta

import pytest

from alc.adapters.llm import LLMUnavailable, LLMUnusableAnswer
from alc.domain import Category, Classification
from alc.worker import BACKOFF_SECONDS, Ack, Nak, Worker
from tests.fakes import (
    FakeClassifier,
    FakeMailStore,
    FakeStatusStore,
    fetched_mail,
)


async def stored_mail(store: FakeMailStore) -> uuid.UUID:
    (mail_id,) = await store.insert_new([fetched_mail(1)])
    return mail_id


def make_worker(store, classifier, status=None, max_attempts=5):
    return Worker(
        store=store,
        classifier=classifier,
        status=status or FakeStatusStore(),
        instance="worker-test",
        max_attempts=max_attempts,
    )


async def test_success_stores_category_audits_and_acks():
    store, status = FakeMailStore(), FakeStatusStore()
    mail_id = await stored_mail(store)
    classifier = FakeClassifier(
        Classification(Category.REKLAMATION, 0.81, "The Sender reports a missed pickup.")
    )

    outcome = await make_worker(store, classifier, status).handle(mail_id, delivery=1)

    assert outcome == Ack()
    row = store.rows[mail_id]
    assert row.category is Category.REKLAMATION
    assert row.category_confidence == 0.81
    assert row.category_reason == "The Sender reports a missed pickup."
    assert row.classified_at is not None
    assert row.classify_attempts == 1
    assert store.claimed_at[mail_id] is None
    # the same audit detail as SqlMailStore.store_classification
    assert store.audit == [
        {
            "actor": "agent",
            "action": "classify",
            "subject_type": "inbound_mail",
            "subject_id": str(mail_id),
            "detail": {"category": "Reklamation", "confidence": 0.81},
        }
    ]
    assert status.last("openai")["state"] == "online"
    # only subject and body reach the LLM; no Sender address or name
    ((subject, body),) = classifier.calls
    assert subject == row.subject and body == row.body_text


async def test_no_api_key_leaves_mail_unclassified_acks_and_spends_no_attempt():
    store, status = FakeMailStore(), FakeStatusStore()
    mail_id = await stored_mail(store)
    classifier = FakeClassifier(configured=False)

    outcome = await make_worker(store, classifier, status).handle(mail_id, delivery=1)

    assert outcome == Ack()
    assert store.rows[mail_id].category is None
    assert store.rows[mail_id].classify_attempts == 0
    assert classifier.calls == []
    openai = status.last("openai")
    assert openai["state"] == "offline"
    assert openai["detail"] == "not configured"


async def test_a_refused_base_url_is_reported_degraded_with_its_reason():
    """F5: OPENAI_BASE_URL without https is a configuration refusal, shown as such."""
    store, status = FakeMailStore(), FakeStatusStore()
    mail_id = await stored_mail(store)
    classifier = FakeClassifier(configured=False, not_configured_reason="URL must use https")

    outcome = await make_worker(store, classifier, status).handle(mail_id, delivery=1)

    assert outcome == Ack()
    assert classifier.calls == []
    assert store.rows[mail_id].classify_attempts == 0
    openai = status.last("openai")
    assert openai["state"] == "degraded"
    assert openai["detail"] == "Not configured (URL must use https)"


async def test_provider_error_naks_with_growing_backoff_and_reports_offline():
    store, status = FakeMailStore(), FakeStatusStore()
    mail_id = await stored_mail(store)
    worker = make_worker(store, FakeClassifier(error=LLMUnavailable("RateLimitError")), status)

    first = await worker.handle(mail_id, delivery=1)
    store.expire_claim(mail_id)  # the nak delay has passed
    second = await worker.handle(mail_id, delivery=2)

    assert isinstance(first, Nak) and isinstance(second, Nak)
    assert (first.delay, second.delay) == BACKOFF_SECONDS[:2]
    assert store.rows[mail_id].category is None
    assert store.rows[mail_id].classify_attempts == 2
    assert status.last("openai")["state"] == "offline"
    assert status.last("openai")["detail"] == "Last call failed (RateLimitError)"
    assert status.last("openai")["ok"] is False


async def test_failed_attempt_keeps_the_claim_until_the_retry_is_due():
    """The scheduler sweep must not republish a mail whose redelivery is already scheduled."""
    store = FakeMailStore()
    mail_id = await stored_mail(store)
    worker = make_worker(store, FakeClassifier(error=LLMUnavailable("APITimeoutError")))

    outcome = await worker.handle(mail_id, delivery=1)

    assert isinstance(outcome, Nak)
    assert store.released[mail_id] == timedelta(seconds=outcome.delay - 1)


async def test_per_mail_refusal_does_not_flip_openai_offline():
    store, status = FakeMailStore(), FakeStatusStore()
    mail_id = await stored_mail(store)
    worker = make_worker(store, FakeClassifier(error=LLMUnusableAnswer("refusal")), status)

    outcome = await worker.handle(mail_id, delivery=1)

    assert isinstance(outcome, Nak)
    assert store.rows[mail_id].classify_attempts == 1
    assert status.last("openai")["state"] == "online"


async def test_last_attempt_acks_and_leaves_the_mail_unclassified():
    store = FakeMailStore()
    mail_id = await stored_mail(store)
    classifier = FakeClassifier(error=LLMUnavailable("APITimeoutError"))
    worker = make_worker(store, classifier, max_attempts=3)

    outcomes = []
    for delivery in range(1, 6):
        outcomes.append(await worker.handle(mail_id, delivery=delivery))
        store.expire_claim(mail_id)

    assert [type(o) for o in outcomes] == [Nak, Nak, Ack, Ack, Ack]
    assert len(classifier.calls) == 3  # bounded by max_attempts, not by redeliveries
    assert store.rows[mail_id].category is None
    assert store.rows[mail_id].classify_attempts == 3


async def test_claimed_mail_is_acked_without_calling_the_llm():
    """Another worker holds the claim: this delivery is a duplicate."""
    store = FakeMailStore()
    mail_id = await stored_mail(store)
    assert await store.claim(mail_id, 5, timedelta(minutes=3)) is not None
    classifier = FakeClassifier()

    assert await make_worker(store, classifier).handle(mail_id, delivery=1) == Ack()
    assert classifier.calls == []


async def test_already_classified_mail_is_acked_without_calling_the_llm():
    store = FakeMailStore()
    mail_id = await stored_mail(store)
    store.set_category(mail_id, Category.GENERAL_INQUIRY)
    classifier = FakeClassifier()

    assert await make_worker(store, classifier).handle(mail_id, delivery=1) == Ack()
    assert classifier.calls == []


async def test_unknown_mail_id_is_acked():
    store = FakeMailStore()
    assert await make_worker(store, FakeClassifier()).handle(uuid.uuid4(), 1) == Ack()


async def test_unexpected_error_releases_the_claim_and_propagates():
    store = FakeMailStore()
    mail_id = await stored_mail(store)
    worker = make_worker(store, FakeClassifier(error=RuntimeError("bug")))

    with pytest.raises(RuntimeError):
        await worker.handle(mail_id, delivery=1)
    assert store.released[mail_id] == timedelta(0)


def test_worker_no_longer_requeues_on_start():
    """The scheduler sweep replaced the worker-start requeue pass."""
    assert not hasattr(Worker, "requeue_unclassified")


async def test_budget_reached_counts_no_attempt_and_holds_the_mail_for_later():
    from alc.llm_usage import BUDGET_RETRY, BudgetExceeded

    store, status = FakeMailStore(), FakeStatusStore()
    mail_id = await stored_mail(store)
    classifier = FakeClassifier(error=BudgetExceeded("classification"))
    worker = make_worker(store, classifier, status, max_attempts=2)

    for _ in range(3):  # more often than max_attempts: nothing is used up
        store.expire_claim(mail_id)
        assert await worker.handle(mail_id, delivery=1) == Ack()

    row = store.rows[mail_id]
    assert row.category is None
    assert row.classify_attempts == 0
    assert store.deferred == [mail_id] * 3
    # the sweep leaves it alone until BUDGET_RETRY has passed
    held = store.claimed_at[mail_id]
    assert held is not None and held > store.now() - worker._claim_ttl + BUDGET_RETRY - timedelta(
        seconds=5
    )
    assert status.last("openai") is None or status.last("openai")["state"] != "offline"

    classifier.error = None
    store.expire_claim(mail_id)
    assert await worker.handle(mail_id, delivery=1) == Ack()
    assert store.rows[mail_id].category is not None


async def test_a_classification_finished_just_before_the_shutdown_cut_off_is_kept():
    """SIGTERM: the model answered, then the handler is cancelled while a slow status
    write is in flight. The paid-for Category is stored first, so the claim is free and
    the redelivered message is acked without a second model call."""
    import asyncio
    from datetime import UTC, datetime

    from alc.queue import _settle_or_hand_back
    from tests.test_queue import FakeMsg

    class SlowStatus(FakeStatusStore):
        async def report(self, *args, **kwargs):
            await asyncio.sleep(3600)  # the database is slow at shutdown

    store = FakeMailStore()
    store.now = lambda: datetime.now(UTC)
    mail_id = await stored_mail(store)
    classifier = FakeClassifier(Classification(Category.REKLAMATION, 0.8, "x"))
    worker = make_worker(store, classifier, SlowStatus())
    stop = asyncio.Event()
    stop.set()
    msg = FakeMsg(str(mail_id).encode())
    async with asyncio.timeout(5):
        await _settle_or_hand_back(msg, worker.handle, stop, grace=0.1)
    assert msg.settled[0][0] == "nak"  # handed back
    assert store.rows[mail_id].category is Category.REKLAMATION
    assert store.claimed_at[mail_id] is None
    again = make_worker(store, classifier)
    assert await again.handle(mail_id, delivery=2) == Ack()
    assert len(classifier.calls) == 1


async def test_a_classification_cancelled_while_it_is_stored_gives_its_claim_back():
    import asyncio
    from datetime import UTC, datetime

    class SlowStore(FakeMailStore):
        async def store_classification(self, *args, **kwargs):
            await asyncio.sleep(3600)

    store = SlowStore()
    store.now = lambda: datetime.now(UTC)
    mail_id = await stored_mail(store)
    task = asyncio.create_task(make_worker(store, FakeClassifier()).handle(mail_id, 1))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert store.released[mail_id] == timedelta(0)
