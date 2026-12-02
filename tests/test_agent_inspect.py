"""How one Conversation's run is told on the Agent page: steps, triggers, waits and what
changed, built from checkpoint history and the step log, never showing mail text."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import timedelta

from langgraph.graph import START

from alc.agent.inspect import (
    AgentInspector,
    ConversationRef,
    StepRecord,
    build_run,
    draft_changes,
    position,
    thread_config,
)
from alc.domain.orders import DraftState, Hints
from tests.fakes import BASE_TIME
from tests.test_agent_loop import CLEAR, Harness
from tests.test_orders_domain import entry

SECRET_NOTE = "Bitte hinten am Tor 7 abstellen, Code 4711"


def ref(conversation, draft) -> ConversationRef:
    return ConversationRef(
        id=conversation.id,
        thread_token=conversation.thread_token,
        state=draft.state,
        last_activity_at=BASE_TIME,
        handed_over_reason=draft.handed_over_reason,
    )


def records(h: Harness) -> list[StepRecord]:
    return [
        StepRecord(**{k: v for k, v in s.items() if k != "id"}, id=s["id"]) for s in h.store.steps
    ]


async def history(h: Harness, conversation) -> list:
    out = [s async for s in h.graph.aget_state_history(thread_config(conversation.id))]
    out.reverse()
    return out


def all_text(run) -> str:
    parts = []
    for s in run.steps:
        parts += [s.label, s.trigger or ""]
        for c in s.changes:
            parts += [c.field, c.old or "", c.new or ""]
    return " ".join(parts)


async def confirmed_run():
    h = Harness()
    await h.known(entry("900001"))
    hints = dataclasses.replace(CLEAR, notes=SECRET_NOTE)
    conversation, _, _ = await h.request(hints)
    await h.reply(conversation, intent="confirm")
    draft = await h.store.draft(conversation.id)
    return h, conversation, draft


async def test_a_confirmed_run_from_checkpoints_and_step_log():
    h, conversation, draft = await confirmed_run()
    run = build_run(ref(conversation, draft), await history(h, conversation), records(h), BASE_TIME)
    assert run.source == "checkpoints"
    assert [s.node for s in run.steps] == [
        "extract",
        "resolve",
        "collect",
        "confirm",
        "wait",
        "interpret",
        "finalise",
    ]
    assert run.steps[0].trigger == "New Inbound Mail"
    # the Sender's reply ends the wait and starts the next run
    assert run.steps[4].trigger == "Sender reply" and run.steps[5].trigger is None
    assert run.steps[4].waited is not None and not run.steps[4].waiting_now
    assert run.current == "Confirmed"
    assert (START, "extract") in run.path and ("finalise", "Confirmed") in run.path
    assert "Confirmed" in run.visited and "Handed to Human" not in run.visited

    changed = {c.field: c.new for s in run.steps for c in s.changes}
    assert changed["Customer"].endswith("(1000001)")
    assert changed["Service point"] == "900001"
    assert changed["Requested date"] == "04.12.2026"
    assert changed["Draft State"] == "Confirmed"
    assert changed["Candidates found"] == "1"
    assert changed["Notes"].startswith("hidden (")
    assert changed["Extracted notes"] == f"hidden ({len(SECRET_NOTE)} characters)"
    assert changed["Extracted street"].startswith("hidden (")
    text = all_text(run)
    # directory values (Location address) are shown; text from the mail is not
    assert SECRET_NOTE not in text
    for body in (m.body for m in h.sender.sent):
        assert body not in text


async def test_a_run_from_the_step_log_alone_shows_waits_and_triggers():
    h, conversation, draft = await confirmed_run()
    run = build_run(ref(conversation, draft), [], records(h), BASE_TIME + timedelta(hours=1))
    assert run.source == "step log"
    assert [s.node for s in run.steps][-3:] == ["wait", "interpret", "finalise"]
    wait = next(s for s in run.steps if s.node == "wait")
    assert wait.trigger == "Sender reply" and wait.waited is not None
    assert run.steps[0].trigger == "New Inbound Mail"


async def test_a_parked_run_waits_now():
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    draft = await h.store.draft(conversation.id)
    later = BASE_TIME + timedelta(days=2)
    for hist in (await history(h, conversation), []):
        run = build_run(ref(conversation, draft), hist, records(h), later)
        assert run.current == "wait"
        assert run.steps[-1].node == "wait" and run.steps[-1].waiting_now
        assert run.steps[-1].waited and run.steps[-1].waited > timedelta(0)


async def test_a_handed_over_run_says_why():
    h = Harness()
    conversation, _, _ = await h.request(Hints(company="Unbekannt AG"))
    await h.reply(conversation, hints=Hints(company="Immer noch unbekannt"))
    draft = await h.store.draft(conversation.id)
    run = build_run(ref(conversation, draft), await history(h, conversation), records(h), BASE_TIME)
    assert run.current == "Handed to Human"
    assert run.hand_over == "Customer still unclear after one clarification"
    assert ("resolve", "Handed to Human") in run.path


def test_a_purged_or_old_conversation_has_no_steps():
    conversation = ConversationRef(uuid.uuid4(), "ALC-X", DraftState.CONFIRMED, BASE_TIME)
    run = build_run(conversation, [], [], BASE_TIME)
    assert run.source == "none" and run.steps == () and run.path == ()
    assert run.current == "Confirmed"


def test_position_follows_the_last_step():
    c = ConversationRef(uuid.uuid4(), "ALC-X", DraftState.COLLECTING_DETAILS, BASE_TIME)
    step = StepRecord(
        c.id, uuid.uuid4(), "collect", "done", "confirm", "new_mail", BASE_TIME, BASE_TIME, {}
    )
    assert position(c, step) == "confirm"
    parked = StepRecord(c.id, uuid.uuid4(), "wait", "parked", None, "x", BASE_TIME, BASE_TIME, {})
    assert position(c, parked) == "wait"
    done = ConversationRef(c.id, "ALC-X", DraftState.DECLINED, BASE_TIME)
    assert position(done, step) == "Declined"


def test_draft_changes_show_structured_values_only():
    before = {"state": "Collecting Details", "notes_length": 0}
    after = {
        "state": "Awaiting Confirmation",
        "action": "tauschen",
        "notes_length": 12,
        "location_name": "Baustelle",
        "location_address": "Weg 1, 12345 Ort",
    }
    changes = {c.field: (c.old, c.new) for c in draft_changes(before, after)}
    assert changes["Draft State"] == ("Collecting Details", "Awaiting Confirmation")
    assert changes["Action"] == (None, "Exchange the container")
    assert changes["Notes"] == (None, "hidden (12 characters)")
    assert changes["Location"] == (None, "Baustelle, Weg 1, 12345 Ort")


class FakeLog:
    def __init__(self, conversation, steps):
        self.c, self.s = conversation, steps

    async def conversation(self, conversation_id):
        return self.c if conversation_id == self.c.id else None

    async def steps(self, conversation_id):
        return self.s

    async def end_state_counts(self):
        return {"Confirmed": 3}

    async def active(self):
        return [(self.c, self.s[-1] if self.s else None)]

    async def finished_since(self, since):
        return [s for s in self.s if s.finished_at > since]

    async def recent(self, limit):
        return [self.c]


async def test_the_inspector_counts_and_reads_runs():
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    draft = await h.store.draft(conversation.id)
    inspector = AgentInspector(FakeLog(ref(conversation, draft), records(h)), h.graph)
    activity = await inspector.activity()
    assert activity.counts == {"Confirmed": 3, "wait": 1}
    assert activity.waiting == 1 and activity.active == 1
    moves = await inspector.moves(BASE_TIME - timedelta(days=1))
    assert ("extract", "resolve") in moves
    run = await inspector.run(conversation.id)
    assert run is not None and run.source == "checkpoints" and run.current == "wait"
    assert await inspector.run(uuid.uuid4()) is None


async def test_the_inspector_survives_a_broken_checkpointer():
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    draft = await h.store.draft(conversation.id)

    class Broken:
        def aget_state_history(self, config):
            raise RuntimeError("database gone")

    inspector = AgentInspector(FakeLog(ref(conversation, draft), records(h)), Broken())
    run = await inspector.run(conversation.id)
    assert run is not None and run.source == "step log"


async def test_an_old_hand_over_without_a_reason_is_explained_from_its_path():
    h = Harness()
    conversation, _, _ = await h.request(Hints(company="Unbekannt AG"))
    await h.reply(conversation, hints=Hints(company="Immer noch unbekannt"))
    draft = dataclasses.replace(await h.store.draft(conversation.id), handed_over_reason=None)
    run = build_run(ref(conversation, draft), await history(h, conversation), [], BASE_TIME)
    assert run.source == "checkpoints"
    assert run.hand_over == (
        "Customer still unclear after one clarification (from the path; not recorded)"
    )
    triggers = [(s.node, s.trigger) for s in run.steps if s.trigger]
    assert triggers == [("extract", "New Inbound Mail"), ("wait", "Sender reply")]
