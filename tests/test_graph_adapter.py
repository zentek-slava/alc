import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from structlog.testing import capture_logs

from alc.adapters.graph import GraphError, GraphMailSource

TENANT = "tenant-0000"
MAILBOX = "postfach@example.test"
TOKEN_URL = f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token"
LIST_URL = f"https://graph.microsoft.com/v1.0/users/{MAILBOX}/mailFolders/inbox/messages"


def graph_message(n: int, received: str = "2026-12-01T08:00:00Z") -> dict:
    return {
        "id": f"graph-{n}",
        "internetMessageId": f"<msg-{n}@example.test>",
        "conversationId": f"conv-{n}",
        "receivedDateTime": received,
        "from": {"emailAddress": {"address": f"sender{n}@example.test", "name": f"Sender {n}"}},
        "sender": {"emailAddress": {"address": f"sender{n}@example.test", "name": f"Sender {n}"}},
        "subject": f"Container Nr. {n}",
        "body": {"contentType": "text", "content": "Guten Tag,\nbitte einen Container."},
    }


class Recorder:
    def __init__(self, pages: list[dict], token_lifetime: int = 3600):
        self.requests: list[httpx.Request] = []
        self.pages = pages
        self.token_calls = 0
        self.token_lifetime = token_lifetime
        self.fail_next_list_with: int | None = None
        self.token_response: httpx.Response | None = None
        self.list_response: httpx.Response | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "login.microsoftonline.com":
            self.token_calls += 1
            if self.token_response is not None:
                return self.token_response
            return httpx.Response(
                200,
                json={
                    "access_token": f"tok-{self.token_calls}",
                    "expires_in": self.token_lifetime,
                    "token_type": "Bearer",
                },
            )
        if self.fail_next_list_with:
            code, self.fail_next_list_with = self.fail_next_list_with, None
            return httpx.Response(code, json={"error": {"code": "x"}})
        if self.list_response is not None:
            return self.list_response
        page = int(request.url.params.get("page", "0"))
        return httpx.Response(200, json=self.pages[page])


def make_source(recorder: Recorder, clock=None) -> GraphMailSource:
    client = httpx.AsyncClient(transport=httpx.MockTransport(recorder))
    return GraphMailSource(
        tenant_id=TENANT,
        client_id="client-0000",
        client_secret="not-a-real-secret",
        mailbox=MAILBOX,
        http=client,
        clock=clock or (lambda: datetime(2026, 12, 1, 9, 0, tzinfo=UTC)),
    )


def two_pages() -> list[dict]:
    return [
        {"value": [graph_message(1)], "@odata.nextLink": f"{LIST_URL}?page=1"},
        {"value": [graph_message(2, "2026-12-01T08:05:00+00:00")]},
    ]


async def test_follows_next_link_and_maps_fields():
    rec = Recorder(two_pages())
    source = make_source(rec)

    mails = await source.list_inbox_since(datetime(2026, 11, 28, 9, 0, tzinfo=UTC))

    assert [m.graph_id for m in mails] == ["graph-1", "graph-2"]
    first = mails[0]
    assert first.internet_message_id == "<msg-1@example.test>"
    assert first.graph_conversation_id == "conv-1"
    assert first.sender_address == "sender1@example.test"
    assert first.sender_name == "Sender 1"
    assert first.subject == "Container Nr. 1"
    assert first.body_text.startswith("Guten Tag")
    assert first.received_at == datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


async def test_first_request_has_filter_order_select_and_text_body_preference():
    rec = Recorder(two_pages())
    await make_source(rec).list_inbox_since(datetime(2026, 11, 28, 9, 0, tzinfo=UTC))

    list_request = next(r for r in rec.requests if r.url.host == "graph.microsoft.com")
    params = list_request.url.params
    assert str(list_request.url).startswith(LIST_URL)
    assert params["$filter"] == "receivedDateTime ge 2026-11-28T09:00:00Z"
    assert params["$orderby"] == "receivedDateTime asc"
    # data minimisation: no recipients, no attachment flag
    assert params["$select"] == (
        "id,internetMessageId,conversationId,receivedDateTime,from,sender,subject,body"
    )
    assert list_request.headers["Prefer"] == 'outlook.body-content-type="text"'
    assert list_request.headers["Authorization"] == "Bearer tok-1"


async def test_token_is_cached_until_near_expiry():
    now = [datetime(2026, 12, 1, 9, 0, tzinfo=UTC)]
    rec = Recorder([{"value": []}], token_lifetime=3600)
    source = make_source(rec, clock=lambda: now[0])

    await source.list_inbox_since(now[0])
    await source.list_inbox_since(now[0])
    assert rec.token_calls == 1

    now[0] += timedelta(minutes=58)  # within the refresh margin before expiry
    await source.list_inbox_since(now[0])
    assert rec.token_calls == 2


async def test_token_post_sends_client_credentials():
    rec = Recorder([{"value": []}])
    await make_source(rec).list_inbox_since(datetime(2026, 12, 1, tzinfo=UTC))
    token_request = rec.requests[0]
    form = dict(httpx.QueryParams(token_request.content.decode()))
    assert str(token_request.url) == TOKEN_URL
    assert form["grant_type"] == "client_credentials"
    assert form["scope"] == "https://graph.microsoft.com/.default"
    assert form["client_id"] == "client-0000"


async def test_refreshes_token_once_on_401():
    rec = Recorder([{"value": [graph_message(1)]}])
    rec.fail_next_list_with = 401
    mails = await make_source(rec).list_inbox_since(datetime(2026, 12, 1, tzinfo=UTC))
    assert len(mails) == 1
    assert rec.token_calls == 2


async def test_raises_graph_error_on_server_error_without_leaking_body():
    rec = Recorder([{"value": []}])
    rec.fail_next_list_with = 503
    with pytest.raises(GraphError) as excinfo:
        await make_source(rec).list_inbox_since(datetime(2026, 12, 1, tzinfo=UTC))
    assert "503" in str(excinfo.value)


async def test_skips_messages_without_internet_message_id():
    msg = graph_message(1)
    del msg["internetMessageId"]
    rec = Recorder([{"value": [msg, graph_message(2)]}])
    mails = await make_source(rec).list_inbox_since(datetime(2026, 12, 1, tzinfo=UTC))
    assert [m.graph_id for m in mails] == ["graph-2"]


async def test_adapter_is_read_only():
    """ADR-0004: the only non-GET request ever issued is the token POST."""
    rec = Recorder(two_pages())
    rec.fail_next_list_with = 401
    source = make_source(rec)
    await source.list_inbox_since(datetime(2026, 11, 28, tzinfo=UTC))
    await source.list_inbox_since(datetime(2026, 11, 28, tzinfo=UTC))

    non_get = [r for r in rec.requests if r.method != "GET"]
    assert non_get, "expected at least the token request"
    for r in non_get:
        assert r.method == "POST"
        assert r.url.host == "login.microsoftonline.com"
        assert r.url.path == f"/{TENANT}/oauth2/v2.0/token"
    for r in rec.requests:
        if r.url.host == "graph.microsoft.com":
            assert r.method == "GET"


def test_adapter_exposes_no_mailbox_modifying_method():
    public = {n for n in dir(GraphMailSource) if not n.startswith("_")}
    assert public == {"list_inbox_since", "aclose"}


@pytest.mark.parametrize(
    "broken",
    [
        {"receivedDateTime": None},
        {"receivedDateTime": "yesterday"},
        {"from": "not-an-object", "sender": 42},
        {"body": "plain string"},
        {"subject": {"unexpected": "object"}},
    ],
)
async def test_a_malformed_item_is_skipped_and_logged_by_graph_id_only(broken):
    bad = {**graph_message(1), **broken}
    rec = Recorder([{"value": [bad, graph_message(2), "not-an-object"]}])
    with capture_logs() as logs:
        mails = await make_source(rec).list_inbox_since(datetime(2026, 12, 1, tzinfo=UTC))
    assert [m.graph_id for m in mails] == ["graph-2"]
    skipped = [e for e in logs if e["event"] == "graph_message_skipped"]
    assert [e.get("graph_id") for e in skipped] == ["graph-1", None]
    dumped = json.dumps(logs, default=str)
    assert "Container Nr." not in dumped and "sender1@" not in dumped and "Guten Tag" not in dumped


async def test_throttling_429_is_a_graph_error():
    rec = Recorder([{"value": []}])
    rec.list_response = httpx.Response(429, headers={"Retry-After": "30"}, json={"error": {}})
    with pytest.raises(GraphError) as excinfo:
        await make_source(rec).list_inbox_since(datetime(2026, 12, 1, tzinfo=UTC))
    assert "429" in str(excinfo.value)


async def test_token_failure_is_a_graph_error_without_the_response_body():
    rec = Recorder([{"value": []}])
    rec.token_response = httpx.Response(
        400, json={"error": "invalid_client", "error_description": "secret-ish detail"}
    )
    with pytest.raises(GraphError) as excinfo:
        await make_source(rec).list_inbox_since(datetime(2026, 12, 1, tzinfo=UTC))
    assert "HTTP 400" in str(excinfo.value)
    assert "secret-ish" not in str(excinfo.value)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"<html>not json</html>"),
        httpx.Response(200, json={"token_type": "Bearer"}),  # no access_token
        httpx.Response(200, json={"access_token": "t", "expires_in": "soon"}),
        httpx.Response(200, json=["not", "an", "object"]),
    ],
)
async def test_unparseable_token_response_is_a_graph_error(response):
    rec = Recorder([{"value": []}])
    rec.token_response = response
    with pytest.raises(GraphError):
        await make_source(rec).list_inbox_since(datetime(2026, 12, 1, tzinfo=UTC))


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"{truncated"),
        httpx.Response(200, json=["not", "an", "object"]),
        httpx.Response(200, json={"value": "not-a-list"}),
    ],
)
async def test_unparseable_list_response_is_a_graph_error(response):
    rec = Recorder([{"value": []}])
    rec.list_response = response
    with pytest.raises(GraphError):
        await make_source(rec).list_inbox_since(datetime(2026, 12, 1, tzinfo=UTC))


@pytest.mark.parametrize(
    "next_link",
    [
        "https://evil.example/v1.0/users/x/messages?page=1",
        "http://graph.microsoft.com/v1.0/users/x/messages?page=1",
        "https://graph.microsoft.com.evil.example/v1.0/x?page=1",
        "https://graph.microsoft.com/beta/users/x/messages?page=1",
    ],
)
async def test_a_next_link_outside_the_graph_base_url_is_not_followed(next_link):
    rec = Recorder([{"value": [graph_message(1)], "@odata.nextLink": next_link}])
    with capture_logs() as logs:
        source = make_source(rec)
        mails = await source.list_inbox_since(datetime(2026, 12, 1, tzinfo=UTC))
    assert source.last_read_cut_short == "Next page link refused"
    assert [m.graph_id for m in mails] == ["graph-1"]
    assert [r.url.host for r in rec.requests if r.method == "GET"] == ["graph.microsoft.com"]
    assert any(e["event"] == "graph_next_link_refused" for e in logs)


async def test_hitting_the_page_cap_is_logged(monkeypatch):
    from alc.adapters import graph

    monkeypatch.setattr(graph, "MAX_PAGES", 2)
    pages = [
        {"value": [graph_message(n)], "@odata.nextLink": f"{LIST_URL}?page={n + 1}"}
        for n in range(3)
    ]
    rec = Recorder(pages)
    with capture_logs() as logs:
        source = make_source(rec)
        mails = await source.list_inbox_since(datetime(2026, 12, 1, tzinfo=UTC))
    assert len(mails) == 2
    assert any(e["event"] == "graph_page_cap_reached" for e in logs)
    assert source.last_read_cut_short is not None
