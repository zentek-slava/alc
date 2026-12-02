"""The web side of the timers: the "Skip time" dev tool, reminder and Stalled events in
the timeline, Stalled under "Needs a person", Salesforce requests in the Outbox, and
the Scheduler's timer pass triggered by a skip. All data is invented."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from alc.domain.orders import (
    DraftState,
    OutboundMode,
    OutboundTarget,
    ReplyKind,
    ReplyState,
    summary_fingerprint,
)
from alc.domain.timers import TimerPolicy
from alc.scheduler import Scheduler
from alc.timers import Timers
from tests.fakes import FakeCaseCreator, FakeMailSender, FakePublisher
from tests.test_scheduler import Clock, FakeMaintenance
from tests.test_web import Env, csrf_from, login
from tests.test_web_conversations import conversation, make_client


@pytest.fixture
def env():
    return Env()


@pytest.fixture
def client(env):
    with make_client(env, dev_tools=True) as c:
        yield c


async def waiting(env, **mail):
    conv, mail_id = await conversation(env, **mail)
    await env.conversations.mark_handled(mail_id)
    d = await env.conversations.draft(conv.id)
    d = await env.conversations.update_draft(d.id, awaiting_since=datetime.now(UTC))
    await env.conversations.record_reply(
        conv.id,
        mail_id,
        ReplyKind.CONFIRMATION_REQUEST,
        state=ReplyState.SENT,
        intended_recipient="disponent1@beispiel-gmbh.example",
        actual_recipient="allowed@example.test",
        subject=f"[{conv.thread_token}] Bitte bestätigen Sie Ihren Auftrag",
        body_text="Guten Tag, ...",
        provider_message_id="m",
        summary_hash=summary_fingerprint(d),
    )
    return conv


def skip(client, conv_id, days, csrf=None):
    page = client.get(f"/conversations/{conv_id}")
    return client.post(
        f"/conversations/{conv_id}/skip-time",
        data={"days": str(days), "csrf_token": csrf or csrf_from(page.text)},
        follow_redirects=False,
    )


async def test_skip_time_is_offered_with_a_confirmation_while_waiting(client, env):
    conv = await waiting(env)
    login(client)
    html = client.get(f"/conversations/{conv.id}").text
    assert 'id="skip-time"' in html
    for label in ("+1 day", "+3 days", "+7 days"):
        assert label in html
    assert html.count('<details class="confirm">') == 3
    assert "Skip 7 days" in html and "not the system clock" in html
    assert f'action="/conversations/{conv.id}/skip-time"' in html


async def test_skip_time_moves_the_clock_and_is_audited_as_simulated(client, env):
    conv = await waiting(env)
    before = (await env.conversations.draft(conv.id)).awaiting_since
    login(client)
    response = skip(client, conv.id, 3)
    assert response.status_code == 303
    assert response.headers["location"] == f"/conversations/{conv.id}?skipped=3#skip-time"
    after = (await env.conversations.draft(conv.id)).awaiting_since
    assert before - after == timedelta(days=3)
    (audit,) = [a for a in env.conversations.audit if a["action"] == "time_skipped"]
    assert audit["actor"] == "admin" and audit["detail"]["simulated"] is True
    page = client.get(response.headers["location"]).text
    assert "Skipped 3 days" in page and "Time skipped by 3 days" in page


async def test_skip_time_rejects_other_amounts_and_a_draft_that_is_not_waiting(client, env):
    conv = await waiting(env)
    login(client)
    assert skip(client, conv.id, 2).status_code == 400
    done, _ = await conversation(env, DraftState.CONFIRMED, n=2)
    response = skip(client, done.id, 3)
    assert response.status_code == 409 and "not waiting for the Sender" in response.text
    assert "Nothing is waiting" in client.get(f"/conversations/{done.id}").text
    assert skip(client, uuid.uuid4(), 3).status_code == 404


async def test_skip_time_needs_csrf_and_a_session(client, env):
    conv = await waiting(env)
    response = client.post(
        f"/conversations/{conv.id}/skip-time", data={"days": "3"}, follow_redirects=False
    )
    assert response.status_code == 303 and response.headers["location"].startswith("/login")
    login(client)
    assert skip(client, conv.id, 3, csrf="forged").status_code == 403
    assert not [a for a in env.conversations.audit if a["action"] == "time_skipped"]


async def test_skip_time_is_not_found_when_dev_tools_are_off(env):
    conv = await waiting(env)
    with make_client(env, dev_tools=False) as client:
        login(client)
        assert 'id="skip-time"' not in client.get(f"/conversations/{conv.id}").text
        assert skip(client, conv.id, 3).status_code == 404
    assert (await env.conversations.draft(conv.id)).awaiting_since is not None
    assert not [a for a in env.conversations.audit if a["action"] == "time_skipped"]


async def test_reminder_and_stalled_appear_in_the_timeline_and_outbox(client, env):
    conv = await waiting(env)
    sender = FakeMailSender()
    timers = Timers(
        store=env.conversations,
        sender=sender,
        cases=FakeCaseCreator(enabled=False),
        policy=TimerPolicy(),
    )
    login(client)
    skip(client, conv.id, 3)
    await timers.run_once()
    skip(client, conv.id, 7)
    await timers.run_once()
    html = client.get(f"/conversations/{conv.id}").text
    assert ">Reminder<" in html and "Erinnerung: Bitte bestätigen Sie Ihren Auftrag" in html
    assert "the Order Draft is Stalled (it waited in Awaiting Confirmation)" in html
    assert "waiting for the Sender since" not in html
    assert "Salesforce" in html and "[ALC TEST] ALC: no answer from Sender" in html
    needs = client.get("/inbox?view=needs-person").text
    assert f"/conversations/{conv.id}" in needs and ">Stalled<" in needs
    assert f"/conversations/{conv.id}" not in client.get("/inbox?view=waiting").text
    outbox = client.get("/outbox?target=salesforce").text
    assert "would have been sent" in outbox and ">Stubbed<" in outbox
    assert "[ALC TEST]" in outbox


async def test_a_real_case_shows_its_id_and_a_real_chip(client, env):
    conv = await waiting(env)
    d = await env.conversations.draft(conv.id)
    await env.conversations.record_outbound(
        d.id,
        OutboundTarget.SALESFORCE,
        OutboundMode.REAL,
        {"Subject": "[ALC TEST] x"},
        external_id="500TEST000000001AAA",
    )
    login(client)
    outbox = client.get("/outbox").text
    assert "sent as Case" in outbox and "500TEST000000001AAA" in outbox and ">Real<" in outbox
    assert "500TEST000000001AAA" in client.get(f"/conversations/{conv.id}").text
    assert 'href="https://' not in outbox  # a Real Case links nowhere


async def test_the_scheduler_runs_the_timer_pass_right_after_a_skip(client, env):
    conv = await waiting(env)
    clock = Clock()
    timers = Timers(
        store=env.conversations,
        sender=FakeMailSender(),
        cases=FakeCaseCreator(),
        policy=TimerPolicy(),
    )
    publisher = FakePublisher()

    async def get_publisher():
        return publisher

    scheduler = Scheduler(
        store=env.mails,
        maintenance=FakeMaintenance(),
        publisher=get_publisher,
        max_attempts=5,
        retention_days=90,
        clock=clock,
    )
    scheduler.attach_timers(timers, every_seconds=300)
    await scheduler.run_due()  # the first pass
    clock.t += 30
    login(client)
    skip(client, conv.id, 3)
    await scheduler.run_due()  # within 5 minutes, but nudged by the skip
    assert [r.kind for r in env.conversations.replies][-1] == ReplyKind.REMINDER
    clock.t += 30
    await scheduler.run_due()  # not due, not nudged: nothing more
    assert len([r for r in env.conversations.replies if r.kind == ReplyKind.REMINDER]) == 1
