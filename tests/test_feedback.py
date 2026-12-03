"""Feedback Cases and the Benchmark without a database: the form's expected values,
exact scoring, run totals and regressions, the pg_trgm emulation, the dry-run harness
(real Order Draft nodes, nothing sent or written), what-if knowledge, the runner, the
job loop's dispatch and the candidate recorder. All data is invented."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

import pytest

from alc.adapters.llm import LLMError
from alc.benchmark import harness, prompt_version
from alc.benchmark.knowledge import InMemoryKnowledgeStore, WhatIfStore, proposal_as_entry
from alc.benchmark.runner import score_case, score_cases
from alc.candidates import RecordingAgent, RecordingDirectory, current_conversation
from alc.domain import Category, Classification
from alc.domain.directory import DirectoryEntry
from alc.domain.feedback import (
    NONE_OF_THESE,
    SHOULD_BE_UNCLEAR,
    CaseResult,
    CaseStatus,
    FeedbackCase,
    Pseudonymisation,
    Stage,
    WhatWrong,
    candidate_key,
    clean_note,
    expected_calls,
    expected_from_form,
    normalise_date,
    options_for,
    regressions,
    score,
    stage_for,
    summarise,
)
from alc.domain.knowledge import AppliesTo, EntryStatus, Kind, KnowledgeEntry
from alc.domain.orders import Hints
from alc.domain.trigram import similarity, word_similarity
from alc.jobs import BENCHMARK_SUBJECT, FEEDBACK_SUBJECT, Jobs
from alc.knowledge import KnowledgeBase
from tests.fakes import FakeAgentModel, FakeClassifier, FakeEmbedder, FakeStatusStore

# --- the form and scoring ----------------------------------------------------------------


def test_a_mail_outside_a_conversation_can_only_be_wrong_in_category_or_otherwise():
    assert options_for(False) == [WhatWrong.CATEGORY, WhatWrong.OTHER]
    assert len(options_for(True)) == len(WhatWrong)


@pytest.mark.parametrize(
    ("what", "resolved", "stage"),
    [
        (WhatWrong.CATEGORY, False, Stage.CLASSIFICATION),
        (WhatWrong.CUSTOMER_LOCATION, True, Stage.RESOLUTION),
        (WhatWrong.ORDER_DETAILS, True, Stage.DETAILS),
        (WhatWrong.ORDER_DETAILS, False, Stage.EXTRACTION),
        (WhatWrong.ASKING, True, Stage.DETAILS),
        (WhatWrong.REPLY_UNDERSTANDING, True, Stage.REPLY_INTERPRETATION),
        (WhatWrong.OTHER, True, Stage.OTHER),
    ],
)
def test_what_was_wrong_decides_the_stage(what, resolved, stage):
    assert stage_for(what, resolved) is stage


def test_expected_values_are_structured_and_validated():
    ok, errors = expected_from_form(WhatWrong.CATEGORY, {"expected_category": "Reklamation"})
    assert ok == {"category": "Reklamation"} and errors == {}
    assert expected_from_form(WhatWrong.CATEGORY, {"expected_category": "Spam"})[0] is None

    keys = ["4711/L1", "4712/L2"]
    chosen, _ = expected_from_form(
        WhatWrong.CUSTOMER_LOCATION, {"expected_candidate": "4712/L2"}, keys
    )
    assert chosen == {"candidate": "4712/L2", "outcome": "candidate"}
    for outcome in (NONE_OF_THESE, SHOULD_BE_UNCLEAR):
        got, _ = expected_from_form(
            WhatWrong.CUSTOMER_LOCATION, {"expected_candidate": outcome}, keys
        )
        assert got == {"candidate": None, "outcome": outcome}
    # a key the agent never saw cannot be chosen
    assert (
        expected_from_form(WhatWrong.CUSTOMER_LOCATION, {"expected_candidate": "9999/L9"}, keys)[0]
        is None
    )

    details, errors = expected_from_form(
        WhatWrong.ORDER_DETAILS,
        {
            "expected_action": "tauschen",
            "expected_quantity": "2",
            "expected_requested_date": "10.12.2026",
            "expected_container": " 7 m³  Absetzmulde ",
        },
    )
    assert errors == {}
    assert details == {
        "fields": {
            "action": "tauschen",
            "container": "7 m³ Absetzmulde",
            "quantity": 2,
            "requested_date": "2026-12-10",
        },
        "asks": None,
    }
    _, errors = expected_from_form(
        WhatWrong.ORDER_DETAILS,
        {"expected_action": "sprengen", "expected_quantity": "0", "expected_requested_date": "x"},
    )
    assert set(errors) == {"expected_action", "expected_quantity", "expected_requested_date"}
    assert "expected_action" in expected_from_form(WhatWrong.ORDER_DETAILS, {})[1]
    asking, _ = expected_from_form(WhatWrong.ASKING, {"expected_asks": "no"})
    assert asking == {"fields": {}, "asks": False}
    assert "expected_asks" in expected_from_form(WhatWrong.ASKING, {})[1]

    assert expected_from_form(WhatWrong.REPLY_UNDERSTANDING, {"expected_intent": "decline"})[0] == {
        "intent": "decline"
    }
    assert expected_from_form(WhatWrong.REPLY_UNDERSTANDING, {"expected_intent": "x"})[0] is None
    assert expected_from_form(WhatWrong.OTHER, {}) == ({}, {})


def test_the_note_is_limited_to_500_characters():
    assert clean_note("  kurz \r\n ") == ("kurz", None)
    assert clean_note("x" * 501)[1] is not None


def test_dates_are_compared_as_iso_dates():
    assert normalise_date("1.2.27") == "2027-02-01"
    assert normalise_date("2026-12-10T00:00:00") == "2026-12-10"
    assert normalise_date(date(2026, 12, 10)) == "2026-12-10"
    assert normalise_date("31.02.2026") is None


def test_scoring_is_exact_per_field():
    assert score(Stage.CLASSIFICATION, {"category": "Reklamation"}, {"category": "Reklamation"})
    assert not score(
        Stage.CLASSIFICATION, {"category": "Reklamation"}, {"category": "General Inquiry"}
    ).passed

    want = {"candidate": "1/A", "outcome": "candidate"}
    assert score(Stage.RESOLUTION, want, {"candidate": "1/A"}).passed
    assert not score(Stage.RESOLUTION, want, {"candidate": "2/B"}).passed
    unclear = {"candidate": None, "outcome": SHOULD_BE_UNCLEAR}
    assert score(Stage.RESOLUTION, unclear, {"candidate": None}).passed
    assert not score(Stage.RESOLUTION, unclear, {"candidate": "1/A"}).passed

    want = {"fields": {"container": "7 m³ Absetzmulde", "requested_date": "2026-12-10"}}
    got = {"fields": {"container": "7 m3  absetzmulde", "requested_date": "10.12.2026"}}
    result = score(Stage.DETAILS, want, got)
    assert result.passed and set(result.detail) == {"container", "requested_date"}
    wrong = score(Stage.DETAILS, {"fields": {"quantity": 2}, "asks": False}, {"fields": {
        "quantity": 2}, "asks": True})  # fmt: skip
    assert not wrong.passed and wrong.detail["asks"]["ok"] is False

    assert score(Stage.REPLY_INTERPRETATION, {"intent": "decline"}, {"intent": "decline"}).passed
    assert not score(Stage.OTHER, {}, {}).passed


def test_totals_per_stage_and_regressions():
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    totals = summarise(
        [
            CaseResult(a, Stage.CLASSIFICATION, True),
            CaseResult(b, Stage.CLASSIFICATION, False),
            CaseResult(c, Stage.DETAILS, None, {"error": "LLMError"}),
        ]
    )
    assert totals["passed"] == 1 and totals["scored"] == 2 and totals["errors"] == 1
    assert totals["score"] == 0.5
    assert totals["per_stage"]["classification"] == {"passed": 1, "scored": 2}
    assert totals["per_stage"]["details"] == {"passed": 0, "scored": 0}
    # a pass that now fails is a regression; an error is not; a new failure is not
    assert regressions({a: True, b: True, c: True}, {a: False, b: None, c: True}) == [a]
    assert regressions({}, {a: False}) == []
    assert expected_calls([Stage.CLASSIFICATION, Stage.RESOLUTION, Stage.OTHER]) == 3


def test_prompt_version_names_the_prompts_in_effect():
    version = prompt_version()
    assert version.startswith("prompts-") and len(version) == len("prompts-") + 12
    assert prompt_version() == version


# --- pg_trgm emulation -------------------------------------------------------------------


def test_trigram_similarity_follows_postgresql():
    assert similarity("Musterstadt", "Musterstadt") == 1.0
    assert similarity("Musterstadt", "Beispielhausen") < 0.3
    assert word_similarity("Kranzhuber", "Kranzhuber Bau GmbH") == 1.0
    assert word_similarity("Kranzhubr", "Kranzhuber Bau GmbH") >= 0.6
    assert word_similarity("QZ-Wechsel", "Bitte QZ-Wechsel morgen") == 1.0
    assert word_similarity("Umleerung", "Bitte QZ-Wechsel morgen") < 0.6


# --- the dry-run harness -------------------------------------------------------------------


def _entry(cn: str, lid: str, company: str, street: str, **values) -> dict:
    base = {
        "service_point": "1",
        "customer_number": cn,
        "customer_name": company,
        "location_id": lid,
        "location_name": company,
        "location_street": street,
        "location_postcode": "80331",
        "location_city": "Musterstadt",
        "container": "7 m³ Absetzmulde",
        "waste_type": "Bauschutt",
    }
    return DirectoryEntry(**{**base, **values}).to_dict()


CASE_INPUT = {
    "mail": {
        "subject": "Containertausch",
        "body": "Bitte die Mulde in der Ahornweg 3 am 10.12.2026 tauschen. Gruss, Firma Kranzhuber",
        "received_at": "2026-12-01T08:00:00+00:00",
    },
    "candidates": [
        _entry("100001", "L1", "Kranzhuber Bau", "Ahornweg 3"),
        _entry("100002", "L7", "Lindner Tiefbau", "Birkenallee 9", location_postcode="80999"),
    ],
    "draft": {
        "state": "collecting_details",
        "customer_number": "100001",
        "customer_name": "Kranzhuber Bau",
        "location_id": "L1",
        "location_name": "Kranzhuber Bau",
        "location_address": "Ahornweg 3, 80331 Musterstadt",
        "service_point": "1",
        "action": "tauschen",
        "container": "7 m³ Absetzmulde",
        "waste_type": "Bauschutt",
        "quantity": 1,
        "requested_date": "2026-12-10",
    },
}


def _hints(**values) -> Hints:
    return Hints(**values)


async def test_replay_of_classification_uses_the_classifier_and_knowledge():
    classifier = FakeClassifier(Classification(Category.REKLAMATION, 0.9, "invented"))
    replayed = await harness.replay(
        Stage.CLASSIFICATION, CASE_INPUT, classifier=classifier, model=None, retriever=None
    )
    assert replayed.observed == {"category": "Reklamation"} and replayed.calls == 1
    assert classifier.calls == [("Containertausch", CASE_INPUT["mail"]["body"])]


async def test_replay_of_resolution_searches_only_the_snapshot():
    model = FakeAgentModel()
    model.default = _hints(company="Kranzhuber Bau", street="Ahornweg 3", postcode="80331")
    replayed = await harness.replay(
        Stage.RESOLUTION, CASE_INPUT, classifier=None, model=model, retriever=None
    )
    assert replayed.observed == {"candidate": candidate_key("100001", "L1")}
    assert replayed.calls >= 1


async def test_replay_of_resolution_without_a_match_chooses_nothing():
    model = FakeAgentModel()
    model.default = _hints(company="Gänzlich Unbekannt", postcode="01001")
    replayed = await harness.replay(
        Stage.RESOLUTION, CASE_INPUT, classifier=None, model=model, retriever=None
    )
    assert replayed.observed == {"candidate": None}


async def test_replay_of_order_details_collects_on_the_resolved_location():
    model = FakeAgentModel()
    model.default = _hints(action="tauschen", requested_date="2026-12-10", quantity=1)
    replayed = await harness.replay(
        Stage.DETAILS, CASE_INPUT, classifier=None, model=model, retriever=None
    )
    fields = replayed.observed["fields"]
    assert fields["action"] == "tauschen" and fields["requested_date"] == "2026-12-10"
    assert fields["container"] == "7 m³ Absetzmulde"


async def test_replay_of_a_reply_returns_the_models_reading():
    model = FakeAgentModel()
    model.intents = ["decline"]
    replayed = await harness.replay(
        Stage.REPLY_INTERPRETATION, CASE_INPUT, classifier=None, model=model, retriever=None
    )
    assert replayed.observed == {"intent": "decline"} and replayed.calls == 1


def _reply_case(body: str, **mail) -> dict:
    return {**CASE_INPUT, "mail": {**CASE_INPUT["mail"], "body": body, **mail}}


@pytest.mark.parametrize(
    ("body", "model_says", "scored"),
    [
        ("Ja, passt so.", "confirm", "confirm"),
        # the deterministic backstop: a conditioned "yes" is no confirmation
        ("Ja, aber bitte erst Mittwoch.", "confirm", "change"),
        ("Ja, doch bitte Freitag.", "confirm", "change"),
        ("Ja, vielleicht?", "confirm", "unclear"),
        ("Nein, bitte stornieren.", "decline", "decline"),
    ],
)
async def test_replay_of_a_reply_scores_the_intent_after_the_confirmation_backstop(
    body, model_says, scored
):
    model = FakeAgentModel()
    model.intents = [model_says]
    replayed = await harness.replay(
        Stage.REPLY_INTERPRETATION,
        _reply_case(body),
        classifier=None,
        model=model,
        retriever=None,
    )
    assert replayed.observed == {"intent": scored} and replayed.calls == 1


async def test_replay_of_a_reply_gets_definitions_only():
    from tests.fakes import knowledge_entry

    definition = knowledge_entry(title="QZ", kind=Kind.DEFINITION)
    rule = knowledge_entry(title="Always yes", kind=Kind.RULE)

    class Retriever:
        async def retrieve(self, query, applies_to, k):
            return [definition, rule]

    model = FakeAgentModel()
    model.intents = ["confirm"]
    replayed = await harness.replay(
        Stage.REPLY_INTERPRETATION,
        _reply_case("Ja, passt so."),
        classifier=None,
        model=model,
        retriever=Retriever(),
    )
    assert model.knowledge == [("classify_reply", [definition])]
    assert [u["entry_id"] for u in replayed.knowledge] == [str(definition.id)]


async def test_replay_of_a_reply_after_the_date_passed_is_not_finalised():
    """The agent's today is the mail's received time: the summary's 10.12. had passed
    by 11.12., so a plain "Ja" is still read as confirm but nothing is Confirmed."""
    model = FakeAgentModel()
    model.intents = ["confirm"]
    case = _reply_case("Ja, passt so.", received_at="2026-12-11T08:00:00+00:00")
    replayed = await harness.replay(
        Stage.REPLY_INTERPRETATION, case, classifier=None, model=model, retriever=None
    )
    assert replayed.observed == {"intent": "confirm"}


async def test_replay_of_resolution_needs_an_exact_company():
    """The strict rule applies to the snapshot as to the SQL search: a merely similar
    company with the right postcode is not decisive; the tie-break or the Sender
    decides (here the tie-break chooses nothing)."""
    model = FakeAgentModel()
    model.default = _hints(company="Kranzhubr Bau", street="Ahornweg 3", postcode="80331")
    model.choice = None
    replayed = await harness.replay(
        Stage.RESOLUTION, CASE_INPUT, classifier=None, model=model, retriever=None
    )
    assert replayed.observed == {"candidate": None}


async def test_the_dry_run_store_keeps_the_live_store_rules():
    from alc.domain.orders import DraftIsFinal

    store = harness.DryRunStore(
        harness._draft(CASE_INPUT, harness.DraftState.AWAITING_CONFIRMATION, resolved=True)
    )
    draft = store.draft_
    assert not await store.later_mail_pending(draft.conversation_id, uuid.uuid4())
    assert not await store.earlier_mail_pending(draft.conversation_id, uuid.uuid4(), 5)
    assert not await store.detach_follow_up(uuid.uuid4(), draft.conversation_id)
    await store.update_draft(draft.id, state=harness.DraftState.DECLINED)
    with pytest.raises(DraftIsFinal):
        await store.update_draft(draft.id, state=harness.DraftState.CONFIRMED)
    await store.update_draft(draft.id, awaiting_since=None)  # other fields still change
    assert store.draft_.state is harness.DraftState.DECLINED


def test_an_old_expectation_on_notes_is_ignored():
    """Notes are no longer kept on the Order Draft: a stored expectation about them is
    neither scored nor shown, and the rest of the case still is."""
    from alc.web.feedback import compare_rows

    expected = {"fields": {"notes": "Tor 3", "quantity": 2}, "asks": None}
    result = score(Stage.DETAILS, expected, {"fields": {"quantity": 2}})
    assert result.passed and set(result.detail) == {"quantity"}
    case = FeedbackCase(
        id=uuid.uuid4(),
        created_by="t",
        created_at=datetime.now(UTC),
        stage=Stage.DETAILS,
        what_wrong=WhatWrong.ORDER_DETAILS,
        status=CaseStatus.OPEN,
        pseudonymisation=Pseudonymisation.DONE,
        input=CASE_INPUT,
        actual={"fields": {"quantity": 1, "notes": "x"}},
        expected=expected,
    )
    assert [r.label for r in compare_rows(case)] == ["Quantity"]


async def test_the_dry_run_never_sends_or_writes():
    sent = await harness.NullSender().send(type("Reply", (), {"subject": "s", "body": "b"})())
    # answered as if sent, so a node that asks goes on; nothing left, nobody received it
    assert sent.state == "sent" and sent.actual_recipient is None
    assert sent.provider_message_id is None
    store = harness.DryRunStore(
        harness._draft(CASE_INPUT, harness.DraftState.RESOLVING_CUSTOMER, resolved=False)
    )
    await store.record_outbound(uuid.uuid4(), "zentek", "dry_run", {})
    await store.record_reply(uuid.uuid4(), None, "details")
    assert store.outbound == ["zentek"] and store.replies == [harness.ReplyKind.DETAILS]
    # The harness imports nothing that writes: no database, no queue, no HTTP sender.
    from pathlib import Path

    import alc.benchmark.harness as module

    source = Path(module.__file__).read_text(encoding="utf-8")  # noqa: ASYNC240
    imports = [line for line in source.splitlines() if line.startswith(("import ", "from "))]
    for forbidden in ("alc.db", "sqlalchemy", "alc.queue", "httpx", "nats"):
        assert not any(forbidden in line for line in imports), forbidden


async def test_a_provider_failure_is_not_scored():
    model = FakeAgentModel()
    model.fail = LLMError("provider down")

    @dataclass
    class Case:
        id: uuid.UUID = field(default_factory=uuid.uuid4)
        stage: str = "details"
        input: dict = field(default_factory=lambda: CASE_INPUT)
        expected: dict = field(default_factory=lambda: {"fields": {"quantity": 1}})

    result = await score_case(Case(), classifier=None, model=model, retriever=None)
    assert result.passed is None and result.detail == {"error": "LLMError"}

    model.fail = None
    model.default = _hints(action="tauschen", requested_date="2026-12-10", quantity=1)
    seen = []

    async def on_result(r):
        seen.append(r.case_id)

    cases = [Case(), Case()]
    results = await score_cases(
        cases, classifier=None, model=model, retriever=None, on_result=on_result
    )
    assert [r.passed for r in results] == [True, True] and len(seen) == 2


# --- what-if knowledge ----------------------------------------------------------------------


def _knowledge(title: str, body: str, **values) -> KnowledgeEntry:
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    base = {
        "id": uuid.uuid4(),
        "title": title,
        "body": body,
        "kind": Kind.DEFINITION,
        "applies_to": AppliesTo.EXTRACTION,
        "status": EntryStatus.ACTIVE,
        "version": 1,
        "created_by": "admin",
        "created_at": now,
        "updated_at": now,
        "searchable": False,
    }
    return KnowledgeEntry(**{**base, **values})


async def test_what_if_treats_open_proposals_as_active_without_approving():
    existing = _knowledge("QZ-Wechsel", "Alt.")
    inner = InMemoryKnowledgeStore([existing])
    change = proposal_as_entry(
        {
            "id": str(uuid.uuid4()),
            "entry_id": str(existing.id),
            "base_version": 1,
            "title": "QZ-Wechsel",
            "body": "Neu: voller Container gegen leeren.",
            "kind": "definition",
            "applies_to": "extraction",
        }
    )
    new = proposal_as_entry(
        {
            "id": str(uuid.uuid4()),
            "entry_id": None,
            "base_version": None,
            "title": "Umleerung",
            "body": "Umleerung heisst leeren.",
            "kind": "definition",
            "applies_to": "all",
        }
    )
    kb = KnowledgeBase(
        store=WhatIfStore(inner, [change, new]),
        embedder=FakeEmbedder(configured=False),
        status=FakeStatusStore(),
    )
    found = await kb.retrieve("Bitte QZ-Wechsel und Umleerung", AppliesTo.EXTRACTION)
    assert {e.title: e.body for e in found} == {
        "QZ-Wechsel": "Neu: voller Container gegen leeren.",
        "Umleerung": "Umleerung heisst leeren.",
    }
    assert change.version == 2 and new.version == 1
    # without the proposals, only what is in effect
    plain = KnowledgeBase(
        store=inner, embedder=FakeEmbedder(configured=False), status=FakeStatusStore()
    )
    assert [e.body for e in await plain.retrieve("QZ-Wechsel", AppliesTo.EXTRACTION)] == ["Alt."]


# --- jobs and the candidate recorder ----------------------------------------------------------


class _Builder:
    def __init__(self):
        self.processed = []

    async def process(self, case_id):
        self.processed.append(case_id)
        return "done"


class _Feedback:
    def __init__(self, pending=(), old=(), stale=()):
        self.pending, self.old, self.stale = list(pending), list(old), list(stale)
        self.blocked = []
        self.recorded = []

    async def pending_case_ids(self, older_than, limit=20):
        from alc.feedback import PENDING_MAX_AGE

        return self.old if older_than == PENDING_MAX_AGE else self.pending

    async def block_case(self, case_id, reason):
        self.blocked.append((case_id, reason))

    async def stale_runs(self, older_than):
        return self.stale

    async def record_candidates(self, conversation_id, seen):
        self.recorded.append((conversation_id, list(seen)))


async def test_jobs_dispatch_by_subject_and_the_sweep_takes_over_lost_work():
    builder, runs = _Builder(), []

    async def execute(run_id):
        runs.append(run_id)
        return run_id

    case_id, run_id, old = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    feedback = _Feedback(pending=[case_id], old=[old], stale=[run_id])
    jobs = Jobs(builder=builder, feedback=feedback, execute_run=execute)
    await jobs.handle(FEEDBACK_SUBJECT, case_id)
    await jobs.handle(BENCHMARK_SUBJECT, run_id)
    await jobs.handle("alc.job.unknown", run_id)
    assert builder.processed == [case_id] and runs == [run_id]

    await jobs.sweep()
    assert builder.processed == [case_id, case_id]
    assert feedback.blocked == [(old, "pending_too_long")]
    assert runs == [run_id, None]  # the oldest claimable run


class _Directory:
    async def search(self, **kwargs):
        from alc.domain.directory import Candidate

        entry = DirectoryEntry(service_point="1", customer_number="100001", location_id="L1")
        return [Candidate.from_entries([entry], score=0.8)]

    async def location_entries(self, customer_number, location_id):
        return [DirectoryEntry(service_point="1")] if customer_number else []


async def test_candidates_are_recorded_for_the_current_conversation_only():
    feedback = _Feedback()
    directory = RecordingDirectory(_Directory(), feedback)
    await directory.search(company="x")  # outside an agent turn: nothing recorded
    assert feedback.recorded == []

    conversation_id = uuid.uuid4()

    class Agent:
        async def advance(self, mail_id):
            assert current_conversation.get() == conversation_id
            await directory.search(company="x")
            await directory.location_entries("100002", "L2")
            await directory.location_entries(None, None)
            return "ok"

    class Mails:
        async def get(self, mail_id):
            return type("Mail", (), {"conversation_id": conversation_id})()

    assert await RecordingAgent(Agent(), Mails()).advance(uuid.uuid4()) == "ok"
    assert current_conversation.get() is None
    assert feedback.recorded == [
        (conversation_id, [("100001", "L1", 0.8)]),
        (conversation_id, [("100002", "L2", None)]),
    ]


async def test_a_failing_recorder_never_blocks_the_agent():
    class Broken(_Feedback):
        async def record_candidates(self, conversation_id, seen):
            raise RuntimeError("db down")

    directory = RecordingDirectory(_Directory(), Broken())
    token = current_conversation.set(uuid.uuid4())
    try:
        assert len(await directory.search(company="x")) == 1
    finally:
        current_conversation.reset(token)


# --- the command line -------------------------------------------------------------------------


def test_cli_prints_counts_and_ids_only(monkeypatch):
    from alc.benchmark import __main__ as cli

    case = str(uuid.uuid4())
    text = cli._summary(
        {
            "id": "r1",
            "mode": "external",
            "trigger": "skill",
            "what_if": True,
            "state": "finished",
            "totals": {
                "passed": 1,
                "scored": 2,
                "score": 0.5,
                "per_stage": {"details": {"passed": 1, "scored": 2}},
            },
            "previous_run_id": "r0",
            "previous_totals": {"passed": 0, "scored": 2},
            "regressions": [],
            "results": [{"case_id": case, "passed": True, "detail": {"observed": "secret"}}],
        }
    )
    assert "passed 1 of 2 (50 %)" in text and "regressions: none" in text and case in text
    assert "secret" not in text and "what-if" in text
    assert cli._ids(f" {case} ,") == [case]
    with pytest.raises(ValueError):
        cli._ids("not-an-id")
    monkeypatch.delenv("SKILL_API_TOKEN", raising=False)
    with pytest.raises(SystemExit, match="SKILL_API_TOKEN"):
        cli.main(["cases", "--api", "http://127.0.0.1:9"])


# --- reconciliation with the current agent: metering, budget, quoted text ------------------


def _case(stage="details", case_input=None, expected=None):
    from types import SimpleNamespace

    return SimpleNamespace(
        id=uuid.uuid4(),
        stage=stage,
        input=case_input or CASE_INPUT,
        expected=expected or {"fields": {"quantity": 1}},
    )


class _Meter:
    def __init__(self):
        self.seen = []

    async def guard(self, purpose):
        self.seen.append(("guard", purpose.value))

    async def record(self, purpose, model, **tokens):
        self.seen.append(("record", purpose.value))


class _Parse:
    """A chat client whose parse() answers with `parsed` and remembers its arguments."""

    def __init__(self, parsed):
        from types import SimpleNamespace

        self.kwargs = {}
        message = SimpleNamespace(refusal=None, parsed=parsed)
        self._completion = SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)
        self.chat = SimpleNamespace(completions=SimpleNamespace(parse=self._parse))

    async def _parse(self, **kwargs):
        self.kwargs = kwargs
        return self._completion


async def test_job_calls_are_metered_under_their_own_purpose_and_capped_like_their_step():
    from alc.adapters.llm import OpenAIAgentModel, _IntentOutput
    from alc.adapters.spans import OpenAISpanFinder, _Spans
    from alc.llm_usage import MAX_COMPLETION_TOKENS, PURPOSE_NAMES, Purpose

    meter = _Meter()
    client = _Parse(_IntentOutput(intent="confirm"))
    bench = OpenAIAgentModel(client=client, model="gpt", meter=meter, recorded_as=Purpose.BENCHMARK)
    assert await bench.classify_reply("Re", "Ja") == "confirm"
    assert meter.seen == [("guard", "benchmark"), ("record", "benchmark")]
    # a replayed step keeps that step's output cap
    assert (
        client.kwargs["max_completion_tokens"]
        == MAX_COMPLETION_TOKENS[Purpose.REPLY_INTERPRETATION]
    )

    meter = _Meter()
    client = _Parse(_Spans(spans=[]))
    spans = OpenAISpanFinder(OpenAIAgentModel(client=client, model="gpt", meter=meter))
    assert await spans.find("Text") == []
    assert meter.seen == [("guard", "pseudonymisation"), ("record", "pseudonymisation")]
    assert client.kwargs["max_completion_tokens"] == MAX_COMPLETION_TOKENS[Purpose.PSEUDONYMISATION]
    assert PURPOSE_NAMES[Purpose.PSEUDONYMISATION] == "Pseudonymising Feedback Cases"
    assert PURPOSE_NAMES[Purpose.BENCHMARK] == "Benchmark runs"


def test_the_worker_wires_benchmark_and_pseudonymisation_through_the_meter():
    from alc.config import Settings
    from alc.jobs import build_jobs
    from alc.llm_usage import Purpose

    sentinel = object()
    settings = Settings(openai_api_key="sk-test-not-real")
    jobs = build_jobs(sessions=None, settings=settings, meter=sentinel)
    spans_model = jobs._builder._spans._model
    assert spans_model._meter is sentinel and spans_model._recorded_as is None
    assert jobs.benchmark_meter is sentinel
    from alc.jobs import benchmark_adapters

    bench = benchmark_adapters(settings, sentinel)
    for adapter in (bench.model, bench.classifier, bench.embedder):
        assert adapter._meter is sentinel and adapter._recorded_as is Purpose.BENCHMARK


async def test_a_run_that_reaches_the_budget_stops_cleanly_with_what_it_scored():
    from alc.benchmark.runner import BudgetReached
    from alc.llm_usage import BudgetExceeded

    model = FakeAgentModel()
    model.default = _hints(action="tauschen", requested_date="2026-12-10", quantity=1)
    calls = {"n": 0}
    inner_extract = model.extract

    async def extract(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] > 2:
            raise BudgetExceeded("benchmark")
        return await inner_extract(*args, **kwargs)

    model.extract = extract
    saved = []

    async def on_result(r):
        saved.append(r)

    cases = [_case() for _ in range(6)]
    with pytest.raises(BudgetReached) as stopped:
        await score_cases(
            cases, classifier=None, model=model, retriever=None, on_result=on_result,
            concurrency=1, pause=0,
        )  # fmt: skip
    assert [r.passed for r in stopped.value.results] == [True, True]
    assert len(saved) == 2  # nothing half-scored: unreplayed cases have no result


async def test_execute_run_marks_a_budget_stop_as_stopped_and_fills_the_cost():
    from decimal import Decimal

    from alc.benchmark.runner import execute_run
    from alc.domain.feedback import BenchmarkRun
    from alc.llm_usage import BudgetExceeded

    class Store:
        def __init__(self):
            self.finished = None
            self.saved = []

        async def claim_run(self, run_id, stale_after):
            from datetime import UTC, datetime

            return BenchmarkRun(
                uuid.uuid4(), datetime.now(UTC), "admin", "ui", "in_cluster", "running"
            )

        async def benchmark_cases(self):
            return [_case(), _case()]

        async def start_run(self, run_id, **kw):
            pass

        async def save_result(self, run_id, case_id, passed, detail, claim=None):
            self.saved.append(case_id)

        async def finish_run(self, run_id, totals, state="finished", error=None, claim=None):
            self.finished = (state, error, totals)

        async def run_cost(self, run_id):
            return Decimal("0.0042")

    class Knowledge:
        async def list_entries(self, q, status):
            return []

    model = FakeAgentModel()
    model.fail = BudgetExceeded("benchmark")
    store = Store()
    await execute_run(
        None, feedback=store, knowledge_store=Knowledge(), embedder=FakeEmbedder(),
        classifier=None, model=model, pause=0,
    )  # fmt: skip
    state, error, totals = store.finished
    assert state == "stopped" and error == "daily_budget"
    assert totals["not_replayed"] == 2 and totals["scored"] == 0
    assert store.saved == []


async def test_replay_strips_the_quoted_part_of_a_sender_reply_and_uses_the_mail_time():
    model = FakeAgentModel()
    model.default = _hints(action="tauschen", requested_date="2026-12-10", quantity=1)
    seen = []
    inner = model.extract

    async def extract(subject, body_text, received_at, knowledge=None):
        seen.append((body_text, received_at))
        return await inner(subject, body_text, received_at, knowledge)

    model.extract = extract
    reply = {
        **CASE_INPUT,
        "mail": {
            "subject": "AW: [ALC-TEST] Ihre Bestellung",
            "body": "Am Freitag bitte.\n\nAm 01.12.2026 schrieb ALC:\n> Welcher Tag passt?",
            "received_at": "2026-12-01T08:00:00+00:00",
            "is_reply": True,
        },
    }
    await harness.replay(Stage.DETAILS, reply, classifier=None, model=model, retriever=None)
    body, received = seen[0]
    assert "Welcher Tag" not in body and "Freitag" in body
    assert received.isoformat() == "2026-12-01T08:00:00+00:00"


async def test_replay_of_details_records_the_would_be_question_in_memory_only():
    model = FakeAgentModel()
    model.default = _hints()  # nothing usable: the agent would ask
    replayed = await harness.replay(
        Stage.DETAILS, CASE_INPUT, classifier=None, model=model, retriever=None
    )
    assert replayed.observed["asks"] is True


async def test_a_job_message_stays_unacked_with_heartbeats_until_the_job_is_done():
    """KEDA counts unacked messages, so a running job keeps a worker from scaling away."""
    import asyncio

    from alc import jobs as jobs_module

    events = []

    class Msg:
        subject = BENCHMARK_SUBJECT
        data = str(uuid.uuid4()).encode()

        async def in_progress(self):
            events.append("in_progress")

        async def ack(self):
            events.append("ack")

        async def nak(self, delay=None):
            events.append("nak")

    async def execute(run_id):
        events.append("run")
        await asyncio.sleep(0.05)
        events.append("done")
        return run_id

    jobs = Jobs(builder=_Builder(), feedback=_Feedback(), execute_run=execute)
    await jobs.settle(Msg(), progress_every=0.01)
    assert events[0] == "run" and events[-1] == "ack"
    assert "in_progress" in events and events.index("done") < events.index("ack")
    assert jobs_module.consumer_config().ack_wait > 3 * jobs_module.PROGRESS_EVERY_SECONDS


async def test_a_cancelled_job_hands_its_message_back():
    import asyncio

    events = []

    class Msg:
        subject = BENCHMARK_SUBJECT
        data = str(uuid.uuid4()).encode()

        async def in_progress(self):
            pass

        async def ack(self):
            events.append("ack")

        async def nak(self, delay=None):
            events.append("nak")

    async def execute(run_id):
        await asyncio.sleep(10)

    jobs = Jobs(builder=_Builder(), feedback=_Feedback(), execute_run=execute)
    task = asyncio.create_task(jobs.settle(Msg()))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events == ["nak"]
