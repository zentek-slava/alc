"""Directory refresh: keeps the Location directory (ADR-0005) filled from order history.

The order-history service answers only order-number lookups (exact or prefix) and caps
each answer at 400 rows, so the job scans the current and the previous year's order
numbers by prefix: it starts at `EN26`, and whenever an answer hits the cap it calls the
ten one-digit-longer prefixes instead (newest first), down to full order numbers. A run
spends at most `max_calls` calls, paced by `delay_seconds`; the cursor (the prefixes
still to call) is saved after every call, so the next run continues where this one
stopped and successive runs cover everything. Each call's rows are upserted per service
point, keeping the newest order. Entries not seen for 13 months are deleted.

A prefix whose call keeps failing (three runs in a row) is split one digit deeper, or,
as a full order number, skipped for the rest of the cycle; the Snowflake component
then shows it, so one bad prefix never stops the scan for good. Only a failure of that
prefix counts: when the service is unavailable (it cannot be reached or says so) or a
probe lookup of another order number fails too, the whole service is out, the cursor
stays as it is and the next run tries the same prefix again.

Run by the scheduler (alc.scheduler) at start and then every few hours.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from alc.adapters.order_history import OrderHistoryError
from alc.domain.directory import (
    MAX_FAILED_RUNS,
    ROW_CAP,
    entries_from_rows,
    next_cursor_after_call,
    next_cursor_after_failure,
    pattern_for,
    seed_cursor,
)
from alc.logging import get_logger
from alc.ports import LocationDirectory, OrderHistory, StatusStore
from alc.status import components as c

log = get_logger(__name__)

RETENTION = timedelta(days=395)  # 13 months
INSTANCE = "directory"  # the Snowflake status row written by this job
_REASON = re.compile(r"\(([^()]+)\)$")
# Failures that say the service is unavailable, whatever was asked: the request did not
# reach it, or it answered that it is overloaded, down or refusing this client.
_UNAVAILABLE = re.compile(
    r"not configured|URL must use https|HTTP (401|403|429|502|503|504)"
    r"|ConnectError|ConnectTimeout|PoolTimeout|UnsupportedProtocol|ProxyError"
)
# An order number that matches nothing: a cheap lookup that only shows the service works.
PROBE_PATTERN = "EN00000000"


def _gave_up_detail(action: str, prefix: str) -> str:
    if action == "split":
        return f"Split a failing prefix ({prefix} after {MAX_FAILED_RUNS} failed runs)"
    return f"Skipped an order number ({prefix} after {MAX_FAILED_RUNS} failed runs)"


def reason_of(exc: Exception) -> str:
    match = _REASON.search(str(exc))
    return match[1] if match else type(exc).__name__


@dataclass(frozen=True)
class RefreshResult:
    calls: int
    entries_upserted: int
    completed_cycle: bool
    error: str | None = None


class DirectoryRefresher:
    def __init__(
        self,
        *,
        history: OrderHistory,
        directory: LocationDirectory,
        status: StatusStore,
        max_calls: int = 300,
        delay_seconds: float = 0.5,
        retries: int = 2,
        row_cap: int = ROW_CAP,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._history = history
        self._directory = directory
        self._status = status
        self._max_calls = max_calls
        self._delay = delay_seconds
        self._retries = retries
        self._row_cap = row_cap
        self._clock = clock
        self._sleep = sleep

    async def _call(self, pattern: str):
        for attempt in range(self._retries + 1):
            try:
                return await self._history.orders_matching(pattern)
            except OrderHistoryError:
                if attempt >= self._retries:
                    raise
                await self._sleep(max(1.0, self._delay * 2) * 2**attempt)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _prefix_at_fault(self, exc: OrderHistoryError) -> bool:
        """Whether a failed call is the prefix's fault rather than an outage: the failure
        is not an availability error and a probe lookup of another order number works."""
        if _UNAVAILABLE.search(reason_of(exc)):
            return False
        try:
            await self._history.orders_matching(PROBE_PATTERN)
        except OrderHistoryError:
            return False
        return True

    async def run_once(self) -> RefreshResult:
        now = self._clock()
        if not getattr(self._history, "configured", True):
            why = getattr(self._history, "not_configured_reason", None) or "not configured"
            await self._status.report(
                c.SNOWFLAKE, INSTANCE, "offline", f"Last refresh failed ({why})", ok=False
            )
            return RefreshResult(0, 0, False, why)

        cursor = await self._directory.load_cursor()
        if not cursor.pending:
            cursor = seed_cursor(now.year, cycle=cursor.cycle)
        calls = upserted = 0
        error: str | None = None
        gave_up: str | None = None  # a status line when a failing prefix was split/skipped
        while cursor.pending and calls < self._max_calls:
            prefix = cursor.pending[-1]
            try:
                rows = await self._call(pattern_for(prefix))
            except OrderHistoryError as exc:
                error = reason_of(exc)
                if not await self._prefix_at_fault(exc):
                    log.warning("directory_refresh_service_unavailable", error=error)
                    break  # an outage: the same prefix is tried again next run
                cursor, action = next_cursor_after_failure(cursor, prefix)
                if action is not None:
                    gave_up = _gave_up_detail(action, prefix)
                    log.warning(
                        "directory_prefix_given_up",
                        action=action,
                        prefix=prefix,
                        failed_runs=MAX_FAILED_RUNS,
                    )
                break
            calls += 1
            cursor = next_cursor_after_call(cursor, prefix, len(rows), self._row_cap)
            upserted += await self._directory.upsert(entries_from_rows(rows), seen_at=now)
            await self._directory.save_cursor(cursor, run_at=now)
            await self._sleep(self._delay)

        completed = not cursor.pending and error is None
        if completed:
            cursor.cycle += 1
            cursor.calls_in_cycle = 0
        deleted = await self._directory.purge_unseen(RETENTION)

        if error is None:
            await self._directory.save_cursor(cursor, success_at=now, run_at=now)
            if cursor.skipped:
                n = len(cursor.skipped)
                what = "order number" if n == 1 else "order numbers"
                await self._status.report(
                    c.SNOWFLAKE,
                    INSTANCE,
                    "degraded",
                    f"Last refresh succeeded ({n} {what} skipped this cycle)",
                    ok=False,
                )
            else:
                await self._status.report(c.SNOWFLAKE, INSTANCE, "online", "Last refresh succeeded")
        else:
            await self._directory.save_cursor(cursor, error=error, run_at=now)
            if gave_up:
                await self._status.report(c.SNOWFLAKE, INSTANCE, "degraded", gave_up, ok=False)
            elif calls:
                await self._status.report(
                    c.SNOWFLAKE, INSTANCE, "degraded", f"Refresh stopped early ({error})", ok=False
                )
            else:
                await self._status.report(
                    c.SNOWFLAKE, INSTANCE, "offline", f"Last refresh failed ({error})", ok=False
                )
        log.info(
            "directory_refresh_completed",
            calls=calls,
            entries_upserted=upserted,
            entries_deleted=deleted,
            pending_prefixes=len(cursor.pending),
            completed_cycle=completed,
            cycle=cursor.cycle,
            error=error,
        )
        return RefreshResult(calls, upserted, completed, error)
