"""The shell every page shares: top bar, navigation tree with counts, search palette, the
optional context panel, and the developer page that proves the scene kit runs in it."""

import json
import re
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from alc.agent.inspect import ConversationRef
from alc.config import Settings
from alc.domain.orders import DraftState
from alc.web.app import CSP, create_app
from tests.test_web import Env, csrf_from, login
from tests.test_web_conversations import conversation

COUNTS = {
    "inbox.all": 14,
    "inbox.needs-person": 3,
    "inbox.waiting": 0,
    "inbox.confirmed": 2,
    "conversations.all": 9,
    "conversations.awaiting-confirmation": 1,
    "outbox.all": 10,
    "knowledge.proposals": 2,
}


class Agent:
    """Stands in for alc.agent.inspect.AgentInspector where the palette reads it."""

    def __init__(self):
        self.fail = False
        self.refs = [
            ConversationRef(
                uuid.uuid4(), "ALC-7F3K9Q2M8XWD", DraftState.CONFIRMED, datetime.now(UTC)
            ),
            ConversationRef(
                uuid.uuid4(), "ALC-4HT2M9PLQ6ZC", DraftState.STALLED, datetime.now(UTC)
            ),
        ]

    async def recent(self, limit=20):
        if self.fail:
            raise RuntimeError("log unavailable")
        return self.refs[:limit]


@pytest.fixture
def env():
    env = Env()
    env.count_calls = 0

    async def counts():
        env.count_calls += 1
        return dict(COUNTS)

    env.services.nav_counts = counts
    env.services.agent = None
    return env


def make_client(env, **settings):
    app = create_app(
        settings=Settings(session_secret="test-session-secret-not-real", **settings),
        services=env.services,
    )
    return TestClient(app, base_url="http://testserver")


@pytest.fixture
def client(env):
    with make_client(env) as c:
        yield c


def tree(html: str) -> str:
    return html[html.index("<nav") : html.index("</nav>")]


def test_the_tree_lists_every_section_with_its_children(client):
    login(client)
    nav = tree(client.get("/outbox").text)
    assert 'aria-label="Main"' in nav
    assert re.findall(r'<span class="tree__label">([^<]+)</span>', nav) == [
        "Inbox",
        "All",
        "Needs a person",
        "Waiting for Sender",
        "Confirmed",
        "Conversations",
        "Resolving Customer",
        "Collecting Details",
        "Awaiting Confirmation",
        "Confirmed",
        "Declined",
        "Stalled",
        "Handed to Human",
        "Outbox",
        "Outbound Requests",
        "Agent Replies",
        "Knowledge",
        "Knowledge Entries",
        "Knowledge Proposals",
        "Feedback",
        "Feedback Cases",
        "Benchmark",
        "Agent",
        "Order Draft loop",
        "Architecture",
        "Live",
        "Walkthrough",
        "Scaling demo",
    ]
    # the folder of the page being shown is open and marked; the others are closed
    assert nav.count('aria-current="page"') == 1
    assert re.search(r'<a class="tree__link" href="/outbox" aria-current="page"', nav)
    assert re.search(r'<ul class="tree__items" id="tree-outbox">', nav)
    assert re.search(r'<ul class="tree__items" id="tree-inbox" hidden>', nav)
    # every folder toggle names what it shows and which list it controls
    assert nav.count('class="tree__toggle"') == 7
    assert (
        'aria-expanded="true" aria-controls="tree-outbox" aria-label="Outbox: show or hide"' in nav
    )


@pytest.mark.parametrize(
    "path, current",
    [
        ("/inbox", "/inbox"),
        ("/inbox?view=needs-person", "/inbox?view=needs-person"),
        ("/inbox?view=state-stalled", "/inbox?view=state-stalled"),
        ("/inbox?view=conversations", "/inbox?view=conversations"),
        ("/knowledge?tab=proposals", "/knowledge?tab=proposals"),
        ("/agent", "/agent"),
        ("/architecture", "/architecture"),
    ],
)
def test_the_tree_marks_the_current_page(client, env, path, current):
    env.services.knowledge = None
    login(client)
    r = client.get(path)
    if r.status_code == 404:  # Knowledge is not wired in this environment
        pytest.skip("page not available here")
    nav = tree(r.text)
    assert re.findall(r'href="([^"]+)" aria-current="page"', nav) == [current.replace("&", "&amp;")]


async def test_a_conversation_page_opens_the_conversations_folder(client, env):
    conv, _ = await conversation(env, DraftState.CONFIRMED)
    login(client)
    nav = tree(client.get(f"/conversations/{conv.id}").text)
    assert '<a class="tree__link" href="/inbox?view=conversations" aria-current="page"' in nav
    assert '<ul class="tree__items" id="tree-conversations">' in nav


def test_a_page_never_waits_for_counts_and_the_tree_fetches_them(client, env):
    login(client)
    html = client.get("/outbox").text
    assert env.count_calls == 0  # the page was rendered from the (still empty) cache
    assert '<span class="tree__count" id="nc-g-inbox"></span>' in html
    assert 'hx-get="/nav/counts" hx-trigger="load, every 20s"' in html
    fragment = client.get("/nav/counts")
    assert fragment.status_code == 200 and env.count_calls == 1
    assert '<span class="tree__count" id="nc-g-inbox" hx-swap-oob="true">14</span>' in fragment.text
    assert (
        '<span class="tree__count" id="nc-inbox-needs-person" hx-swap-oob="true">3</span>'
        in fragment.text
    )
    assert (
        '<span class="tree__count" id="nc-inbox-waiting" hx-swap-oob="true">0</span>'
        in fragment.text
    )
    # a count that is not known stays empty rather than showing a wrong number
    assert (
        '<span class="tree__count" id="nc-state-stalled" hx-swap-oob="true"></span>'
        in fragment.text
    )
    # numbers only: no link, no script, nothing but count spans
    assert set(re.findall(r"<(\w+)", fragment.text)) == {"span"}
    # the next page shows the cached counts at once, without another query
    assert '<span class="tree__count" id="nc-g-inbox">14</span>' in client.get("/outbox").text
    client.get("/nav/counts")
    assert env.count_calls == 1  # cached for a few seconds


def test_counts_need_a_session_and_survive_a_failing_store(client, env):
    assert client.get("/nav/counts", follow_redirects=False).status_code == 303
    r = client.get("/nav/counts", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 401 and r.headers["HX-Redirect"] == "/login"

    async def broken():
        raise RuntimeError("database down")

    env.services.nav_counts = broken
    login(client)
    r = client.get("/nav/counts")
    assert r.status_code == 200 and "nc-g-inbox" in r.text
    assert client.get("/inbox").status_code == 200


def test_without_a_counts_provider_the_tree_still_renders(client, env):
    env.services.nav_counts = None
    login(client)
    assert 'id="nc-g-inbox"></span>' in client.get("/inbox").text
    assert client.get("/nav/counts").status_code == 200


def test_the_inbox_filters_show_counts(client):
    login(client)
    html = client.get("/inbox").text
    assert 'aria-current="true">All <span class="pill__count tabular">14</span></a>' in html
    assert 'Needs a person <span class="pill__count tabular">3</span>' in html


async def test_the_inbox_can_show_one_draft_state(client, env):
    await conversation(env, DraftState.HANDED_TO_HUMAN, n=1, subject="Erste Anfrage")
    await conversation(env, DraftState.CONFIRMED, n=2, subject="Zweite Anfrage")
    mail = await env.mails.insert_new([__import__("tests.fakes", fromlist=["x"]).fetched_mail(3)])
    assert mail
    login(client)
    handed = client.get("/inbox?view=state-handed-to-human").text
    assert "Erste Anfrage" in handed and "Zweite Anfrage" not in handed
    # the chosen Draft State is one more filter, marked as the current one
    assert re.search(r'view=state-handed-to-human" aria-current="true">Handed to Human', handed)
    assert "state-handed-to-human" in client.get("/inbox").text.split("</nav>")[0]
    in_conversation = client.get("/inbox/rows?view=conversations").text
    assert "Erste Anfrage" in in_conversation and "Zweite Anfrage" in in_conversation
    assert "Bitte Abholung Container 3" not in in_conversation
    # an unknown view falls back to All
    assert "Bitte Abholung Container 3" in client.get("/inbox/rows?view=state-nonsense").text


def test_the_top_bar_has_the_search_and_the_palette_is_a_dialog(client):
    login(client)
    html = client.get("/inbox").text
    assert '<body data-search="/search.json">' in html
    assert 'id="search-open" aria-haspopup="dialog"' in html
    assert '<div class="palette" id="palette" role="dialog" aria-modal="true"' in html
    assert 'aria-label="Search" hidden>' in html
    assert 'role="listbox"' in html
    # signed out there is nothing to search and no tree counts to fetch
    client.post("/logout", data={"csrf_token": csrf_from(html)})
    page = client.get("/login").text
    assert "palette" not in page and "data-search" not in page and "nav/counts" not in page


def test_search_lists_pages_and_recent_conversations_without_mail_content(client, env):
    assert client.get("/search.json", follow_redirects=False).status_code == 303
    env.services.agent = Agent()
    login(client)
    r = client.get("/search.json")
    assert r.headers["content-type"].startswith("application/json")
    assert r.headers["Cache-Control"] == "no-store"
    entries = r.json()["entries"]
    assert {e["group"] for e in entries} == {"Pages", "Conversations"}
    assert all(set(e) == {"title", "sub", "href", "group"} for e in entries)
    assert all(e["href"].startswith("/") and not e["href"].startswith("//") for e in entries)
    found = [e for e in entries if e["group"] == "Conversations"]
    assert [e["title"] for e in found] == ["ALC-7F3K9Q2M8XWD", "ALC-4HT2M9PLQ6ZC"]
    assert found[1]["sub"] == "Conversation · Stalled"
    assert found[0]["href"] == f"/conversations/{env.services.agent.refs[0].id}"
    # the pages are still listed when Conversations cannot be read
    env.services.agent.fail = True
    assert {e["group"] for e in client.get("/search.json").json()["entries"]} == {"Pages"}


def test_a_page_without_an_aside_has_no_context_panel(client):
    login(client)
    html = client.get("/inbox").text
    assert '<main class="content" id="main" tabindex="-1">' in html
    assert "content__aside" not in html and "content__main" not in html


def test_the_scene_demo_is_a_developer_page(env):
    with make_client(env) as off:
        login(off)
        assert off.get("/dev/scene").status_code == 404
        assert "/dev/scene" not in off.get("/inbox").text
    with make_client(env, dev_tools_enabled=True) as on:
        assert on.get("/dev/scene", follow_redirects=False).status_code == 303
        login(on)
        r = on.get("/dev/scene")
        assert r.status_code == 200 and r.headers["Content-Security-Policy"] == CSP
        html = r.text
        assert 'href="/dev/scene" aria-current="page"' in tree(html)
        # the three-column layout: stage in the middle, the step panel on the right
        assert '<main class="content content--aside content--steps has-stepper"' in html
        assert '<aside class="content__aside" aria-label="Current step">' in html
        assert (
            'class="scene" data-role="scene" role="img" aria-label="A synthetic isometric map'
            in html
        )
        for part in (
            "stage",
            "tiles",
            "rail",
            "panel",
            "back",
            "next",
            "replay",
            "pause",
            "overview",
        ):
            assert f'data-role="{part}"' in html, part
        # no inline style, no inline handler, and the only script without a src is the data block
        assert not re.search(r"\sstyle\s*=", html) and "<style" not in html
        assert not re.search(r"\son[a-z]+\s*=", html)
        blocks = [s for s in re.findall(r"<script[^>]*>", html) if "src=" not in s]
        assert blocks == ['<script type="application/json" id="scene-data" data-stepthrough>']
        for src in ("scene-core.js", "scene.js", "stepthrough.js"):
            assert f'<script src="/static/js/{src}" defer></script>' in html
            assert on.get(f"/static/js/{src}").status_code == 200
        island = re.search(r"data-stepthrough>(.*?)</script>", html, re.S)[1]
        assert "<" not in island and ">" not in island and "&" not in island
        doc = json.loads(island)
        assert doc["version"] == 1 and len(doc["steps"]) == 7
        # without JavaScript the steps are still readable in the panel
        assert "A mail arrives" in html and "A person looks" in html
        assert "Step 7 / 7" in html


def test_an_unknown_address_is_a_page_for_a_signed_in_person_only(client):
    # not signed in: nothing of the shell is shown
    anonymous = client.get("/no-such-page")
    assert anonymous.status_code == 404 and "<nav" not in anonymous.text
    login(client)
    r = client.get("/no-such-page")
    assert r.status_code == 404 and "Page not found" in r.text and 'aria-label="Main"' in r.text
    assert r.headers["content-security-policy"] == CSP
    # the API and htmx requests keep the plain answer
    assert client.get("/api/no-such-thing").json() == {"detail": "Not Found"}
    assert "<nav" not in client.get("/no-such-page", headers={"HX-Request": "true"}).text
