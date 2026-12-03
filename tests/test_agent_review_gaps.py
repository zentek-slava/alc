"""Review findings 6, 7 and 12 over fakes: a requested date that passes before the order
is recorded, a clarification or details reply that cannot be sent, and the recorded
order built from what the Sender confirmed. All data is invented."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from alc.domain.orders import (
    DraftState,
    HandOverReason,
    Hints,
    OutboundTarget,
    ReplyKind,
    ReplyState,
)
from alc.queue import Ack, Nak
from tests.fakes import BASE_TIME
from tests.test_agent_loop import CLEAR, Harness
from tests.test_orders_domain import entry

# CLEAR asks for 2026-12-04; BASE_TIME is 2026-12-01.
AFTER_THE_DATE = BASE_TIME + timedelta(days=4)


@pytest.fixture
def h():
    return Harness()


def _set_clock(h: Harness, when) -> None:
    h.agent._steps.d.clock = lambda: when


# --- finding 6: the requested date passes before confirmation or recording --------------


async def test_a_date_that_passed_before_the_confirmation_is_asked_for_again(h):
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    assert h.kinds() == [ReplyKind.CONFIRMATION_REQUEST]

    _set_clock(h, AFTER_THE_DATE)
    await h.reply(conversation, intent="confirm")

    draft = await h.store.draft(conversation.id)
    assert draft.state == DraftState.COLLECTING_DETAILS
    assert draft.requested_date is None
    assert h.kinds() == [ReplyKind.CONFIRMATION_REQUEST, ReplyKind.DETAILS]
    assert "Datum" in h.sender.sent[-1].body
    assert h.store.outbound == []

    # The Sender gives a new date, sees a new summary and confirms it.
    await h.reply(conversation, Hints(requested_date="2026-12-08"))
    draft = await h.store.draft(conversation.id)
    assert draft.state == DraftState.AWAITING_CONFIRMATION
    assert draft.requested_date.isoformat() == "2026-12-08"
    await h.reply(conversation, intent="confirm")
    assert await h.state(conversation) == DraftState.CONFIRMED
    assert h.kinds()[-2:] == [ReplyKind.CONFIRMATION_REQUEST, ReplyKind.CONFIRMED]


async def test_a_date_that_passed_before_recording_hands_over(h):
    """Only after a crash between the confirmation and finalise, across midnight."""
    await h.known(entry("900001"))
    conversation, mail_id, _ = await h.request(CLEAR)
    _set_clock(h, AFTER_THE_DATE)
    out = await h.agent._steps.finalise(
        {"conversation_id": str(conversation.id), "mail_id": str(mail_id)}
    )

    assert out["route"] == "end"
    draft = await h.store.draft(conversation.id)
    assert draft.state == DraftState.HANDED_TO_HUMAN
    assert draft.handed_over_reason == HandOverReason.DATE_PASSED.value
    assert h.store.outbound == []
    assert h.kinds()[-1] == ReplyKind.HANDED_OVER


# --- finding 7: a clarification or details reply that cannot be sent --------------------


@pytest.mark.parametrize("failure", ["failed", "refused"])
@pytest.mark.parametrize(
    ("known", "hints", "kind"),
    [
        ((), CLEAR, ReplyKind.CLARIFICATION),  # nobody in the directory: who is it?
        ((entry("900001"),), replace(CLEAR, requested_date=None), ReplyKind.DETAILS),
    ],
)
async def test_a_question_that_cannot_be_sent_is_retried_then_handed_over(
    h, failure, known, hints, kind
):
    await h.known(*known)
    h.sender.state = failure
    conversation, mail_id, outcome = await h.request(hints)

    assert isinstance(outcome, Nak)  # not parked waiting for an answer never asked
    draft = await h.store.draft(conversation.id)
    assert draft.awaiting_since is None
    for _ in range(2):  # max_attempts=3
        h.store.agent_claimed[mail_id] = None
        outcome = await h.agent.advance(mail_id)
    assert outcome == Ack()
    draft = await h.store.draft(conversation.id)
    assert draft.state == DraftState.HANDED_TO_HUMAN
    assert draft.handed_over_reason == HandOverReason.REPLY_NOT_SENT.value
    assert h.kinds() == [kind]  # one row, retried; no hand-over reply attempted


@pytest.mark.parametrize(
    ("known", "hints", "kind"),
    [
        ((), CLEAR, ReplyKind.CLARIFICATION),
        ((entry("900001"),), replace(CLEAR, requested_date=None), ReplyKind.DETAILS),
    ],
)
async def test_a_question_that_failed_once_is_sent_on_the_retry(h, known, hints, kind):
    await h.known(*known)
    h.sender.state = "failed"
    conversation, mail_id, outcome = await h.request(hints)
    assert isinstance(outcome, Nak)

    h.sender.state = "sent"
    h.store.agent_claimed[mail_id] = None
    assert await h.agent.advance(mail_id) == Ack()
    (reply,) = h.store.replies
    assert reply.kind == kind and reply.state == ReplyState.SENT
    draft = await h.store.draft(conversation.id)
    assert draft.awaiting_since is not None  # now it waits for the answer


# --- finding 12: what was confirmed is what is recorded ---------------------------------


async def test_notes_are_not_kept_on_the_draft(h):
    await h.known(entry("900001"))
    # An old checkpoint may still carry a notes sentence: it is dropped on load (O1).
    old = Hints.from_dict({**CLEAR.to_dict(), "notes": "Bitte Tor 3, Hund im Hof"})
    conversation, _, _ = await h.request(old)
    assert (await h.store.draft(conversation.id)).notes is None


async def test_the_recorded_order_is_the_confirmed_one_when_the_directory_changed(h):
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    summary = h.sender.sent[0].body
    assert "Absetzmulde 7 m³" in summary and "Bauschutt" in summary

    # A directory refresh between summary and confirmation changes the service point.
    await h.known(
        entry(
            "900001",
            container="Container 10 m³",
            container_number="C10",
            waste_type="Holz",
            waste_type_number="H",
            avv_code="170201",
        )
    )
    await h.reply(conversation, intent="confirm")

    assert await h.state(conversation) == DraftState.CONFIRMED
    (mynature,) = [o for o in h.store.outbound if o["target"] == OutboundTarget.MYNATURE]
    (position,) = mynature["payload"]["Positions"]
    assert position["ContType"] == "Absetzmulde 7 m³"
    assert position["SortDesc"] == "Bauschutt"
    # Codes that belong to another container or waste type are left out.
    assert position["ContTypeNumber"] is None
    assert "C10" not in str(mynature["payload"]) and "170201" not in str(mynature["payload"])


async def test_the_recorded_order_keeps_codes_that_still_match(h):
    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    await h.reply(conversation, intent="confirm")
    (mynature,) = [o for o in h.store.outbound if o["target"] == OutboundTarget.MYNATURE]
    (position,) = mynature["payload"]["Positions"]
    assert position["ContTypeNumber"] == "AM7"
    assert "170107" in str(mynature["payload"])


# --- test gap: the daily budget is reached in the middle of a graph run -----------------


async def test_a_budget_pause_at_the_answer_loses_nothing_and_resumes_with_one_reply(h):
    from alc.llm_usage import BudgetExceeded

    await h.known(entry("900001"))
    conversation, _, _ = await h.request(CLEAR)
    h.model.fail = BudgetExceeded("reply_interpretation")
    mail_id, outcome = await h.reply(conversation, intent="confirm")
    assert outcome == Ack()
    for _ in range(5):  # more than max_attempts=3
        h.store.agent_claimed[mail_id] = None
        assert await h.agent.advance(mail_id) == Ack()
    assert h.mails.rows[mail_id].agent_attempts == 0
    assert h.mails.rows[mail_id].agent_handled_at is None
    draft = await h.store.draft(conversation.id)
    assert draft.state == DraftState.AWAITING_CONFIRMATION and draft.handed_over_reason is None
    assert h.kinds() == [ReplyKind.CONFIRMATION_REQUEST] and h.store.outbound == []

    h.model.fail = None  # midnight, or the limit was raised
    h.store.agent_claimed[mail_id] = None
    assert await h.agent.advance(mail_id) == Ack()
    assert await h.state(conversation) == DraftState.CONFIRMED
    assert h.kinds() == [ReplyKind.CONFIRMATION_REQUEST, ReplyKind.CONFIRMED]
    assert len(h.sender.sent) == 2 and len(h.store.outbound) == 1
    assert h.mails.rows[mail_id].agent_handled_at is not None


async def test_a_budget_pause_after_extraction_resumes_with_exactly_one_summary(h):
    """Extraction succeeded, the tie-break is refused: the run stops mid-graph and is
    taken up again from its checkpoint, not from scratch, with one summary in all."""
    from alc.llm_usage import BudgetExceeded

    # Two Locations of the same Customer at the same address: a tie-break is needed.
    await h.known(entry("900001"), entry("900002", location_id="502", location_number="S-502"))
    real = h.model.choose_candidate
    refuse = {"on": True}

    async def choose(hints, candidates, knowledge=None):
        if refuse["on"]:
            raise BudgetExceeded("resolution_tiebreak")
        return await real(hints, candidates, knowledge)

    h.model.choose_candidate = choose
    h.model.choice = 0
    conversation, mail_id, outcome = await h.request(CLEAR)
    assert outcome == Ack()
    for _ in range(4):
        h.store.agent_claimed[mail_id] = None
        assert await h.agent.advance(mail_id) == Ack()
    assert h.mails.rows[mail_id].agent_attempts == 0
    assert h.kinds() == [] and (await h.store.draft(conversation.id)).customer_number is None

    refuse["on"] = False
    h.store.agent_claimed[mail_id] = None
    assert await h.agent.advance(mail_id) == Ack()
    draft = await h.store.draft(conversation.id)
    assert draft.state == DraftState.AWAITING_CONFIRMATION
    assert draft.location_id == "501"
    assert h.kinds() == [ReplyKind.CONFIRMATION_REQUEST]
    assert len(h.sender.sent) == 1
