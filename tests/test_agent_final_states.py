"""No final Draft State is ever left (review finding 1), and a Sender mail that the
graph never took in is not swallowed (finding 2). Over fakes; all data is invented."""

from __future__ import annotations

import itertools
import uuid
from dataclasses import replace

import pytest

from alc.adapters.llm import LLMUnavailable
from alc.agent.graph import STEPS, DraftEnded, _logged
from alc.domain import Category, Classification
from alc.domain.orders import (
    FINAL_STATES,
    DraftIsFinal,
    DraftState,
    HandOverReason,
    ReplyKind,
)
from alc.queue import Ack
from tests.fakes import FakeClassifier, fetched_mail
from tests.test_agent_loop import CLEAR, SENDER, Harness
from tests.test_orders_domain import entry
from tests.test_worker_conversations import worker_for

# --- the store refuses to leave a final state -------------------------------------------


@pytest.mark.parametrize(
    ("final", "target"),
    [(f, t) for f in FINAL_STATES for t in DraftState if t != f],
)
async def test_update_draft_refuses_every_transition_out_of_a_final_state(final, target):
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    draft = await h.store.draft(conversation.id)
    h.store.drafts[conversation.id] = replace(draft, state=final)
    audit = list(h.store.audit)

    with pytest.raises(DraftIsFinal):
        await h.store.update_draft(draft.id, state=target)

    assert (await h.store.draft(conversation.id)).state == final
    assert h.store.audit == audit  # nothing audited


# --- no node leaves a final state, whatever ended the draft -------------------------------

# How a draft can be final: the state and the hand-over reason it carries.
ENDINGS = [
    (DraftState.CONFIRMED, None),
    (DraftState.DECLINED, None),
    (DraftState.STALLED, None),
    *((DraftState.HANDED_TO_HUMAN, r.value) for r in HandOverReason),
]
# The node whose own end each ending is (it may finish its reply after a crash).
OWN_END = {
    (DraftState.CONFIRMED, None): ("finalise", ReplyKind.CONFIRMED),
    (DraftState.DECLINED, None): ("interpret", ReplyKind.DECLINED),
    (DraftState.HANDED_TO_HUMAN, "customer_unclear"): ("resolve", ReplyKind.HANDED_OVER),
    (DraftState.HANDED_TO_HUMAN, "details_incomplete"): ("collect", ReplyKind.HANDED_OVER),
    (DraftState.HANDED_TO_HUMAN, "confirmation_unclear"): ("interpret", ReplyKind.HANDED_OVER),
    (DraftState.HANDED_TO_HUMAN, "too_many_mails"): ("interpret", ReplyKind.HANDED_OVER),
    (DraftState.HANDED_TO_HUMAN, "service_point_gone"): ("finalise", ReplyKind.HANDED_OVER),
    (DraftState.HANDED_TO_HUMAN, "date_passed"): ("finalise", ReplyKind.HANDED_OVER),
}


@pytest.mark.parametrize(("ending", "node"), list(itertools.product(ENDINGS, STEPS)))
async def test_no_node_entry_leaves_a_final_state(ending, node):
    state, reason = ending
    h = Harness()
    await h.known(entry("900001"))
    conversation, first, _ = await h.request(CLEAR)
    (mail_id, _) = await h.reply(conversation, intent="change")  # parked again: summary
    draft = await h.store.draft(conversation.id)
    h.store.drafts[conversation.id] = replace(draft, state=state, handed_over_reason=reason)
    replies, outbound = list(h.store.replies), list(h.store.outbound)
    h.model.intents[:] = ["confirm"]
    steps = h.agent._steps
    run = _logged(node, getattr(steps, node), steps)
    graph_state = {
        "conversation_id": str(conversation.id),
        "mail_id": str(mail_id),
        "hints": CLEAR.to_dict(),
        "consumed": [str(first), str(mail_id)],
        "waiting_for": "confirmation",
    }

    own = OWN_END.get(ending)
    if own is not None and own[0] == node:
        out = await run(graph_state)
        assert out["route"] == "end"
        new = [r for r in h.store.replies if r not in replies]
        assert [r.kind for r in new] == [own[1]]  # only its own end reply, once
    else:
        with pytest.raises(DraftEnded):
            await run(graph_state)
        assert h.store.replies == replies
    after = await h.store.draft(conversation.id)
    assert (after.state, after.handed_over_reason) == (state, reason)
    assert h.store.outbound == outbound


# --- the reviewer's scenario: Handed to Human must not flip to Confirmed -----------------


async def test_a_draft_handed_over_after_failed_attempts_never_becomes_confirmed():
    h = Harness()  # max_attempts=3
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    subject = f"AW: [{conversation.thread_token}] ja"
    (b,) = await h.mails.insert_new(
        [fetched_mail(50, minutes=50, subject=subject, sender_address=SENDER, body_text="Ja")]
    )
    (c,) = await h.mails.insert_new(
        [fetched_mail(51, minutes=51, subject=subject + " 2", sender_address=SENDER)]
    )
    await h.store.attach_mail(b, conversation.id)
    h.model.fail = LLMUnavailable("down")
    await h.agent.advance(b)
    # The Sender writes again while "ja" is being retried: attached (not final yet).
    assert await h.store.attach_mail(c, conversation.id)
    for _ in (2, 3):
        h.store.agent_claimed[b] = None
        await h.agent.advance(b)
    draft = await h.store.draft(conversation.id)
    assert draft.state == DraftState.HANDED_TO_HUMAN
    assert draft.handed_over_reason == HandOverReason.MODEL_UNAVAILABLE.value

    h.model.fail = None
    h.model.intents.append("confirm")
    outcome = await h.agent.advance(c)

    draft = await h.store.draft(conversation.id)
    assert draft.state == DraftState.HANDED_TO_HUMAN
    assert draft.handed_over_reason == HandOverReason.MODEL_UNAVAILABLE.value
    assert h.store.outbound == []
    assert ReplyKind.CONFIRMED not in h.kinds()
    # The graph is ended, and the second mail goes back to classification as a new
    # mail that follows the finished Conversation.
    assert outcome is None
    mail = await h.mails.get(c)
    assert mail.conversation_id is None and mail.follows_conversation_id == conversation.id
    snapshot = await h.graph.aget_state({"configurable": {"thread_id": str(conversation.id)}})
    assert not snapshot.next


async def test_a_stalled_draft_parked_at_wait_is_ended_not_resumed():
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    subject = f"AW: [{conversation.thread_token}] ja"
    (b,) = await h.mails.insert_new(
        [fetched_mail(50, minutes=50, subject=subject, sender_address=SENDER, body_text="Ja")]
    )
    await h.store.attach_mail(b, conversation.id)  # attached just before the stall
    draft = await h.store.draft(conversation.id)
    h.store.drafts[conversation.id] = replace(draft, state=DraftState.STALLED)
    h.model.intents.append("confirm")

    assert await h.agent.advance(b) is None
    assert await h.state(conversation) == DraftState.STALLED
    assert h.store.outbound == [] and ReplyKind.CONFIRMED not in h.kinds()
    assert (await h.mails.get(b)).follows_conversation_id == conversation.id


# --- finding 2: a second quick reply is not swallowed -------------------------------------


async def test_a_reply_attached_while_the_first_run_finished_the_draft_is_classified():
    """'ja' and then 'doch bitte Mittwoch': the second is attached while the first run
    holds the lock and, delivered after the draft was Confirmed, is classified as a new
    mail that follows the Conversation instead of being acked silently."""
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    change = Classification(Category.ORDER_CHANGE_CANCELLATION, 0.9, "change")
    classifier = FakeClassifier(change)
    w = worker_for(h, classifier)
    subject = f"AW: [{conversation.thread_token}] x"
    (b,) = await h.mails.insert_new(
        [fetched_mail(50, minutes=50, subject=subject, sender_address=SENDER, body_text="Ja")]
    )
    # The first run ("ja") is under way when the second arrives (received after the
    # summary was answered and after "ja" was taken in).
    h.store.locked.add(conversation.id)
    assert await w.handle(b, 1) != Ack()  # busy: attached, retried later
    h.store.locked.discard(conversation.id)
    h.model.intents.append("confirm")
    assert await w.handle(b, 2) == Ack()
    assert await h.state(conversation) == DraftState.CONFIRMED
    (c,) = await h.mails.insert_new(
        [fetched_mail(51, minutes=51, subject=subject + "2", sender_address=SENDER)]
    )
    # Attached before the draft ended (the race the review found), then delivered.
    h.mails.rows[c] = replace(h.mails.rows[c], conversation_id=conversation.id)

    assert await w.handle(c, 1) == Ack()

    mail = await h.mails.get(c)
    assert mail.conversation_id is None
    assert mail.follows_conversation_id == conversation.id
    assert mail.category == Category.ORDER_CHANGE_CANCELLATION
    assert len(classifier.calls) == 1


async def test_a_later_change_received_before_finalisation_wins_over_an_earlier_ja():
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    subject = f"AW: [{conversation.thread_token}] Antwort"
    (b,) = await h.mails.insert_new(
        [fetched_mail(50, minutes=50, subject=subject, sender_address=SENDER, body_text="Ja")]
    )
    (c,) = await h.mails.insert_new(
        [
            fetched_mail(
                51,
                minutes=51,
                subject=subject + " 2",
                sender_address=SENDER,
                body_text="Doch bitte erst Mittwoch",
            )
        ]
    )
    h.model.extractions[subject + " 2"] = replace(CLEAR, requested_date="2026-12-09")
    await h.store.attach_mail(b, conversation.id)
    await h.store.attach_mail(c, conversation.id)  # both in before "ja" is processed
    h.model.intents.extend(["confirm", "change"])

    assert await h.agent.advance(b) == Ack()
    # "ja" does not confirm: a later mail is waiting; no summary is sent for it either.
    assert await h.state(conversation) == DraftState.AWAITING_CONFIRMATION
    assert h.store.outbound == []
    assert h.kinds() == [ReplyKind.CONFIRMATION_REQUEST]

    assert await h.agent.advance(c) == Ack()
    draft = await h.store.draft(conversation.id)
    assert draft.state == DraftState.AWAITING_CONFIRMATION
    assert draft.requested_date.isoformat() == "2026-12-09"
    assert h.kinds() == [ReplyKind.CONFIRMATION_REQUEST, ReplyKind.CONFIRMATION_REQUEST]
    assert h.store.outbound == []


async def test_mails_are_taken_in_received_order():
    """A later mail delivered first waits for the earlier one still to be processed."""
    h = Harness()
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    subject = f"AW: [{conversation.thread_token}] Antwort"
    (b,) = await h.mails.insert_new(
        [fetched_mail(50, minutes=50, subject=subject, sender_address=SENDER, body_text="Ja")]
    )
    (c,) = await h.mails.insert_new(
        [fetched_mail(51, minutes=51, subject=subject + " 2", sender_address=SENDER)]
    )
    await h.store.attach_mail(b, conversation.id)
    await h.store.attach_mail(c, conversation.id)

    outcome = await h.agent.advance(c)

    assert outcome != Ack() and outcome is not None
    assert (await h.mails.get(c)).agent_attempts == 0  # no attempt counted
    assert uuid.UUID(str(b)) in h.mails.rows


async def test_the_candidate_recorders_keep_strict_resolution_and_the_detach_path():
    """The worker wraps the directory and the agent to record the candidates seen
    (alc.candidates). Through the wrappers a merely similar company still does not
    resolve, an exact one does, every search the strict checks make is recorded, and a
    detached reply (advance returns None) still reaches classification."""
    from alc.candidates import RecordingAgent, RecordingDirectory

    class Seen:
        def __init__(self):
            self.rows = []

        async def record_candidates(self, conversation_id, seen):
            self.rows.append((conversation_id, list(seen)))

    h = Harness()
    await h.known(entry("900001"))
    seen = Seen()
    h.agent._steps.d.directory = RecordingDirectory(h.directory, seen)
    h.agent = RecordingAgent(h.agent, h.mails)

    vague, _, _ = await h.request(replace(CLEAR, company=CLEAR.company + "x"))
    assert (await h.store.draft(vague.id)).customer_number is None
    clear, _, _ = await h.request(CLEAR)
    assert (await h.store.draft(clear.id)).customer_number == "1000001"
    assert {c for c, _ in seen.rows} == {vague.id, clear.id}

    h.model.intents.append("confirm")
    await h.reply(clear, intent="confirm")
    assert await h.state(clear) == DraftState.CONFIRMED
    w = worker_for(h, FakeClassifier(Classification(Category.GENERAL_INQUIRY, 0.9, "x")))
    (late,) = await h.mails.insert_new(
        [
            fetched_mail(
                60, minutes=60, subject=f"AW: [{clear.thread_token}] y", sender_address=SENDER
            )
        ]
    )
    h.mails.rows[late] = replace(h.mails.rows[late], conversation_id=clear.id)
    assert await w.handle(late, 1) == Ack()
    mail = await h.mails.get(late)
    assert mail.follows_conversation_id == clear.id and mail.category is not None
