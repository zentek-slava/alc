from datetime import UTC, datetime, timedelta

import pytest

from alc.adapters.graph import GraphError
from alc.poller import Poller
from tests.fakes import (
    BASE_TIME,
    FakeMailSource,
    FakeMailStore,
    FakePublisher,
    FakeStatusStore,
    fetched_mail,
)

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def make_poller(source, store=None, publisher=None, status=None, lookback_days=3):
    return Poller(
        source=source,
        store=store or FakeMailStore(),
        publisher=publisher or FakePublisher(),
        status=status or FakeStatusStore(),
        instance="poller-test",
        lookback_days=lookback_days,
        clock=lambda: NOW,
    )


async def test_first_poll_uses_lookback_window():
    source = FakeMailSource()
    await make_poller(source, lookback_days=3).poll_once()
    assert source.calls == [NOW - timedelta(days=3)]


async def test_later_polls_use_watermark_minus_overlap():
    store = FakeMailStore()
    await store.insert_new([fetched_mail(1, minutes=30)])
    source = FakeMailSource()
    poller = make_poller(source, store=store)
    await poller.poll_once()  # on start: the full lookback window
    await poller.poll_once()
    assert source.calls == [
        NOW - timedelta(days=3),
        BASE_TIME + timedelta(minutes=30) - timedelta(minutes=5),
    ]


async def test_every_thirtieth_cycle_rereads_the_full_lookback_window():
    """Mail that re-enters the Inbox with an older timestamp is picked up (idempotently)."""
    store = FakeMailStore()
    await store.insert_new([fetched_mail(1, minutes=30)])
    source = FakeMailSource()
    poller = make_poller(source, store=store)
    for _ in range(61):
        await poller.poll_once()
    full = [i for i, since in enumerate(source.calls) if since == NOW - timedelta(days=3)]
    assert full == [0, 30, 60]


async def test_mail_moved_back_into_the_inbox_is_stored_by_the_full_reread():
    store = FakeMailStore()
    await store.insert_new([fetched_mail(1, minutes=600)])
    moved_back = fetched_mail(2, minutes=10)  # older than the watermark
    source = FakeMailSource([moved_back])
    poller = make_poller(source, store=store)
    await poller.poll_once()
    assert moved_back.internet_message_id in {m.internet_message_id for m in store.rows.values()}


async def test_new_mails_are_stored_and_published_once():
    source = FakeMailSource([fetched_mail(1), fetched_mail(2, minutes=1)])
    store, publisher = FakeMailStore(), FakePublisher()
    poller = make_poller(source, store=store, publisher=publisher)

    assert await poller.poll_once() == 2
    assert await poller.poll_once() == 0  # overlap window re-reads the same mails

    assert len(store.rows) == 2
    assert sorted(publisher.ids) == sorted(store.rows)
    # dedup id = mail id + attempt count (0), so JetStream drops a duplicate publish
    # after a restart; the scheduler's sweep uses the same scheme
    assert all(dedup == f"{mail_id}:0" for mail_id, dedup in publisher.published)


async def test_restart_is_idempotent():
    source = FakeMailSource([fetched_mail(1), fetched_mail(2, minutes=1)])
    store, publisher = FakeMailStore(), FakePublisher()
    await make_poller(source, store=store, publisher=publisher).poll_once()
    # a fresh process with the same database
    await make_poller(source, store=store, publisher=publisher).poll_once()
    assert len(store.rows) == 2
    assert len(publisher.published) == 2


async def test_nothing_is_published_when_the_insert_fails():
    source = FakeMailSource([fetched_mail(1)])
    store, publisher = FakeMailStore(), FakePublisher()
    store.fail_insert = True
    with pytest.raises(RuntimeError):
        await make_poller(source, store=store, publisher=publisher).poll_once()
    assert publisher.published == []


async def test_successful_poll_reports_graph_online():
    status = FakeStatusStore()
    await make_poller(FakeMailSource([fetched_mail(1)]), status=status).poll_once()
    graph = status.last("graph")
    assert graph["state"] == "online"
    assert graph["ok"] is True


async def test_graph_failure_reports_graph_offline_and_publishes_nothing():
    status, publisher = FakeStatusStore(), FakePublisher()
    source = FakeMailSource(error=GraphError("Token request failed (HTTP 401)"))
    poller = make_poller(source, publisher=publisher, status=status)

    assert await poller.poll_once() == 0
    graph = status.last("graph")
    assert graph["state"] == "offline"
    assert graph["ok"] is False
    assert "HTTP 401" in graph["detail"]
    assert publisher.published == []


async def test_publish_failure_does_not_lose_the_stored_mail():
    """Stored but unpublished mails stay Unclassified; the scheduler's sweep is the backstop."""
    source = FakeMailSource([fetched_mail(1)])
    store, publisher = FakeMailStore(), FakePublisher()
    publisher.fail = True
    await make_poller(source, store=store, publisher=publisher).poll_once()
    assert len(store.rows) == 1
    assert await store.unclassified_ids() == list(store.rows)


class FlakyPublisher(FakePublisher):
    def __init__(self, fail_from: int):
        super().__init__()
        self.attempts = 0
        self.fail_from = fail_from

    async def publish_mail(self, mail_id, dedup_id=None):
        self.attempts += 1
        if self.fail or self.attempts >= self.fail_from:
            raise ConnectionError("nats down")
        await super().publish_mail(mail_id, dedup_id)


async def test_publish_loop_stops_at_the_first_failure_and_retries_next_cycle():
    source = FakeMailSource([fetched_mail(n, minutes=n) for n in range(1, 5)])
    store = FakeMailStore()
    publisher = FlakyPublisher(fail_from=2)
    poller = make_poller(source, store=store, publisher=publisher)

    await poller.poll_once()
    assert publisher.attempts == 2  # one success, one failure, then it stops
    assert len(publisher.published) == 1

    publisher.fail_from = 10**6
    await poller.poll_once()
    assert sorted(publisher.ids) == sorted(store.rows)


async def test_unpublished_ids_are_retried_even_when_graph_fails():
    source = FakeMailSource([fetched_mail(1)])
    store, publisher = FakeMailStore(), FakePublisher()
    poller = make_poller(source, store=store, publisher=publisher)
    publisher.fail = True
    await poller.poll_once()
    assert publisher.published == []

    publisher.fail = False
    source.error = GraphError("Graph unreachable (ConnectError)")
    await poller.poll_once()
    assert publisher.ids == list(store.rows)


async def test_cut_short_graph_read_reports_graph_degraded():
    status = FakeStatusStore()
    source = FakeMailSource([fetched_mail(1)])
    source.last_read_cut_short = "Next page link refused"
    await make_poller(source, status=status).poll_once()
    graph = status.last("graph")
    assert graph["state"] == "degraded"
    assert graph["detail"] == "Next page link refused"
    assert graph["ok"] is False


async def test_a_mail_body_is_stored_up_to_the_ingestion_cap():
    """The cap bounds what any later step (and a Feedback Case's chunked model pass)
    ever has to read: 64,000 characters."""
    from alc.domain import MAX_STORED_BODY_CHARS

    assert MAX_STORED_BODY_CHARS == 64_000
    long_body = "Bitte die Mulde tauschen. " * 3000  # 78,000 characters
    source = FakeMailSource()
    source.mails = [fetched_mail(1, body_text=long_body), fetched_mail(2)]
    store = FakeMailStore()
    await make_poller(source, store=store).poll_once()
    bodies = {m.graph_id: m.body_text for m in store.rows.values()}
    assert bodies["graph-1"] == long_body[:MAX_STORED_BODY_CHARS]
    assert bodies["graph-2"] == fetched_mail(2).body_text
