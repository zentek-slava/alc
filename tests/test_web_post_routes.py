"""Every state-changing UI route needs a session and a valid CSRF token.

Walks `app.routes`, so a route added later is covered without editing this test.
Exempt: `/api/*` (the skill API, bearer token, no session) and the session check
on `/login` (it still needs its CSRF token).
"""

import re
import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from alc.config import Settings
from alc.web.app import create_app
from tests.test_web import Env, login

SERVICE_NAMES = ("knowledge", "feedback", "costs", "burst", "embeddings", "agent", "directory")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _app():
    env = Env()
    for name in SERVICE_NAMES:
        setattr(env.services, name, AsyncMock(name=name))
    settings = Settings(
        session_secret="test-session-secret-not-real",
        skill_api_token="t" * 40,
        dev_tools_enabled=True,
        _env_file=None,
    )
    return env, create_app(settings=settings, services=env.services)


def _state_changing_routes(app) -> list[tuple[str, str]]:
    found = []
    for route in app.routes:
        if not isinstance(route, APIRoute) or route.path.startswith("/api/"):
            continue
        for method in sorted(route.methods - SAFE_METHODS):
            found.append((method, route.path))
    return found


_, _APP = _app()
ROUTES = _state_changing_routes(_APP)


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)


def _service_calls(env) -> list[str]:
    return [
        f"{name}.{call[0]}"
        for name in SERVICE_NAMES
        for call in getattr(env.services, name).mock_calls
    ]


def test_the_walk_finds_the_ui_forms():
    paths = {path for _, path in ROUTES}
    assert {"/login", "/logout", "/knowledge/new", "/agent/budget"} <= paths
    assert len(ROUTES) >= 15


@pytest.mark.parametrize(("method", "path"), [r for r in ROUTES if r[1] != "/login"])
def test_without_a_session_a_state_changing_route_sends_to_login(method, path):
    env, app = _app()
    with TestClient(app, base_url="http://testserver") as client:
        r = client.request(method, _concrete(path), data={"x": "1"}, follow_redirects=False)
        htmx = client.request(
            method,
            _concrete(path),
            data={"x": "1"},
            headers={"HX-Request": "true"},
            follow_redirects=False,
        )
    assert r.status_code == 303
    assert r.headers["location"].startswith("/login")
    assert htmx.status_code == 401
    assert _service_calls(env) == []


@pytest.mark.parametrize(("method", "path"), ROUTES)
@pytest.mark.parametrize("token", [None, "forged-token"])
def test_with_a_session_but_no_valid_csrf_token_a_route_is_refused(method, path, token):
    env, app = _app()
    with TestClient(app, base_url="http://testserver") as client:
        assert login(client).status_code == 303
        audited = len(env.audit.rows)
        data = {"x": "1"} if token is None else {"x": "1", "csrf_token": token}
        r = client.request(method, _concrete(path), data=data, follow_redirects=False)
        assert r.status_code == 403, r.text[:200]
        assert _service_calls(env) == []
        assert len(env.audit.rows) == audited
        assert client.get("/inbox", follow_redirects=False).status_code == 200  # still signed in


def test_login_without_a_session_still_needs_its_csrf_token():
    _, app = _app()
    with TestClient(app, base_url="http://testserver") as client:
        r = client.post(
            "/login",
            data={"username": "admin", "password": "correct-horse-test-only"},
            follow_redirects=False,
        )
    assert r.status_code == 403
