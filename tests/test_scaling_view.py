"""The Architecture page's "Worker scaling" strip: numbers, phrase and sparklines."""

from datetime import UTC, datetime, timedelta

from alc.db.scaling import ScalingSample
from alc.queue import QueueDepth
from alc.status.derive import Replicas, StatusInputs, derive
from alc.status.scaling import SPARK_H, SPARK_W, WINDOW, scaling_view

NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
EMPTY = QueueDepth(0, 0)


def components(ready=2, desired=2, queue=EMPTY, replicas=True):
    return derive(
        StatusInputs(
            now=NOW,
            rows=[],
            db_ok=True,
            queue=queue,
            replicas={"worker": Replicas(ready, desired)} if replicas else None,
        )
    )


def sample(seconds_ago, depth, workers):
    return ScalingSample(NOW - timedelta(seconds=seconds_ago), depth, workers)


def test_numbers_and_floor_and_ceiling():
    v = scaling_view(components(3, 4, QueueDepth(30, 2)), [], floor=2, ceiling=6, now=NOW)
    assert (v.ready, v.desired, v.floor, v.ceiling, v.queue_depth) == (3, 4, 2, 6, 32)
    assert v.phrase == "Scaling up: 3 of 4 replicas ready"
    assert v.tone == "degraded"


def test_phrases_for_the_quiet_states():
    assert scaling_view(components(2, 2), [], 2, 6, NOW).phrase == "At the floor of 2"
    assert scaling_view(components(0, 0), [], 0, 6, NOW).phrase == "Scaled to zero"
    v = scaling_view(components(4, 4, QueueDepth(12, 4)), [], 2, 6, NOW)
    assert v.phrase == "4 replicas working through 16 waiting"
    assert v.tone == "online"
    assert scaling_view(components(6, 6, QueueDepth(80, 6)), [], 2, 6, NOW).phrase == (
        "At the ceiling of 6 with 86 waiting"
    )
    assert scaling_view(components(4, 2), [], 2, 6, NOW).phrase == "Scaling down to 2"


def test_without_kubernetes_the_counts_are_unknown():
    v = scaling_view(components(replicas=False), [], None, None, NOW)
    assert v.desired is None and v.phrase == "Replica counts unavailable"
    assert v.tone == "unknown"


def test_sparklines_span_ten_minutes_and_fit_their_box():
    samples = [sample(590, 0, 2), sample(300, 50, 4), sample(120, None, 6), sample(5, 0, 2)]
    v = scaling_view(components(), samples, 2, 6, NOW)
    assert WINDOW == timedelta(minutes=10)
    assert v.peak_depth == 50 and v.peak_workers == 6
    for line in (v.queue_line, v.workers_line):
        for point in line.split():
            x, y = (float(p) for p in point.split(","))
            assert 0 <= x <= SPARK_W and 0 <= y <= SPARK_H
    assert len(v.queue_line.split()) == 3  # the unknown depth is left out
    assert len(v.workers_line.split()) == 4
    # the oldest sample is at the left, the newest at the right
    xs = [float(p.split(",")[0]) for p in v.workers_line.split()]
    assert xs == sorted(xs) and xs[0] < 10 and xs[-1] > SPARK_W - 10


def test_no_history_gives_empty_lines():
    v = scaling_view(components(), [], 2, 6, NOW)
    assert v.queue_line == "" and v.workers_line == ""
    assert not v.has_history
