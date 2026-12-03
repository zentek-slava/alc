"""A worker told to stop (SIGTERM on scale-down) finishes or hands back its message.

The message in hand may finish within SHUTDOWN_GRACE_SECONDS; after that the handler is
cancelled and the message is nak'ed for prompt redelivery to another worker, well before
Kubernetes would kill the pod (terminationGracePeriodSeconds, tests/test_infra_scaling.py).
"""

import asyncio
import uuid

from alc import queue
from alc.queue import SHUTDOWN_NAK_DELAY_SECONDS, Ack, _settle_or_hand_back
from tests.test_queue import FakeMsg


async def test_without_a_stop_the_message_is_settled_as_usual():
    msg = FakeMsg(str(uuid.uuid4()).encode())

    async def handler(mail_id, delivery):
        return Ack()

    await _settle_or_hand_back(msg, handler, asyncio.Event(), grace=1.0)
    assert msg.settled == [("ack", None)]


async def test_a_message_that_finishes_within_the_grace_period_is_acked():
    msg = FakeMsg(str(uuid.uuid4()).encode())
    stop = asyncio.Event()

    async def handler(mail_id, delivery):
        stop.set()  # SIGTERM arrives while the message is in hand
        await asyncio.sleep(0.05)
        return Ack()

    await _settle_or_hand_back(msg, handler, stop, grace=2.0)
    assert msg.settled == [("ack", None)]


async def test_a_message_still_running_after_the_grace_period_is_cancelled_and_handed_back():
    msg = FakeMsg(str(uuid.uuid4()).encode())
    stop = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(mail_id, delivery):
        stop.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return Ack()

    async with asyncio.timeout(5):
        await _settle_or_hand_back(msg, handler, stop, grace=0.1)
    assert cancelled.is_set()
    assert msg.settled == [("nak", SHUTDOWN_NAK_DELAY_SECONDS)]


def test_the_grace_period_fits_well_inside_the_pods_termination_grace_period():
    # The chart gives the worker terminationGracePeriodSeconds of at least this much;
    # tests/test_infra_scaling.py checks the rendered value.
    needed = queue.SHUTDOWN_GRACE_SECONDS + queue.DRAIN_TIMEOUT_SECONDS + 10
    assert needed <= queue.WORKER_TERMINATION_GRACE_SECONDS
    assert SHUTDOWN_NAK_DELAY_SECONDS <= 2
