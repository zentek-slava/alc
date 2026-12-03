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
    OutboundState,
    OutboundTarget,
    ReplyKind,
    ReplyState,
)
from alc.domain.replies import BANNER_PREFIX, reminder_reply
from alc.domain.timers import TimerAction, TimerPolicy, due_action
from alc.timers import CASE_BACKOFF, CASE_MAX_ATTEMPTS, CaseSettings, Timers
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
    nan, inf = float("nan"), float("inf")
    bad_pairs = ((0, 7), (7, 7), (8, 7), (-1, 7), (3, inf), (inf, inf), (nan, 7), (3, nan))
    for bad in (*bad_pairs, (1e-9, 1e-8), (3, 1e9)):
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

    async def waiting(
        self, state=DraftState.AWAITING_CONFIRMATION, n=1, kind=None, state_of_reply="sent"
    ):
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
        kind = kind or ReplyKind.CONFIRMATION_REQUEST
        await self.answer(conversation.id, mail_id, kind, state_of_reply)
        return conversation

    async def answer(self, conversation_id, mail_id, kind, state_of_reply="sent"):
        from alc.domain.orders import summary_fingerprint

        fingerprint = None
        if kind == ReplyKind.CONFIRMATION_REQUEST:
            fingerprint = summary_fingerprint(await self.store.draft(conversation_id))
        if state_of_reply == "stale":
            fingerprint, state_of_reply = "an older summary", "sent"
        await self.store.record_reply(
            conversation_id,
            mail_id,
            kind,
            summary_hash=fingerprint,
            state=ReplyState(state_of_reply),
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
    assert case["state"] == OutboundState.SENT and case["attempts"] == 1
    assert case["payload"] == payload
    assert w.sender.sent == []  # Stalled directly: no reminder at day 8


async def test_a_created_case_is_sent_even_when_the_status_store_fails():
    """The real adapter with a status store that raises: the Case Salesforce created is
    settled `sent` with its id, never left `sending` and later `unconfirmed` (S6)."""
    import httpx

    from alc.adapters.salesforce import SalesforceCaseCreator

    class BrokenStatus:
        async def report(self, *args, **kwargs):
            raise ConnectionError("status store down")

    def salesforce(request):
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "tok-not-real"})
        return httpx.Response(201, json={"id": "500TEST000000009AAA"})

    w = World()
    w.timers._cases = SalesforceCaseCreator(
        enabled=True,
        base_url="https://example-org--test.sandbox.my.salesforce.com",
        client_id="id-not-real",
        client_secret="secret-not-real",
        status=BrokenStatus(),
        http=httpx.AsyncClient(transport=httpx.MockTransport(salesforce)),
    )
    await w.waiting()
    w.clock.advance(days=8)
    report = await w.timers.run_once()
    await w.timers.run_once()
    (case,) = w.store.outbound
    assert case["state"] == OutboundState.SENT and case["external_id"] == "500TEST000000009AAA"
    assert report.cases == {"created": 1}


async def test_the_case_is_recorded_as_sending_before_salesforce_is_called():
    w = World(switch_on=True)
    seen = []

    async def watch(payload):
        seen.append([(o["state"], o["mode"]) for o in w.store.outbound])
        return await original(payload)

    original, w.cases.create_case = w.cases.create_case, watch
    await w.waiting()
    w.clock.advance(days=7)
    await w.timers.run_once()
    assert seen == [[(OutboundState.SENDING, OutboundMode.REAL)]]
    assert w.store.outbound[0]["state"] == OutboundState.SENT


async def test_a_case_cut_off_mid_call_is_unconfirmed_and_never_sent_again():
    """The scheduler stopped after Salesforce had the request: a retry cannot know whether
    the Case exists, so it does not create a second one; a person checks by hand."""
    w = World(switch_on=True)
    w.cases.crash = RuntimeError("scheduler killed")
    conversation = await w.waiting()
    w.clock.advance(days=7)
    await w.timers.run_once()
    (case,) = w.store.outbound
    assert case["state"] == OutboundState.SENDING and len(w.cases.payloads) == 1
    for _ in range(3):
        w.clock.advance(days=1)
        await w.timers.run_once()
    (case,) = w.store.outbound
    assert case["state"] == OutboundState.UNCONFIRMED and len(w.cases.payloads) == 1
    request = await w.store.outbound_for(case["draft_id"], OutboundTarget.SALESFORCE)
    assert request.needs_a_person
    assert (await w.store.salesforce_counts())["unconfirmed"] == 1
    assert await w.store.case_candidates(w.clock()) == []
    assert (await w.store.draft(conversation.id)).state == DraftState.STALLED


async def test_a_failing_case_is_retried_with_backoff_and_given_up_after_six_attempts():
    w = World(switch_on=True, case_state="failed")
    conversation = await w.waiting()
    w.clock.advance(days=7)
    assert (await w.timers.run_once()).cases == {"failed": 1}
    (case,) = w.store.outbound
    assert case["state"] == OutboundState.FAILED and case["last_error"] == "HTTP 400"
    assert case["next_attempt_at"] == w.clock() + CASE_BACKOFF[0]
    assert (await w.timers.run_once()).cases == {}  # not before the backoff is over
    started = w.clock()
    for _ in range(200):  # passes every 10 minutes for well over a day
        w.clock.advance(minutes=10)
        await w.timers.run_once()
    assert len(w.cases.payloads) == CASE_MAX_ATTEMPTS == 6
    (case,) = w.store.outbound
    assert case["state"] == OutboundState.FAILED and case["attempts"] == 6
    assert case["next_attempt_at"] is None  # given up: visible, not retried
    last_try = started + sum(CASE_BACKOFF, timedelta())
    assert timedelta(hours=20) <= last_try - started <= timedelta(hours=26)
    counts = await w.store.salesforce_counts()
    assert counts["failed"] == 1 and counts["retrying"] == 0
    assert (await w.store.draft(conversation.id)).state == DraftState.STALLED


async def test_a_failed_case_that_goes_through_later_is_recorded_once():
    w = World(switch_on=True, case_state="failed")
    await w.waiting()
    w.clock.advance(days=7)
    await w.timers.run_once()
    w.cases.state = "created"
    w.clock.advance(minutes=10)
    assert (await w.timers.run_once()).cases == {"created": 1}
    w.clock.advance(days=1)
    assert (await w.timers.run_once()).cases == {}
    (case,) = w.store.outbound
    assert case["state"] == OutboundState.SENT and case["attempts"] == 2
    assert len(w.cases.payloads) == 2
    # the retry still knows what the draft stalled in
    assert "stalled: Awaiting Confirmation" in case["payload"]["Description"]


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


@pytest.mark.parametrize("held_by", ["unhandled", "budget", "unattached"])
async def test_pending_sender_mail_holds_reminder_and_stall(held_by):
    """The wait is not the Sender's: their answer is in, and the worker has not got to it
    (still queued, paused by the daily budget, or not yet attached by its token)."""
    w = World()
    conversation = await w.waiting()
    subject = f"AW: [{conversation.thread_token}] Ja, passt"
    (mail_id,) = await w.mails.insert_new([fetched_mail(9, sender_address=SENDER, subject=subject)])
    if held_by != "unattached":
        await w.store.attach_mail(mail_id, conversation.id)
    if held_by == "budget":
        await w.store.defer_agent(mail_id, timedelta(minutes=5), timedelta(hours=8))
    w.clock.advance(days=8)
    report = await w.timers.run_once()
    assert (report.reminded, report.stalled) == (0, 0) and w.sender.sent == []
    assert (await w.store.draft(conversation.id)).state == DraftState.AWAITING_CONFIRMATION


async def test_a_reminder_cut_off_mid_send_is_unconfirmed_and_not_sent_again():
    w = World()
    w.sender.crash = RuntimeError("scheduler killed")
    await w.waiting()
    w.clock.advance(days=3)
    await w.timers.run_once()
    (reminder,) = w.reminders()
    assert reminder.state == ReplyState.SENDING  # recorded before it was handed over
    w.clock.advance(hours=1)
    await w.timers.run_once()
    (reminder,) = w.reminders()
    assert reminder.state == ReplyState.UNCONFIRMED and w.sender.sent == []
    actors = {a.get("actor") for a in w.store.audit if a["action"].startswith("agent_reply")}
    assert actors == {"agent", "scheduler"}  # the summary by the agent, the rest by the timer


@pytest.mark.parametrize("summary", ["unconfirmed", "failed", "stale"])
async def test_a_summary_not_known_to_have_left_is_sent_again_instead_of_a_reminder(summary):
    from alc.domain.orders import summary_fingerprint

    w = World()
    conversation = await w.waiting(kind=ReplyKind.CONFIRMATION_REQUEST, state_of_reply=summary)
    draft_now = await w.store.draft(conversation.id)
    w.clock.advance(days=3)
    assert (await w.timers.run_once()).reminded == 1
    (sent,) = w.sender.sent
    assert sent.subject == f"[{conversation.thread_token}] Bitte bestätigen Sie Ihren Auftrag"
    assert "Erinnerung" not in sent.subject and "Absetzmulde 7 cbm" in sent.body
    (again,) = [r for r in w.store.replies if r.kind == ReplyKind.SUMMARY_RESENT]
    assert again.summary_hash == summary_fingerprint(draft_now)
    # the Sender's "Ja" to it counts: it is the summary as the draft is now
    assert await w.store.summary_confirmable(
        conversation.id, summary_fingerprint(draft_now), w.clock()
    )
    w.clock.advance(hours=12)
    await w.timers.run_once()
    assert len(w.sender.sent) == 1  # one timer mail per waiting period


async def test_a_reminder_shows_the_current_summary_and_counts_as_one():
    from alc.domain.orders import summary_fingerprint

    w = World()
    conversation = await w.waiting()
    w.clock.advance(days=3)
    await w.timers.run_once()
    (reminder,) = w.reminders()
    draft_now = await w.store.draft(conversation.id)
    assert reminder.summary_hash == summary_fingerprint(draft_now)


async def test_the_timer_pass_writes_the_step_log():
    w = World()
    conversation = await w.waiting()
    w.clock.advance(days=3)
    await w.timers.run_once()
    w.clock.advance(days=4)
    await w.timers.run_once()
    rows = [(s["node"], s["outcome"], s["next"], s["trigger"]) for s in w.store.steps]
    assert rows == [
        ("wait", "reminded", None, "timer"),
        ("wait", "done", "Stalled", "timer"),
    ]
    assert all(s["conversation_id"] == conversation.id for s in w.store.steps)
    assert w.store.steps[1]["draft"]["state"] == "Stalled"
    assert "notes" not in w.store.steps[1]["draft"]  # structured fields only


async def test_a_refused_reminder_is_recorded_once_and_not_retried():
    w = World()
    w.sender.state = "refused"
    await w.waiting()
    w.clock.advance(days=3)
    await w.timers.run_once()
    await w.timers.run_once()
    (reminder,) = w.reminders()
    assert reminder.state == ReplyState.REFUSED and len(w.sender.sent) == 1


@pytest.mark.parametrize("outcome", ["failed", "refused"])
async def test_a_reminder_that_did_not_leave_is_not_counted_as_reminded(outcome):
    w = World()
    w.sender.state = outcome
    await w.waiting()
    w.clock.advance(days=3)
    report = await w.timers.run_once()
    assert report.reminded == 0 and len(w.reminders()) == 1
    w2 = World()
    await w2.waiting()
    w2.clock.advance(days=3)
    assert (await w2.timers.run_once()).reminded == 1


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


async def test_graph_loop_reminder_then_answer_then_stalled_and_a_late_answer_follows():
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

    # Too late: Stalled is final. The answer is not taken in (not even silently marked
    # handled); the worker classifies it like any new mail and links it as "follows".
    from alc.domain import Classification
    from tests.fakes import FakeClassifier
    from tests.test_agent_loop import SENDER as LOOP_SENDER
    from tests.test_worker_conversations import worker_for

    sent = len(h.sender.sent)
    subject = f"AW: [{conversation.thread_token}] Ja, bitte so ausführen"
    (late,) = await h.mails.insert_new(
        [fetched_mail(70, minutes=70, subject=subject, sender_address=LOOP_SENDER)]
    )
    assert not await h.store.attach_mail(late, conversation.id)  # never onto a final draft
    answer = Classification(Category.GENERAL_INQUIRY, 0.8, "Answers an old question.")
    classifier = FakeClassifier(answer)
    await worker_for(h, classifier).handle(late, 1)
    mail = await h.mails.get(late)
    assert len(classifier.calls) == 1 and mail.category == Category.GENERAL_INQUIRY
    assert mail.conversation_id is None and mail.follows_conversation_id == conversation.id
    assert await h.state(conversation) == DraftState.STALLED
    assert len(h.sender.sent) == sent
    assert [o["target"] for o in h.store.outbound] == [OutboundTarget.SALESFORCE]


async def test_a_hanging_call_is_cut_off_and_the_pass_keeps_its_time_budget():
    """S7: the scheduler's main loop touches the liveness file once per turn, so a timer
    pass must not hang past the probe: each Conversation gets HANDLE_TIMEOUT, and the
    pass stops taking new ones after its PASS_BUDGET."""
    import asyncio
    import time

    from alc import timers as timers_module

    class HangingSender(FakeMailSender):
        async def send(self, reply):
            self.sent.append(reply)
            await asyncio.sleep(3600)

    w = World()
    w.timers = Timers(
        store=w.store,
        sender=HangingSender(),
        cases=w.cases,
        policy=POLICY,
        clock=w.clock,
        pass_budget=0.25,
        handle_timeout=0.1,
    )
    for n in range(1, 8):
        await w.waiting(n=n)
    w.clock.advance(days=3)
    started = time.monotonic()
    async with asyncio.timeout(5):
        report = await w.timers.run_once()
    elapsed = time.monotonic() - started
    assert report.reminded == 0 and elapsed < 0.25 + 0.1 + 0.1
    handled = len(w.timers._sender.sent)
    assert 2 <= handled < 7  # cut off per Conversation, then out of budget
    assert all(r.state == ReplyState.SENDING for r in w.reminders())  # unconfirmed next pass
    from alc.scheduler import TIMER_PASS_LIMIT
    from tests.test_queue import liveness_max_age

    budget = timers_module.PASS_BUDGET + timers_module.HANDLE_TIMEOUT
    assert budget < TIMER_PASS_LIMIT < liveness_max_age() - 60


async def test_the_scheduler_cuts_off_a_timer_pass_that_hangs_anyway(monkeypatch):
    import asyncio

    from alc import scheduler as scheduler_module
    from alc.scheduler import Scheduler

    class Hanging:
        async def nudged(self):
            return False

        async def run_once(self):
            await asyncio.sleep(3600)

    monkeypatch.setattr(scheduler_module, "TIMER_PASS_LIMIT", 0.05)
    s = Scheduler(store=None, maintenance=None, publisher=None, max_attempts=5, retention_days=90)
    s.attach_timers(Hanging(), every_seconds=300)
    async with asyncio.timeout(5):
        await s._run_timers_if_due(0.0)
    assert s._next_timers == 0.0 + scheduler_module.SWEEP_EVERY  # tried again soon
