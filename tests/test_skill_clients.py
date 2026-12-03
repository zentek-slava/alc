"""The skill's clients (`.claude/skills/improve-interpretation/api.py` and
`python -m alc.benchmark ... --api`) send the bearer token only over https, or plain
http to this host, and never follow a redirect (checklist B6). Servers are local and
synthetic."""

from __future__ import annotations

import http.server
import importlib.util
import json
import threading
from pathlib import Path

import pytest

API_PY = Path(__file__).resolve().parents[1] / ".claude/skills/improve-interpretation/api.py"
TOKEN = "tok-" + "x" * 32


def _load_api():
    spec = importlib.util.spec_from_file_location("skill_api_client", API_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


api = _load_api()


class _Server:
    """A local HTTP server that remembers every request and its Authorization header."""

    def __init__(self, respond):
        hits = self.hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def _any(self):
                hits.append((self.command, self.path, self.headers.get("Authorization")))
                respond(self)

            do_GET = do_POST = _any

            def log_message(self, *args):
                pass

        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _json(handler, payload, status=200):
    body = json.dumps(payload).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


@pytest.fixture
def servers():
    made = []

    def make(respond):
        server = _Server(respond)
        made.append(server)
        return server

    yield make
    for s in made:
        s.close()


@pytest.mark.parametrize(
    "url",
    [
        "http://alc.example.test",
        "http://10.0.0.5:8080",
        "ftp://127.0.0.1",
        "127.0.0.1:8080",
        "http://localhost.example.test",
    ],
)
def test_api_py_refuses_a_url_that_is_not_https_or_local(url, monkeypatch, capsys):
    monkeypatch.setenv("SKILL_API_TOKEN", TOKEN)
    monkeypatch.setenv("ALC_URL", url)
    assert api.main(["get", "/api/feedback/cases"]) == 2
    err = capsys.readouterr().err
    assert "https" in err and TOKEN not in err


@pytest.mark.parametrize(
    "url",
    ["https://alc.example.test", "http://localhost:8080", "http://127.0.0.1", "http://[::1]:80"],
)
def test_api_py_accepts_https_and_local_http(url):
    assert api.url_problem(url) is None


def test_api_py_never_follows_a_redirect_with_the_token(servers, monkeypatch, capsys):
    elsewhere = servers(lambda h: _json(h, {}))

    def redirect(h):
        h.send_response(302)
        h.send_header("Location", f"{elsewhere.url}/stolen")
        h.send_header("Content-Length", "0")
        h.end_headers()

    front = servers(redirect)
    monkeypatch.setenv("SKILL_API_TOKEN", TOKEN)
    monkeypatch.setenv("ALC_URL", front.url)
    assert api.main(["get", "/api/feedback/cases"]) == 1
    assert elsewhere.hits == []
    assert "redirect" in capsys.readouterr().err.lower()


def test_api_py_keeps_only_the_fields_asked_for(servers, monkeypatch, capsys):
    case = {"id": "c1", "stage": "classification", "input": {"mail": {"body": "Invented"}}}
    server = servers(lambda h: _json(h, {"cases": [case]}))
    monkeypatch.setenv("SKILL_API_TOKEN", TOKEN)
    monkeypatch.setenv("ALC_URL", server.url)
    assert api.main(["get", "/api/feedback/cases", "--fields", "id,stage"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"cases": [{"id": "c1", "stage": "classification"}]}
    assert server.hits[0][2] == f"Bearer {TOKEN}"


def test_the_benchmark_cli_refuses_a_remote_http_url(monkeypatch):
    from alc.benchmark import __main__ as cli

    monkeypatch.setenv("SKILL_API_TOKEN", TOKEN)
    with pytest.raises(SystemExit, match="https"):
        cli.main(["cases", "--api", "http://alc.example.test"])


def test_the_benchmark_cli_never_follows_a_redirect(servers, monkeypatch):
    from alc.benchmark import __main__ as cli

    elsewhere = servers(lambda h: _json(h, {"cases": []}))

    def redirect(h):
        h.send_response(307)
        h.send_header("Location", f"{elsewhere.url}/api/feedback/cases")
        h.send_header("Content-Length", "0")
        h.end_headers()

    front = servers(redirect)
    monkeypatch.setenv("SKILL_API_TOKEN", TOKEN)
    with pytest.raises(SystemExit, match="307"):
        cli.main(["cases", "--api", front.url])
    assert elsewhere.hits == []


def test_the_benchmark_cli_queue_ends_on_a_stopped_run(servers, monkeypatch, capsys):
    from alc.benchmark import __main__ as cli

    run = {
        "id": "r1",
        "mode": "in_cluster",
        "trigger": "skill",
        "what_if": False,
        "state": "stopped",
        "totals": {"passed": 0, "scored": 0, "not_replayed": 2},
        "results": [],
    }

    def respond(h):
        if h.command == "POST":
            _json(h, {"id": "r1", "state": "queued"}, status=202)
        else:
            _json(h, run)

    server = servers(respond)
    monkeypatch.setenv("SKILL_API_TOKEN", TOKEN)
    monkeypatch.setattr(cli, "WAIT_SECONDS", 2)
    monkeypatch.setattr(cli, "POLL_SECONDS", 0)
    assert cli.main(["queue", "--api", server.url]) == 1
    assert "stopped" in capsys.readouterr().out
