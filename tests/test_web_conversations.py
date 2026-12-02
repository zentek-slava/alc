"""Inbox filter, Conversation page, Outbox and the "Simulate Sender reply" dev tool."""

import uuid

import pytest
from fastapi.testclient import TestClient

from alc.adapters.sendgrid import SendResult
from alc.config import Settings
from alc.domain import Category
from alc.domain.orders import DraftState, OutboundMode, OutboundTarget, ReplyKind, ReplyState
from alc.web.app import create_app
from tests.fakes import fetched_mail
from tests.test_web import Env, csrf_from, login

SECRET = "test-session-secret-not-real"


def make_client(env, dev_tools):
    settings = Settings(session_secret=SECRET, dev_tools_enabled=dev_tools)
    return TestClient(create_app(settings=settings, services=env.services), base_url="http://t")


@pytest.fixture
def env():
    return Env()


@pytest.fixture
def client(env):
    with make_client(env, dev_tools=True) as c:
        yield c


async def conversation(env, state=DraftState.AWAITING_CONFIRMATION, n=1, **mail):
    (mail_id,) = await env.mails.insert_new([fetched_mail(n, **mail)])
    env.mails.set_category(mail_id, Category.NEW_ORDER_REQUEST)
    conv = await env.conversations.start_for_mail(mail_id)
    draft = await env.conversations.draft(conv.id)
    await env.conversations.update_draft(
        draft.id, state=state, customer_number="1000001", customer_name="Beispiel Bau GmbH"
    )
    return conv, mail_id


async def test_inbox_shows_the_draft_state_and_filters(client, env):
    await conversation(env, DraftState.HANDED_TO_HUMAN, n=1, subject="Erste Anfrage")
    await conversation(env, DraftState.CONFIRMED, n=2, subject="Zweite Anfrage")
    login(client)
    html = client.get("/inbox").text
    assert "Handed to Human" in html and "Confirmed" in html
    assert 'aria-current="true"' in html and "Needs a person" in html
    needs = client.get("/inbox?view=needs-person").text
    assert "Erste Anfrage" in needs and "Zweite Anfrage" not in needs
    confirmed = client.get("/inbox/rows?view=confirmed").text
    assert "Zweite Anfrage" in confirmed and "Erste Anfrage" not in confirmed
    assert "Nothing in this view" in client.get("/inbox?view=waiting").text
    assert "Erste Anfrage" in client.get("/inbox?view=bogus").text  # unknown view: All


async def test_conversation_page_shows_timeline_draft_and_outbound(client, env):
    conv, mail_id = await conversation(env, body_text="<script>alert(1)</script> Bitte tauschen")
    await env.conversations.record_reply(
        conv.id,
        mail_id,
        ReplyKind.CONFIRMATION_REQUEST,
        state=ReplyState.SENT,
        intended_recipient="disponent1@beispiel-gmbh.example",
        actual_recipient="allowed@example.test",
        subject=f"[{conv.thread_token}] Bitte bestätigen Sie Ihren Auftrag",
        body_text="[TEST MODE — this reply was redirected. Intended recipient: x]\n\nGuten Tag,",
        provider_message_id="m-1",
    )
    draft = await env.conversations.draft(conv.id)
    await env.conversations.record_outbound(
        draft.id, OutboundTarget.MYNATURE, OutboundMode.STUBBED, {"Type": "CreateOrder"}
    )
    login(client)
    html = client.get(f"/conversations/{conv.id}").text
    assert conv.thread_token in html
    assert "Awaiting Confirmation" in html and "Beispiel Bau GmbH" in html
    assert "timeline__item--in" in html and "timeline__item--out" in html
    assert "Intended recipient" in html and "allowed@example.test" in html
    assert "TEST MODE" in html
    assert "&lt;script&gt;" in html and "<script>alert" not in html  # escaped
    assert "Stubbed" in html and "&#34;Type&#34;: &#34;CreateOrder&#34;" in html
    assert "Simulate Sender reply" in html


async def test_unknown_conversation_is_404(client):
    login(client)
    assert client.get(f"/conversations/{uuid.uuid4()}").status_code == 404


async def test_outbox_lists_requests_newest_first_and_filters_by_target(client, env):
    conv, mail_id = await conversation(env)
    draft = await env.conversations.draft(conv.id)
    await env.conversations.record_outbound(
        draft.id, OutboundTarget.MYNATURE, OutboundMode.STUBBED, {"Type": "CreateOrder"}
    )
    await env.conversations.record_outbound(
        draft.id, OutboundTarget.ZENTEK_CONNECT, OutboundMode.STUBBED, {"service": "tauschen"}
    )
    result = SendResult("refused", "a@b.example", None, "s", "b", reason="Allowlist empty")
    await env.conversations.record_reply(
        conv.id,
        mail_id,
        ReplyKind.DETAILS,
        state=ReplyState(result.state),
        intended_recipient=result.intended_recipient,
        actual_recipient=None,
        subject="[x] Rückfrage",
        body_text="b",
        provider_message_id=None,
    )
    login(client)
    html = client.get("/outbox").text
    assert html.index("Zentek Connect") < html.index("&#34;Type&#34;")  # newest first
    assert "would have been sent" in html and "Refused" in html
    only = client.get("/outbox?target=mynature").text
    assert "CreateOrder" in only and "tauschen" not in only


async def test_simulated_reply_is_created_audited_and_queued(client, env):
    conv, _ = await conversation(env)
    login(client)
    token = csrf_from(client.get(f"/conversations/{conv.id}").text)
    r = client.post(
        f"/conversations/{conv.id}/simulate-reply",
        data={"body": "Ja, bitte so ausführen.", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303
    simulated = [m for m in env.mails.rows.values() if m.simulated]
    assert len(simulated) == 1 and simulated[0].conversation_id == conv.id
    assert env.publisher.published == [(simulated[0].id, f"{simulated[0].id}:0")]
    (audit,) = [a for a in env.conversations.audit if a["action"] == "simulated_sender_reply"]
    assert audit["actor"] == "admin" and audit["detail"]["simulated"] is True
    assert "Simulated" in client.get(f"/conversations/{conv.id}").text


async def test_simulated_reply_needs_csrf_text_and_a_signed_in_user(client, env):
    conv, _ = await conversation(env)
    r = client.post(
        f"/conversations/{conv.id}/simulate-reply", data={"body": "Ja"}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert True and not any(m.simulated for m in env.mails.rows.values())
    login(client)
    r = client.post(
        f"/conversations/{conv.id}/simulate-reply", data={"body": "Ja", "csrf_token": "forged"}
    )
    assert r.status_code == 403
    token = csrf_from(client.get(f"/conversations/{conv.id}").text)
    r = client.post(
        f"/conversations/{conv.id}/simulate-reply", data={"body": "  ", "csrf_token": token}
    )
    assert r.status_code == 400 and "Write the Sender" in r.text
    assert not any(m.simulated for m in env.mails.rows.values())


async def test_dev_tools_off_hides_the_form_and_refuses_the_route(env):
    conv, _ = await conversation(env)
    with make_client(env, dev_tools=False) as client:
        login(client)
        html = client.get(f"/conversations/{conv.id}").text
        assert "Simulate Sender reply" not in html
        token = csrf_from(html)
        r = client.post(
            f"/conversations/{conv.id}/simulate-reply", data={"body": "Ja", "csrf_token": token}
        )
        assert r.status_code == 404
    assert not any(m.simulated for m in env.mails.rows.values())
    assert env.publisher.published == []


def test_dev_tools_are_off_by_default():
    assert Settings(session_secret=SECRET).dev_tools_enabled is False


async def test_an_unconfirmed_reply_shows_an_amber_chip_in_the_outbox_and_timeline(client, env):
    conv, mail_id = await conversation(env)
    await env.conversations.record_reply(
        conv.id,
        mail_id,
        ReplyKind.CONFIRMATION_REQUEST,
        state=ReplyState.UNCONFIRMED,
        intended_recipient="disponent1@beispiel-gmbh.example",
        actual_recipient=None,
        subject="[x] Bitte bestätigen",
        body_text="b",
        provider_message_id=None,
    )
    login(client)
    chip = '<span class="chip chip--amber">Unconfirmed</span>'
    assert chip in client.get("/outbox").text
    assert chip in client.get(f"/conversations/{conv.id}").text


async def test_a_mail_following_a_finished_conversation_links_to_it(client, env):
    """S1: visible in the Inbox and on the Inbound Mail page; the Conversation is not
    resumed."""
    conv, _ = await conversation(env, DraftState.CONFIRMED, n=1)
    (mail_id,) = await env.mails.insert_new([fetched_mail(2, subject="Bitte doch stornieren")])
    await env.conversations.link_follow_up(mail_id, conv.id)
    login(client)
    assert f"Follows {conv.thread_token}" in client.get("/inbox/rows").text
    detail = client.get(f"/inbound-mail/{mail_id}").text
    assert f'href="/conversations/{conv.id}"' in detail and conv.thread_token in detail
