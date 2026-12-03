"""The Salesforce Case adapter (httpx MockTransport): the switch, the sandbox guard and
the only two requests it can make (ADR-0004). URLs, ids and secrets are invented."""

import json
import re
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from structlog.testing import capture_logs

from alc.adapters.salesforce import (
    CASE_PATH,
    TOKEN_PATH,
    SalesforceCaseCreator,
    SalesforceGuardViolation,
    base_url_refusal,
)
from alc.status import components as c
from tests.fakes import FakeStatusStore

ROOT = Path(__file__).parents[1]
BASE = "https://example-org--test.sandbox.my.salesforce.com"
SECRET = "client-secret-not-real"
PAYLOAD = {"Subject": "[ALC TEST] ALC: no answer", "Description": "d", "Origin": "Email"}


class Recorder:
    def __init__(self, token=None, case=None):
        self.requests: list[httpx.Request] = []
        self.token = token or httpx.Response(
            200, json={"access_token": "tok-not-real", "instance_url": "https://evil.example"}
        )
        self.case = case or httpx.Response(201, json={"id": "500TEST000000001AAA", "success": True})

    def __call__(self, request: httpx.Request):
        self.requests.append(request)
        if request.url.path == TOKEN_PATH:
            return self.token
        return self.case


def creator(rec=None, enabled=True, base_url=BASE, allow_non_sandbox=False, status=None):
    rec = rec or Recorder()
    return SalesforceCaseCreator(
        enabled=enabled,
        base_url=base_url,
        client_id="client-id-not-real",
        client_secret=SECRET,
        allow_non_sandbox=allow_non_sandbox,
        status=status or FakeStatusStore(),
        http=httpx.AsyncClient(transport=httpx.MockTransport(rec)),
    )


async def test_switch_off_sends_nothing_and_answers_stubbed():
    rec = Recorder()
    result = await creator(rec, enabled=False).create_case(PAYLOAD)
    assert result.state == "stubbed" and result.recorded and result.case_id is None
    assert rec.requests == []


async def test_switch_on_gets_a_token_then_creates_one_case():
    rec, status = Recorder(), FakeStatusStore()
    result = await creator(rec, status=status).create_case(PAYLOAD)
    assert result.state == "created" and result.case_id == "500TEST000000001AAA"
    token, case = rec.requests
    assert (token.method, str(token.url)) == ("POST", BASE + TOKEN_PATH)
    form = parse_qs(token.content.decode())
    assert form == {
        "grant_type": ["client_credentials"],
        "client_id": ["client-id-not-real"],
        "client_secret": [SECRET],
    }
    assert SECRET not in str(token.url)  # in the body, never in the URL
    assert (case.method, str(case.url)) == ("POST", BASE + CASE_PATH)
    assert case.headers["Authorization"] == "Bearer tok-not-real"
    assert json.loads(case.content) == PAYLOAD
    assert status.last(c.SALESFORCE)["detail"] == "Last Case created"


async def test_the_token_responses_instance_url_is_not_followed():
    rec = Recorder()
    await creator(rec).create_case(PAYLOAD)
    assert {r.url.host for r in rec.requests} == {"example-org--test.sandbox.my.salesforce.com"}


@pytest.mark.parametrize(
    "url, why",
    [
        ("", "not configured"),
        ("http://example-org--test.sandbox.my.salesforce.com", "not https"),
        ("https://example-org.my.salesforce.com", "not a sandbox"),
        ("https://login.salesforce.com", "not a sandbox"),
        ("https://sandbox.my.salesforce.com.evil.example", "not a sandbox"),
        ("https://x.sandbox.my.salesforce.com@evil.example", "URL invalid"),
        ("https://user:pw@example-org--test.sandbox.my.salesforce.com", "URL invalid"),
        ("https://example-org--test.sandbox.my.salesforce.com/services", "URL invalid"),
        ("https://example-org--test.sandbox.my.salesforce.com:8443", "URL invalid"),
        ("https://example-org--test.sandbox.my.salesforce.com?x=1", "URL invalid"),
    ],
)
async def test_anything_but_an_https_sandbox_url_is_refused(url, why):
    assert base_url_refusal(url) == why
    rec, status = Recorder(), FakeStatusStore()
    result = await creator(rec, base_url=url, status=status).create_case(PAYLOAD)
    assert result.state == "refused" and not result.recorded
    assert rec.requests == []
    assert status.last(c.SALESFORCE)["state"] == "degraded"


async def test_a_non_sandbox_org_needs_the_explicit_override():
    production = "https://example-org.my.salesforce.com"
    rec = Recorder()
    assert (await creator(rec, base_url=production).create_case(PAYLOAD)).state == "refused"
    allowed = await creator(rec, base_url=production, allow_non_sandbox=True).create_case(PAYLOAD)
    assert allowed.state == "created"
    # https is required even then
    assert base_url_refusal("http://example-org.my.salesforce.com", True) == "not https"


async def test_missing_credentials_refuse_without_a_request():
    rec = Recorder()
    adapter = SalesforceCaseCreator(
        enabled=True,
        base_url=BASE,
        client_id="",
        client_secret="",
        status=FakeStatusStore(),
        http=httpx.AsyncClient(transport=httpx.MockTransport(rec)),
    )
    assert (await adapter.create_case(PAYLOAD)).reason == "not configured"
    assert rec.requests == []


async def test_only_case_fields_may_be_sent():
    rec = Recorder()
    for adapter in (creator(rec), creator(rec, enabled=False)):
        with pytest.raises(SalesforceGuardViolation):
            await adapter.create_case({**PAYLOAD, "AccountId": "001TEST"})
    assert rec.requests == []


async def test_no_other_path_can_be_requested():
    rec = Recorder()
    adapter = creator(rec)
    for path in (
        "/services/data/v64.0/sobjects/Case/500TEST000000001AAA",
        "/services/data/v64.0/query/?q=SELECT+Id+FROM+Case",
        "/services/data/v64.0/sobjects/Account",
        "/services/data/v64.0/sobjects/EmailMessage",
    ):
        with pytest.raises(SalesforceGuardViolation):
            await adapter._post(path, json={})
    assert rec.requests == []


def test_the_adapter_source_issues_only_posts_through_one_method():
    source = (ROOT / "src/alc/adapters/salesforce.py").read_text()
    assert re.findall(r"self\._http\.(\w+)\(", source) == ["aclose", "post"]
    assert re.findall(r"await self\._post\(\s*(\w+)", source) == ["TOKEN_PATH", "CASE_PATH"]
    for verb in ("patch", "put", "delete", "get("):
        assert f".{verb}" not in source.replace("data.get(", "").replace(".json().get(", "")
    assert re.findall(r"\"[^\"\n]*sobjects[^\"\n]*\"", source) == [
        '"/services/data/v64.0/sobjects/Case"'
    ]


@pytest.mark.parametrize(
    "token, case, reason",
    [
        (
            httpx.Response(400, json={"error": "invalid_client", "error_description": "Erika"}),
            None,
            "HTTP 400 invalid_client",
        ),
        (httpx.Response(200, json={}), None, "HTTP 200 no access token"),
        (
            None,
            httpx.Response(
                400,
                json=[{"errorCode": "REQUIRED_FIELD_MISSING", "message": "Musterweg 1"}],
            ),
            "HTTP 400 REQUIRED_FIELD_MISSING",
        ),
        (None, httpx.Response(201, json={"success": True}), "HTTP 201 no Case id"),
        (None, httpx.Response(500, text="<html>Musterweg</html>"), "HTTP 500"),
    ],
)
async def test_errors_carry_status_and_code_but_no_response_text(token, case, reason):
    status = FakeStatusStore()
    with capture_logs() as logs:
        result = await creator(Recorder(token, case), status=status).create_case(PAYLOAD)
    assert result.state == "failed" and not result.recorded
    assert result.reason == reason
    assert "Erika" not in repr(logs) and "Muster" not in repr(logs) + result.reason
    last = status.last(c.SALESFORCE)
    assert last["state"] == "offline" and last["detail"].startswith("Last Case failed (HTTP ")


async def test_transport_errors_are_named_by_class():
    def broken(request):
        raise httpx.ConnectError("boom")

    adapter = SalesforceCaseCreator(
        enabled=True,
        base_url=BASE,
        client_id="id",
        client_secret=SECRET,
        status=FakeStatusStore(),
        http=httpx.AsyncClient(transport=httpx.MockTransport(broken)),
    )
    result = await adapter.create_case(PAYLOAD)
    assert (result.state, result.reason) == ("failed", "ConnectError")


async def test_the_switch_is_reported_for_the_architecture_page():
    status = FakeStatusStore()
    await creator(enabled=False, status=status).report_switch()
    await creator(enabled=True, status=status).report_switch()
    details = [(r["instance"], r["detail"]) for r in status.reports]
    assert details == [("switch", "Switch off"), ("switch", "Switch on")]


class BrokenStatus:
    """A status store whose database is down: every report raises."""

    def __init__(self):
        self.calls = 0

    async def report(self, *args, **kwargs):
        self.calls += 1
        raise ConnectionError("status store down")


@pytest.mark.parametrize(
    "rec, base_url, expected",
    [
        (Recorder(), BASE, "created"),
        (Recorder(case=httpx.Response(503)), BASE, "failed"),
        (Recorder(), "http://example-org--test.sandbox.my.salesforce.com", "refused"),
    ],
)
async def test_a_failing_status_store_never_changes_the_case_result(rec, base_url, expected):
    """Status reporting is informational: a Case that was created stays created (and
    is not left `sending`, later `unconfirmed`) when the status row cannot be written
    (S6). The failure is logged by class."""
    status = BrokenStatus()
    with capture_logs() as logs:
        result = await creator(rec, base_url=base_url, status=status).create_case(PAYLOAD)
        await creator(rec, status=status).report_switch()
    assert result.state == expected
    if expected == "created":
        assert result.case_id == "500TEST000000001AAA"
    assert status.calls == 2
    failed = [e for e in logs if e["event"] == "salesforce_status_report_failed"]
    assert [e["error"] for e in failed] == ["ConnectionError", "ConnectionError"]
    assert "status store down" not in repr(logs)


async def test_a_transport_error_with_a_failing_status_store_is_still_a_failed_result():
    def broken(request):
        raise httpx.ConnectError("boom")

    adapter = SalesforceCaseCreator(
        enabled=True,
        base_url=BASE,
        client_id="id",
        client_secret=SECRET,
        status=BrokenStatus(),
        http=httpx.AsyncClient(transport=httpx.MockTransport(broken)),
    )
    result = await adapter.create_case(PAYLOAD)
    assert (result.state, result.reason) == ("failed", "ConnectError")


SANDBOX = "example-org--test.sandbox.my.salesforce.com"


@pytest.mark.parametrize(
    "url",
    [
        f"https://evil.example\\.{SANDBOX}",
        f"https://evil.example\\@{SANDBOX}",
        f"https://x.sandbox.my.salesforce{chr(0x3002)}com",
        f"https://x{chr(0x3002)}sandbox.my.salesforce.com",
        f"https://x.{chr(0x17F)}andbox.my.salesforce.com",
        f"https://x.sandbox.my.salesforce.com{chr(0xFF0E)}evil.example",
        f"https://evil.example%2f.{SANDBOX}",
        f"https://evil.example\t.{SANDBOX}",
        f"https://evil.example;.{SANDBOX}",
        f"https://evil.example .{SANDBOX}",
        "https://.sandbox.my.salesforce.com",
        "https://sandbox.my.salesforce.com",
        f"https://{SANDBOX}.",
        f"https://[::1].{SANDBOX}",
        f"https:{SANDBOX}",
        f"https:///{SANDBOX}",
    ],
)
async def test_the_host_must_fully_match_a_sandbox_host_name(url):
    rec = Recorder()
    assert base_url_refusal(url) is not None
    assert (await creator(rec, base_url=url).create_case(PAYLOAD)).state == "refused"
    assert rec.requests == []


async def test_requests_go_to_the_checked_host_only():
    rec = Recorder()
    await creator(rec, base_url=f" HTTPS://{SANDBOX.upper()}/ ").create_case(PAYLOAD)
    assert [str(r.url) for r in rec.requests] == [
        f"https://{SANDBOX}{TOKEN_PATH}",
        f"https://{SANDBOX}{CASE_PATH}",
    ]


async def test_a_redirect_is_never_followed_even_by_a_client_that_would():
    rec = Recorder(case=httpx.Response(307, headers={"location": "https://evil.example/x"}))
    adapter = SalesforceCaseCreator(
        enabled=True,
        base_url=BASE,
        client_id="id",
        client_secret=SECRET,
        status=FakeStatusStore(),
        http=httpx.AsyncClient(transport=httpx.MockTransport(rec), follow_redirects=True),
    )
    result = await adapter.create_case(PAYLOAD)
    assert (result.state, result.reason) == ("failed", "HTTP 307")
    assert {r.url.host for r in rec.requests} == {SANDBOX}


async def test_with_the_switch_off_not_even_a_token_is_requested():
    rec = Recorder()
    adapter = creator(rec, enabled=False)
    for call in (adapter._token(), adapter._post(CASE_PATH, json=PAYLOAD)):
        with pytest.raises(SalesforceGuardViolation):
            await call
    assert rec.requests == []
