"""The Agent page: the Order Draft loop, live counts, and one Conversation's run."""

from __future__ import annotations

import dataclasses
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from alc.agent.inspect import AgentInspector
from alc.config import Settings
from alc.domain.orders import DraftState, Hints
from alc.web.app import create_app
from tests.fakes import FakeAgentLog
from tests.test_agent_loop import CLEAR, Harness
from tests.test_orders_domain import entry
from tests.test_web import Env, login, scene_of, scene_update

SECRET = "test-session-secret-not-real"
NOTE = "Schlüssel liegt beim Pförtner, Tor 7"


class AgentEnv:
    """The web app over a Harness: real graph runs with fake stores."""

    def __init__(self) -> None:
        self.h = Harness()
        self.env = Env()
        self.env.services.conversations = self.h.store
        self.env.services.agent = AgentInspector(FakeAgentLog(self.h.store), self.h.graph)

    def client(self, dev_tools=True):
        settings = Settings(session_secret=SECRET, dev_tools_enabled=dev_tools)
        return TestClient(
            create_app(settings=settings, services=self.env.services), base_url="http://t"
        )


@pytest.fixture
def a():
    return AgentEnv()


@pytest.fixture
def client(a):
    with a.client() as c:
        yield c


async def confirmed(a):
    await a.h.known(entry("900001"))
    conversation, _, _ = await a.h.request(dataclasses.replace(CLEAR, notes=NOTE))
    await a.h.reply(conversation, intent="confirm")
    return conversation


async def waiting(a):
    await a.h.known(entry("900001"))
    conversation, _, _ = await a.h.request(CLEAR)
    return conversation


async def handed_over(a):
    conversation, _, _ = await a.h.request(Hints(company="Unbekannt AG"))
    await a.h.reply(conversation, hints=Hints(company="Immer noch unbekannt"))
    return conversation


def test_the_agent_page_needs_a_session(client):
    response = client.get("/agent", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/login?next=/agent"
    live = client.get("/agent/live", headers={"HX-Request": "true"}, follow_redirects=False)
    assert live.status_code == 401


async def test_overview_shows_every_step_end_state_and_where_conversations_are(client, a):
    await waiting(a)
    await confirmed(a)
    login(client)
    html = client.get("/agent").text
    scene = scene_of(html)
    labels = {o["id"]: o["label"] for o in scene["objects"]}
    for label in ("Read the mail", "Find the Customer", "Wait for the Sender", "Record the order"):
        assert label in labels.values() and label in html
    for end in ("Confirmed", "Declined", "Handed to Human", "Stalled"):
        assert labels[end] == end
    assert 'href="/agent" aria-current="page"' in html  # the navigation tree
    callouts = {c["on"]: c for c in scene["state"]["callouts"]}
    assert callouts["wait"]["text"] == "1 waiting" and callouts["wait"]["pal"] == "amber"
    assert callouts["Confirmed"]["text"] == "1"
    assert scene["tileValues"]["waiting"] == 1 and scene["tileValues"]["confirmed"] == 1
    assert re.search(r'<strong class="tabular">1</strong> waiting for the Sender', html)
    assert 'hx-get="/agent/live" hx-trigger="every 5s" hx-include="#agent-since"' in html
    assert "Recent Conversations" in html and "/agent?conversation=" in html
    assert " style=" not in html  # strict CSP


async def test_a_confirmed_run_shows_its_path_steps_and_changes_but_no_mail_text(client, a):
    conversation = await confirmed(a)
    login(client)
    html = client.get(f"/agent?conversation={conversation.id}").text
    assert conversation.thread_token in html
    scene = scene_of(html)
    steps = scene["steps"]
    # the rail is the steps this Conversation took, then its end state
    run = await a.env.services.agent.run(conversation.id)
    assert [s["title"] for s in steps] == [*(s.label for s in run.steps), "Ended: Confirmed"]
    last = steps[-1]["state"]
    assert last["focus"] == ["Confirmed"] and "Confirmed" not in last["ghost"]
    assert last["edges"]["finalise>Confirmed"] == "active"
    assert last["edges"]["__start__>extract"] == "past"
    assert last["edges"]["interpret>Declined"] == "ghost"
    assert steps[0]["state"]["packets"] == [
        {"edge": "__start__>extract", "kind": "mail", "shape": "envelope"}
    ]
    facts = [dict(map(tuple, s["facts"])) for s in steps]
    assert facts[0]["Started by"] == "New Inbound Mail"
    assert any(f.get("Started by") == "Sender reply" for f in facts)
    assert any("Waited" in f for f in facts)
    for text in ("New Inbound Mail", "Sender reply", "Service point", "900001", "04.12.2026"):
        assert text in html
    # the Agent Replies of the run: which kind and whether they left, never their text
    notes = [n for s in steps for n in s.get("notes", []) if n["label"] == "Agent Reply"]
    assert [n["chip"] for n in notes] == ["sent", "sent"]
    assert "the summary, asking for a confirmation" in notes[0]["text"]
    assert NOTE not in html and "hidden (" in html
    for mail in a.h.sender.sent:
        assert mail.body not in html and mail.subject not in html
    for row in a.h.mails.rows.values():
        assert (row.subject or "§") not in html and row.body_text not in html


async def test_a_handed_over_run_says_why_in_plain_words(client, a):
    conversation = await handed_over(a)
    login(client)
    html = client.get(f"/agent?conversation={conversation.id}").text
    assert "Customer still unclear after one clarification" in html
    steps = scene_of(html)["steps"]
    assert steps[-1]["title"] == "Ended: Handed to Human" and steps[-1]["tone"] == "red"
    assert steps[-1]["note"]["label"] == "Why a person"
    assert steps[-2]["kind"] == "Hand-over"
    assert steps[-2]["notes"][0]["text"] == "Customer still unclear after one clarification"


async def test_a_purged_or_unknown_conversation_is_explained(client, a):
    await waiting(a)
    login(client)
    for value in (str(uuid.uuid4()), "not-an-id"):
        response = client.get(f"/agent?conversation={value}")
        assert response.status_code == 404
        assert "no longer available" in response.text
        assert "Read the mail" in response.text  # the overview is still there


async def test_a_conversation_without_any_history_still_opens(client, a):
    conversation = await waiting(a)
    a.h.store.steps.clear()
    a.env.services.agent = AgentInspector(FakeAgentLog(a.h.store), None)
    login(client)
    html = client.get(f"/agent?conversation={conversation.id}").text
    assert "No step history" in html


async def test_live_refresh_sends_counts_and_one_packet_per_move_as_data(client, a):
    await waiting(a)
    login(client)
    since = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    html = client.get("/agent/live", params={"since": since}).text
    assert "<svg" not in html and "<html" not in html
    assert 'id="agent-summary"' in html and 'hx-swap-oob="true"' in html
    assert re.search(r'<input type="hidden" id="agent-since"[^>]*hx-swap-oob="true"', html)
    update = scene_update(html)
    assert set(update) == {"state", "tiles", "once"}
    assert update["tiles"]["waiting"] == 1
    assert {"edge": "extract>resolve", "kind": "read", "shape": "dot"} in update["once"]
    assert update["once"][-1] == {"edge": "confirm>wait", "kind": "read", "shape": "dot"}
    quiet = client.get("/agent/live", params={"since": datetime.now(UTC).isoformat()}).text
    assert scene_update(quiet)["once"] == []


async def test_live_refresh_of_a_run_sends_its_steps_as_data(client, a):
    conversation = await waiting(a)
    login(client)
    page = client.get("/agent", params={"conversation": str(conversation.id)}).text
    before = scene_of(page)["steps"]
    html = client.get("/agent/live", params={"conversation": str(conversation.id)}).text
    assert re.search(r'id="agent-run"[^>]*hx-swap-oob="true"', html)
    assert [s["key"] for s in scene_update(html)["steps"]] == [s["key"] for s in before]
    assert before[-1]["title"] == "Wait for the Sender" and before[-1]["kind"] == "Waiting point"
    # the run goes on: the next refresh brings more steps, the earlier ones keep their keys
    await a.h.reply(conversation, intent="confirm")
    grown = scene_update(
        client.get("/agent/live", params={"conversation": str(conversation.id)}).text
    )["steps"]
    assert len(grown) > len(before)
    assert [s["key"] for s in grown][: len(before)] == [s["key"] for s in before]
    gone = client.get("/agent/live", params={"conversation": str(uuid.uuid4())})
    assert gone.status_code == 404


def test_without_the_agent_service_the_page_says_so():
    env = Env()
    settings = Settings(session_secret=SECRET)
    with TestClient(create_app(settings=settings, services=env.services), base_url="http://t") as c:
        login(c)
        html = c.get("/agent").text
    assert "Read the mail" in html  # the picture comes from the code
    assert "not available" in html


async def test_the_conversation_page_links_to_its_run_and_says_why_it_was_handed_over(client, a):
    conversation = await handed_over(a)
    login(client)
    html = client.get(f"/conversations/{conversation.id}").text
    assert f'href="/agent?conversation={conversation.id}"' in html
    assert "See how the agent handled this" in html
    assert "Customer still unclear after one clarification" in html
    assert DraftState.HANDED_TO_HUMAN.value in html


async def test_a_run_shows_tokens_cost_and_knowledge_per_step_and_a_total(client, a):
    from decimal import Decimal

    from alc.agent.inspect import KnowledgeUsed, StepUsage

    conversation = await confirmed(a)
    log = a.env.services.agent._log
    extract = next(
        s["step_key"] for s in a.h.store.steps if s["node"] == "extract" and s["outcome"] == "done"
    )
    log.usage[conversation.id] = {extract: StepUsage(1834, Decimal("0.006120"), 1)}
    log.totals[conversation.id] = StepUsage(2950, Decimal("0.009870"), 3)
    log.knowledge[conversation.id] = {extract: [KnowledgeUsed("Tor 7 heißt Hof B", 3)]}
    login(client)
    html = client.get(f"/agent?conversation={conversation.id}").text
    assert "1,834 tokens" in html and "$0.0061" in html
    assert "Tor 7 heißt Hof B" in html and "v3" in html
    assert re.search(r"chip--lilac tabular\">≈ \$0\.0099 · 2,950 tokens · 3 calls", html)
    steps = scene_of(html)["steps"]
    first = dict(map(tuple, steps[0]["facts"]))
    assert first["Model"] == "1,834 tokens · ≈ $0.0061"
    assert first["Knowledge"] == "Tor 7 heißt Hof B v3"
    assert steps[0]["tiles"]["tokens"] == 1834 and steps[-1]["tiles"]["tokens"] == 1834
    assert dict(map(tuple, steps[-1]["facts"]))["Model"].startswith("2,950 tokens")
    assert " style=" not in html


async def test_a_run_without_recorded_usage_shows_no_cost(client, a):
    conversation = await confirmed(a)
    login(client)
    html = client.get(f"/agent?conversation={conversation.id}").text
    assert "Language-model cost" not in html and not re.search(r"\d tokens", html)


async def test_a_stalled_run_shows_the_timer_transition_and_its_markers(client, a):
    from alc.domain.timers import TimerPolicy
    from alc.timers import Timers
    from tests.fakes import FakeCaseCreator

    conversation = await waiting(a)
    now = [datetime.now(UTC)]
    timers = Timers(
        store=a.h.store,
        sender=a.h.sender,
        cases=FakeCaseCreator(enabled=False),
        policy=TimerPolicy(),
        clock=lambda: now[0],
    )
    assert await a.h.store.skip_time(conversation.id, 3, "admin") == "skipped"
    await timers.run_once()
    assert await a.h.store.skip_time(conversation.id, 4, "admin") == "skipped"
    await timers.run_once()
    assert (await a.h.store.draft(conversation.id)).state == DraftState.STALLED
    login(client)
    html = client.get(f"/agent?conversation={conversation.id}").text
    assert "Ended: Stalled" in html
    steps = scene_of(html)["steps"]
    assert steps[-1]["state"]["edges"]["wait>Stalled"] == "active"
    because = dict(map(tuple, steps[-1]["facts"]))["Because"]
    assert because == "no answer for 7 days (the scheduler's timer pass, no mail needed)"
    wait = steps[-2]
    assert wait["title"] == "Wait for the Sender"
    assert "skipped, simulated" in dict(map(tuple, wait["facts"]))["Waited"]
    assert [n["label"] for n in wait["notes"] if n.get("simulated")] == ["Skip time", "Skip time"]
    for text in (
        "Reminder sent to the Sender",
        "Stalled: the Sender did not answer",
        "Salesforce Case recorded (Stubbed, not sent)",
        "Skipped 3 days (simulated)",
        "Skipped 4 days (simulated)",
    ):
        assert text in html, text
    assert html.count('class="note tone-amber"') >= 3
    assert " style=" not in html


class _FeedbackCases:
    def __init__(self, cases=()):
        self.cases = list(cases)

    async def cases_for_conversation(self, conversation_id):
        return [c for c in self.cases if c.conversation_id == conversation_id]


async def test_a_run_links_mark_as_incorrect_and_shows_its_feedback_cases(client, a):
    from types import SimpleNamespace

    from alc.domain.feedback import CaseStatus

    conversation = await confirmed(a)
    case = SimpleNamespace(
        id=uuid.uuid4(), short_id="abcd1234", status=CaseStatus.OPEN,
        conversation_id=conversation.id,
    )  # fmt: skip
    a.env.services.feedback = _FeedbackCases()
    login(client)
    html = client.get(f"/agent?conversation={conversation.id}").text
    assert f'href="/conversations/{conversation.id}/feedback"' in html
    assert "Mark as incorrect" in html and "No Feedback Case" in html

    a.env.services.feedback = _FeedbackCases([case])
    html = client.get(f"/agent?conversation={conversation.id}").text
    assert f'href="/feedback/cases/{case.id}"' in html and "abcd1234" in html
    assert "Feedback Case" in html


# --- only directory values and fixed vocabularies reach the page (A1, A7) -------------------

MARK = "MARK Herr Max Mustermann 0171-5550000"
MARK_PARTS = ("MARK", "Mustermann", "0171-5550000")
FREE_TEXT = (
    "company",
    "street",
    "postcode",
    "city",
    "site_name",
    "container",
    "waste_type",
    "notes",
    "action",
    "requested_date",
    "quantity",
)


def marked(**values) -> Hints:
    """Every field the extraction fills, carrying a name and a phone number."""
    text = {f: f"{MARK} {f}" for f in FREE_TEXT}
    return Hints(**{**text, "order_numbers": [f"{MARK} order"], **values})


async def test_no_mail_free_text_reaches_the_agent_page(client, a):
    await a.h.known(entry("900001"))
    # resolved to a directory service point; every other field carries the marker
    resolved = marked(
        company=CLEAR.company,
        street=CLEAR.street,
        postcode=CLEAR.postcode,
        city=CLEAR.city,
        action="tauschen",
        requested_date=CLEAR.requested_date,
        container=CLEAR.container,
        waste_type=None,
    )
    confirmed, _, _ = await a.h.request(resolved)
    await a.h.reply(confirmed, hints=marked(), intent="change")
    unresolved, _, _ = await a.h.request(marked())  # nothing in the directory matches
    await a.h.reply(unresolved, hints=marked())
    login(client)
    since = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    pages = {"/agent": client.get("/agent").text}
    for conversation in (confirmed, unresolved):
        cid = str(conversation.id)
        run = client.get("/agent", params={"conversation": cid})
        live = client.get("/agent/live", params={"conversation": cid, "since": since})
        assert run.status_code == 200 and live.status_code in (200, 286)
        assert "Extracted container" in run.text and "hidden (" in run.text
        pages[f"run {cid}"], pages[f"live {cid}"] = run.text, live.text
    for where, html in pages.items():
        for part in MARK_PARTS:
            assert part not in html, f"{part!r} from the mail reached {where}"
    run = await a.env.services.agent.run(confirmed.id)
    changed = {c.field: c.new for s in run.steps for c in s.changes}
    assert changed["Customer"] == "Beispiel Bau GmbH (1000001)"  # directory values stay
    assert changed["Service point"] == "900001"
    assert changed["Action"] == "Exchange the container"  # the fixed vocabulary stays
    hidden = f"hidden ({len(MARK + ' container')} characters)"
    assert any(c.new == hidden for s in run.steps for c in s.changes)


# --- the run view: gaps, polling, history cap (review finding 14) ---------------------------


async def test_a_missing_step_log_row_shows_a_gap_and_does_not_shift_the_timeline(a):
    await a.h.known(entry("900001"))
    conversation, _, _ = await a.h.request(CLEAR)
    await a.h.reply(conversation, hints=Hints(requested_date="2026-12-11"), intent="change")
    full = await a.env.services.agent.run(conversation.id)
    first = next(r for r in a.h.store.steps if r["node"] == "extract")
    a.h.store.steps.remove(first)

    run = await a.env.services.agent.run(conversation.id)

    assert [s.node for s in run.steps] == [s.node for s in full.steps]
    assert [i for i, s in enumerate(run.steps) if s.gap] == [0]  # only the missing one
    later = [s for s in run.steps if s.node == "extract"][1]
    assert later.step_key == [s for s in full.steps if s.node == "extract"][1].step_key
    assert not any(s.gap for s in full.steps)


async def test_the_gap_is_visible_on_the_page(client, a):
    await a.h.known(entry("900001"))
    conversation, _, _ = await a.h.request(CLEAR)
    a.h.store.steps.remove(next(r for r in a.h.store.steps if r["node"] == "collect"))
    login(client)
    html = client.get("/agent", params={"conversation": str(conversation.id)}).text
    assert "Step log row missing" in html


async def test_polling_stops_once_the_conversation_has_ended(client, a):
    ended = await confirmed(a)
    open_one, _, _ = await a.h.request(CLEAR)
    login(client)
    since = (datetime.now(UTC) - timedelta(hours=1)).isoformat()

    page = client.get("/agent", params={"conversation": str(ended.id)}).text
    assert "data-final" in page and 'hx-trigger="every 5s"' not in page
    live = client.get("/agent/live", params={"conversation": str(ended.id), "since": since})
    assert live.status_code == 286  # htmx stops polling

    page = client.get("/agent", params={"conversation": str(open_one.id)}).text
    assert "data-final" not in page and 'hx-trigger="every 5s"' in page
    live = client.get("/agent/live", params={"conversation": str(open_one.id), "since": since})
    assert live.status_code == 200


async def test_the_checkpoint_history_read_is_capped(a, monkeypatch):
    import alc.agent.inspect as inspect

    conversation = await confirmed(a)
    monkeypatch.setattr(inspect, "HISTORY_LIMIT", 3)
    run = await a.env.services.agent.run(conversation.id)
    assert run.history_cut and len(run.steps) <= 3
