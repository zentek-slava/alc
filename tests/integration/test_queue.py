import asyncio
import contextlib
import uuid

from alc.db.repositories import SqlMailStore, SqlStatusStore
from alc.domain import Category
from alc.queue import CONSUMER, STREAM, JetStreamQueue
from alc.worker import Worker
from tests.fakes import FakeClassifier, fetched_mail


async def test_stream_and_consumer_are_created_idempotently(nats_url):
    first, second = JetStreamQueue(nats_url), JetStreamQueue(nats_url)
    await first.connect()
    await second.connect()
    info = await first._jetstream().consumer_info(STREAM, CONSUMER)
    assert info.config.ack_wait == 180
    assert info.config.max_deliver == 5
    await first.close()
    await second.close()


async def test_duplicate_publish_is_dropped(nats_url):
    queue = JetStreamQueue(nats_url)
    await queue.connect()
    before = (await queue.depth()).total
    mail_id = uuid.uuid4()
    await queue.publish_mail(mail_id, dedup_id=str(mail_id))
    await queue.publish_mail(mail_id, dedup_id=str(mail_id))
    assert (await queue.depth()).total == before + 1
    await queue.close()


async def test_end_to_end_poll_queue_classify(nats_url, sessions):
    queue = JetStreamQueue(nats_url)
    await queue.connect()
    store = SqlMailStore(sessions)
    ids = await store.insert_new([fetched_mail(10), fetched_mail(11, minutes=1)])
    for mail_id in ids:
        await queue.publish_mail(mail_id, dedup_id=str(mail_id))

    worker = Worker(
        store=store,
        classifier=FakeClassifier(),
        status=SqlStatusStore(sessions),
        instance="worker-it",
    )
    stop = asyncio.Event()
    consumer = asyncio.create_task(queue.consume(worker.handle, stop))
    try:
        async with asyncio.timeout(30):
            while await store.unclassified_ids():
                await asyncio.sleep(0.2)
    finally:
        stop.set()
        await consumer

    for mail_id in ids:
        assert (await store.get(mail_id)).category is Category.NEW_ORDER_REQUEST
    assert (await queue.depth()).total == 0
    await queue.close()


async def test_existing_stream_and_consumer_are_updated_when_their_config_differs(nats_url):
    from alc.queue import MAX_AGE_SECONDS

    # an "old" deployment: shorter ack_wait, no max_age
    old = JetStreamQueue(nats_url, ack_wait=30)
    await old.connect()
    js = old._jetstream()
    stream = (await js.stream_info(STREAM)).config
    stream.max_age = None
    await js.update_stream(stream)
    await old.close()

    current = JetStreamQueue(nats_url)
    await current.connect()
    js = current._jetstream()
    assert (await js.stream_info(STREAM)).config.max_age == MAX_AGE_SECONDS
    assert (await js.consumer_info(STREAM, CONSUMER)).config.ack_wait == 180
    await current.close()


async def _drain(queue, store):
    async with asyncio.timeout(30):
        while await store.unclassified_ids() or (await queue.depth()).total:
            await asyncio.sleep(0.2)


async def test_a_killed_worker_mail_is_redelivered_and_classified(nats_url, sessions):
    """The first worker dies mid-call; after ack_wait the message goes to another worker."""
    from datetime import timedelta

    store = SqlMailStore(sessions)
    (mail_id,) = await store.insert_new([fetched_mail(21)])
    queue = JetStreamQueue(nats_url, ack_wait=2)  # short, for the test
    await queue.connect()
    await queue.publish_mail(mail_id, dedup_id=f"{mail_id}:kill")

    started = asyncio.Event()

    class HangingClassifier(FakeClassifier):
        async def classify(self, subject, body_text):
            started.set()
            await asyncio.sleep(3600)

    def worker(classifier, name):
        return Worker(
            store=store,
            classifier=classifier,
            status=SqlStatusStore(sessions),
            instance=name,
            claim_ttl=timedelta(seconds=1),  # below the test's ack_wait
        )

    stop_a = asyncio.Event()
    a = asyncio.create_task(queue.consume(worker(HangingClassifier(), "a").handle, stop_a))
    async with asyncio.timeout(10):
        await started.wait()
    a.cancel()  # killed: no ack, no nak, the claim stays behind
    with contextlib.suppress(asyncio.CancelledError):
        await a

    healthy = FakeClassifier()
    stop_b = asyncio.Event()
    b = asyncio.create_task(queue.consume(worker(healthy, "b").handle, stop_b))
    try:
        await _drain(queue, store)
    finally:
        stop_b.set()
        await b
    mail = await store.get(mail_id)
    assert mail.category is Category.NEW_ORDER_REQUEST
    assert mail.classify_attempts == 2  # the killed attempt counts
    assert len(healthy.calls) == 1
    await queue.close()
    restore = JetStreamQueue(nats_url)  # put the consumer back to the default ack_wait
    await restore.connect()
    await restore.close()


async def test_the_sweep_republishes_a_mail_whose_message_was_lost(nats_url, sessions):
    from sqlalchemy import func, update

    from alc.db.models import InboundMailRow
    from alc.scheduler import Scheduler

    store = SqlMailStore(sessions)
    (mail_id,) = await store.insert_new([fetched_mail(22)])  # stored, never published
    async with sessions.begin() as s:
        await s.execute(
            update(InboundMailRow)
            .where(InboundMailRow.id == mail_id)
            .values(created_at=func.now() - timedelta_minutes(5))
        )
    queue = JetStreamQueue(nats_url)
    await queue.connect()

    async def publisher():
        return queue

    class NoMaintenance:
        async def purge_inbound_mail(self, retention_days):
            return 0

        async def prune_audit_log(self, older_than):
            return 0

        async def prune_component_status(self, older_than):
            return 0

        async def prune_login_attempts(self, older_than):
            return 0

    scheduler = Scheduler(
        store=store,
        maintenance=NoMaintenance(),
        publisher=publisher,
        max_attempts=5,
        retention_days=90,
    )
    assert await scheduler.sweep() == 1
    assert await scheduler.sweep() == 1  # same attempt count: JetStream drops the duplicate
    assert (await queue.depth()).total == 1

    worker = Worker(
        store=store, classifier=FakeClassifier(), status=SqlStatusStore(sessions), instance="w"
    )
    stop = asyncio.Event()
    consumer = asyncio.create_task(queue.consume(worker.handle, stop))
    try:
        await _drain(queue, store)
    finally:
        stop.set()
        await consumer
    assert (await store.get(mail_id)).category is Category.NEW_ORDER_REQUEST
    await queue.close()


def timedelta_minutes(n):
    from datetime import timedelta

    return timedelta(minutes=n)


async def test_sigterm_stops_a_consuming_worker_cleanly(nats_url, migrated, tmp_path):
    import json
    import os
    import signal
    import sys

    env = {
        **os.environ,
        "DATABASE_URL": migrated.database_url,
        "NATS_URL": nats_url,
        "LIVENESS_FILE": str(tmp_path / "alive"),
        "HOSTNAME": "worker-sigterm",
    }
    env.pop("OPENAI_API_KEY", None)
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "alc.worker",
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        # consuming: the liveness file is touched by the consume loop
        async with asyncio.timeout(30):
            while not (tmp_path / "alive").exists():
                await asyncio.sleep(0.2)
            first = (tmp_path / "alive").stat().st_mtime
            while (tmp_path / "alive").stat().st_mtime == first:
                await asyncio.sleep(0.5)
        proc.send_signal(signal.SIGTERM)
        async with asyncio.timeout(15):
            out, _ = await proc.communicate()
        assert proc.returncode == 0
        events = [
            json.loads(line).get("event") for line in out.splitlines() if line.startswith(b"{")
        ]
        assert "worker_stopped" in events
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
