"""The Architecture page's "Worker scaling" strip. Pure: no I/O.

Live numbers come from the derived Worker and queue views (Kubernetes replica counts,
JetStream depth); the 10-minute history from the scheduler's scaling samples
(alc.db.scaling). The sparklines are SVG polylines in a SPARK_W x SPARK_H box, so the
page needs no chart library and no inline style.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from alc.status import components as c
from alc.status.derive import ComponentView

WINDOW = timedelta(minutes=10)
SPARK_W = 240
SPARK_H = 48
PAD = 3  # keeps a line's stroke inside the box


@dataclass(frozen=True)
class ScalingView:
    ready: int | None
    desired: int | None
    floor: int | None
    ceiling: int | None
    queue_depth: int | None
    phrase: str
    tone: str  # a status state: online | degraded | unknown
    queue_line: str = ""
    workers_line: str = ""
    peak_depth: int = 0
    peak_workers: int = 0

    @property
    def has_history(self) -> bool:
        return bool(self.queue_line or self.workers_line)


def _line(samples: Sequence, value: Callable, top: int, now: datetime) -> str:
    start = now - WINDOW
    span = WINDOW.total_seconds()
    points = []
    for s in samples:
        v = value(s)
        if v is None or s.at < start:
            continue
        x = PAD + (SPARK_W - 2 * PAD) * min(max((s.at - start).total_seconds() / span, 0), 1)
        y = SPARK_H - PAD - (SPARK_H - 2 * PAD) * min(v / max(top, 1), 1)
        points.append(f"{x:.1f},{y:.1f}")
    return " ".join(points)


def _phrase(ready, desired, floor, ceiling, waiting) -> tuple[str, str]:
    if desired is None:
        return "Replica counts unavailable", "unknown"
    if ready is not None and ready < desired:
        return f"Scaling up: {ready} of {desired} replicas ready", "degraded"
    if ready is not None and ready > desired:
        return f"Scaling down to {desired}", "online"
    if desired == 0:
        return "Scaled to zero", "online"
    if waiting:
        if ceiling is not None and desired >= ceiling:
            return f"At the ceiling of {ceiling} with {waiting} waiting", "online"
        noun = "replica" if desired == 1 else "replicas"
        return f"{desired} {noun} working through {waiting} waiting", "online"
    if floor is not None and desired == floor:
        return f"At the floor of {floor}", "online"
    return f"{desired} replicas, nothing waiting", "online"


def scaling_view(
    components: Sequence[ComponentView],
    samples: Sequence,
    floor: int | None,
    ceiling: int | None,
    now: datetime,
) -> ScalingView:
    views = {v.key: v for v in components}
    worker = views.get(c.WORKER)
    replicas = worker.replicas if worker else None
    queue = views.get(c.NATS)
    waiting = queue.queue_depth if queue else None
    ready = replicas.ready if replicas else None
    desired = replicas.desired if replicas else None
    phrase, tone = _phrase(ready, desired, floor, ceiling, waiting)
    recent = [s for s in samples if s.at >= now - WINDOW]
    peak_depth = max((s.queue_depth or 0 for s in recent), default=0)
    peak_workers = max((s.workers for s in recent), default=0)
    top_workers = max(peak_workers, ceiling or 0, 1)
    return ScalingView(
        ready=ready,
        desired=desired,
        floor=floor,
        ceiling=ceiling,
        queue_depth=waiting,
        phrase=phrase,
        tone=tone,
        queue_line=_line(recent, lambda s: s.queue_depth, max(peak_depth, 1), now),
        workers_line=_line(recent, lambda s: s.workers, top_workers, now),
        peak_depth=peak_depth,
        peak_workers=peak_workers,
    )
