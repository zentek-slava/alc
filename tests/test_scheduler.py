"""The scheduler: the Unclassified-mail sweep and the retention purge."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from alc.domain import Category
from alc.scheduler import (
    AUDIT_RETENTION,
    CLAIM_TTL,
    LOGIN_ATTEMPT_RETENTION,
    PURGE_EVERY,
    SWEEP_EVERY,
    SWEEP_MIN_AGE,
    Scheduler,
)
from tests.fakes import FakeMailStore, FakePublisher, fetched_mail

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


class FakeMaintenance:
    def __init__(self):
        self.calls: list[tuple] = []
        self.fail = False

    async def purge_inbound_mail(
        self, retention_days: int, conversation_max_age_days: int | None = None
    ) -> int:
        if self.fail:
            raise ConnectionError("database down")
        self.calls.append(("purge_inbound_mail", retention_days))
        if conversation_max_age_days is not None:
            self.calls.append(("conversation_max_age_days", conversation_max_age_days))
        return 3

    async def prune_audit_log(self, older_than: timedelta) -> int:
        self.calls.append(("prune_audit_log", older_than))
        return 0

    async def prune_component_status(self, older_than: timedelta) -> int:
        self.calls.append(("prune_component_status", older_than))
        return 0

    async def prune_login_attempts(self, older_than: timedelta) -> int:
        self.calls.append(("prune_login_attempts", older_than))
        return 0


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make_scheduler(store=None, publisher=None, maintenance=None, clock=None, max_attempts=5):
    publisher = publisher if publisher is not None else FakePublisher()

    async def get_publisher():
        return publisher

    return Scheduler(
        store=store or FakeMailStore(),
        maintenance=maintenance or FakeMaintenance(),
        publisher=get_publisher,
        max_attempts=max_attempts,
        retention_days=90,
        clock=clock or Clock(),
    )


async def old_store(*mails):
    store = FakeMailStore()
    store.now = lambda: NOW - timedelta(minutes=10)  # rows created 10 minutes ago
    ids = await store.insert_new(list(mails))
    store.now = lambda: NOW
    return store, ids


def test_cadence_and_windows_match_the_contract():
    assert SWEEP_EVERY == 120
    assert SWEEP_MIN_AGE == timedelta(minutes=3)
    assert CLAIM_TTL == timedelta(minutes=3)
    assert PURGE_EVERY == 24 * 3600
    assert AUDIT_RETENTION == timedelta(days=400)
    assert LOGIN_ATTEMPT_RETENTION >= timedelta(minutes=15)


async def test_sweep_republishes_unclassified_mail_with_attempt_in_the_dedup_id():
    store, (a, b, c) = await old_store(fetched_mail(1), fetched_mail(2), fetched_mail(3))
    store.rows[b] = replace(store.rows[b], classify_attempts=2)
    publisher = FakePublisher()

    assert await make_scheduler(store, publisher).sweep() == 3

    assert sorted(publisher.published) == sorted([(a, f"{a}:0"), (b, f"{b}:2"), (c, f"{c}:0")])


async def test_sweep_skips_fresh_claimed_exhausted_and_classified_mail():
    from alc.domain import Category

    store, (classified, claimed, exhausted, stale_claim) = await old_store(
        *(fetched_mail(n) for n in range(1, 5))
    )
    store.set_category(classified, Category.NOT_RELEVANT)
    store.claimed_at[claimed] = NOW - timedelta(minutes=1)
    store.claimed_at[stale_claim] = NOW - timedelta(minutes=6)
    store.rows[exhausted] = replace(store.rows[exhausted], classify_attempts=5)
    (fresh,) = await store.insert_new([fetched_mail(9)])  # created just now
    publisher = FakePublisher()

    await make_scheduler(store, publisher).sweep()

    assert publisher.ids == [stale_claim]
    assert fresh not in publisher.ids


async def test_sweep_stops_at_the_first_publish_failure():
    store, _ = await old_store(fetched_mail(1), fetched_mail(2))
    publisher = FakePublisher()
    publisher.fail = True
    assert await make_scheduler(store, publisher).sweep() == 0


async def test_sweep_without_a_queue_is_skipped():
    store, _ = await old_store(fetched_mail(1))

    async def no_queue():
        return None

    scheduler = make_scheduler(store)
    scheduler._publisher = no_queue
    assert await scheduler.sweep() == 0


async def test_run_due_purges_on_start_then_daily_and_sweeps_every_two_minutes():
    clock, maintenance = Clock(), FakeMaintenance()
    store, _ = await old_store(fetched_mail(1))
    publisher = FakePublisher()
    scheduler = make_scheduler(store, publisher, maintenance, clock)

    await scheduler.run_due()  # on start: purge and sweep
    assert ("purge_inbound_mail", 90) in maintenance.calls
    assert ("prune_audit_log", AUDIT_RETENTION) in maintenance.calls
    assert ("prune_login_attempts", LOGIN_ATTEMPT_RETENTION) in maintenance.calls
    assert any(call[0] == "prune_component_status" for call in maintenance.calls)
    assert len(publisher.published) == 1

    maintenance.calls.clear()
    clock.t += 60
    await scheduler.run_due()
    assert maintenance.calls == [] and len(publisher.published) == 1

    clock.t += 61
    await scheduler.run_due()
    assert len(publisher.published) == 2  # second sweep
    assert maintenance.calls == []

    clock.t += PURGE_EVERY
    await scheduler.run_due()
    assert ("purge_inbound_mail", 90) in maintenance.calls


async def test_a_failing_job_does_not_stop_the_others():
    maintenance = FakeMaintenance()
    maintenance.fail = True
    store, _ = await old_store(fetched_mail(1))
    publisher = FakePublisher()
    await make_scheduler(store, publisher, maintenance).run_due()
    assert len(publisher.published) == 1


# --- directory refresh -----------------------------------------------------------


class FakeRefresher:
    def __init__(self, fail=False):
        self.runs = 0
        self.fail = fail
        self.release = None

    async def run_once(self):
        self.runs += 1
        if self.release is not None:
            await self.release.wait()
        if self.fail:
            raise RuntimeError("bug")


async def test_directory_refresh_runs_at_start_then_on_its_interval_in_the_background():
    import asyncio

    clock, refresher = Clock(), FakeRefresher()
    refresher.release = asyncio.Event()
    store, _ = await old_store(fetched_mail(1))
    publisher = FakePublisher()
    scheduler = make_scheduler(store, publisher, clock=clock)
    scheduler.attach_directory_refresh(refresher, every_seconds=6 * 3600)

    await scheduler.run_due()
    await asyncio.sleep(0)
    assert refresher.runs == 1
    assert len(publisher.published) == 1  # the sweep was not held up by the refresh

    clock.t += 3 * 3600
    await scheduler.run_due()  # still running and not due: no second run
    refresher.release.set()
    await scheduler.wait_for_background()
    assert refresher.runs == 1

    clock.t += 3 * 3600 + 1
    await scheduler.run_due()
    await scheduler.wait_for_background()
    assert refresher.runs == 2


async def test_a_failing_directory_refresh_is_logged_and_retried_on_schedule():
    clock, refresher = Clock(), FakeRefresher(fail=True)
    scheduler = make_scheduler(clock=clock)
    scheduler.attach_directory_refresh(refresher, every_seconds=100)
    await scheduler.run_due()
    await scheduler.wait_for_background()
    clock.t += 101
    await scheduler.run_due()
    await scheduler.wait_for_background()
    assert refresher.runs == 2


async def test_sweep_republishes_agent_work_and_starts_missing_conversations():
    from alc.scheduler import Scheduler
    from tests.fakes import FakeConversationStore

    store = FakeMailStore()
    conversations = FakeConversationStore(store)
    (request, pending, other) = await store.insert_new(
        [fetched_mail(1), fetched_mail(2), fetched_mail(3)]
    )
    for mail_id in (request, pending, other):
        store.set_category(mail_id, Category.NEW_ORDER_REQUEST)
    await conversations.start_for_mail(pending)  # in a Conversation, not handled yet
    await conversations.start_for_mail(other)
    await conversations.mark_handled(other)
    publisher = FakePublisher()

    async def get_publisher():
        return publisher

    scheduler = Scheduler(
        store=store,
        maintenance=FakeMaintenance(),
        publisher=get_publisher,
        max_attempts=5,
        retention_days=90,
        clock=Clock(),
        conversations=conversations,
    )
    assert await scheduler.sweep() == 2
    assert dict(publisher.published) == {pending: f"{pending}:a0", request: f"{request}:start"}


def test_the_sweep_stays_out_of_the_dedup_window():
    """A republish never relies on JetStream's duplicate window: a mail younger than the
    window plus a margin is still on its first trip (its publish may lag its insert)."""
    from alc.queue import DUPLICATE_WINDOW_SECONDS
    from alc.scheduler import REDELIVERY_GRACE

    assert SWEEP_MIN_AGE > timedelta(seconds=DUPLICATE_WINDOW_SECONDS)
    assert REDELIVERY_GRACE >= timedelta(seconds=DUPLICATE_WINDOW_SECONDS)


async def test_a_mail_handed_back_for_redelivery_is_not_republished_beside_it():
    """A failed attempt gives its claim back shortly before JetStream redelivers the
    nak'ed message. The sweep must not add a second message for the same mail then (it
    would run the next attempt early, past the back-off); only once the redelivery has
    had REDELIVERY_GRACE does a mail with no claim count as lost."""
    from alc.scheduler import REDELIVERY_GRACE

    store, (mail_id,) = await old_store(fetched_mail(1))
    store.rows[mail_id] = replace(store.rows[mail_id], classify_attempts=1)
    # released 9.5 s ago for a redelivery after 10 s: the claim went stale 0.5 s ago
    # (RELEASE_LEAD), and JetStream redelivers the nak'ed message in 0.5 s
    store.claimed_at[mail_id] = NOW - CLAIM_TTL - timedelta(seconds=0.5)
    publisher = FakePublisher()
    await make_scheduler(store, publisher).sweep()
    assert publisher.ids == []
    store.claimed_at[mail_id] = NOW - CLAIM_TTL - REDELIVERY_GRACE - timedelta(seconds=1)
    await make_scheduler(store, publisher).sweep()
    assert publisher.published == [(mail_id, f"{mail_id}:1")]
