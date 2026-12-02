"""The developer command line: `python -m alc.devtools burst|remove|status`."""

import io
import json
import uuid

import pytest

from alc.config import Settings
from alc.db.scaling import BurstStats
from alc.devtools import CLI_ACTOR, run
from alc.queue import QueueDepth
from tests.fakes import FakePublisher


class FakeBurst:
    def __init__(self):
        self.inserted: list = []
        self.removed = 0

    async def insert(self, mails, actor):
        self.inserted.append((len(mails), actor))
        return [uuid.uuid4() for _ in mails]

    async def remove(self, actor):
        self.removed += 1
        return 7

    async def count(self):
        return 3

    async def stats(self, max_deliver):
        return BurstStats(10, 8, 2, 0, 0, 1)


class FakeQueue(FakePublisher):
    async def depth(self):
        return QueueDepth(4, 2)

    async def redelivered(self):
        return 1


async def call(argv, dev_tools=True, queue=None):
    burst, queue, out = FakeBurst(), queue if queue is not None else FakeQueue(), io.StringIO()
    code = await run(
        argv,
        settings=Settings(dev_tools_enabled=dev_tools),
        burst=burst,
        queue=queue,
        out=out,
    )
    return code, burst, queue, out.getvalue()


async def test_burst_inserts_queues_and_reports_counts_only():
    code, burst, queue, out = await call(["burst", "--count", "20"])
    assert code == 0
    assert burst.inserted == [(20, CLI_ACTOR)]
    assert len(queue.published) == 20
    assert all(dedup == f"{mail_id}:0" for mail_id, dedup in queue.published)
    assert json.loads(out) == {"sent": 20, "queued": 20}


async def test_burst_is_refused_while_dev_tools_are_off():
    code, burst, queue, out = await call(["burst", "--count", "20"], dev_tools=False)
    assert code == 2
    assert burst.inserted == [] and queue.published == []
    assert "DEV_TOOLS_ENABLED" in out


@pytest.mark.parametrize("count", ["0", "501", "x"])
async def test_burst_size_is_checked(count):
    with pytest.raises(SystemExit):
        await call(["burst", "--count", count])


async def test_a_burst_left_unqueued_is_picked_up_by_the_sweep():
    queue = FakeQueue()
    queue.fail = True
    code, _, _, out = await call(["burst", "--count", "5"], queue=queue)
    assert code == 0
    assert json.loads(out) == {"sent": 5, "queued": 0}


async def test_remove_deletes_every_burst_mail():
    code, burst, _, out = await call(["remove"])
    assert code == 0 and burst.removed == 1
    assert json.loads(out) == {"deleted": 7}


async def test_remove_is_refused_while_dev_tools_are_off():
    code, burst, _, _ = await call(["remove"], dev_tools=False)
    assert code == 2 and burst.removed == 0


async def test_status_prints_counts_for_the_proof_script():
    code, _, _, out = await call(["status"], dev_tools=False)
    assert code == 0
    assert json.loads(out) == {
        "pending": 4,
        "ack_pending": 2,
        "redelivered": 1,
        "burst_total": 10,
        "burst_classified": 8,
        "burst_unclassified": 2,
        "burst_over_max_deliver": 0,
        "burst_in_conversation": 0,
        "max_deliver": 5,
    }


async def test_status_without_the_queue_reports_unknown_depth():
    code, _, _, out = await call(["status"], queue=False)
    data = json.loads(out)
    assert code == 0
    assert data["pending"] is None and data["burst_total"] == 10
