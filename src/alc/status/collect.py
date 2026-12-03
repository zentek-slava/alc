"""Gather live inputs (database, queue, Kubernetes) and derive component states."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from alc.db.repositories import SqlStatusStore
from alc.logging import get_logger
from alc.queue import JetStreamQueue, QueueDepth
from alc.status.derive import ComponentView, StatusInputs, derive
from alc.status.k8s import KubernetesReplicas

log = get_logger(__name__)

PROBE_TIMEOUT = 3.0
RECONNECT_EVERY = 10.0


class LazyQueue:
    """A queue connection that the web opens on demand and re-opens after failures."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._queue: JetStreamQueue | None = None
        self._last_attempt = 0.0
        self._lock = asyncio.Lock()

    async def get(self) -> JetStreamQueue | None:
        if self._queue is not None and self._queue.connected:
            return self._queue
        async with self._lock:
            if self._queue is not None and self._queue.connected:
                return self._queue
            if time.monotonic() - self._last_attempt < RECONNECT_EVERY:
                return None
            self._last_attempt = time.monotonic()
            queue = JetStreamQueue(self._url)
            try:
                async with asyncio.timeout(PROBE_TIMEOUT):
                    await queue.connect(connect_timeout=PROBE_TIMEOUT)
            except Exception as exc:
                log.warning("queue_connect_failed", error=type(exc).__name__)
                return None
            self._queue = queue
            return queue

    async def depth(self) -> QueueDepth | None:
        queue = await self.get()
        if queue is None:
            return None
        try:
            async with asyncio.timeout(PROBE_TIMEOUT):
                return await queue.depth()
        except Exception as exc:
            log.warning("queue_depth_failed", error=type(exc).__name__)
            return None

    async def close(self) -> None:
        if self._queue is not None:
            await self._queue.close()


class StatusCollector:
    def __init__(
        self,
        *,
        status: SqlStatusStore,
        queue: LazyQueue,
        replicas: KubernetesReplicas,
        poll_interval_seconds: int,
        unclassifiable: Callable[[], Awaitable[int]] | None = None,
        directory_stats: Callable[[], Awaitable] | None = None,
        outbound_counts: Callable[[], Awaitable[dict[str, int]]] | None = None,
        llm_budget: Callable[[], Awaitable] | None = None,
        salesforce_cases: Callable[[], Awaitable[dict[str, int]]] | None = None,
    ) -> None:
        self._status = status
        self._queue = queue
        self._replicas = replicas
        self._poll_interval = poll_interval_seconds
        self._unclassifiable = unclassifiable
        self._directory_stats = directory_stats
        self._outbound_counts = outbound_counts
        self._llm_budget = llm_budget
        self._salesforce_cases = salesforce_cases

    async def _optional(self, probe, name: str):
        if probe is None:
            return None
        try:
            async with asyncio.timeout(PROBE_TIMEOUT):
                return await probe()
        except Exception as exc:
            log.warning(f"{name}_failed", error=type(exc).__name__)
            return None

    async def _count_unclassifiable(self) -> int | None:
        if self._unclassifiable is None:
            return None
        try:
            async with asyncio.timeout(PROBE_TIMEOUT):
                return await self._unclassifiable()
        except Exception as exc:
            log.warning("unclassifiable_count_failed", error=type(exc).__name__)
            return None

    async def _snapshot(self):
        try:
            async with asyncio.timeout(PROBE_TIMEOUT):
                return await self._status.snapshot()
        except Exception as exc:
            log.warning("status_snapshot_failed", error=type(exc).__name__)
            return None

    async def collect(self) -> list[ComponentView]:
        (
            snapshot,
            depth,
            replicas,
            unclassifiable,
            directory,
            outbound,
            budget,
            cases,
        ) = await asyncio.gather(
            self._snapshot(),
            self._queue.depth(),
            self._replicas.fetch(),
            self._count_unclassifiable(),
            self._optional(self._directory_stats, "directory_stats"),
            self._optional(self._outbound_counts, "outbound_counts"),
            self._optional(self._llm_budget, "llm_budget"),
            self._optional(self._salesforce_cases, "salesforce_cases"),
        )
        now, rows = snapshot if snapshot else (None, [])
        return derive(
            StatusInputs(
                now=now,
                rows=rows,
                db_ok=snapshot is not None,
                queue=depth,
                replicas=replicas,
                poll_interval_seconds=self._poll_interval,
                unclassifiable=unclassifiable,
                directory_entries=directory.entries if directory else None,
                directory_refreshed_at=directory.last_success_at if directory else None,
                outbound_counts=outbound,
                llm_budget=budget,
                salesforce_cases=cases,
            )
        )
