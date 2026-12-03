"""The order-history, SendGrid and Zentek Connect adapters (httpx MockTransport).

Read-only systems can only be read (ADR-0004); the mail adapter's allowlist guard is
checked on the final payload. All addresses and data are invented.
"""

import json
import re
from pathlib import Path

import httpx
import pytest
from structlog.testing import capture_logs

from alc.adapters.order_history import HttpOrderHistory, OrderHistoryError
from alc.adapters.sendgrid import SENDGRID_URL, OutgoingReply, SendGridMailSender
from alc.adapters.zentek_connect import ZentekConnectError, ZentekConnectReader
from tests.fakes import FakeStatusStore
from tests.test_directory_domain import raw_row

ROOT = Path(__file__).parents[1]
HISTORY_URL = "https://orders.example.test/api/v1/orders"


def history(handler) -> HttpOrderHistory:
    return HttpOrderHistory(
        url=HISTORY_URL,
        api_key="test-key-not-real",
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


# --- order history -------------------------------------------------------------


async def test_order_history_posts_the_pattern_and_minimises_rows():
    seen = []

    def handler(request: httpx.Request):
        seen.append(request)
        return httpx.Response(200, json={"result": [raw_row()], "status": 200})

    rows = await history(handler).orders_matching("EN2621%")
    (request,) = seen
    assert request.method == "POST" and str(request.url) == HISTORY_URL
    assert request.headers["X-API-Key"] == "test-key-not-real"
    assert json.loads(request.content) == {"en_number": "EN2621%"}
    (row,) = rows
    assert row.order_number == "EN26000001"
    assert "Erika Muster" not in repr(rows) and "dispo@" not in repr(rows)


@pytest.mark.parametrize("pattern", ["EN26%; DROP", "%", "XX26%", "EN123456789", "EN26%%", ""])
async def test_order_history_refuses_anything_but_an_order_number_pattern(pattern):
    calls = []
    with pytest.raises(ValueError):
        await history(lambda r: calls.append(r)).orders_matching(pattern)
    assert calls == []


@pytest.mark.parametrize(
    "response, reason",
    [
        (httpx.Response(401, json={"error": "Erika Muster"}), "HTTP 401"),
        (httpx.Response(500, text="Musterweg 1"), "HTTP 500"),
        (httpx.Response(200, text="<html>Musterweg</html>"), "invalid JSON"),
        (httpx.Response(200, json={"rows": []}), "unexpected shape"),
    ],
)
async def test_order_history_errors_carry_no_response_body(response, reason):
    with pytest.raises(OrderHistoryError) as excinfo:
        await history(lambda r: response).orders_matching("EN26%")
    assert reason in str(excinfo.value)
    assert "Muster" not in str(excinfo.value)


async def test_order_history_transport_error_is_named_by_class():
    def handler(request):
        raise httpx.ConnectError("boom")

    with pytest.raises(OrderHistoryError, match=r"\(ConnectError\)"):
        await history(handler).orders_matching("EN26%")


def test_order_history_adapter_can_issue_nothing_but_the_one_post():
    source = (ROOT / "src/alc/adapters/order_history.py").read_text()
    assert [m for m in re.findall(r"_http\.(\w+)\(", source) if m != "aclose"] == ["post"]
    assert "self._url" in source.split("_http.post(")[1].split(")")[0]


# --- SendGrid with the allowlist guard ---------------------------------------------

ALLOWED = "pruefung@zentek-test.example"
SENDER = "kunde@beispiel-bau.example"


def sendgrid(handler=None, allowlist=ALLOWED, mail_from="service@zentek-test.example"):
    sent = []

    def default(request):
        sent.append(request)
        return httpx.Response(202, headers={"X-Message-Id": "msg-123"})

    status = FakeStatusStore()
    sender = SendGridMailSender(
        api_key="SG.test-not-real",
        mail_from=mail_from,
        allowlist=allowlist,
        reply_to="postfach@zentek-test.example",
        status=status,
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler or default)),
    )
    return sender, sent, status


def all_recipients(payload: dict) -> list[str]:
    return [
        r["email"]
        for p in payload["personalizations"]
        for kind in ("to", "cc", "bcc")
        for r in p.get(kind, [])
    ]


async def test_reply_is_redirected_to_the_first_allowlisted_address_with_a_banner():
    sender, sent, status = sendgrid(allowlist=f"{ALLOWED}, zweite@zentek-test.example")
    result = await sender.send(OutgoingReply(SENDER, "[ALC-7F3K9Q] Rückfrage", "Guten Tag,\n…"))

    assert result.state == "sent" and result.provider_message_id == "msg-123"
    assert result.actual_recipient == ALLOWED and result.intended_recipient == SENDER
    (request,) = sent
    assert request.method == "POST" and str(request.url) == SENDGRID_URL
    assert request.headers["Authorization"] == "Bearer SG.test-not-real"
    payload = json.loads(request.content)
    assert all_recipients(payload) == [ALLOWED]
    assert payload["from"]["email"] == "service@zentek-test.example"
    assert payload["reply_to"]["email"] == "postfach@zentek-test.example"
    assert payload["tracking_settings"]["click_tracking"]["enable"] is False
    assert payload["tracking_settings"]["open_tracking"]["enable"] is False
    (content,) = payload["content"]
    assert content["type"] == "text/plain"
    assert content["value"].startswith(
        f"[TEST MODE — this reply was redirected. Intended recipient: {SENDER}]\n\n"
    )
    assert result.body_text == content["value"]
    assert status.last("sendgrid")["state"] == "online"


async def test_the_sender_can_never_become_a_recipient():
    sender, sent, _ = sendgrid()
    await sender.send(OutgoingReply(f"{SENDER}, {ALLOWED}", "x", "y"))
    payload = json.loads(sent[0].content)
    assert all_recipients(payload) == [ALLOWED]
    assert SENDER not in json.dumps(payload["personalizations"])


@pytest.mark.parametrize(
    "intended, subject",
    [
        (SENDER, "Rückfrage\r\nBcc: opfer@beispiel.example"),
        (f"{SENDER}\r\nBcc: opfer@beispiel.example", "Rückfrage"),
        (f"{SENDER}\nCc: opfer@beispiel.example", "Rückfrage\nTo: opfer@beispiel.example"),
    ],
)
async def test_header_injection_cannot_add_recipients(intended, subject):
    sender, sent, _ = sendgrid()
    result = await sender.send(OutgoingReply(intended, subject, "Text"))
    payload = json.loads(sent[0].content)
    assert all_recipients(payload) == [ALLOWED]
    assert "\n" not in payload["subject"] and "\r" not in payload["subject"]
    assert "opfer@" not in json.dumps(payload["personalizations"])
    assert "headers" not in payload
    banner_line = payload["content"][0]["value"].split("\n", 1)[0]
    assert "\r" not in banner_line
    assert result.state == "sent"


@pytest.mark.parametrize(
    "allowlist, mail_from, reason",
    [
        ("", "service@zentek-test.example", "Allowlist empty"),
        ("   ,  ", "service@zentek-test.example", "Allowlist empty"),
        ("not-an-address", "service@zentek-test.example", "Allowlist invalid"),
        (ALLOWED, "", "Sender address missing"),
    ],
)
async def test_refuses_without_allowlist_or_service_address(allowlist, mail_from, reason):
    sender, sent, status = sendgrid(allowlist=allowlist, mail_from=mail_from)
    result = await sender.send(OutgoingReply(SENDER, "x", "y"))
    assert result.state == "refused"
    assert result.actual_recipient is None
    assert sent == []
    report = status.last("sendgrid")
    assert report["state"] == "degraded"
    assert report["detail"] == f"Reply refused ({reason})"


async def test_refuses_without_api_key():
    status = FakeStatusStore()
    sender = SendGridMailSender(
        api_key="", mail_from="s@zentek-test.example", allowlist=ALLOWED, reply_to="", status=status
    )
    result = await sender.send(OutgoingReply(SENDER, "x", "y"))
    assert result.state == "refused"
    assert status.last("sendgrid")["detail"] == "Reply refused (not configured)"


@pytest.mark.parametrize(
    "response, state, reason",
    [
        (httpx.Response(401, json={"errors": [{"message": SENDER}]}), "failed", "HTTP 401"),
        (
            httpx.Response(403, json={"errors": [{"message": "from not verified"}]}),
            "failed",
            "HTTP 403",
        ),
        (httpx.Response(500), "failed", "HTTP 500"),
    ],
)
async def test_provider_failures_are_failed_and_offline(response, state, reason):
    sender, _, status = sendgrid(handler=lambda r: response)
    with capture_logs() as logs:
        result = await sender.send(OutgoingReply(SENDER, "x", "y"))
    assert result.state == state and result.status_code == response.status_code
    report = status.last("sendgrid")
    assert report["state"] == "offline" and report["detail"] == f"Last reply failed ({reason})"
    assert SENDER not in json.dumps(logs) and ALLOWED not in json.dumps(logs)


def test_sendgrid_adapter_sends_only_through_the_guarded_path():
    source = (ROOT / "src/alc/adapters/sendgrid.py").read_text()
    assert [m for m in re.findall(r"_http\.(\w+)\(", source) if m != "aclose"] == ["post"]
    assert "_assert_allowlisted(payload" in source


# --- Zentek Connect (read only) --------------------------------------------------------

ZC_URL = "https://connect.example.test"


def zc(handler) -> ZentekConnectReader:
    return ZentekConnectReader(
        base_url=ZC_URL,
        username="api-user",
        password="test-password-not-real",
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


async def test_zentek_connect_finds_an_order_by_mynature_number_with_basic_auth():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=[{"id": 4711}])

    assert await zc(handler).has_order("EN26000009") is True
    (request,) = seen
    assert request.method == "GET"
    assert str(request.url) == f"{ZC_URL}/public-api/order-by-mynature-number/EN26000009"
    assert request.headers["Authorization"].startswith("Basic ")


@pytest.mark.parametrize("response", [httpx.Response(404), httpx.Response(200, json=[])])
async def test_zentek_connect_unknown_order(response):
    assert await zc(lambda r: response).has_order("EN26000009") is False


@pytest.mark.parametrize(
    "response", [httpx.Response(401), httpx.Response(500), httpx.Response(200, text="x")]
)
async def test_zentek_connect_failures_raise(response):
    with pytest.raises(ZentekConnectError):
        await zc(lambda r: response).has_order("EN26000009")


async def test_zentek_connect_refuses_anything_but_an_order_number():
    calls = []
    with pytest.raises(ValueError):
        await zc(lambda r: calls.append(r)).has_order("../order/1/edit")
    assert calls == []


def test_zentek_connect_adapter_exposes_get_only():
    source = (ROOT / "src/alc/adapters/zentek_connect.py").read_text()
    assert [m for m in re.findall(r"_http\.(\w+)\(", source) if m != "aclose"] == ["get"]


async def test_zentek_connect_takes_the_order_history_spelling_as_is():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(404)

    assert await zc(handler).has_order("En26000009") is False
    assert str(seen[0].url).endswith("/order-by-mynature-number/En26000009")


# --- configuration: whole-string patterns and https only (N2, N3) -----------------


async def test_order_history_refuses_a_pattern_with_a_trailing_newline():
    calls = []
    with pytest.raises(ValueError):
        await history(lambda r: calls.append(r)).orders_matching("EN2621%\n")
    assert calls == []


async def test_zentek_connect_refuses_an_order_number_with_a_trailing_newline():
    calls = []
    with pytest.raises(ValueError):
        await zc(lambda r: calls.append(r)).has_order("EN26000009\n")
    assert calls == []


def test_sendgrid_addresses_must_match_as_a_whole():
    from alc.adapters.sendgrid import is_address

    assert is_address("pruefung@zentek-test.example")
    assert not is_address("pruefung@zentek-test.example\n")


@pytest.mark.parametrize(
    "url", ["http://orders.example.test/api", "ftp://orders.example.test", "orders.example.test"]
)
async def test_order_history_refuses_a_url_without_https(url):
    calls = []
    h = HttpOrderHistory(
        url=url,
        api_key="test-key-not-real",
        http=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: calls.append(r))),
    )
    assert h.configured is False
    assert h.not_configured_reason == "URL must use https"
    with pytest.raises(OrderHistoryError, match=r"\(URL must use https\)"):
        await h.orders_matching("EN2621%")
    assert calls == []


async def test_zentek_connect_refuses_a_url_without_https():
    calls = []
    reader = ZentekConnectReader(
        base_url="http://connect.example.test",
        username="api-user",
        password="test-password-not-real",
        http=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: calls.append(r))),
    )
    assert reader.configured is False
    assert reader.not_configured_reason == "URL must use https"
    with pytest.raises(ZentekConnectError, match=r"\(URL must use https\)"):
        await reader.has_order("EN26000009")
    assert calls == []


def test_https_urls_and_local_http_are_accepted():
    from alc.adapters import url_problem

    assert url_problem("https://orders.example.test/x") is None
    assert url_problem("http://localhost:8080/x") is None
    assert url_problem("http://127.0.0.1:8080/x") is None
    assert url_problem("http://orders.example.test/x") == "URL must use https"
    assert url_problem("") == "not configured"
