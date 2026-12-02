"""Timers: the reminder on day 3, Stalled on day 7 with a Salesforce Case behind the
switch (alc.domain.timers, alc.timers). An injectable clock, no sleeping. All data is
invented."""

from dataclasses import replace
from datetime import date, timedelta

import pytest

from alc.domain import Category
from alc.domain.cases import CASE_FIELDS, stalled_case
from alc.domain.orders import (
    DraftState,
    OrderDraft,
    OutboundMode,
    OutboundTarget,
    ReplyKind,
    ReplyState,
)
from alc.domain.replies import BANNER_PREFIX, reminder_reply
from alc.domain.timers import TimerAction, TimerPolicy, due_action
from alc.timers import CaseSettings, Timers
from tests.fakes import (
    BASE_TIME,
    FakeCaseCreator,
    FakeConversationStore,
    FakeMailSender,
    FakeMailStore,
    fetched_mail,
)

POLICY = TimerPolicy()  # 3 and 7 days
SENDER = "disponent1@beispiel-gmbh.example"


class Clock:
    def __init__(self):
        self.now = BASE_TIME

    def __call__(self):
        return self.now

    def advance(self, **delta):
        self.now += timedelta(**delta)


def draft(state=DraftState.AWAITING_CONFIRMATION, waited=timedelta(days=0), **values):
    import uuid

    return OrderDraft(
        id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        state=state,
        awaiting_since=BASE_TIME - waited,
        **values,
    )


# --- the pure decision ----------------------------------------------------------------


@pytest.mark.parametrize(
    "waited, reminded, expected",
    [
        (timedelta(days=2, hours=23), False, None),
        (timedelta(days=3), False, TimerAction.REMIND),
        (timedelta(days=5), True, None),
        (timedelta(days=6, hours=23), False, TimerAction.REMIND),
        (timedelta(days=7), True, TimerAction.STALL),
        (timedelta(days=7), False, TimerAction.STALL),  # no reminder once it stalls
        (timedelta(days=30), False, TimerAction.STALL),
    ],
)
def test_due_action_by_waiting_time(waited, reminded, expected):
    assert due_action(draft(waited=waited), BASE_TIME, POLICY, reminded) == expected


@pytest.mark.parametrize(
    "state",
    [DraftState.CONFIRMED, DraftState.DECLINED, DraftState.HANDED_TO_HUMAN, DraftState.STALLED],
)
def test_final_drafts_have_no_timer(state):
    assert due_action(draft(state, waited=timedelta(days=9)), BASE_TIME, POLICY, False) is None


def test_a_draft_that_is_not_parked_has_no_timer():
    running = replace(draft(waited=timedelta(days=9)), awaiting_since=None)
    assert due_action(running, BASE_TIME, POLICY, False) is None


def test_policy_from_days_is_checked():
    assert TimerPolicy.from_days(3, 7) == POLICY
    for bad in ((0, 7), (7, 7), (8, 7)):
        with pytest.raises(ValueError):
            TimerPolicy.from_days(*bad)


# --- reminder and Case texts -----------------------------------------------------------


def test_reminder_repeats_the_open_question_politely_in_german():
    summary = "Standort: Beispielweg 1\nDatum: Dienstag, 08.12.2026"
    confirm = reminder_reply("ALC-7F3K9Q", "confirmation", summary=summary)
    assert confirm.kind == "reminder"
    assert confirm.subject == "[ALC-7F3K9Q] Erinnerung: Bitte bestätigen Sie Ihren Auftrag"
    assert confirm.body.startswith("Guten Tag,") and "freundlich" in confirm.body
    assert summary in confirm.body and "Ihr Zentek Service-Team" in confirm.body
    details = reminder_reply("ALC-7F3K9Q", "details", missing=["requested_date"])
    assert "zu welchem Datum" in details.body and "[ALC-7F3K9Q]" in details.subject
    clarification = reminder_reply("ALC-7F3K9Q", "clarification")
    assert "früheren Auftrags" in clarification.body


def test_case_carries_draft_fields_and_the_sender_address_but_no_mail_text():
    d = draft(
        DraftState.COLLECTING_DETAILS,
        customer_number="1000001",
        customer_name="Beispiel Bau GmbH",
        location_name="Lager Nord",
        location_address="Beispielweg 1, 12345 Musterstadt",
        container="Absetzmulde 7 cbm",
        action="tauschen",
        requested_date=date(2026, 12, 8),
    )
    payload = stalled_case(
        conversation_id=d.conversation_id,
        thread_token="ALC-7F3K9Q",
        draft=d,
        stalled_in=DraftState.COLLECTING_DETAILS,
        missing=["service_point"],
        sender_address=SENDER,
        stall_days=7,
    )
    assert set(payload) <= CASE_FIELDS
    assert payload["Subject"] == (
        "[ALC TEST] ALC: no answer from Sender for 7 days — Beispiel Bau GmbH"
    )
    assert payload["Origin"] == "Email" and payload["SuppliedEmail"] == SENDER
    text = payload["Description"]
    for part in (
        "Draft State when it stalled: Collecting Details",
        "container and waste type",
        "Beispiel Bau GmbH (1000001)",
        "Absetzmulde 7 cbm",
        "08.12.2026",
        str(d.conversation_id),
        "ALC-7F3K9Q",
    ):
        assert part in text, part
    assert SENDER not in text  # only in SuppliedEmail
    assert "RecordTypeId" not in payload and "OwnerId" not in payload


def test_case_subject_without_customer_and_optional_ids():
    payload = stalled_case(
        conversation_id=draft().conversation_id,
        thread_token="ALC-7F3K9Q",
        draft=draft(DraftState.RESOLVING_CUSTOMER),
        stalled_in=DraftState.RESOLVING_CUSTOMER,
        missing=[],
        sender_address="not an address\r\nBcc: x@example.test",
        stall_days=7,
        record_type_id="012TEST00000001",
        owner_id="005TEST00000001",
    )
    assert payload["Subject"].endswith("— Customer unresolved")
    assert "SuppliedEmail" not in payload
    assert payload["RecordTypeId"] == "012TEST00000001" and payload["OwnerId"] == "005TEST00000001"


# --- the timer pass ------------------------------------------------------------------


class World:
    def __init__(self, switch_on=False, case_state="created"):
        self.mails = FakeMailStore()
        self.store = FakeConversationStore(self.mails)
        self.sender = FakeMailSender()
        self.cases = FakeCaseCreator(enabled=switch_on, state=case_state)
        self.clock = Clock()
        self.timers = Timers(
            store=self.store,
            sender=self.sender,
            cases=self.cases,
            policy=POLICY,
            clock=self.clock,
            case_settings=CaseSettings(),
        )

    async def waiting(self, state=DraftState.AWAITING_CONFIRMATION, n=1, kind=None):
        """A Conversation whose agent answered its mail and parked, waiting now."""
        (mail_id,) = await self.mails.insert_new(
            [fetched_mail(n, sender_address=SENDER, body_text="Bitte Mulde tauschen. Geheim-42")]
        )
        self.mails.set_category(mail_id, Category.NEW_ORDER_REQUEST)
        conversation = await self.store.start_for_mail(mail_id)
        await self.store.mark_handled(mail_id)
        d = await self.store.draft(conversation.id)
        await self.store.update_draft(
            d.id,
            state=state,
            customer_number="1000001",
            customer_name="Beispiel Bau GmbH",
            location_name="Lager Nord",
            container="Absetzmulde 7 cbm",
            action="tauschen",
            quantity=1,
            requested_date=date(2026, 12, 8),
            awaiting_since=self.clock(),
        )
        await self.answer(conversation.id, mail_id, kind or ReplyKind.CONFIRMATION_REQUEST)
        return conversation

    async def answer(self, conversation_id, mail_id, kind):
        await self.store.record_reply(
            conversation_id,
            mail_id,
            kind,
            state=ReplyState.SENT,
            intended_recipient=SENDER,
            actual_recipient="allowed@example.test",
            subject="s",
            body_text="b",
            provider_message_id="m",
        )

    async def sender_answers(self, conversation_id):
        """The Sender answers; the worker handles it and the graph parks again."""
        (mail_id,) = await self.mails.insert_new(
            [fetched_mail(len(self.mails.rows) + 1, sender_address=SENDER)]
        )
        await self.store.attach_mail(mail_id, conversation_id)
        await self.store.mark_handled(mail_id)
        d = await self.store.draft(conversation_id)
        await self.store.update_draft(d.id, awaiting_since=self.clock())
        await self.answer(conversation_id, mail_id, ReplyKind.CONFIRMATION_REQUEST)

    def reminders(self):
        return [r for r in self.store.replies if r.kind == ReplyKind.REMINDER]


async def test_nothing_happens_before_day_three():
    w = World()
    await w.waiting()
    w.clock.advance(days=2, hours=23)
    report = await w.timers.run_once()
    assert (report.reminded, report.stalled) == (0, 0) and w.sender.sent == []


async def test_one_reminder_per_waiting_period_with_the_same_thread_token():
    w = World()
    conversation = await w.waiting()
    w.clock.advance(days=3)
    assert (await w.timers.run_once()).reminded == 1
    w.clock.advance(hours=12)
    assert (await w.timers.run_once()).reminded == 0  # once per period
    (sent,) = w.sender.sent
    assert sent.intended_recipient == SENDER
    assert sent.subject.startswith(f"[{conversation.thread_token}] Erinnerung")
    assert "Absetzmulde 7 cbm" in sent.body and "Geheim-42" not in sent.body
    (reminder,) = w.reminders()
    assert reminder.state == ReplyState.SENT and reminder.body_text.startswith(BANNER_PREFIX)
    assert (await w.store.draft(conversation.id)).state == DraftState.AWAITING_CONFIRMATION


async def test_a_new_sender_answer_resets_the_cycle():
    w = World()
    conversation = await w.waiting()
    w.clock.advance(days=3)
    await w.timers.run_once()
    w.clock.advance(days=1)
    await w.sender_answers(conversation.id)
    w.clock.advance(days=3)
    assert (await w.timers.run_once()).reminded == 1
    assert len(w.reminders()) == 2
    w.clock.advance(days=3, hours=23)  # 6d23h since the answer: not Stalled yet
    await w.timers.run_once()
    assert (await w.store.draft(conversation.id)).state == DraftState.AWAITING_CONFIRMATION


async def test_reminder_asks_for_what_is_missing_in_collecting_details():
    w = World()
    await w.waiting(DraftState.COLLECTING_DETAILS, kind=ReplyKind.DETAILS)
    d = next(iter(w.store.drafts.values()))
    await w.store.update_draft(d.id, requested_date=None)
    w.clock.advance(days=3)
    await w.timers.run_once()
    (sent,) = w.sender.sent
    assert "Rückfrage zu Ihrem Auftrag" in sent.subject and "zu welchem Datum" in sent.body


async def test_day_seven_stalls_without_a_reply_and_records_a_stubbed_case_while_off():
    w = World(switch_on=False)
    conversation = await w.waiting()
    w.clock.advance(days=3)
    await w.timers.run_once()
    w.clock.advance(days=4)
    report = await w.timers.run_once()
    assert report.stalled == 1 and report.cases == {"stubbed": 1}
    d = await w.store.draft(conversation.id)
    assert d.state == DraftState.STALLED and d.awaiting_since is None
    assert len(w.sender.sent) == 1  # the reminder only; nobody is listening now
    assert w.cases.payloads == []  # nothing reached Salesforce
    (case,) = w.store.outbound
    assert case["target"] == OutboundTarget.SALESFORCE and case["mode"] == OutboundMode.STUBBED
    assert case["payload"]["Subject"].startswith("[ALC TEST] ALC: no answer from Sender")
    assert "Draft State when it stalled: Awaiting Confirmation" in case["payload"]["Description"]
    assert case["external_id"] is None
    stalled = [a for a in w.store.audit if (a.get("detail") or {}).get("to") == "Stalled"]
    assert stalled[0]["actor"] == "scheduler"
    assert w.cases.switch_reports == 2


async def test_switch_on_creates_exactly_one_case_and_stores_its_id():
    w = World(switch_on=True)
    conversation = await w.waiting()
    w.clock.advance(days=8)
    await w.timers.run_once()
    await w.timers.run_once()
    await w.timers.handle(conversation.id)  # a retry finds the recorded Case
    (payload,) = w.cases.payloads
    (case,) = w.store.outbound
    assert case["mode"] == OutboundMode.REAL and case["external_id"] == "500TEST00000000001"
    assert case["payload"] == payload
    assert w.sender.sent == []  # Stalled directly: no reminder at day 8


async def test_a_failed_case_is_retried_on_the_next_pass_then_recorded_once():
    w = World(switch_on=True, case_state="failed")
    conversation = await w.waiting()
    w.clock.advance(days=7)
    assert (await w.timers.run_once()).cases == {"failed": 1}
    assert w.store.outbound == []
    assert (await w.store.draft(conversation.id)).state == DraftState.STALLED
    w.cases.state = "created"
    assert (await w.timers.run_once()).cases == {"created": 1}
    assert (await w.timers.run_once()).cases == {}
    assert len(w.store.outbound) == 1 and len(w.cases.payloads) == 2
    # the retry still knows what the draft stalled in
    assert "stalled: Awaiting Confirmation" in w.store.outbound[0]["payload"]["Description"]


async def test_a_busy_conversation_is_left_for_the_next_pass():
    w = World()
    conversation = await w.waiting()
    w.clock.advance(days=3)
    w.store.locked.add(conversation.id)  # the worker (or another scheduler) holds it
    report = await w.timers.run_once()
    assert report.skipped_busy == 1 and w.sender.sent == []
    w.store.locked.clear()
    assert (await w.timers.run_once()).reminded == 1


async def test_an_unhandled_sender_answer_suppresses_reminder_and_stall():
    w = World()
    conversation = await w.waiting()
    (mail_id,) = await w.mails.insert_new([fetched_mail(9, sender_address=SENDER)])
    await w.store.attach_mail(mail_id, conversation.id)  # not handled by the worker yet
    w.clock.advance(days=8)
    report = await w.timers.run_once()
    assert (report.reminded, report.stalled) == (0, 0)
    assert (await w.store.draft(conversation.id)).state == DraftState.AWAITING_CONFIRMATION


async def test_a_refused_reminder_is_recorded_once_and_not_retried():
    w = World()
    w.sender.state = "refused"
    await w.waiting()
    w.clock.advance(days=3)
    await w.timers.run_once()
    await w.timers.run_once()
    (reminder,) = w.reminders()
    assert reminder.state == ReplyState.REFUSED and len(w.sender.sent) == 1


async def test_skip_time_moves_the_waiting_clock_and_nudges_the_pass():
    w = World()
    conversation = await w.waiting()
    assert not await w.timers.nudged()
    assert await w.store.skip_time(conversation.id, 3, "admin") == "skipped"
    assert await w.timers.nudged()
    assert not await w.timers.nudged()
    assert (await w.timers.run_once()).reminded == 1  # the system clock did not move
    assert await w.store.skip_time(conversation.id, 7, "admin") == "skipped"
    assert (await w.timers.run_once()).stalled == 1
    assert await w.store.skip_time(conversation.id, 1, "admin") == "not_waiting"
    kinds = [e["kind"] for e in w.store.events]
    assert kinds == ["time_skipped", "time_skipped", "stalled"]


# --- with the real Order Draft graph ----------------------------------------------------


async def test_graph_loop_reminder_then_answer_then_stalled_and_a_late_answer_is_ignored():
    from tests.test_agent_loop import CLEAR, Harness
    from tests.test_orders_domain import entry

    h = Harness()
    await h.known(entry("900001"))
    clock = Clock()
    cases = FakeCaseCreator(enabled=False)
    timers = Timers(store=h.store, sender=h.sender, cases=cases, policy=POLICY, clock=clock)
    conversation, _, _ = await h.request(CLEAR)
    assert await h.state(conversation) == DraftState.AWAITING_CONFIRMATION

    clock.advance(days=3)
    assert (await timers.run_once()).reminded == 1
    assert h.kinds() == [ReplyKind.CONFIRMATION_REQUEST, ReplyKind.REMINDER]
    assert "Erinnerung" in h.sender.sent[-1].subject

    # An unclear answer: the summary again, and a new waiting period from the graph.
    await h.reply(conversation, intent="unclear")
    assert h.kinds()[-1] == ReplyKind.CONFIRMATION_REQUEST
    clock.now = (await h.store.draft(conversation.id)).awaiting_since + timedelta(days=7)
    report = await timers.run_once()
    assert report.stalled == 1 and report.reminded == 0
    assert await h.state(conversation) == DraftState.STALLED

    sent = len(h.sender.sent)
    await h.reply(conversation, intent="confirm")  # too late: a person follows up now
    assert await h.state(conversation) == DraftState.STALLED
    assert len(h.sender.sent) == sent
    assert [o["target"] for o in h.store.outbound] == [OutboundTarget.SALESFORCE]
