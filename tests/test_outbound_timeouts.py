"""A request that may have reached SendGrid or Salesforce before the connection broke is
`unconfirmed` and never sent again (review O8); one that cannot have left (no
connection) is `failed` and may be retried. A Salesforce configuration refusal with the
switch on is shown on every timer pass, before any Case is attempted (review O5).

Hosts, ids and secrets are invented."""

from __future__ import annotations

import httpx
import pytest

from alc.adapters.salesforce import CASE_PATH, TOKEN_PATH, SalesforceCaseCreator
from alc.domain.orders import OutboundState, ReplyKind, ReplyState
from alc.domain.replies import ReplyDraft
from alc.reply_sending import send_reply_once
from alc.status import components as c
from tests.fakes import FakeMailSender, FakeStatusStore
from tests.test_http_adapters import SENDER, sendgrid
from tests.test_salesforce_adapter import BASE, PAYLOAD, SECRET
from tests.test_timers import World

# Raised after the request was (or may have been) written: the far side may have it.
AFTER_SEND = [
    httpx.ReadTimeout("t"),
    httpx.WriteTimeout("t"),
    httpx.ReadError("t"),
    httpx.WriteError("t"),
    httpx.RemoteProtocolError("t"),
]
# Raised before anything left: no connection.
BEFORE_SEND = [httpx.ConnectError("t"), httpx.ConnectTimeout("t"), httpx.PoolTimeout("t")]


def _raising(exc):
    def handler(request):
        raise exc

    return handler


@pytest.mark.parametrize("exc", AFTER_SEND, ids=lambda e: type(e).__name__)
async def test_a_reply_cut_off_after_it_was_sent_is_unconfirmed(exc):
    from alc.adapters.sendgrid import OutgoingReply

    sender, _, status = sendgrid(_raising(exc))
    result = await sender.send(OutgoingReply(SENDER, "Betreff", "Text"))
    assert result.state == "unconfirmed" and result.reason == type(exc).__name__
    assert status.last(c.SENDGRID)["state"] == "offline"


@pytest.mark.parametrize("exc", BEFORE_SEND, ids=lambda e: type(e).__name__)
async def test_a_reply_that_never_left_is_failed(exc):
    from alc.adapters.sendgrid import OutgoingReply

    sender, _, _ = sendgrid(_raising(exc))
    result = await sender.send(OutgoingReply(SENDER, "Betreff", "Text"))
    assert result.state == "failed"


def _salesforce(handler, status=None):
    return SalesforceCaseCreator(
        enabled=True,
        base_url=BASE,
        client_id="client-id-not-real",
        client_secret=SECRET,
        status=status or FakeStatusStore(),
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def _case_step_raises(exc):
    def handler(request):
        if request.url.path == TOKEN_PATH:
            return httpx.Response(200, json={"access_token": "tok-not-real"})
        assert request.url.path == CASE_PATH
        raise exc

    return handler


@pytest.mark.parametrize("exc", AFTER_SEND, ids=lambda e: type(e).__name__)
async def test_a_case_request_cut_off_after_it_was_sent_is_unconfirmed(exc):
    result = await _salesforce(_case_step_raises(exc)).create_case(PAYLOAD)
    assert result.state == "unconfirmed" and result.reason == type(exc).__name__


@pytest.mark.parametrize("exc", BEFORE_SEND, ids=lambda e: type(e).__name__)
async def test_a_case_request_that_never_left_is_failed(exc):
    result = await _salesforce(_case_step_raises(exc)).create_case(PAYLOAD)
    assert result.state == "failed"


@pytest.mark.parametrize("exc", AFTER_SEND + BEFORE_SEND, ids=lambda e: type(e).__name__)
async def test_a_broken_token_request_is_failed_whatever_broke(exc):
    """The token request creates nothing, so trying again cannot make a second Case."""
    result = await _salesforce(_raising(exc)).create_case(PAYLOAD)
    assert result.state == "failed"


async def test_an_unconfirmed_case_is_recorded_so_and_never_sent_again():
    w = World(switch_on=True, case_state="unconfirmed")
    await w.waiting()
    w.clock.advance(days=7)
    assert (await w.timers.run_once()).cases == {"unconfirmed": 1}
    (case,) = w.store.outbound
    assert case["state"] == OutboundState.UNCONFIRMED and case["next_attempt_at"] is None
    for _ in range(200):  # well past every back-off
        w.clock.advance(minutes=10)
        await w.timers.run_once()
    assert len(w.cases.payloads) == 1
    assert (await w.store.salesforce_counts())["unconfirmed"] == 1


@pytest.mark.parametrize("retry_failed", [True, False], ids=["agent", "timer"])
async def test_an_unconfirmed_reply_is_never_sent_again(retry_failed):
    """The agent retries a `failed` reply; an `unconfirmed` one it never sends again."""
    w = World()
    conversation = await w.waiting()
    mail_id = w.mails.rows and next(iter(w.mails.rows))
    sender = FakeMailSender(state="unconfirmed")
    draft = ReplyDraft(kind=ReplyKind.REMINDER.value, subject="Erinnerung", body="Text")
    for _ in range(3):
        state = await send_reply_once(
            w.store, sender, conversation.id, mail_id, draft, retry_failed=retry_failed
        )
        assert state == ReplyState.UNCONFIRMED
    assert len(sender.sent) == 1


async def test_a_refused_salesforce_configuration_shows_on_every_timer_pass():
    """With the switch on, a URL or credentials ALC refuses are reported with the switch,
    so the tile is degraded before (and without) the first Stalled draft."""
    for base_url, client_id in (("http://example-org--test.sandbox.my.salesforce.com", "id"),
                                ("https://login.salesforce.com", "id"),
                                (BASE, "")):  # fmt: skip
        status = FakeStatusStore()
        creator = SalesforceCaseCreator(
            enabled=True,
            base_url=base_url,
            client_id=client_id,
            client_secret=SECRET,
            status=status,
            http=httpx.AsyncClient(transport=httpx.MockTransport(_raising(AssertionError()))),
        )
        await creator.report_switch()
        refused = [r for r in status.reports if r["instance"] == c.SINGLETON]
        assert refused and refused[-1]["state"] == "degraded", base_url
        assert refused[-1]["detail"].startswith("Case refused ("), base_url


async def test_a_usable_salesforce_configuration_reports_only_the_switch():
    status = FakeStatusStore()
    await _salesforce(_raising(AssertionError()), status).report_switch()
    assert [(r["instance"], r["detail"]) for r in status.reports] == [("switch", "Switch on")]
