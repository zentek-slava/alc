"""Work handed back on shutdown is never lost, against real NATS JetStream and PostgreSQL:
a Benchmark run cut off goes back to `queued`, a run that cannot start yet keeps its
message, graceful hand-backs do not use up deliveries (jobs and mail), and only the
worker holding a run's current claim may write to it."""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import update

from alc import jobs as j
from alc import queue as q
from alc.db.feedback import RunLost, SqlFeedbackStore
from alc.db.models import BenchmarkRunRow
from tests.integration.test_feedback import _classification_case

STALE = timedelta(minutes=3)


async def _consumer_state(js, consumer):
    info = await js.consumer_info(q.STREAM, consumer)
    return info.num_pending + info.num_ack_pending


async def _purge(js, subject):
    await js.purge_stream(q.STREAM, subject=subject)


async def test_benchmark_hand_backs_do_not_use_up_deliveries(nats_url):
    queue = q.JetStreamQueue(nats_url)
    await queue.connect()
    js = queue.jetstream()
    await _purge(js, "alc.job.>")
    run_id = uuid.uuid4()
    await j.publish_job(queue, j.BENCHMARK_SUBJECT, run_id)
    sub = await js.pull_subscribe("alc.job.>", durable=j.CONSUMER, stream=j.STREAM)

    async def never(job_id):
        await asyncio.sleep(3600)

    jobs = j.Jobs(builder=None, feedback=None, execute_run=never)
    try:
        for _ in range(6):  # twice the old max_deliver of 3
            msgs = await sub.fetch(1, timeout=5)  # still delivered after every hand-back
            assert msgs[0].data == str(run_id).encode()
            task = asyncio.create_task(jobs.settle(msgs[0]))
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert await _consumer_state(js, j.CONSUMER) == 1
    finally:
        await sub.unsubscribe()
        await _purge(js, "alc.job.>")
        await queue.close()


async def test_a_run_that_cannot_start_yet_keeps_its_message(nats_url):
    queue = q.JetStreamQueue(nats_url)
    await queue.connect()
    js = queue.jetstream()
    await _purge(js, "alc.job.>")
    run_id = uuid.uuid4()
    await j.publish_job(queue, j.BENCHMARK_SUBJECT, run_id)
    sub = await js.pull_subscribe("alc.job.>", durable=j.CONSUMER, stream=j.STREAM)

    class Queued:
        async def get_run(self, rid):
            return type("Run", (), {"state": "queued"})()

    async def busy(job_id):
        return None  # another run is in progress

    jobs = j.Jobs(builder=None, feedback=Queued(), execute_run=busy)
    try:
        msgs = await sub.fetch(1, timeout=5)
        await jobs.settle(msgs[0], defer_seconds=0.5)
        assert await _consumer_state(js, j.CONSUMER) == 1  # not acked away
        again = await sub.fetch(1, timeout=5)
        assert again[0].data == str(run_id).encode()
        await again[0].ack()
    finally:
        await sub.unsubscribe()
        await _purge(js, "alc.job.>")
        await queue.close()


async def test_a_mail_handed_back_on_its_last_delivery_is_delivered_again(nats_url):
    queue = q.JetStreamQueue(nats_url, max_deliver=2)
    await queue.connect()
    js = queue.jetstream()
    await _purge(js, q.SUBJECT)
    mail_id = uuid.uuid4()
    await queue.publish_mail(mail_id, dedup_id=q.dedup_id(mail_id, 0))
    sub = await js.pull_subscribe(q.SUBJECT, durable=q.CONSUMER, stream=q.STREAM)

    async def hang(mid, delivery):
        await asyncio.sleep(3600)

    try:
        for _ in range(4):  # twice past max_deliver
            msgs = await sub.fetch(1, timeout=5)
            assert msgs[0].data == str(mail_id).encode()
            stop = asyncio.Event()
            stop.set()
            await q._settle_or_hand_back(
                msgs[0], hang, stop, grace=0.05, max_deliver=2, republish=queue.republish
            )
        last = await sub.fetch(1, timeout=5)  # still there after four hand-backs
        assert last[0].data == str(mail_id).encode()
        await last[0].ack()
    finally:
        await sub.unsubscribe()
        await _purge(js, q.SUBJECT)
        await queue.close()
        restore = q.JetStreamQueue(nats_url)  # the consumer back to its normal config
        await restore.connect()
        await restore.close()


# --- the run's claim ---------------------------------------------------------------------


async def _stale(sessions, run_id):
    async with sessions.begin() as s:
        await s.execute(
            update(BenchmarkRunRow)
            .where(BenchmarkRunRow.id == run_id)
            .values(heartbeat_at=BenchmarkRunRow.heartbeat_at - timedelta(hours=1))
        )


async def test_only_the_current_claim_writes_to_a_run(sessions):
    feedback = SqlFeedbackStore(sessions)
    case_id = await _classification_case(sessions, 1)
    run_id = await feedback.create_run(trigger="ui", actor="admin")
    first = await feedback.claim_run(run_id, STALE)
    await feedback.save_result(run_id, case_id, True, {}, claim=first.claim)
    assert await feedback.heartbeat_run(run_id, first.claim)

    await _stale(sessions, run_id)
    second = await feedback.claim_run(None, STALE)  # taken over by another worker
    assert second.id == run_id and second.claim != first.claim
    assert not await feedback.heartbeat_run(run_id, first.claim)
    with pytest.raises(RunLost):
        await feedback.save_result(run_id, case_id, False, {}, claim=first.claim)
    assert not await feedback.finish_run(run_id, {"passed": 9}, claim=first.claim)
    assert (await feedback.get_run(run_id)).state == "running"
    assert await feedback.results(run_id) == {}

    await feedback.save_result(run_id, case_id, True, {}, claim=second.claim)
    assert await feedback.finish_run(run_id, {"passed": 1}, claim=second.claim)
    run = await feedback.get_run(run_id)
    assert run.state == "finished" and run.totals == {"passed": 1}


async def test_a_run_cut_off_goes_back_to_queued_without_using_an_attempt(sessions):
    feedback = SqlFeedbackStore(sessions)
    case_id = await _classification_case(sessions, 1)
    run_id = await feedback.create_run(trigger="ui", actor="admin")
    for _ in range(5):  # more often than MAX_RUN_ATTEMPTS
        claimed = await feedback.claim_run(run_id, STALE)
        assert claimed is not None and claimed.state == "running"
        await feedback.save_result(run_id, case_id, True, {}, claim=claimed.claim)
        assert await feedback.requeue_run(run_id, claimed.claim)
        run = await feedback.get_run(run_id)
        assert run.state == "queued" and await feedback.results(run_id) == {}
    assert (await feedback.active_run()).id == run_id


async def test_a_run_that_keeps_dying_fails_after_a_few_attempts(sessions):
    from alc.db.feedback import MAX_RUN_ATTEMPTS

    feedback = SqlFeedbackStore(sessions)
    await _classification_case(sessions, 1)
    run_id = await feedback.create_run(trigger="ui", actor="admin")
    for _ in range(MAX_RUN_ATTEMPTS):
        assert await feedback.claim_run(None, STALE) is not None
        await _stale(sessions, run_id)  # the worker died without a word
    assert await feedback.claim_run(None, STALE) is None
    run = await feedback.get_run(run_id)
    assert run.state == "failed" and run.error == "too_many_attempts"


async def test_a_case_cut_off_at_shutdown_frees_its_claim_without_using_an_attempt(sessions):
    from alc.db.models import FeedbackCaseRow
    from tests.integration.test_feedback import FakeSpans, _builder, _resolution_case

    class Slow(FakeSpans):
        async def find(self, text):
            await asyncio.sleep(10)

    _, case_id, _, _ = await _resolution_case(sessions)
    task = asyncio.create_task(_builder(sessions, spans=Slow()).process(case_id))
    await asyncio.sleep(0.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with sessions() as s:
        row = await s.get(FeedbackCaseRow, case_id)
        assert row.claimed_at is None and row.pseudonymisation_attempts == 0
    assert await _builder(sessions).process(case_id) == "done"  # at once, not after the TTL
