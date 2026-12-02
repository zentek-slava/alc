"""The scheduler records a scaling sample (queue depth, running workers) every 10 s."""

from alc.queue import QueueDepth
from alc.scheduler import SAMPLE_EVERY
from tests.test_scheduler import Clock, make_scheduler


class FakeSamples:
    def __init__(self, fail=False):
        self.recorded: list[int | None] = []
        self.fail = fail

    async def record(self, queue_depth):
        if self.fail:
            raise ConnectionError("database down")
        self.recorded.append(queue_depth)
        return 2


async def test_a_sample_every_ten_seconds_with_the_queue_depth():
    clock = Clock()
    scheduler = make_scheduler(clock=clock)
    samples = FakeSamples()
    depths = [QueueDepth(4, 1), None]

    async def depth():
        return depths.pop(0)

    scheduler.attach_scaling_samples(samples, depth)
    await scheduler.run_due()
    await scheduler.run_due()  # not due yet
    clock.t += SAMPLE_EVERY
    await scheduler.run_due()  # queue unreachable: recorded as unknown
    assert samples.recorded == [5, None]
    assert SAMPLE_EVERY == 10


async def test_a_failing_sample_does_not_stop_the_other_jobs():
    scheduler = make_scheduler()

    async def depth():
        return QueueDepth(0, 0)

    scheduler.attach_scaling_samples(FakeSamples(fail=True), depth)
    await scheduler.run_due()  # logged, not raised
