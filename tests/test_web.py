import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from html import unescape

import pytest
from fastapi.testclient import TestClient

from alc.auth import hash_password
from alc.config import Settings
from alc.db.repositories import StatusRow, StoredUser
from alc.domain import Category
from alc.queue import QueueDepth
from alc.status.derive import Replicas, StatusInputs, derive
from alc.web.app import create_app
from alc.web.services import WebServices
from tests.fakes import (
    FakeAuditLog,
    FakeConversationStore,
    FakeLoginThrottle,
    FakeMailStore,
    FakePublisher,
    fetched_mail,
)

PASSWORD = "correct-horse-test-only"


class FakeUsers:
    def __init__(self):
        self.users = {"admin": StoredUser("admin", hash_password(PASSWORD))}

    async def get(self, username):
        return self.users.get(username)

    async def set_password_hash(self, username, password_hash):
        self.users[username] = StoredUser(username, password_hash)


class Env:
    def __init__(self):
        self.mails = FakeMailStore()
        self.audit = FakeAuditLog()
        self.throttle = FakeLoginThrottle()
        self.ready = {"database": True, "queue": True}
        self.status_rows = []
        self.replicas = None
        self.queue = None
        self.components_fail = False
        self.conversations = FakeConversationStore(self.mails)
        self.publisher = FakePublisher()
        self.services = WebServices(
            mails=self.mails,
            users=FakeUsers(),
            audit=self.audit,
            throttle=self.throttle,
            components=self._components,
            readiness=self._readiness,
            conversations=self.conversations,
            publisher=self._publisher,
        )

    async def _publisher(self):
        return self.publisher

    async def _components(self):
        if self.components_fail:
            raise RuntimeError("status store down")
        return derive(
            StatusInputs(
                now=datetime.now(UTC),
                rows=self.status_rows,
                db_ok=True,
                queue=self.queue,
                replicas=self.replicas,
            )
        )

    def run_two_workers(self):
        now = datetime.now(UTC)
        self.status_rows = [
            StatusRow(k, pod, "online", "Heartbeat", now, now)
            for k, pod in [
                ("worker", "alc-worker-6f-aaaaa"),
                ("worker", "alc-worker-6f-bbbbb"),
                ("web", "alc-web-5c-ccccc"),
                ("poller", "alc-poller-7b-ddddd"),
                ("scheduler", "alc-scheduler-8c-eeeee"),
            ]
        ]
        self.replicas = {
            "worker": Replicas(2, 2),
            "web": Replicas(1, 1),
            "poller": Replicas(1, 1),
            "scheduler": Replicas(1, 1),
        }
        self.queue = QueueDepth(0, 0)

    async def _readiness(self):
        return self.ready


@pytest.fixture
def env():
    return Env()


@pytest.fixture
def client(env):
    settings = Settings(session_secret="test-session-secret-not-real")
    app = create_app(settings=settings, services=env.services)
    with TestClient(app, base_url="http://testserver") as c:
        yield c


def csrf_from(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, "form has no CSRF token"
    return match.group(1)


def login(client, username="admin", password=PASSWORD):
    token = csrf_from(client.get("/login").text)
    return client.post(
        "/login",
        data={"username": username, "password": password, "csrf_token": token},
        follow_redirects=False,
    )


# --- health -----------------------------------------------------------------


def test_healthz_is_public_and_has_no_data(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_readyz_depends_on_the_database_only(client, env):
    assert client.get("/readyz").status_code == 200
    env.ready = {"database": True, "queue": False}
    r = client.get("/readyz")
    assert r.status_code == 200  # the queue is reported, but does not take the web out
    assert r.json() == {"database": True, "queue": False}
    env.ready = {"database": False, "queue": True}
    r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json() == {"database": False, "queue": True}


# --- auth -------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/inbox",
        "/inbox/rows",
        "/architecture",
        "/architecture/diagram",
        f"/inbound-mail/{uuid.uuid4()}",
    ],
)
def test_unauthenticated_requests_redirect_to_login(client, path):
    r = client.get(path, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/login")


def test_unauthenticated_htmx_request_gets_hx_redirect(client):
    r = client.get("/inbox/rows", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 401
    assert r.headers["HX-Redirect"] == "/login"


def test_static_files_are_public(client):
    assert client.get("/static/css/tokens.css").status_code == 200
    assert client.get("/static/js/htmx.min.js").status_code == 200
    font = client.get("/static/fonts/JetBrainsMono-Regular.woff2")
    assert font.headers["content-type"] == "font/woff2"
    # the typeface ships with its licence (SIL Open Font License)
    assert "SIL OPEN FONT LICENSE" in client.get("/static/fonts/LICENSE-JetBrainsMono-OFL.txt").text


def test_login_sets_httponly_lax_session_cookie_and_audits(client, env):
    r = login(client)
    assert r.status_code == 303
    assert r.headers["location"] == "/inbox"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert env.audit.rows[-1]["actor"] == "admin"
    assert env.audit.rows[-1]["action"] == "login"
    assert client.get("/inbox").status_code == 200


def test_wrong_password_is_rejected_and_audited_without_username(client, env):
    r = login(client, password="wrong")
    assert r.status_code == 400
    assert "Sign-in failed" in r.text
    assert env.audit.rows[-1]["action"] == "login_failed"
    assert env.audit.rows[-1]["actor"] == "anonymous"
    assert client.get("/inbox", follow_redirects=False).status_code == 303


def test_login_without_csrf_token_is_rejected(client, env):
    client.get("/login")
    r = client.post(
        "/login", data={"username": "admin", "password": PASSWORD}, follow_redirects=False
    )
    assert r.status_code == 403
    assert env.audit.rows == []


def test_login_with_wrong_csrf_token_is_rejected(client):
    client.get("/login")
    r = client.post(
        "/login",
        data={"username": "admin", "password": PASSWORD, "csrf_token": "forged"},
        follow_redirects=False,
    )
    assert r.status_code == 403


def test_logout_requires_csrf_and_clears_session(client, env):
    login(client)
    assert client.post("/logout", data={}, follow_redirects=False).status_code == 403
    token = csrf_from(client.get("/inbox").text)
    r = client.post("/logout", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303
    assert env.audit.rows[-1]["action"] == "logout"
    assert client.get("/inbox", follow_redirects=False).status_code == 303


def test_login_redirects_only_to_local_next(client):
    token = csrf_from(client.get("/login?next=//evil.example/x").text)
    r = client.post(
        "/login?next=//evil.example/x",
        data={"username": "admin", "password": PASSWORD, "csrf_token": token},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/inbox"


def test_five_failed_sign_ins_throttle_the_sixth_with_a_friendly_429(client, env, monkeypatch):
    from alc import auth

    verified = []
    real_verify = auth.verify_password

    def counting_verify(password_hash, password):
        verified.append(1)
        return real_verify(password_hash, password)

    monkeypatch.setattr(auth, "verify_password", counting_verify)
    for _ in range(5):
        assert login(client, password="wrong").status_code == 400
    audited = len(env.audit.rows)
    assert audited == 5

    r = login(client, password=PASSWORD)  # even the right password waits now
    assert r.status_code == 429
    assert "Too many failed sign-ins" in r.text and "15 minutes" in r.text
    assert len(verified) == 5  # checked before hashing: no argon2 work when throttled
    for _ in range(3):
        assert login(client, password="wrong").status_code == 429
    assert len(env.audit.rows) == audited  # no audit row per throttled attempt
    assert client.get("/inbox", follow_redirects=False).status_code == 303


def test_throttle_is_per_username_case_insensitive_and_per_ip(client, env):
    for _ in range(5):
        login(client, username="Admin", password="wrong")
    assert login(client, username="ADMIN", password=PASSWORD).status_code == 429


def test_throttle_keys_are_salted_hashes_not_raw_values(client, env):
    login(client, username="Admin", password="wrong")
    keys = {key for key, _ in env.throttle.attempts}
    assert len(keys) == 2
    for key in keys:
        assert "admin" not in key.lower() and "testclient" not in key
        assert re.fullmatch(r"(user|ip):[0-9a-f]{64}", key)


def test_failures_age_out_of_the_window(client, env):

    for _ in range(5):
        login(client, password="wrong")
    env.throttle.now = lambda: datetime.now(UTC) + timedelta(minutes=16)
    assert login(client).status_code == 303


def test_successful_sign_in_clears_the_username_failures(client, env):
    for _ in range(4):
        login(client, password="wrong")
    assert login(client).status_code == 303
    user_keys = [k for k, _ in env.throttle.attempts if k.startswith("user:")]
    assert user_keys == []


async def test_password_verification_runs_in_a_thread_behind_a_semaphore(monkeypatch):
    import asyncio
    import threading
    import time

    from alc import auth

    loop_thread = threading.get_ident()
    running, peak, threads = [0], [0], set()

    def slow_verify(password_hash, password):
        threads.add(threading.get_ident())
        running[0] += 1
        peak[0] = max(peak[0], running[0])
        time.sleep(0.05)
        running[0] -= 1
        return False

    monkeypatch.setattr(auth, "verify_password", slow_verify)
    slots = asyncio.Semaphore(2)
    await asyncio.gather(*(auth.verify_password_async(None, "x", slots) for _ in range(6)))
    assert loop_thread not in threads
    assert peak[0] <= 2


def test_session_has_an_absolute_eight_hour_lifetime(client, monkeypatch):
    from alc.web import security

    start = 1_800_000_000.0
    monkeypatch.setattr(security, "now", lambda: start)
    assert login(client).status_code == 303
    for hours in (1, 4, 7.9):  # activity does not extend the lifetime
        monkeypatch.setattr(security, "now", lambda h=hours: start + h * 3600)
        assert client.get("/inbox", follow_redirects=False).status_code == 200
    monkeypatch.setattr(security, "now", lambda: start + 8 * 3600 + 1)
    r = client.get("/inbox", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")


def test_a_session_without_sign_in_time_is_not_accepted(client):
    """A signed cookie from before the absolute lifetime existed carries no login_at."""
    import base64
    import json

    from itsdangerous import TimestampSigner

    payload = base64.b64encode(json.dumps({"user": "admin"}).encode())
    cookie = TimestampSigner("test-session-secret-not-real").sign(payload).decode()
    client.cookies.set("alc_session", cookie)
    r = client.get("/inbox", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")


# --- pages ------------------------------------------------------------------


async def add_mail(env, **overrides):
    (mail_id,) = await env.mails.insert_new([fetched_mail(1, **overrides)])
    return mail_id


async def test_inbox_lists_mail_with_category_chip(client, env):
    mail_id = await add_mail(env)
    env.mails.set_category(mail_id, Category.REKLAMATION)
    login(client)
    html = client.get("/inbox").text
    assert "Bitte Abholung Container 1" in html
    assert "Erika Beispiel 1" in html
    assert "chip--peach" in html and "Reklamation" in html
    assert "90 %" in html
    assert f'href="/inbound-mail/{mail_id}"' in html
    assert 'hx-trigger="every 10s"' in html


def test_inbox_empty_state(client):
    login(client)
    assert "No Inbound Mail yet" in client.get("/inbox").text


async def test_inbox_shows_unclassified(client, env):
    await add_mail(env)
    login(client)
    assert "Unclassified" in client.get("/inbox/rows").text


async def test_mail_content_is_escaped_everywhere(client, env):
    mail_id = await add_mail(
        env,
        subject="<script>alert('s')</script>",
        sender_name="<img src=x onerror=alert(1)>",
        body_text="Hallo <b>fett</b>\n<script>alert('b')</script>",
    )
    login(client)
    for path in ("/inbox", "/inbox/rows", f"/inbound-mail/{mail_id}"):
        html = client.get(path).text
        assert "<script>alert(" not in html
        assert "<img src=x" not in html
        assert "&lt;script&gt;" in html
    detail = client.get(f"/inbound-mail/{mail_id}").text
    assert "&lt;b&gt;fett&lt;/b&gt;" in detail


async def test_mail_detail_shows_reason(client, env):
    mail_id = await add_mail(env)
    env.mails.set_category(mail_id, Category.NEW_ORDER_REQUEST)
    login(client)
    html = client.get(f"/inbound-mail/{mail_id}").text
    assert "The Sender asks for a container pickup." in html
    assert "New Order Request" in html


def test_unknown_mail_is_404(client):
    login(client)
    assert client.get(f"/inbound-mail/{uuid.uuid4()}").status_code == 404


def test_architecture_page_shows_all_components(client):
    login(client)
    html = client.get("/architecture").text
    for name in (
        "Poller",
        "Worker",
        "NATS JetStream",
        "PostgreSQL",
        "Microsoft Graph",
        "OpenAI",
        "Snowflake",
        "SendGrid",
        "Salesforce",
        "MyNature",
        "Zentek Connect",
        "Scheduler",
        "Web",
    ):
        assert name in html
    assert "Switch state not reported yet" in html  # Salesforce, before the scheduler runs
    assert 'hx-trigger="every 5s"' in html


def scene_of(html: str) -> dict:
    """The scene document a page carries in its JSON data block."""
    return json.loads(re.search(r"data-stepthrough>(.*?)</script>", html, re.S)[1])


def scene_update(html: str) -> dict:
    """The data a live refresh carries for the page's scene."""
    # htmx removes every <script> from a swapped response (allowScriptTags is off), so the
    # data travels as the text of a hidden element and the response holds no script at all
    assert "<script" not in html
    return json.loads(
        unescape(re.search(r"<div data-scene-update hidden>(.*?)</div>", html, re.S)[1])
    )


def test_architecture_fragment_is_partial(client):
    login(client)
    html = client.get("/architecture/diagram").text
    assert "<html" not in html and '<svg class="scene"' not in html
    assert "status--" in html
    # the scene is refreshed through data; the summary, the list and the strip out of band
    assert set(scene_update(html)) == {"state", "tiles"}
    for part in ("graph-summary", "component-list", "scaling"):
        assert re.search(rf'id="{part}"[^>]*hx-swap-oob="true"', html), part


def test_architecture_scene_has_a_block_per_worker_and_what_travels_on_each_line(client, env):
    env.run_two_workers()
    login(client)
    html = client.get("/architecture").text
    scene = scene_of(html)
    state = scene["state"]
    assert {"w1", "w2"} <= set(state["show"]) and "w3" not in state["show"]
    assert {c["on"]: c["text"] for c in state["callouts"]}["worker"] == "2 replicas"
    assert "Replicas: " in html and "Worker 2 of 2 ready" in html
    edges = {e["id"]: e for e in scene["edges"]}
    for edge in ("graph>poller", "nats>worker", "scheduler>salesforce", "web>kubernetes"):
        assert edge in edges, edge
    assert edges["worker>mynature"]["kind"] == "stub"
    assert state["edges"]["poller>nats"] == "active"
    assert any(p["edge"] == "poller>nats" for p in state["packets"])
    # the component list names each replica; the shapes of what travels are below the scene
    assert ">Worker 1 <small>Pod " in html and ">Worker 2 <small>Pod " in html
    assert "Microsoft Graph → Poller" in html and ">GET inbox messages<" in html
    assert "internetMessageId: string" in html
    assert "Scheduler → Salesforce" in html and ">Case on Stalled<" in html
    assert ">recorded only<" in html and ">directory refresh<" in html
    assert "What each component does" in html


def test_architecture_scene_is_one_image_with_its_content_beside_it(client, env):
    env.run_two_workers()
    login(client)
    html = client.get("/architecture").text
    assert re.search(r'<svg class="scene" data-role="scene" role="img" aria-label="ALC as', html)
    # no steps: no Replay and no Zoom, but Pause; the list beside it carries the content
    assert 'data-role="pause"' in html and 'data-role="replay"' not in html
    # on a phone the map is shown whole and small; this button enlarges it
    assert 'data-role="enlarge" aria-pressed="false"' in html and "stage__compact" in html
    assert '<aside class="content__aside" aria-label="Components">' in html
    assert html.count('<details class="disclosure">') >= 10  # keyboard-reachable shapes
    for href in ("/architecture/walkthrough", "/architecture/scaling"):
        assert f'<a class="segmented__option" href="{href}"' in html
    assert '<a class="segmented__option" href="/architecture" aria-current="true"' in html


def test_architecture_refresh_sends_data_and_never_the_picture(client, env):
    env.run_two_workers()
    login(client)
    page = client.get("/architecture").text
    assert 'hx-get="/architecture/diagram" hx-trigger="every 5s"' in page
    before = scene_update(client.get("/architecture/diagram").text)
    assert before["state"] == scene_of(page)["state"]
    assert before["tiles"]["waiting"] == 0
    env.queue = QueueDepth(3, 0)  # mail waiting: the depth, the queue's places, faster packets
    after = scene_update(client.get("/architecture/diagram").text)
    assert after["tiles"]["waiting"] == 3 and after["state"]["slots"]["nats"] == 1
    gap = {p["edge"]: p["gap"] for p in after["state"]["packets"]}
    was = {p["edge"]: p["gap"] for p in before["state"]["packets"]}
    assert gap["nats>worker"] < was["nats>worker"]
    summary = re.search(r'<p id="graph-summary"[^>]*>', client.get("/architecture/diagram").text)
    assert 'hx-swap-oob="true"' in summary[0]


def test_long_status_details_become_a_headline_and_a_human_second_line(client, env):
    now = datetime.now(UTC)
    env.status_rows = [
        StatusRow("openai", "-", "offline", "Last call failed (APIConnectionError)", now, now)
    ]
    login(client)
    html = client.get("/architecture").text
    row = html[html.index('<span class="complist__name">OpenAI') :]
    row = row[: row.index("</li>")]
    assert "<small>Last call failed</small>" in row
    assert "<small>Could not connect</small>" in row
    assert "status--offline" in row
    assert "APIConnectionError" not in html
    assert scene_of(html)["state"]["status"]["openai"] == "offline"


def test_architecture_escapes_status_details(client, env):
    now = datetime.now(UTC)
    env.status_rows = [
        StatusRow("graph", "-", "offline", "<script>alert('g')</script>", now, now),
        StatusRow("worker", "<img src=x onerror=alert(1)>", "online", "Heartbeat", now, now),
    ]
    login(client)
    for path in ("/architecture", "/architecture/diagram"):
        html = client.get(path).text
        assert "<script>alert(" not in html
        assert "<img src=x" not in html
        assert "&lt;script&gt;" in html


def test_architecture_without_status_shows_empty_state_and_fragment_is_503(client, env):
    env.components_fail = True
    login(client)
    html = client.get("/architecture").text
    assert "Component status is not available" in html
    assert "What each component does" in html
    assert client.get("/architecture/diagram").status_code == 503


def test_pages_use_no_inline_style_or_script(client, env):
    env.run_two_workers()
    login(client)
    pages = (
        "/login",
        "/inbox",
        "/architecture",
        "/architecture/diagram",
        "/architecture/walkthrough",
        "/architecture/walkthrough/live",
        "/architecture/scaling",
        "/agent",
    )
    for path in pages:
        html = client.get(path).text
        assert not re.search(r"\sstyle\s*=", html), path
        assert not re.search(r"<style", html), path
        assert not re.search(r"\son[a-z]+\s*=", html), path
        for script in re.findall(r"<script[^>]*>", html):
            # the only scripts without a source are JSON data blocks, which never run
            assert "src=" in script or 'type="application/json"' in script, path
        assert "nav/counts" in html or path == "/login" or "/" in path[1:]


def test_navigation_has_only_built_pages(client):
    login(client)
    html = client.get("/inbox").text
    nav = html[html.index("<nav") : html.index("</nav>")]
    # the folders of the tree, in order
    assert re.findall(r'<a class="tree__link" href="([^"]+)"', nav) == [
        "/inbox",
        "/inbox?view=conversations",
        "/outbox",
        "/knowledge",
        "/feedback",
        "/agent",
        "/architecture",
    ]
    # every link in the tree leads to a page this app serves
    pages = (
        "/inbox",
        "/outbox",
        "/knowledge",
        "/feedback",
        "/agent",
        "/architecture",
        "/architecture/walkthrough",
        "/architecture/scaling",
    )
    hrefs = re.findall(r'href="([^"]+)"', nav)
    assert len(hrefs) == 28
    assert all(h.split("?")[0].split("#")[0] in pages for h in hrefs), hrefs
    assert "/architecture/walkthrough" in hrefs and "/architecture/scaling" in hrefs
    for href in hrefs:
        if not href.startswith(("/feedback", "/knowledge")):  # not wired in this environment
            assert client.get(href).status_code == 200, href
    # who is signed in, and Sign out, are in the top bar
    bar = html[html.index('<header class="topbar">') : html.index("</header>")]
    assert "admin" in bar
    assert "Sign out" in bar and 'action="/logout"' in bar


def test_security_headers(client):
    r = client.get("/login")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"


def test_csp_has_no_inline_allowances(client):
    login(client)
    csp = client.get("/architecture").headers["content-security-policy"]
    directives = dict(d.strip().split(" ", 1) for d in csp.split(";"))
    assert directives["script-src"] == "'self'"
    assert directives["style-src"] == "'self'"
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    assert "nonce-" not in csp and "sha256-" not in csp


def test_pages_link_an_svg_favicon_that_is_served(client):
    html = client.get("/login").text
    assert '<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">' in html
    icon = client.get("/static/img/favicon.svg")
    assert icon.status_code == 200
    assert icon.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in icon.text and "<script" not in icon.text
    # browsers that still ask for /favicon.ico get the same icon, not a 404
    legacy = client.get("/favicon.ico", follow_redirects=False)
    assert legacy.status_code in (301, 308)
    assert legacy.headers["location"] == "/static/img/favicon.svg"


def test_htmx_is_configured_not_to_inject_inline_indicator_styles(client):
    """htmx would otherwise add a <style> element, which the CSP (style-src 'self') blocks."""
    import json

    html = client.get("/login").text
    meta = re.search(r"<meta name=\"htmx-config\" content='([^']+)'>", html)
    assert json.loads(meta[1])["includeIndicatorStyles"] is False
    css = client.get("/static/css/components.css").text
    assert ".htmx-request" in css  # the busy state comes from the stylesheet instead


# --- presentation helpers ---------------------------------------------------


def test_relative_time_reads_like_a_person_would_say_it():
    from zoneinfo import ZoneInfo

    from alc.web.app import _relative_time

    berlin = ZoneInfo("Europe/Berlin")
    now = datetime(2026, 12, 2, 14, 0, tzinfo=berlin)

    def ago(**delta):
        return _relative_time(now - timedelta(**delta), now)

    assert ago(seconds=20) == "Just now"
    assert ago(minutes=4) == "4 min ago"
    assert ago(hours=3) == "3 h ago"
    assert ago(hours=30) == "Yesterday"
    assert ago(days=3) == "3 days ago"
    assert ago(days=20) == "12.11.2026"
    assert _relative_time(None) == ""


async def test_inbox_shows_relative_and_exact_time_and_a_quiet_confidence_meter(client, env):
    mail_id = await add_mail(env)
    env.mails.set_category(mail_id, Category.NEW_ORDER_REQUEST)
    login(client)
    html = client.get("/inbox/rows").text
    assert re.search(
        r'<time class="when" datetime="[^"]+" title="\d\d\.\d\d\.\d{4} \d\d:\d\d">', html
    )
    assert 'class="when__rel"' in html and 'class="when__abs tabular"' in html
    assert '<progress class="meter__bar" max="100" value="90" aria-hidden="true">' in html
    assert f'id="mail-{mail_id}"' in html  # htmx restores keyboard focus by id after a refresh
    assert "table--fixed" in html and "table-wrap--sticky" in html


async def test_unclassified_chip_is_outlined_so_it_differs_from_neutral_categories(client, env):
    await add_mail(env)
    login(client)
    assert (
        '<span class="chip chip--neutral chip--outline">Unclassified</span>'
        in client.get("/inbox/rows").text
    )


def test_shell_has_a_skip_link_icons_and_one_main_landmark(client):
    login(client)
    html = client.get("/inbox").text
    assert '<a class="skip-link" href="#main">' in html
    assert html.count("<main") == 1 and 'id="main"' in html
    nav = html[html.index("<nav") : html.index("</nav>")]
    assert nav.count("<svg") >= 4 and nav.count('aria-hidden="true"') >= 4
    assert "<use" not in html and "http" not in nav  # icons are inline, nothing external


def test_the_walkthrough_and_the_scaling_demo_are_step_through_pages(client, env):
    env.run_two_workers()
    login(client)
    tour = client.get("/architecture/walkthrough")
    assert tour.status_code == 200
    scene = scene_of(tour.text)
    assert [s["short"] for s in scene["steps"]][:4] == ["Mailbox", "Poller", "Queue", "Workers"]
    assert len(scene["steps"]) == 13
    assert '<main class="content content--aside content--steps has-stepper"' in tour.text
    # without JavaScript every step is in the panel, with the status of the moment
    assert "The Poller reads the mail" in tour.text and "Status now" in tour.text
    refreshed = scene_update(client.get("/architecture/walkthrough/live").text)
    assert [s["key"] for s in refreshed["steps"]] == [s["key"] for s in scene["steps"]]

    demo = client.get("/architecture/scaling")
    assert demo.status_code == 200 and "Recorded sequence" in demo.text
    assert len(scene_of(demo.text)["steps"]) == 6
    assert 'id="scaling-data"' in demo.text and "/static/js/scaling-demo.js" in demo.text
    assert "hx-get" not in demo.text.split("<main", 1)[1]  # a recording does not poll
    assert client.get("/architecture/scaling/live").status_code == 404
