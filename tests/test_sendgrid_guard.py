"""The SendGrid payload guard refuses anything but one allowlisted `to` (ADR-0004).

Negative behavioural tests: each payload shape that could reach a second recipient or
add headers is refused before anything is sent.
"""

from __future__ import annotations

import copy

import httpx
import pytest

from alc.adapters.sendgrid import GuardViolation, OutgoingReply, SendGridMailSender
from alc.adapters.sendgrid import _assert_allowlisted as guard
from tests.fakes import FakeStatusStore

ALLOWED = ["allowed@example.test"]
GOOD = {
    "personalizations": [{"to": [{"email": "allowed@example.test"}]}],
    "from": {"email": "service@alc.example"},
    "subject": "s",
    "content": [{"type": "text/plain", "value": "b"}],
}


def with_(change):
    payload = copy.deepcopy(GOOD)
    change(payload)
    return payload


def test_the_plain_payload_passes():
    guard(copy.deepcopy(GOOD), ALLOWED)


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p["personalizations"][0].update(cc=[{"email": "allowed@example.test"}]),
        lambda p: p["personalizations"][0].update(bcc=[{"email": "x@evil.example"}]),
        lambda p: p["personalizations"][0].update(headers={"X-A": "1"}),
        lambda p: p["personalizations"][0]["to"].append({"email": "x@evil.example"}),
        lambda p: p["personalizations"][0]["to"].append({"email": "allowed@example.test"}),
        lambda p: p["personalizations"].append({"to": [{"email": "allowed@example.test"}]}),
        lambda p: p.update(headers={"Bcc": "x@evil.example"}),
        lambda p: p.update(cc=[{"email": "x@evil.example"}]),
        lambda p: p["personalizations"][0]["to"].__setitem__(0, {"email": "x@evil.example"}),
        lambda p: p.update(personalizations=[]),
    ],
    ids=[
        "cc",
        "bcc",
        "personalization-headers",
        "second-to",
        "allowlisted-twice",
        "second-personalization",
        "headers",
        "top-level-cc",
        "not-allowlisted",
        "no-recipient",
    ],
)
def test_guard_refuses(change):
    with pytest.raises(GuardViolation):
        guard(with_(change), ALLOWED)


async def test_a_violating_payload_is_never_posted(monkeypatch):
    posted = []

    async def handler(request):
        posted.append(request)
        return httpx.Response(202)

    sender = SendGridMailSender(
        api_key="test-key-not-real",
        mail_from="service@alc.example",
        allowlist="allowed@example.test",
        reply_to="",
        status=FakeStatusStore(),
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    import alc.adapters.sendgrid as module

    real = module._assert_allowlisted

    def tampered(payload, allowlist):
        payload["personalizations"][0]["bcc"] = [{"email": "x@evil.example"}]
        real(payload, allowlist)

    monkeypatch.setattr(module, "_assert_allowlisted", tampered)
    with pytest.raises(GuardViolation):
        await sender.send(OutgoingReply("sender@kunde.example", "s", "b"))
    assert posted == []
