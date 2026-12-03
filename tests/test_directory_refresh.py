"""The directory refresh job: adaptive prefix scan, budget, cursor, retries, status."""

from datetime import UTC, datetime, timedelta

import pytest

from alc.adapters.order_history import OrderHistoryError
from alc.directory_refresh import RETENTION, DirectoryRefresher
from alc.domain.directory import MAX_FAILED_RUNS, ScanCursor
from tests.fakes import FakeDirectory, FakeOrderHistory, FakeStatusStore
from tests.test_directory_domain import raw_row

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)


def rows(prefix: str, count: int, service_points: int = 3):
    return [
        raw_row(
            AUFTRAG_NR=f"{prefix}{i:06d}"[:10], LEISTUNGSORT_NR=f"{prefix[-2:]}{i % service_points}"
        )
        for i in range(count)
    ]


def refresher(history, directory=None, status=None, max_calls=300, retries=2):
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    r = DirectoryRefresher(
        history=history,
        directory=directory or FakeDirectory(),
        status=status or FakeStatusStore(),
        clock=lambda: NOW,
        max_calls=max_calls,
        delay_seconds=0.5,
        retries=retries,
        row_cap=getattr(history, "cap", 400),
        sleep=sleep,
    )
    return r, slept


async def test_a_small_year_is_covered_in_one_call_each_and_entries_are_stored():
    history = FakeOrderHistory(rows("EN26", 12) + rows("EN25", 5))
    directory, status = FakeDirectory(), FakeStatusStore()
    r, slept = refresher(history, directory, status)

    result = await r.run_once()

    assert history.patterns == ["EN26%", "EN25%"]  # newest first
    assert result.calls == 2 and result.completed_cycle
    assert len(directory.entries) == 6
    assert directory.cursor.pending == [] and directory.cursor.cycle == 1
    assert directory.last_success_at == NOW
    assert slept == [0.5, 0.5]
    report = status.last("snowflake")
    assert report["state"] == "online" and report["instance"] == "directory"
    assert report["detail"] == "Last refresh succeeded"


async def test_a_capped_prefix_is_scanned_one_digit_deeper_newest_first():
    history = FakeOrderHistory(rows("EN26", 30), cap=10)
    r, _ = refresher(history)
    await r.run_once()
    assert history.patterns[:3] == ["EN26%", "EN269%", "EN268%"]
    assert "EN260%" in history.patterns


async def test_the_call_budget_stops_the_run_and_the_next_run_continues():
    history = FakeOrderHistory(rows("EN26", 30), cap=10)
    directory = FakeDirectory()
    r, _ = refresher(history, directory, max_calls=3)

    first = await r.run_once()
    assert first.calls == 3 and not first.completed_cycle
    remaining = list(directory.cursor.pending)
    assert remaining

    second = await r.run_once()
    assert history.patterns[3] == f"{remaining[-1]}%"  # continues where it stopped
    assert second.calls <= 3


async def test_bounded_retries_then_offline_and_the_cursor_is_kept():
    history = FakeOrderHistory(
        rows("EN26", 3), fail=OrderHistoryError("Order history call failed (HTTP 503)")
    )
    directory, status = FakeDirectory(), FakeStatusStore()
    r, slept = refresher(history, directory, status, retries=2)

    result = await r.run_once()

    assert len(history.patterns) == 3  # one call and two retries
    assert result.calls == 0 and result.error
    assert directory.cursor.pending == ["EN25", "EN26"]  # nothing lost
    assert slept[:2] == [1.0, 2.0]  # backing off
    report = status.last("snowflake")
    assert report["state"] == "offline"
    assert report["detail"] == "Last refresh failed (HTTP 503)"
    assert report["ok"] is False


async def test_a_failure_after_progress_is_degraded():
    history = FakeOrderHistory(rows("EN26", 30), cap=10)
    directory, status = FakeDirectory(), FakeStatusStore()
    r, _ = refresher(history, directory, status, retries=0)
    original = history.orders_matching
    calls = []

    async def flaky(pattern):
        calls.append(pattern)
        if len(calls) == 2:
            raise OrderHistoryError("Order history unreachable (ConnectError)")
        return await original(pattern)

    history.orders_matching = flaky
    result = await r.run_once()
    assert result.calls == 1
    assert status.last("snowflake")["state"] == "degraded"
    assert status.last("snowflake")["detail"] == "Refresh stopped early (ConnectError)"


async def test_retention_is_thirteen_months_and_purge_runs():
    purged = []
    directory = FakeDirectory()

    async def purge(older_than):
        purged.append(older_than)
        return 0

    directory.purge_unseen = purge
    r, _ = refresher(FakeOrderHistory([]), directory)
    await r.run_once()
    assert purged == [RETENTION]
    assert timedelta(days=390) <= RETENTION <= timedelta(days=400)


async def test_a_completed_cycle_starts_the_next_one_from_the_newest_year():
    directory = FakeDirectory()
    directory.cursor = ScanCursor(pending=[], cycle=4)
    history = FakeOrderHistory(rows("EN26", 2))
    r, _ = refresher(history, directory)
    await r.run_once()
    assert history.patterns[0] == "EN26%"
    assert directory.cursor.cycle == 5


async def test_not_configured_is_offline_without_calls():
    class Unconfigured(FakeOrderHistory):
        configured = False

    history = Unconfigured([])
    status = FakeStatusStore()
    r, _ = refresher(history, status=status)
    await r.run_once()
    assert history.patterns == []
    assert status.last("snowflake")["detail"] == "Last refresh failed (not configured)"


async def test_a_url_without_https_is_offline_and_named():
    from alc.adapters.order_history import HttpOrderHistory

    history = HttpOrderHistory(url="http://orders.example.test/api", api_key="test-key-not-real")
    status = FakeStatusStore()
    r, _ = refresher(history, status=status)
    result = await r.run_once()
    await history.aclose()
    assert result.error == "URL must use https"
    assert status.last("snowflake")["detail"] == "Last refresh failed (URL must use https)"


# --- a prefix that keeps failing does not block the scan (N5) --------------------


class FailsOn(FakeOrderHistory):
    """Fails every call for patterns starting with `bad`, answers the rest."""

    def __init__(self, raw_rows, bad: str, cap: int = 400):
        super().__init__(raw_rows, cap=cap)
        self.bad = bad

    async def orders_matching(self, pattern):
        if pattern.rstrip("%") == self.bad:
            self.patterns.append(pattern)
            raise OrderHistoryError("Order history call failed (HTTP 500)")
        return await super().orders_matching(pattern)


async def test_a_prefix_failing_three_runs_is_split_one_digit_deeper():
    directory, status = FakeDirectory(), FakeStatusStore()
    directory.cursor = ScanCursor(pending=["EN25", "EN26"])
    history = FailsOn(rows("EN26", 3), bad="EN26")
    r, _ = refresher(history, directory, status, retries=0)

    for _ in range(2):
        await r.run_once()
        assert directory.cursor.pending == ["EN25", "EN26"]
    await r.run_once()

    assert directory.cursor.pending[:1] == ["EN25"]
    assert directory.cursor.pending[1:] == [f"EN26{d}" for d in range(10)]
    assert directory.cursor.failed_runs == 0
    report = status.last("snowflake")
    assert report["state"] == "degraded"
    assert report["detail"] == "Split a failing prefix (EN26 after 3 failed runs)"


async def test_a_full_order_number_failing_three_runs_is_skipped_and_stays_visible():
    directory, status = FakeDirectory(), FakeStatusStore()
    directory.cursor = ScanCursor(pending=["EN25", "EN26000001"])
    history = FailsOn(rows("EN25", 2), bad="EN26000001")
    r, _ = refresher(history, directory, status, retries=0)

    for _ in range(3):
        await r.run_once()
    assert "EN26000001" not in directory.cursor.pending
    assert directory.cursor.skipped == ["EN26000001"]
    assert status.last("snowflake")["detail"] == (
        "Skipped an order number (EN26000001 after 3 failed runs)"
    )

    await r.run_once()  # the rest of the cycle still succeeds, the skip stays visible
    report = status.last("snowflake")
    assert report["state"] == "degraded"
    assert report["detail"] == "Last refresh succeeded (1 order number skipped this cycle)"


async def test_a_failing_prefix_that_recovers_resets_its_count():
    directory = FakeDirectory()
    directory.cursor = ScanCursor(pending=["EN25", "EN26"])
    history = FailsOn(rows("EN26", 3), bad="EN26")
    r, _ = refresher(history, directory, retries=0)
    await r.run_once()
    await r.run_once()
    history.bad = "nothing"
    await r.run_once()
    assert directory.cursor.failed_runs == 0 and directory.cursor.failed_prefix is None


def test_the_failure_count_survives_a_json_round_trip():
    cursor = ScanCursor(pending=["EN26"], failed_prefix="EN26", failed_runs=2, skipped=["EN25"])
    again = ScanCursor.from_json(cursor.to_json())
    assert (again.failed_prefix, again.failed_runs, again.skipped) == ("EN26", 2, ["EN25"])
    assert ScanCursor.from_json('{"pending": []}').failed_runs == 0


# --- an outage of the whole service is not a poison prefix --------------------------


@pytest.mark.parametrize(
    "error",
    [
        "Order history call failed (HTTP 500)",  # every call fails the same way
        "Order history call failed (HTTP 503)",
        "Order history unreachable (ConnectError)",
        "Order history unreachable (ReadTimeout)",
    ],
)
async def test_a_total_outage_never_splits_or_skips_a_prefix(error):
    directory, status = FakeDirectory(), FakeStatusStore()
    directory.cursor = ScanCursor(pending=["EN25", "EN26000001"])
    history = FakeOrderHistory(rows("EN26", 3), fail=OrderHistoryError(error))
    r, _ = refresher(history, directory, status, retries=0)

    for _ in range(3 * MAX_FAILED_RUNS):
        result = await r.run_once()
        assert result.error
        assert directory.cursor.pending == ["EN25", "EN26000001"]  # retried next run
        assert directory.cursor.skipped == []
    assert status.last("snowflake")["state"] == "offline"


async def test_an_availability_error_on_one_prefix_is_not_counted_against_it():
    """A connection error says nothing about the prefix, even if other calls work."""

    class Unreachable(FailsOn):
        async def orders_matching(self, pattern):
            if pattern.rstrip("%") == self.bad:
                self.patterns.append(pattern)
                raise OrderHistoryError("Order history unreachable (ConnectError)")
            return await FakeOrderHistory.orders_matching(self, pattern)

    directory = FakeDirectory()
    directory.cursor = ScanCursor(pending=["EN25", "EN26"])
    r, _ = refresher(Unreachable(rows("EN26", 3), bad="EN26"), directory, retries=0)
    for _ in range(3 * MAX_FAILED_RUNS):
        await r.run_once()
        assert directory.cursor.pending == ["EN25", "EN26"]
        assert directory.cursor.failed_runs == 0
