"""The skill API against malformed but authenticated input: every bad body is a 4xx,
never a 500; external Benchmark results are validated before they are stored and can
never break the Feedback Case page; reads of proposals and runs are audited, one row per
request. All data is invented."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from alc.db.models import AuditLogRow
from tests.integration.test_feedback import (
    AUTH,
    _builder,
    _in_db,
    _login,
    _resolution_case,
    web,  # noqa: F401 - fixture
)

OK = {"title": "QZ", "body": "b", "kind": "rule", "applies_to": "all", "rationale": "r"}


@pytest.fixture
def seeded(web):  # noqa: F811
    client, settings = web

    async def seed(sessions):
        _, case_id, _, _ = await _resolution_case(sessions)
        await _builder(sessions).process(case_id)
        return case_id

    return client, settings, client.portal.call(_in_db(settings, seed))


def _post(client, path, **kw):
    return client.post(path, headers={**AUTH, **kw.pop("headers", {})}, **kw)


@pytest.mark.parametrize(
    "body",
    [
        {**OK, "kind": []},
        {**OK, "kind": {}},
        {**OK, "applies_to": ["all"]},
        {**OK, "title": {"a": 1}},
        {**OK, "body": ["x"]},
        {**OK, "rationale": 5},
        {**OK, "title": "a\u0000b"},
        {**OK, "body": "a\u0000b"},
        {**OK, "source_ref": "a\u0000"},
        {**OK, "title": "\ud800"},
        {**OK, "entry_id": 5},
    ],
)
def test_a_malformed_proposal_is_422_not_500(seeded, body):
    client, _, _ = seeded
    raw = json.dumps(body).encode()  # keeps lone surrogates as \\ud800 escapes
    r = _post(
        client,
        "/api/knowledge/proposals",
        content=raw,
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422, (body, r.status_code, r.text[:200])


@pytest.mark.parametrize(
    "raw",
    [b"[" * 30000, b'{"title": NaN}', b'{"title": Infinity}', b'{"title":"\xff"}', b"{" * 200],
)
def test_unparseable_json_is_422(seeded, raw):
    client, _, _ = seeded
    for path in ("/api/knowledge/proposals", "/api/benchmark/runs"):
        r = _post(client, path, content=raw)
        assert r.status_code == 422, (path, raw[:20], r.status_code)


def test_a_body_over_the_limit_is_refused_before_it_is_read(seeded):
    client, _, _ = seeded
    from alc.web.api_input import API_BODY_LIMIT

    big = b" " * (API_BODY_LIMIT + 1)
    assert _post(client, "/api/benchmark/runs", content=big).status_code == 413
    assert client.post("/api/benchmark/runs", content=big).status_code == 413  # no token

    def chunks():
        for _ in range(API_BODY_LIMIT // 1024 + 2):
            yield b" " * 1024

    # streamed without a Content-Length: counted while it arrives
    assert _post(client, "/api/knowledge/proposals", content=chunks()).status_code == 413
    assert _post(client, "/api/benchmark/runs", content=chunks()).status_code == 413


def _ext(case_id, **kw):
    return {
        "prompt_version": "p",
        "results": [{"case_id": str(case_id), "passed": True, "detail": {}}],
        **kw,
    }


def test_external_results_are_validated(seeded):
    client, _, case_id = seeded
    cid = str(case_id)
    bad = [
        {"prompt_version": "p", "results": [{"case_id": cid, "passed": True}] * 2},
        {"prompt_version": "p", "results": ["x"]},
        {"prompt_version": "p", "results": [{"case_id": cid, "passed": "yes"}]},
        {"prompt_version": "p", "results": [{"case_id": cid, "passed": True, "detail": []}]},
        {
            "prompt_version": "p",
            "results": [{"case_id": cid, "passed": False, "detail": {"fields": ["x"]}}],
        },
        {
            "prompt_version": "p",
            "results": [{"case_id": cid, "passed": False, "detail": {"fields": {"category": "x"}}}],
        },
        {
            "prompt_version": "p",
            "results": [{"case_id": cid, "passed": None, "detail": {"error": ["x"]}}],
        },
        {"prompt_version": "p", "results": [{"case_id": cid, "detail": {"surprise": 1}}]},
        _ext(case_id, knowledge_snapshot=["x"]),
        _ext(case_id, knowledge_snapshot={"entries": "all"}),
        _ext(case_id, knowledge_snapshot={"entries": [{"id": 1, "version": "x"}]}),
        {"prompt_version": ["p"], "results": [{"case_id": cid, "passed": True}]},
        {"proposal_ids": "abc"},
        {"proposal_ids": [{"id": 1}]},
    ]
    for body in bad:
        r = _post(client, "/api/benchmark/runs", json=body)
        assert r.status_code == 422, (body, r.status_code, r.text[:200])

    good = {
        "prompt_version": "p",
        "knowledge_snapshot": {"entries": [], "proposals": [], "working_copy": True},
        "results": [
            {
                "case_id": cid,
                "passed": False,
                "detail": {
                    "fields": {"candidate": {"ok": False, "expected": "A/1", "observed": None}},
                    "observed": {"candidate": None},
                    "knowledge": [],
                    "calls": 2,
                },
            }
        ],
    }
    assert _post(client, "/api/benchmark/runs", json=good).status_code == 201


def test_the_case_page_survives_any_stored_detail(seeded):
    """Even a detail of an unexpected shape (written before validation existed)."""
    client, settings, case_id = seeded
    from alc.db.feedback import SqlFeedbackStore

    async def store(sessions):
        await SqlFeedbackStore(sessions).record_external_run(
            actor="improvement_skill",
            prompt_version="p",
            knowledge_snapshot={},
            proposal_ids=[],
            results=[(case_id, False, {"fields": ["x", {"ok": 1}], "error": {"a": 1}})],
            totals={"passed": 0, "scored": 1},
        )

    client.portal.call(_in_db(settings, store))
    _login(client)
    r = client.get(f"/feedback/cases/{case_id}")
    assert r.status_code == 200 and "Latest Benchmark result" in r.text


def test_reads_of_proposals_and_runs_are_audited_once_per_request(seeded):
    client, settings, _ = seeded
    assert client.get("/api/knowledge/proposals?status=all", headers=AUTH).status_code == 200
    assert client.get("/api/benchmark/runs", headers=AUTH).status_code == 200
    run = _post(
        client,
        "/api/benchmark/runs",
        json=_ext(client.get("/api/feedback/cases", headers=AUTH).json()["cases"][0]["id"]),
    ).json()
    assert client.get(f"/api/benchmark/runs/{run['id']}", headers=AUTH).status_code == 200

    async def actions(sessions):
        async with sessions() as s:
            return [a.action for a in await s.scalars(select(AuditLogRow))]

    seen = client.portal.call(_in_db(settings, actions))
    assert seen.count("skill_api_proposals_read") == 1
    assert seen.count("skill_api_runs_read") == 2


def test_the_skill_queues_one_run_at_a_time_and_at_most_a_daily_number(seeded, monkeypatch):
    client, settings, case_id = seeded
    from alc.web import feedback as web_feedback

    first = _post(client, "/api/benchmark/runs", json={})
    assert first.status_code == 202
    again = _post(client, "/api/benchmark/runs", json={})
    assert again.status_code == 409 and "in progress" in again.json()["detail"]

    async def finish(sessions):
        from alc.db.feedback import SqlFeedbackStore

        await SqlFeedbackStore(sessions).finish_run(
            __import__("uuid").UUID(first.json()["id"]), {}, state="failed", error="x"
        )

    client.portal.call(_in_db(settings, finish))
    monkeypatch.setattr(web_feedback, "API_RUNS_PER_DAY", 3)
    # two external runs count too (the first queued run makes three)
    for _ in range(2):
        assert _post(client, "/api/benchmark/runs", json=_ext(case_id)).status_code == 201
    r = _post(client, "/api/benchmark/runs", json={})
    assert r.status_code == 429 and "per day" in r.json()["detail"]
    assert _post(client, "/api/benchmark/runs", json=_ext(case_id)).status_code == 429
