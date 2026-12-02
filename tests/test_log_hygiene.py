"""Checklist A7: logs carry identifiers only — never subjects, bodies, addresses or names.

Every path below runs inside `capture_logs`, and the error texts that end up in status
details (GraphError, LLMError) are checked as well.
"""

import json
from datetime import UTC, datetime, timedelta

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from openai import AsyncOpenAI
from structlog.testing import capture_logs

from alc.adapters.graph import GraphError, GraphMailSource
from alc.adapters.llm import LLMError, LLMUnavailable, LLMUnusableAnswer, OpenAIClassifier
from alc.config import Settings
from alc.poller import Poller
from alc.scheduler import Scheduler
from alc.web.app import create_app
from alc.worker import Worker
from tests.fakes import (
    FakeClassifier,
    FakeMailSource,
    FakeMailStore,
    FakePublisher,
    FakeStatusStore,
    fetched_mail,
)

SUBJECT = "Geheimer Betreff Containerdienst"
ADDRESS = "vertraulich@beispiel-gmbh.example"
NAME = "Vertraulich Person"
BODY = "Vertraulicher Inhalt der Nachricht"
MAIL = fetched_mail(7, subject=SUBJECT, sender_address=ADDRESS, sender_name=NAME, body_text=BODY)
FORBIDDEN = ("Geheimer Betreff", "vertraulich@", "Vertraulich Person", "Vertraulicher Inhalt")


def assert_clean(*things):
    dumped = json.dumps(things, default=str)
    for needle in FORBIDDEN:
        assert needle not in dumped, needle


async def test_poller_worker_and_scheduler_logs_contain_no_mail_content():
    store, publisher = FakeMailStore(), FakePublisher()
    with capture_logs() as logs:
        poller = Poller(
            source=FakeMailSource([MAIL]),
            store=store,
            publisher=publisher,
            status=FakeStatusStore(),
            instance="t",
            clock=lambda: datetime(2026, 12, 1, 9, tzinfo=UTC),
        )
        await poller.poll_once()
        (mail_id,) = publisher.ids
        for classifier in (
            FakeClassifier(error=LLMUnavailable("APIConnectionError")),
            FakeClassifier(error=LLMUnusableAnswer("refusal")),
            FakeClassifier(error=RuntimeError("unexpected")),
            FakeClassifier(configured=False),
            FakeClassifier(),
        ):
            worker = Worker(
                store=store, classifier=classifier, status=FakeStatusStore(), instance="t"
            )
            for delivery in (1, 5):
                store.expire_claim(mail_id)
                try:
                    await worker.handle(mail_id, delivery=delivery)
                except RuntimeError:
                    pass

        store.now = lambda: datetime.now(UTC) + timedelta(minutes=10)

        async def queue():
            return publisher

        class NoMaintenance:
            async def purge_inbound_mail(self, retention_days):
                return 0

            async def prune_audit_log(self, older_than):
                return 0

            async def prune_component_status(self, older_than):
                return 0

            async def prune_login_attempts(self, older_than):
                return 0

        await Scheduler(
            store=store,
            maintenance=NoMaintenance(),
            publisher=queue,
            max_attempts=5,
            retention_days=90,
        ).run_due()

    assert logs, "expected some log events"
    assert_clean(logs)
    assert str(mail_id) in json.dumps(logs, default=str)


def graph_item(**overrides):
    item = {
        "id": "graph-7",
        "internetMessageId": "<msg-7@example.test>",
        "conversationId": "conv-7",
        "receivedDateTime": "2026-12-01T08:00:00Z",
        "from": {"emailAddress": {"address": ADDRESS, "name": NAME}},
        "subject": SUBJECT,
        "body": {"contentType": "text", "content": BODY},
    }
    item.update(overrides)
    return item


@pytest.mark.parametrize(
    "list_response",
    [
        httpx.Response(200, json={"value": [graph_item(receivedDateTime=SUBJECT)]}),
        httpx.Response(200, json={"value": [graph_item(subject={"text": SUBJECT})]}),
        httpx.Response(200, json={"value": [graph_item()], "@odata.nextLink": f"https://x/{BODY}"}),
        httpx.Response(500, json={"error": {"message": BODY}}),
        httpx.Response(429, json={"error": {"message": SUBJECT}}),
        httpx.Response(200, content=f"<html>{BODY}</html>".encode()),
    ],
)
async def test_graph_adapter_error_paths_log_and_raise_no_mail_content(list_response):
    def handler(request):
        if request.url.host == "login.microsoftonline.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        return list_response

    source = GraphMailSource(
        tenant_id="tenant-0000",
        client_id="client-0000",
        client_secret="not-a-real-secret",
        mailbox="postfach@example.test",
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    error = None
    with capture_logs() as logs:
        try:
            await source.list_inbox_since(datetime(2026, 12, 1, tzinfo=UTC))
        except GraphError as exc:
            error = str(exc)
    assert_clean(logs, error)


async def test_graph_token_failure_raises_no_response_body():
    def handler(request):
        return httpx.Response(401, json={"error_description": f"{NAME} {ADDRESS}"})

    source = GraphMailSource(
        tenant_id="tenant-0000",
        client_id="client-0000",
        client_secret="not-a-real-secret",
        mailbox="postfach@example.test",
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    with capture_logs() as logs, pytest.raises(GraphError) as excinfo:
        await source.list_inbox_since(datetime(2026, 12, 1, tzinfo=UTC))
    assert_clean(logs, str(excinfo.value))


def _completion(content: str, refusal=None) -> dict:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 0,
        "model": "gpt-5.4",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content, "refusal": refusal},
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(500, json={"error": {"message": BODY}}),
        httpx2.Response(400, json={"error": {"message": f"Invalid input: {SUBJECT}"}}),
        httpx2.Response(429, json={"error": {"message": NAME}}),
        httpx2.Response(200, json=_completion(json.dumps({"category": SUBJECT}))),
        httpx2.Response(200, json=_completion("", refusal=f"I will not process {BODY}")),
    ],
)
async def test_llm_adapter_error_paths_raise_no_mail_content(response):
    client = AsyncOpenAI(
        api_key="sk-test-not-real",
        base_url="https://llm.example.test/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(lambda r: response)),
        max_retries=0,
    )
    classifier = OpenAIClassifier(client=client, model="gpt-5.4")
    with capture_logs() as logs, pytest.raises(LLMError) as excinfo:
        await classifier.classify(SUBJECT, BODY)
    assert_clean(logs, str(excinfo.value), repr(excinfo.value))


def test_web_app_logs_contain_no_usernames_or_mail_content():
    from tests.test_web import Env, csrf_from

    env = Env()
    app = create_app(
        settings=Settings(session_secret="test-session-secret-not-real"), services=env.services
    )
    with capture_logs() as logs, TestClient(app) as client:
        for _ in range(7):  # failures, then throttled
            token = csrf_from(client.get("/login").text)
            client.post(
                "/login",
                data={"username": NAME, "password": BODY, "csrf_token": token},
                follow_redirects=False,
            )
    assert any(e["event"] == "login_failed" for e in logs)
    assert any(e["event"] == "login_throttled" for e in logs)
    assert_clean(logs, env.audit.rows, env.throttle.attempts)
