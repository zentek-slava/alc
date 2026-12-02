"""The Skill API's gate (/api/knowledge): authentication before rate limiting, a
separate per-client limit for unauthenticated callers, refusals audited in aggregate,
and a too-short SKILL_API_TOKEN switching the API off."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from structlog.testing import capture_logs

from alc.config import Settings
from alc.web.app import create_app
from alc.web.knowledge import (
    ANON_RATE_LIMIT,
    API_RATE_LIMIT,
    REFUSED_AUDIT_EVERY,
    SKILL_TOKEN_MIN_LENGTH,
    SkillApiGate,
)
from tests.test_web import Env

TOKEN = "s" * SKILL_TOKEN_MIN_LENGTH
AUTH = {"Authorization": f"Bearer {TOKEN}"}
WRONG = {"Authorization": "Bearer wrong"}


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class EmptyKnowledge:
    async def list_entries(self, query, status):
        return []


@pytest.fixture
def env():
    e = Env()
    e.services.knowledge = EmptyKnowledge()
    return e


def make_app(env, token=TOKEN):
    settings = Settings(
        session_secret="test-session-secret-not-real", skill_api_token=SecretStr(token)
    )
    return create_app(settings=settings, services=env.services)


def refused_rows(env):
    return [r for r in env.audit.rows if r["action"] == "skill_api_refused"]


def test_an_unauthenticated_flood_does_not_block_the_skill(env):
    app = make_app(env)
    with TestClient(app, client=("203.0.113.7", 1000)) as attacker:
        codes = [
            attacker.get("/api/knowledge/entries", headers=WRONG).status_code
            for _ in range(API_RATE_LIMIT + 5)
        ]
    assert codes[0] == 401 and codes[-1] == 429
    with TestClient(app, client=("198.51.100.2", 1000)) as skill:
        assert skill.get("/api/knowledge/entries", headers=AUTH).status_code == 200
    # Even from the flooding address a correct token still gets through.
    with TestClient(app, client=("203.0.113.7", 1000)) as same_host:
        assert same_host.get("/api/knowledge/entries", headers=AUTH).status_code == 200


def test_a_flood_writes_one_aggregated_audit_row_per_minute(env):
    app = make_app(env)
    clock = FakeClock()
    app.state.skill_api_gate.clock = clock
    with TestClient(app, client=("203.0.113.7", 1000)) as attacker:
        with capture_logs() as logs:
            for _ in range(50):
                attacker.get("/api/knowledge/entries")
    rows = refused_rows(env)
    assert rows == [
        {
            "actor": "anonymous",
            "action": "skill_api_refused",
            "subject_type": None,
            "subject_id": None,
            "detail": {"count": 1},
        }
    ]
    refused_logs = [e for e in logs if e["event"] == "skill_api_refused"]
    assert len(refused_logs) == 1
    assert "203.0.113.7" not in repr(logs) and TOKEN not in repr(logs)

    clock.now += REFUSED_AUDIT_EVERY
    with TestClient(app, client=("203.0.113.7", 1000)) as attacker:
        attacker.get("/api/knowledge/entries", headers=WRONG)
    assert [r["detail"] for r in refused_rows(env)] == [{"count": 1}, {"count": 50}]
    assert "203.0.113.7" not in repr(env.audit.rows)


def test_unauthenticated_callers_are_limited_per_client():
    clock = FakeClock()
    gate = SkillApiGate(TOKEN, clock=clock, max_clients=3)
    for _ in range(ANON_RATE_LIMIT):
        assert gate.allow_anonymous("a")
    assert not gate.allow_anonymous("a")
    assert gate.allow_anonymous("b")
    clock.now += 61
    assert gate.allow_anonymous("a")


def test_the_per_client_table_is_bounded():
    gate = SkillApiGate(TOKEN, clock=FakeClock(), max_clients=3)
    for host in ("a", "b", "c", "d", "e"):
        gate.allow_anonymous(host)
    assert len(gate.clients) == 3


def test_the_authenticated_limit_is_per_process_and_still_applies(env):
    app = make_app(env)
    with TestClient(app) as skill:
        codes = [
            skill.get("/api/knowledge/entries", headers=AUTH).status_code
            for _ in range(API_RATE_LIMIT + 1)
        ]
    assert codes[:API_RATE_LIMIT] == [200] * API_RATE_LIMIT and codes[-1] == 429


def test_a_short_token_switches_the_api_off_with_a_warning(env):
    short = "x" * (SKILL_TOKEN_MIN_LENGTH - 1)
    with capture_logs() as logs:
        app = make_app(env, token=short)
    warnings = [e for e in logs if e["event"] == "skill_api_token_too_short"]
    assert len(warnings) == 1 and warnings[0]["log_level"] == "warning"
    assert short not in repr(logs) and str(len(short)) not in repr(warnings[0])
    with TestClient(app) as client:
        r = client.get("/api/knowledge/entries", headers={"Authorization": f"Bearer {short}"})
        assert r.status_code == 404
    assert refused_rows(env) == []


def test_no_token_switches_the_api_off_silently(env):
    with capture_logs() as logs:
        app = make_app(env, token="")
    assert not [e for e in logs if e["event"] == "skill_api_token_too_short"]
    with TestClient(app) as client:
        assert client.get("/api/knowledge/entries", headers=AUTH).status_code == 404


def test_a_token_of_the_minimum_length_works(env):
    with capture_logs() as logs:
        app = make_app(env)
    assert not [e for e in logs if e["event"] == "skill_api_token_too_short"]
    with TestClient(app) as client:
        assert client.get("/api/knowledge/entries", headers=AUTH).json() == {"entries": []}


class EmptyFeedback:
    async def list_cases(self, status, done_only=False):
        return []

    async def latest_results(self, ids):
        return {}


def test_the_feedback_endpoints_share_the_gate(env):
    """/api/feedback uses the very guard /api/knowledge returns: authentication before
    the rate limit, one shared per-process limit, the short-token switch."""
    env.services.feedback = EmptyFeedback()
    app = make_app(env)
    with TestClient(app, client=("203.0.113.7", 1000)) as attacker:
        codes = [
            attacker.get("/api/feedback/cases", headers=WRONG).status_code
            for _ in range(API_RATE_LIMIT + 5)
        ]
    assert codes[0] == 401 and codes[-1] == 429
    with TestClient(app, client=("203.0.113.7", 1000)) as skill:
        assert skill.get("/api/feedback/cases", headers=AUTH).json() == {"cases": []}
        # the same per-process budget as /api/knowledge
        codes = [
            skill.get(path, headers=AUTH).status_code
            for path in ["/api/knowledge/entries", "/api/feedback/cases"] * API_RATE_LIMIT
        ]
    assert codes.count(429) == len(codes) - (API_RATE_LIMIT - 1)
    assert [r["detail"] for r in refused_rows(env)][:1] == [{"count": 1}]

    short = make_app(env, token="x" * (SKILL_TOKEN_MIN_LENGTH - 1))
    with TestClient(short) as client:
        r = client.get("/api/feedback/cases", headers={"Authorization": "Bearer " + "x" * 31})
        assert r.status_code == 404
