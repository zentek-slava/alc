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
    hints = dataclasses.replace(CLEAR, site_name=SECRET_NOTE)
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
    assert "Notes" not in changed  # notes are not kept on the Order Draft (review 12)
    assert changed["Extracted site name"] == f"hidden ({len(SECRET_NOTE)} characters)"
    assert "Extracted notes" not in changed  # no longer extracted (review O1)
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


def test_only_directory_values_and_fixed_vocabularies_are_shown():
    from alc.agent.inspect import state_changes
    from tests.test_web_agent import FREE_TEXT
    from tests.test_web_agent import MARK as mark

    hints = dict.fromkeys(FREE_TEXT, mark)
    changes = {c.field: c.new for c in state_changes({}, {"hints": hints})}
    assert mark not in " ".join(str(v) for v in changes.values())
    assert all(v == f"hidden ({len(mark)} characters)" for v in changes.values())
    good = {"action": "leeren", "requested_date": "2026-12-04", "quantity": 2}
    shown = {c.field: c.new for c in state_changes({}, {"hints": good})}
    assert shown == {
        "Extracted action": "Empty the container",
        "Extracted date": "04.12.2026",
        "Extracted quantity": "2",
    }
    snap = {"action": mark, "quantity": mark, "requested_date": mark, "container": "AM 10"}
    drafted = {c.field: c.new for c in draft_changes(None, snap)}
    assert drafted["Action"] == drafted["Quantity"] == f"hidden ({len(mark)} characters)"
    assert drafted["Requested date"] == f"hidden ({len(mark)} characters)"
    assert drafted["Container"] == "AM 10"  # the service point's, from the directory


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

    async def events(self, conversation_id):
        return []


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


# --- the scheduler's timer pass in a run ---------------------------------------------------


async def stalled_run(switch_on=False):
    """A summary sent and waited on; the timer pass reminds on day 3, stalls on day 7."""
    from alc.domain.timers import TimerPolicy
    from alc.timers import Timers
    from tests.fakes import FakeCaseCreator

    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    now = [BASE_TIME]
    timers = Timers(
        store=h.store,
        sender=h.sender,
        cases=FakeCaseCreator(enabled=switch_on),
        policy=TimerPolicy(),
        clock=lambda: now[0],
    )
    now[0] = BASE_TIME + timedelta(days=3)
    await timers.run_once()
    waiting = records(h)
    now[0] = BASE_TIME + timedelta(days=7)
    await timers.run_once()
    return h, conversation, await h.store.draft(conversation.id), waiting


def events_of(step):
    return [(e.kind, e.label) for e in step.events]


async def test_a_reminder_marks_the_waiting_step_and_it_keeps_waiting():
    h, conversation, _, waiting = await stalled_run()
    draft = dataclasses.replace(
        await h.store.draft(conversation.id), state=DraftState.AWAITING_CONFIRMATION
    )
    run = build_run(ref(conversation, draft), await history(h, conversation), waiting, BASE_TIME)
    last = run.steps[-1]
    assert last.node == "wait" and last.waiting_now
    assert events_of(last) == [("reminded", "Reminder sent to the Sender")]
    assert run.current == "wait"
    assert position(ref(conversation, draft), waiting[-1]) == "wait"  # not "extract"


async def test_a_stalled_run_ends_in_stalled_from_checkpoints_and_from_the_step_log():
    h, conversation, draft, _ = await stalled_run()
    assert draft.state == DraftState.STALLED
    for source, past in (("checkpoints", await history(h, conversation)), ("step log", [])):
        run = build_run(ref(conversation, draft), past, records(h), BASE_TIME)
        assert run.source == source
        last = run.steps[-1]
        assert last.node == "wait" and not last.waiting_now and last.next == "Stalled"
        assert [k for k, _ in events_of(last)] == ["reminded", "stalled"]
        assert run.current == "Stalled" and ("wait", "Stalled") in run.path
        assert "Stalled" in run.visited


async def test_the_inspector_adds_skip_time_and_the_case_to_the_run():
    from alc.agent.inspect import RunEvent, skip_event

    h, conversation, draft, _ = await stalled_run()

    class Log(FakeLog):
        async def events(self, conversation_id):
            return [
                skip_event(BASE_TIME, 7),
                RunEvent(BASE_TIME, "case", "Salesforce Case recorded (Stubbed, not sent)"),
            ]

    run = await AgentInspector(Log(ref(conversation, draft), records(h)), h.graph).run(
        conversation.id
    )
    kinds = [e.kind for s in run.steps for e in s.events]
    assert kinds.count("time_skipped") == 1 and kinds.count("case") == 1
    assert next(e for s in run.steps for e in s.events if e.simulated).tone == "amber"

    class Broken(FakeLog):
        async def events(self, conversation_id):
            raise RuntimeError("database gone")

    run = await AgentInspector(Broken(ref(conversation, draft), records(h)), h.graph).run(
        conversation.id
    )
    assert run is not None and run.current == "Stalled"


def test_case_events_say_plainly_what_happened():
    from alc.agent.inspect import case_event
    from alc.domain.orders import OutboundMode, OutboundState

    def label(**values):
        base = {"mode": OutboundMode.REAL, "state": OutboundState.SENT, "external_id": None}
        base.update(values)
        return case_event(BASE_TIME, **base, attempts=1, last_error=None, next_attempt_at=None)

    stubbed = label(mode=OutboundMode.STUBBED, state=OutboundState.RECORDED)
    assert stubbed.label == "Salesforce Case recorded (Stubbed, not sent)"
    assert label(external_id="500TEST1").label == "Salesforce Case created: 500TEST1"
    assert "check in Salesforce" in label(state=OutboundState.UNCONFIRMED).label
    assert label(state=OutboundState.UNCONFIRMED).tone == "amber"
    failed = case_event(
        BASE_TIME,
        mode=OutboundMode.REAL,
        state=OutboundState.FAILED,
        external_id=None,
        attempts=6,
        last_error="HTTP 503",
        next_attempt_at=None,
    )
    assert failed.label == "Salesforce Case failed after 6 attempts (HTTP 503): check by hand"
    assert failed.tone == "red"
