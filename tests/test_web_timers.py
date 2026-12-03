"""The web side of the timers: the "Skip time" dev tool, reminder and Stalled events in
the timeline, Stalled under "Needs a person", Salesforce requests in the Outbox, and
the Scheduler's timer pass triggered by a skip. All data is invented."""

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from alc.domain.orders import (
    DraftState,
    OutboundState,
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
    # One confirmation dialog per choice (components/confirm.html), in the dev-tool rim.
    panel = html[html.index('id="skip-time"') :]
    assert panel.count('<details class="confirm" id="skip-') == 3
    assert "devtool" in html[html.rindex("<section", 0, html.index('id="skip-time"')) :][:200]
    assert "Developer tool" in panel
    assert "Skip 7 days" in panel and "not the system clock" in panel
    assert panel.count(f'action="/conversations/{conv.id}/skip-time"') == 3
    assert panel.count('name="days" value="7"') == 1
    # Each dialog says what the scheduler then does, from the configured days.
    assert "Waiting for 0 days now" in panel
    assert "+1 day: waited 1 day, the reminder comes after 3 days: nothing is sent yet." in panel
    assert "+3 days: waited 3 days: the scheduler sends the reminder" in panel
    assert "+7 days: waited 7 days: the scheduler marks the Order Draft Stalled" in panel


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
    request = await env.conversations.begin_outbound(
        d.id, OutboundTarget.SALESFORCE, {"Subject": "[ALC TEST] x"}
    )
    await env.conversations.settle_outbound(
        request.id, state=OutboundState.SENT, external_id="500TEST000000001AAA"
    )
    login(client)
    outbox = client.get("/outbox").text
    assert (
        ">Sent<" in outbox
        and "Case 500TEST000000001AAA" in outbox
        and "500TEST000000001AAA" in outbox
        and ">Real<" in outbox
    )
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


@pytest.mark.parametrize(
    "state, values, chip_text, words",
    [
        ("sending", {}, ">Sending<", "being created in Salesforce now"),
        ("sent", {"external_id": "500TEST000000002AAA"}, ">Sent<", "Case 500TEST000000002AAA"),
        ("unconfirmed", {}, ">Unconfirmed<", "check in Salesforce whether the Case exists"),
        (
            "failed",
            {"attempts": 2, "last_error": "HTTP 503", "next_attempt_at": "soon"},
            ">Retrying<",
            "attempt 2 of 6 failed (HTTP 503); tried again from",
        ),
        (
            "failed",
            {"attempts": 6, "last_error": "HTTP 503", "next_attempt_at": None},
            ">Failed<",
            "failed after 6 attempts (HTTP 503): create the Case by hand",
        ),
    ],
)
async def test_a_real_case_shows_its_state_in_the_outbox_and_on_the_conversation(
    client, env, state, values, chip_text, words
):
    conv = await waiting(env)
    d = await env.conversations.draft(conv.id)
    await env.conversations.begin_outbound(d.id, OutboundTarget.SALESFORCE, {"Subject": "x"})
    row = env.conversations.outbound[-1]
    if values.get("next_attempt_at") == "soon":
        values = {**values, "next_attempt_at": datetime.now(UTC) + timedelta(hours=1)}
    row.update(state=OutboundState(state), **values)
    login(client)
    for page in (client.get("/outbox").text, client.get(f"/conversations/{conv.id}").text):
        assert ">Real<" in page and chip_text in page and words in page
    outbox = client.get("/outbox").text
    by_hand = state == "unconfirmed" or (state == "failed" and values["next_attempt_at"] is None)
    assert ("1</strong> Case to check by hand" in outbox) == by_hand


async def test_cases_to_check_by_hand_are_named_under_needs_a_person(client, env):
    conv = await waiting(env)
    d = await env.conversations.draft(conv.id)
    login(client)
    assert "to check by hand" not in client.get("/inbox?view=needs-person").text
    request = await env.conversations.begin_outbound(d.id, OutboundTarget.SALESFORCE, {})
    await env.conversations.settle_outbound(request.id, state=OutboundState.UNCONFIRMED)
    page = client.get("/inbox?view=needs-person").text
    assert (
        ">1</strong> Salesforce Case to check by hand" in page
        and 'href="/outbox?target=salesforce"' in page
    )
    assert "to check by hand" not in client.get("/inbox").text  # only under Needs a person


async def test_the_needs_a_person_summary_counts_every_row_it_lists(client, env):
    """Handed to Human, Stalled and a wait on an unconfirmed reply are all listed, and
    the list's summary counts each of them (it once left out the unconfirmed waits)."""
    await conversation(env, DraftState.HANDED_TO_HUMAN, n=11)
    await conversation(env, DraftState.STALLED, n=12)
    conv = await waiting(env, n=13)
    replies = env.conversations.replies
    (i,) = [i for i, r in enumerate(replies) if r.conversation_id == conv.id]
    replies[i] = replace(replies[i], state=ReplyState.UNCONFIRMED)
    await conversation(env, DraftState.CONFIRMED, n=14)
    login(client)
    for url in ("/inbox?view=needs-person", "/inbox/rows?view=needs-person"):
        page = client.get(url).text
        assert page.count('id="mail-') == 3
        assert ">3</strong> need a person" in page, url
    all_rows = client.get("/inbox/rows").text
    assert all_rows.count('id="mail-') == 4 and ">3</strong> need a person" in all_rows


async def test_a_wait_on_an_unconfirmed_reply_is_shown_under_needs_a_person(client, env):
    """Review 7: a question that may not have reached the Sender is not a silent wait."""
    conv = await waiting(env)
    login(client)
    page = client.get("/inbox?view=needs-person").text
    assert f"/conversations/{conv.id}" not in page and "may not have reached" not in page

    # The summary was cut off while being sent: it may or may not have left.
    replies = env.conversations.replies
    (i,) = [i for i, r in enumerate(replies) if r.conversation_id == conv.id]
    replies[i] = replace(replies[i], state=ReplyState.SENDING)
    await env.conversations.mark_reply_unconfirmed(replies[i].id)
    assert await env.conversations.unconfirmed_waits() == 1
    page = client.get("/inbox?view=needs-person").text
    assert f"/conversations/{conv.id}" in page
    assert ">1</strong> Conversation waits on a reply that may not have reached" in page
    assert "may not have reached" not in client.get("/inbox").text
