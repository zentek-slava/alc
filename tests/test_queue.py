"""Settling a JetStream message from the handler's outcome (alc.queue._settle)."""

import uuid
from types import SimpleNamespace

from alc import queue
from alc.queue import (
    ACK_WAIT_SECONDS,
    HANDLER_BACKOFF_SECONDS,
    MAX_DELIVER,
    Ack,
    Nak,
    _settle,
    consumer_config,
    stream_config,
)


class FakeMsg:
    def __init__(self, data: bytes, delivered: int = 1):
        self.data = data
        self.subject = queue.SUBJECT
        self.metadata = SimpleNamespace(num_delivered=delivered)
        self.settled: list[tuple[str, float | None]] = []

    async def ack(self):
        self.settled.append(("ack", None))

    async def nak(self, delay=None):
        self.settled.append(("nak", delay))

    async def term(self):
        self.settled.append(("term", None))


def handler_returning(outcome):
    async def handler(mail_id, delivery):
        return outcome

    return handler


async def failing_handler(mail_id, delivery):
    raise ConnectionError("database down")


async def test_ack_outcome_acks():
    msg = FakeMsg(str(uuid.uuid4()).encode())
    await _settle(msg, handler_returning(Ack()))
    assert msg.settled == [("ack", None)]


async def test_nak_outcome_naks_with_its_delay():
    msg = FakeMsg(str(uuid.uuid4()).encode(), delivered=2)
    await _settle(msg, handler_returning(Nak(delay=30)))
    assert msg.settled == [("nak", 30)]


async def test_invalid_message_is_terminated():
    msg = FakeMsg(b"not-a-uuid")
    await _settle(msg, handler_returning(Ack()))
    assert msg.settled == [("term", None)]


async def test_handler_exception_naks_with_increasing_delays():
    """A database outage must not burn through max_deliver in under a minute."""
    delays = []
    for delivery in range(1, MAX_DELIVER):
        msg = FakeMsg(str(uuid.uuid4()).encode(), delivered=delivery)
        await _settle(msg, failing_handler)
        ((kind, delay),) = msg.settled
        assert kind == "nak"
        delays.append(delay)
    assert delays == list(HANDLER_BACKOFF_SECONDS) == [10, 30, 60, 120]
    assert sum(delays) > 180


async def test_handler_exception_on_last_delivery_terminates_for_the_sweep():
    """The scheduler sweep republishes; a nak on the last delivery would leave it stuck."""
    msg = FakeMsg(str(uuid.uuid4()).encode(), delivered=MAX_DELIVER)
    await _settle(msg, failing_handler)
    assert msg.settled == [("term", None)]


async def test_nak_outcome_on_last_delivery_terminates():
    msg = FakeMsg(str(uuid.uuid4()).encode(), delivered=MAX_DELIVER)
    await _settle(msg, handler_returning(Nak(delay=60)))
    assert msg.settled == [("term", None)]


def test_ack_wait_covers_the_worst_case_classify_time():
    from alc.adapters.llm import LLM_MAX_RETRIES, LLM_TIMEOUT_SECONDS

    assert LLM_TIMEOUT_SECONDS == 45
    assert ACK_WAIT_SECONDS >= LLM_TIMEOUT_SECONDS * (1 + LLM_MAX_RETRIES) + 60
    assert consumer_config().ack_wait == ACK_WAIT_SECONDS == 180


def test_stream_keeps_messages_at_most_seven_days():
    assert stream_config().max_age == 7 * 24 * 3600


async def test_a_long_handler_keeps_its_message_in_progress(monkeypatch):
    """N8: an agent run longer than ack_wait must not be redelivered to a second worker."""
    import asyncio

    monkeypatch.setattr(queue, "PROGRESS_EVERY_SECONDS", 0.01)
    msg = FakeMsg(str(uuid.uuid4()).encode())
    msg.progress = 0

    async def in_progress():
        msg.progress += 1

    msg.in_progress = in_progress

    async def slow(mail_id, delivery):
        await asyncio.sleep(0.08)
        return Ack()

    await _settle(msg, slow)
    assert msg.progress >= 3 and msg.settled == [("ack", None)]


async def test_progress_heartbeats_stop_at_the_cap(monkeypatch):
    import asyncio

    monkeypatch.setattr(queue, "PROGRESS_EVERY_SECONDS", 0.01)
    monkeypatch.setattr(queue, "PROGRESS_MAX_SECONDS", 0.03)
    msg = FakeMsg(str(uuid.uuid4()).encode())
    msg.progress = 0

    async def in_progress():
        msg.progress += 1

    msg.in_progress = in_progress

    async def slow(mail_id, delivery):
        await asyncio.sleep(0.12)
        return Ack()

    await _settle(msg, slow)
    assert 1 <= msg.progress <= 4


def test_heartbeat_interval_is_well_inside_ack_wait():
    assert queue.PROGRESS_EVERY_SECONDS * 3 <= ACK_WAIT_SECONDS


async def test_a_long_handler_keeps_the_liveness_file_fresh_through_consume(monkeypatch):
    """S7: the worker's main loop touches the liveness file once per message, so an
    agent run longer than the probe's maxAgeSeconds would restart a healthy worker. The
    in-progress keep-alive touches it too (bounded by PROGRESS_MAX_SECONDS)."""
    import asyncio

    monkeypatch.setattr(queue, "PROGRESS_EVERY_SECONDS", 0.01)
    stop = asyncio.Event()
    msg = FakeMsg(str(uuid.uuid4()).encode())

    async def in_progress():
        pass

    msg.in_progress = in_progress

    class Sub:
        delivered = False

        async def fetch(self, n, **kwargs):
            if self.delivered:
                stop.set()
                raise TimeoutError
            self.delivered = True
            return [msg]

        async def unsubscribe(self):
            pass

    class JS:
        async def pull_subscribe(self, *args, **kwargs):
            return Sub()

    q = queue.JetStreamQueue("nats://unused.invalid:4222")
    q._js = JS()
    ticks = []
    during = []

    async def slow(mail_id, delivery):
        start = len(ticks)
        await asyncio.sleep(0.08)
        during.append(len(ticks) - start)
        return Ack()

    async with asyncio.timeout(5):
        await q.consume(slow, stop, on_tick=lambda: ticks.append(1))
    assert during[0] >= 3 and msg.settled == [("ack", None)]


def liveness_max_age() -> float:
    import yaml

    from tests.test_infra import ROOT

    values = yaml.safe_load((ROOT / "infra/helm/alc/values.yaml").read_text())
    return values["liveness"]["maxAgeSeconds"]


def test_the_keep_alive_beats_well_inside_the_liveness_probes_max_age():
    assert queue.PROGRESS_EVERY_SECONDS * 3 <= liveness_max_age()
