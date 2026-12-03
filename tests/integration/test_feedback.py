"""Feedback Cases and the Benchmark against real PostgreSQL and NATS: pseudonymisation
in the worker (fail closed), the retention purge, Benchmark runs and the rules for
marking a case addressed, the Feedback page and the improvement skill's API (including
everything it must not be able to do). All names, numbers and texts are invented."""

from __future__ import annotations

import random
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, text

from alc.benchmark.runner import execute_run
from alc.db.conversations import SqlConversationStore
from alc.db.directory import SqlLocationDirectory
from alc.db.feedback import NotAllowed, SqlFeedbackStore
from alc.db.knowledge import SqlKnowledgeStore
from alc.db.models import AuditLogRow, FeedbackCaseRow
from alc.db.repositories import SqlMailStore
from alc.db.session import make_engine, make_sessionmaker
from alc.domain import Category, Classification
from alc.domain.directory import DirectoryEntry
from alc.domain.feedback import CaseStatus, Pseudonymisation, Stage, WhatWrong, candidate_key
from alc.domain.knowledge import AppliesTo, EntryDraft, Kind, ProposalSource
from alc.feedback import CaseBuilder
from alc.web.app import create_app
from tests.fakes import (
    BASE_TIME,
    FakeAgentModel,
    FakeClassifier,
    FakeEmbedder,
    FakeSpanFinder,
    fetched_mail,
)

SENDER = "Wiebke Quandtmeier"
COMPANY = "Kranzhuber Bau GmbH"
BODY = (
    "Guten Tag,\n\nbitte am 10.12.2026 die 7 m³ Absetzmulde Bauschutt an der Baustelle "
    "Ahornweg 3, 80331 Musterstadt tauschen. QZ-Wechsel wie immer.\n"
    "Rückfragen gern an 0171 2345678 oder w.quandtmeier@kranzhuber.example.\n\n"
    f"Mit freundlichen Grüßen\n{SENDER}\n{COMPANY}"
)
RAW_VALUES = (
    "Quandtmeier",
    "Kranzhuber",
    "Ahornweg",
    "80331",
    "Musterstadt",
    "2345678",
    "kranzhuber.example",
    "100001",
)


FakeSpans = FakeSpanFinder  # the model's span pass: here it finds nothing more


def _entry(cn, lid, company, street, **values) -> DirectoryEntry:
    return DirectoryEntry(
        **{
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
            **values,
        }
    )


async def _conversation(sessions, n=1, category=Category.NEW_ORDER_REQUEST):
    mails = SqlMailStore(sessions)
    (mail_id,) = await mails.insert_new(
        [
            fetched_mail(
                n,
                subject="Containertausch Baustelle",
                body_text=BODY,
                sender_name=SENDER,
                sender_address="w.quandtmeier@kranzhuber.example",
            )
        ]
    )
    await mails.store_classification(mail_id, Classification(category, 0.9, "x"), BASE_TIME)
    conversations = SqlConversationStore(sessions)
    conversation = await conversations.start_for_mail(mail_id)
    directory = SqlLocationDirectory(sessions)
    await directory.upsert(
        [
            _entry("100001", "L1", COMPANY, "Ahornweg 3"),
            _entry("100002", "L7", "Lindner Tiefbau", "Birkenallee 9", service_point="2"),
        ],
        datetime.now(UTC),
    )
    feedback = SqlFeedbackStore(sessions)
    await feedback.record_candidates(
        conversation.id, [("100001", "L1", 0.9), ("100002", "L7", 0.5)]
    )
    draft = await conversations.draft(conversation.id)
    await conversations.update_draft(
        draft.id,
        state=draft.state,
        customer_number="100002",
        customer_name="Lindner Tiefbau",
        location_id="L7",
        location_name="Lindner Tiefbau",
    )
    return mail_id, conversation.id


def _builder(sessions, spans=None, seed=3) -> CaseBuilder:
    return CaseBuilder(
        feedback=SqlFeedbackStore(sessions),
        mails=SqlMailStore(sessions),
        conversations=SqlConversationStore(sessions),
        directory=SqlLocationDirectory(sessions),
        knowledge=SqlKnowledgeStore(sessions),
        spans=spans or FakeSpans(),
        prompt_version="prompts-test",
        rng_factory=lambda: random.Random(seed),  # noqa: S311
    )


async def _resolution_case(sessions, n=1, note="Firma Kranzhuber ist richtig, nicht Lindner."):
    mail_id, conversation_id = await _conversation(sessions, n)
    feedback = SqlFeedbackStore(sessions)
    case_id = await feedback.create_case(
        stage=Stage.RESOLUTION,
        what_wrong=WhatWrong.CUSTOMER_LOCATION,
        inbound_mail_id=mail_id,
        conversation_id=conversation_id,
        expected={"candidate": candidate_key("100001", "L1"), "outcome": "candidate"},
        note=note,
        actor="admin",
    )
    return feedback, case_id, mail_id, conversation_id


async def test_a_case_is_pseudonymised_and_no_raw_value_is_stored(sessions):
    feedback, case_id, _, _ = await _resolution_case(sessions)
    pending = await feedback.get_case(case_id)
    assert pending.pseudonymisation is Pseudonymisation.PENDING and pending.input is None

    spans = FakeSpans()
    assert await _builder(sessions, spans).process(case_id) == "done"
    assert await _builder(sessions, spans).process(case_id) == "skipped"  # only once

    case = await feedback.get_case(case_id)
    assert case.pseudonymisation is Pseudonymisation.DONE
    assert case.replaced_count and case.replaced_count >= 8
    async with sessions() as s:
        row = await s.get(FeedbackCaseRow, case_id)
        stored = str([row.pseudonymised_input, row.actual_output, row.expected_output, row.note])
        assert row.pending_expected is None and row.pending_note is None
    for raw in RAW_VALUES:
        assert raw not in stored, raw
    # what makes the case useful is kept
    body = case.input["mail"]["body"]
    for kept in ("10.12.2026", "7 m³ Absetzmulde", "Bauschutt", "tauschen", "QZ-Wechsel"):
        assert kept in body
    assert case.input["mail"]["body"].count("\n") == BODY.count("\n")
    # expected and actual point at the snapshot's (pseudonymised) candidates
    keys = {candidate_key(e["customer_number"], e["location_id"]) for e in case.input["candidates"]}
    assert case.expected["candidate"] in keys and case.actual["candidate"] in keys
    assert case.expected["candidate"] != case.actual["candidate"]
    assert case.note and "Kranzhuber" not in case.note
    assert case.prompt_version == "prompts-test"
    # the model span pass saw the text with the known values already replaced
    assert all(raw not in spans.texts[0] for raw in ("Quandtmeier", "Kranzhuber"))
    # audit: ids only
    async with sessions() as s:
        audit = (await s.scalars(select(AuditLogRow))).all()
    assert "feedback_case_created" in [a.action for a in audit]
    assert all("Kranzhuber" not in str(a.detail) for a in audit)


async def test_candidates_with_waste_catalogue_codes_are_pseudonymised_not_blocked(sessions):
    """Directory entries from order history carry AVV codes ("17 09 04") and their
    descriptions, which hold more codes; they are kept, and must not block the case."""
    feedback, case_id, _, _ = await _resolution_case(sessions)
    avv = {
        "avv_code": "17 09 04",
        "avv_description": "gemischte Bau- und Abbruchabfälle mit Ausnahme derjenigen, "
        "die unter 17 09 01, 17 09 02 und 17 09 03 fallen",
    }
    await SqlLocationDirectory(sessions).upsert(
        [
            _entry("100001", "L1", COMPANY, "Ahornweg 3", **avv),
            _entry("100002", "L7", "Lindner Tiefbau", "Birkenallee 9", service_point="2", **avv),
        ],
        datetime.now(UTC),
    )
    assert await _builder(sessions).process(case_id) == "done"
    case = await feedback.get_case(case_id)
    assert {e["avv_code"] for e in case.input["candidates"]} == {"17 09 04"}
    assert all("17 09 03" in e["avv_description"] for e in case.input["candidates"])
    stored = str(case.input)
    for raw in RAW_VALUES:
        assert raw not in stored, raw


async def test_without_a_model_or_when_the_verifier_objects_nothing_is_stored(sessions):
    feedback, case_id, _, _ = await _resolution_case(sessions)
    assert await _builder(sessions, FakeSpans(configured=False)).process(case_id) == "blocked"
    case = await feedback.get_case(case_id)
    assert case.pseudonymisation is Pseudonymisation.BLOCKED
    assert case.input is None and case.note is None and case.blocked_reason
    async with sessions() as s:
        raw = await s.scalar(
            text(
                "SELECT count(*) FROM feedback_case WHERE pending_expected IS NULL "
                "AND pending_note IS NULL AND pseudonymised_input IS NULL AND note IS NULL"
            )
        )
    assert raw == 1  # SQL NULL, not a JSON null

    # The verifier objects: retried with fresh placeholders, then blocked without text.
    feedback, case_id, _, _ = await _resolution_case(sessions, n=2)
    from alc.domain import pseudonymise

    real_verify = pseudonymise.Pseudonymiser.verify
    pseudonymise.Pseudonymiser.verify = lambda self, texts: pseudonymise.Verdict(
        False, ("pattern:number",)
    )
    try:
        outcomes = []
        for _ in range(3):
            outcomes.append(await _builder(sessions).process(case_id))
            async with sessions.begin() as s:  # what the sweep's claim timeout would do
                await s.execute(text("UPDATE feedback_case SET claimed_at = NULL"))
    finally:
        pseudonymise.Pseudonymiser.verify = real_verify
    assert outcomes == ["retry", "retry", "blocked"]
    case = await feedback.get_case(case_id)
    assert case.blocked_reason == "verifier:pattern:number" and case.input is None


async def test_a_note_that_grows_past_500_characters_is_stored(sessions):
    """A person types at most 500 characters; placeholders can be longer than what they
    replace (an e-mail address becomes kontaktN@beispielN.invalid)."""
    note = " ".join(f"a{i}@k.example" for i in range(60))[:500]
    feedback, case_id, _, _ = await _resolution_case(sessions, note=note)
    assert await _builder(sessions).process(case_id) == "done"
    case = await feedback.get_case(case_id)
    assert case.pseudonymisation is Pseudonymisation.DONE
    assert len(case.note) > 500 and "k.example" not in case.note
    assert case.input["mail"]["received_at"].endswith("T12:00:00+01:00")  # the day only


async def test_the_purge_nulls_the_references_and_keeps_the_case(sessions):
    feedback, case_id, _, _ = await _resolution_case(sessions)
    await _builder(sessions).process(case_id)
    async with sessions.begin() as s:
        await s.execute(text("DELETE FROM conversation"))
        await s.execute(text("DELETE FROM inbound_mail"))
    case = await feedback.get_case(case_id)
    assert case is not None and case.inbound_mail_id is None and case.conversation_id is None
    assert case.pseudonymisation is Pseudonymisation.DONE and case.input


async def test_a_purged_source_blocks_a_pending_case(sessions):
    feedback, case_id, _, _ = await _resolution_case(sessions)
    async with sessions.begin() as s:
        await s.execute(text("DELETE FROM conversation"))
        await s.execute(text("DELETE FROM inbound_mail"))
    assert await _builder(sessions).process(case_id) == "blocked"
    assert (await feedback.get_case(case_id)).blocked_reason == "source_purged"


async def _classification_case(sessions, n, expected="Reklamation"):
    mails = SqlMailStore(sessions)
    (mail_id,) = await mails.insert_new([fetched_mail(n, subject=f"Mail {n}")])
    await mails.store_classification(
        mail_id, Classification(Category.GENERAL_INQUIRY, 0.6, "x"), BASE_TIME
    )
    feedback = SqlFeedbackStore(sessions)
    case_id = await feedback.create_case(
        stage=Stage.CLASSIFICATION,
        what_wrong=WhatWrong.CATEGORY,
        inbound_mail_id=mail_id,
        conversation_id=None,
        expected={"category": expected},
        note="",
        actor="admin",
    )
    assert await _builder(sessions).process(case_id) == "done"
    return case_id


async def _run(sessions, classifier, proposal_ids=()):
    feedback = SqlFeedbackStore(sessions)
    run_id = await feedback.create_run(trigger="cli", actor="admin", proposal_ids=proposal_ids)
    await execute_run(
        run_id,
        feedback=feedback,
        knowledge_store=SqlKnowledgeStore(sessions),
        embedder=FakeEmbedder(configured=False),
        classifier=classifier,
        model=FakeAgentModel(),
    )
    return await feedback.get_run(run_id)


async def test_benchmark_runs_score_cases_and_guard_marking_addressed(sessions):
    feedback = SqlFeedbackStore(sessions)
    complaint = await _classification_case(sessions, 1, "Reklamation")
    inquiry = await _classification_case(sessions, 2, "General Inquiry")

    says = lambda c: FakeClassifier(Classification(c, 0.9, "x"))  # noqa: E731
    baseline = await _run(sessions, says(Category.GENERAL_INQUIRY))
    assert baseline.state == "finished" and baseline.totals["passed"] == 1
    assert baseline.totals["per_stage"]["classification"] == {"passed": 1, "scored": 2}
    with pytest.raises(NotAllowed, match="did not pass"):
        await feedback.mark_addressed_by_run(complaint, baseline.id, "improvement_skill")

    # A what-if run (an open proposal treated as active) never marks a case addressed.
    kb = SqlKnowledgeStore(sessions)
    proposal = await kb.create_proposal(
        EntryDraft("Mail", "Invented rule.", Kind.RULE, AppliesTo.CLASSIFICATION),
        entry_id=None,
        rationale="Feedback Case",
        source=ProposalSource.IMPROVEMENT_SKILL,
        source_ref="fc",
        actor="improvement_skill",
    )
    what_if = await _run(sessions, says(Category.REKLAMATION), [str(proposal)])
    assert what_if.what_if and what_if.knowledge_snapshot["proposals"] == [str(proposal)]
    with pytest.raises(NotAllowed, match="what-if"):
        await feedback.mark_addressed_by_run(complaint, what_if.id, "improvement_skill")

    # Fixing one case by breaking another: a regression, so nothing is marked addressed.
    regressed = await _run(sessions, says(Category.REKLAMATION))
    assert await feedback.regressions(regressed) == [inquiry]
    with pytest.raises(NotAllowed, match="regressions"):
        await feedback.mark_addressed_by_run(complaint, regressed.id, "improvement_skill")

    class ByDetail:
        configured = True

        async def classify(self, subject, body_text, knowledge=None):
            category = Category.REKLAMATION if subject.endswith("1") else Category.GENERAL_INQUIRY
            return Classification(category, 0.9, "x")

    await _run(sessions, ByDetail())  # back to both right, against the regressed run
    final = await _run(sessions, ByDetail())
    assert final.totals["passed"] == 2 and await feedback.regressions(final) == []
    await feedback.mark_addressed_by_run(complaint, final.id, "improvement_skill")
    case = await feedback.get_case(complaint)
    assert case.status is CaseStatus.ADDRESSED and case.addressed_by_run == final.id
    with pytest.raises(NotAllowed, match="open"):
        await feedback.mark_addressed_by_run(complaint, final.id, "improvement_skill")
    # addressed cases keep being replayed; dismissed ones are not
    assert {c.id for c in await feedback.benchmark_cases()} == {complaint, inquiry}
    await feedback.set_status(inquiry, CaseStatus.DISMISSED, "admin", reason="not_a_mistake")
    assert {c.id for c in await feedback.benchmark_cases()} == {complaint}


async def test_only_one_in_cluster_run_runs_at_a_time(sessions):
    feedback = SqlFeedbackStore(sessions)
    await _classification_case(sessions, 1)
    first = await feedback.create_run(trigger="ui", actor="admin")
    second = await feedback.create_run(trigger="ui", actor="admin")
    claimed = await feedback.claim_run(first, timedelta(minutes=3))
    assert claimed is not None and claimed.id == first
    assert await feedback.claim_run(second, timedelta(minutes=3)) is None
    assert (await feedback.active_run()).id == first


# --- the Feedback page and the skill API ---------------------------------------------------

SKILL_TOKEN = "skill-token-test-only-at-least-32-chars"  # at least 32 characters
AUTH = {"Authorization": f"Bearer {SKILL_TOKEN}"}


def _csrf(html: str) -> str:
    return re.search(r'name="csrf_token" value="([^"]+)"', html)[1]


async def _truncate(database_url):
    engine = make_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE benchmark_result, benchmark_run, feedback_case, "
                    "conversation_candidate, inbound_mail, conversation, order_draft, "
                    "directory_entry, knowledge_use, knowledge_entry_version, "
                    "knowledge_proposal, knowledge_entry, audit_log, login_attempt CASCADE"
                )
            )
    finally:
        await engine.dispose()


@pytest.fixture
def web(migrated, nats_url):
    settings = migrated.model_copy(
        update={
            "nats_url": nats_url,
            "session_secret": SecretStr("integration-secret-not-real"),
            "skill_api_token": SecretStr(SKILL_TOKEN),
        }
    )
    with TestClient(create_app(settings=settings)) as client:
        client.portal.call(_truncate, settings.database_url)
        yield client, settings
        client.portal.call(_truncate, settings.database_url)


def _login(client):
    token = _csrf(client.get("/login").text)
    r = client.post(
        "/login",
        data={"username": "admin", "password": "test-only-password", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303


def _in_db(settings, fn):
    async def call():
        engine = make_engine(settings.database_url)
        try:
            return await fn(make_sessionmaker(engine))
        finally:
            await engine.dispose()

    return call


def test_mark_as_incorrect_needs_a_session_and_csrf_and_creates_a_case(web):
    client, settings = web
    mail_id, conversation_id = client.portal.call(_in_db(settings, _conversation))
    assert (
        client.get(f"/conversations/{conversation_id}/feedback", follow_redirects=False)
    ).status_code == 303
    _login(client)

    page = client.get(f"/conversations/{conversation_id}/feedback").text
    assert "What was wrong?" in page and "Wrong Customer or Location" in page
    page = client.get(f"/conversations/{conversation_id}/feedback?what=customer_location").text
    assert "Which Customer and Location were right?" in page
    assert candidate_key("100001", "L1") in page and "It should have been unclear" in page
    token = _csrf(page)
    form = {"what": "customer_location", "expected_candidate": "100001/L1", "note": "Kranzhuber"}
    assert client.post(f"/conversations/{conversation_id}/feedback", data=form).status_code == 403
    bad = client.post(
        f"/conversations/{conversation_id}/feedback",
        data={**form, "expected_candidate": "999/L9", "csrf_token": token},
    )
    assert bad.status_code == 400 and "Choose the right Customer and Location" in bad.text
    r = client.post(
        f"/conversations/{conversation_id}/feedback",
        data={**form, "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303
    case_id = uuid.UUID(r.headers["location"].split("/")[3].split("?")[0])
    page = client.get(r.headers["location"]).text
    assert "Replacing names, addresses and numbers" in page and "Kranzhuber" not in page

    # a mail outside the Order Draft loop: only the Category or something else
    page = client.get(f"/inbound-mail/{mail_id}/feedback").text
    assert "Mark as incorrect" in page

    # a misunderstood reply is about the reply, unless the form names another mail
    async def reply(sessions):
        return await SqlConversationStore(sessions).add_simulated_reply(
            conversation_id, "Ja, bitte so ausführen.", "admin"
        )

    reply_id = client.portal.call(_in_db(settings, reply))
    r = client.post(
        f"/conversations/{conversation_id}/feedback",
        data={"what": "reply_understanding", "expected_intent": "confirm", "csrf_token": token},
        follow_redirects=False,
    )
    reply_case = uuid.UUID(r.headers["location"].split("/")[3].split("?")[0])

    async def mail_of(sessions):
        return (await SqlFeedbackStore(sessions).get_case(reply_case)).inbound_mail_id

    assert client.portal.call(_in_db(settings, mail_of)) == reply_id

    async def check(sessions):
        case = await SqlFeedbackStore(sessions).get_case(case_id)
        async with sessions() as s:
            audit = (await s.scalars(select(AuditLogRow))).all()
        return case, audit

    case, audit = client.portal.call(_in_db(settings, check))
    assert case.stage is Stage.RESOLUTION and case.created_by == "admin"
    created = [a for a in audit if a.action == "feedback_case_created"]
    assert created and created[0].actor == "admin" and "Kranzhuber" not in str(created[0].detail)


def test_feedback_page_case_view_dismiss_and_benchmark_queue(web):
    client, settings = web

    async def seed(sessions):
        _, case_id, _, _ = await _resolution_case(sessions)
        await _builder(sessions).process(case_id)
        return case_id

    case_id = client.portal.call(_in_db(settings, seed))
    _login(client)
    page = client.get("/feedback").text
    assert str(case_id)[:8] in page and "Run Benchmark" in page and "Not run yet" in page
    # the Benchmark stands first, the cases with their filters in one panel under it
    assert page.index('id="benchmark"') < page.index('id="cases"') < page.index('class="filters"')
    assert client.get("/feedback?status=dismissed").text.count(str(case_id)[:8]) == 0
    view = client.get(f"/feedback/cases/{case_id}").text
    assert "What the agent did" in view and "What would have been right" in view
    assert "Kranzhuber" not in view and "Quandtmeier" not in view
    token = _csrf(view)

    r = client.post(f"/feedback/cases/{case_id}/dismiss", data={"csrf_token": token, "reason": ""})
    assert r.status_code == 400  # a reason is required
    r = client.post("/feedback/benchmark", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303 and "run_queued" in r.headers["location"]
    r = client.post("/feedback/benchmark", data={"csrf_token": token}, follow_redirects=False)
    assert "run_busy" in r.headers["location"]  # one run at a time
    panel = client.get("/feedback/benchmark").text
    assert 'hx-trigger="every 3s"' in panel and "Queued" in panel

    r = client.post(
        f"/feedback/cases/{case_id}/dismiss",
        data={"csrf_token": token, "reason": "not_a_mistake"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "Dismissed" in client.get(f"/feedback/cases/{case_id}").text
    for path in ("/feedback", f"/feedback/cases/{case_id}", "/feedback/benchmark"):
        html = client.get(path).text
        assert not re.search(r"\sstyle\s*=|<style|\son[a-z]+\s*=", html), path


def test_skill_api_reads_pseudonymised_cases_and_runs_but_cannot_do_more(web):
    client, settings = web

    async def seed(sessions):
        feedback, case_id, mail_id, conversation_id = await _resolution_case(sessions)
        await _builder(sessions).process(case_id)
        pending = await feedback.create_case(
            stage=Stage.CLASSIFICATION,
            what_wrong=WhatWrong.CATEGORY,
            inbound_mail_id=mail_id,
            conversation_id=None,
            expected={"category": "Reklamation"},
            note="Kranzhuber",
            actor="admin",
        )
        kb = SqlKnowledgeStore(sessions)
        entry = await kb.create_entry(
            EntryDraft("QZ-Wechsel", "Invented.", Kind.DEFINITION, AppliesTo.ALL), "admin"
        )
        proposal = await kb.create_proposal(
            EntryDraft("QZ-Wechsel", "Changed.", Kind.DEFINITION, AppliesTo.ALL),
            entry_id=entry,
            rationale="x",
            source=ProposalSource.IMPROVEMENT_SKILL,
            source_ref=str(case_id),
            actor="improvement_skill",
        )
        return case_id, pending, mail_id, conversation_id, entry, proposal

    case_id, pending, mail_id, conversation_id, entry, proposal = client.portal.call(
        _in_db(settings, seed)
    )
    assert client.get("/api/feedback/cases").status_code == 401
    assert (
        client.get("/api/feedback/cases", headers={"Authorization": "Bearer no"}).status_code == 401
    )

    cases = client.get("/api/feedback/cases?status=open", headers=AUTH).json()["cases"]
    assert [c["id"] for c in cases] == [str(case_id)]  # the pending case is not served
    one = client.get(f"/api/feedback/cases/{case_id}", headers=AUTH).json()
    assert one["input"]["mail"]["body"] and one["expected"]["outcome"] == "candidate"
    served = str(one)
    for raw in RAW_VALUES:
        assert raw not in served, raw
    assert "inbound_mail_id" not in one and "conversation_id" not in one
    hidden = client.get(f"/api/feedback/cases/{pending}", headers=AUTH).json()
    assert hidden["input"] is None and hidden["note"] is None

    # runs: in the cluster (queued) or replayed on a developer machine (recorded)
    r = client.post("/api/benchmark/runs", headers=AUTH, json={"proposal_ids": [str(proposal)]})
    assert r.status_code == 202
    queued = r.json()["id"]
    assert client.get(f"/api/benchmark/runs/{queued}", headers=AUTH).json()["what_if"] is True
    bad = client.post("/api/benchmark/runs", headers=AUTH, json={"proposal_ids": [str(entry)]})
    assert bad.status_code == 422
    external = client.post(
        "/api/benchmark/runs",
        headers=AUTH,
        json={
            "prompt_version": "prompts-workingcopy",
            "results": [{"case_id": str(case_id), "passed": True, "detail": {}}],
        },
    )
    assert external.status_code == 201
    run = external.json()
    assert run["mode"] == "external" and run["what_if"] is True and run["totals"]["passed"] == 1
    r = client.post(
        f"/api/feedback/cases/{case_id}/addressed", headers=AUTH, json={"run_id": run["id"]}
    )
    assert r.status_code == 409 and "what-if" in r.json()["detail"]
    fake = client.post(
        "/api/benchmark/runs",
        headers=AUTH,
        json={"prompt_version": "p", "results": [{"case_id": str(uuid.uuid4()), "passed": True}]},
    )
    assert fake.status_code == 422  # only cases that exist and are replayed
    proposals = client.get("/api/knowledge/proposals?status=open", headers=AUTH).json()
    assert [p["id"] for p in proposals["proposals"]] == [str(proposal)]

    # cannot: approve or reject proposals, edit or archive entries, read any mail,
    # see the Feedback page, change a case's status, create or delete cases
    cannot = [
        ("post", f"/knowledge/proposals/{proposal}/approve"),
        ("post", f"/knowledge/proposals/{proposal}/reject"),
        ("post", f"/api/knowledge/proposals/{proposal}/approve"),
        ("post", f"/knowledge/entries/{entry}/edit"),
        ("post", f"/knowledge/entries/{entry}/archive"),
        ("put", f"/api/knowledge/entries/{entry}"),
        ("get", f"/inbound-mail/{mail_id}"),
        ("get", f"/conversations/{conversation_id}"),
        ("get", f"/api/inbound-mail/{mail_id}"),
        ("get", "/feedback"),
        ("post", f"/feedback/cases/{case_id}/dismiss"),
        ("post", f"/feedback/cases/{case_id}/addressed"),
        ("post", f"/api/feedback/cases/{case_id}/dismiss"),
        ("post", "/api/feedback/cases"),
        ("delete", f"/api/feedback/cases/{case_id}"),
        ("post", f"/conversations/{conversation_id}/feedback"),
    ]
    for method, path in cannot:
        r = getattr(client, method)(path, headers=AUTH, follow_redirects=False)
        assert r.status_code in (303, 403, 404, 405), (method, path, r.status_code)
        assert "Wiebke" not in r.text and "Kranzhuber" not in r.text

    async def state(sessions):
        kb = SqlKnowledgeStore(sessions)
        feedback = SqlFeedbackStore(sessions)
        return (
            (await kb.get_proposal(proposal)).status.value,
            (await kb.get_entry(entry)).version,
            (await feedback.get_case(case_id)).status,
        )

    assert client.portal.call(_in_db(settings, state)) == ("open", 1, CaseStatus.OPEN)


def test_skill_api_for_feedback_is_off_without_a_token(migrated, nats_url):
    settings = migrated.model_copy(
        update={"nats_url": nats_url, "session_secret": SecretStr("integration-secret-not-real")}
    )
    with TestClient(create_app(settings=settings)) as client:
        for path in ("/api/feedback/cases", "/api/benchmark/runs"):
            assert client.get(path, headers=AUTH).status_code == 404


async def test_the_retention_purge_nulls_the_references_and_keeps_the_case(sessions):
    """Against the scheduler's real purge (alc.db.repositories.SqlMaintenance)."""
    from alc.db.repositories import SqlMaintenance

    feedback, case_id, mail_id, _ = await _resolution_case(sessions)
    await _builder(sessions).process(case_id)
    async with sessions.begin() as s:
        old = datetime.now(UTC) - timedelta(days=200)
        await s.execute(
            text("UPDATE inbound_mail SET received_at = :t, created_at = :t"), {"t": old}
        )
        await s.execute(
            text("UPDATE conversation SET created_at = :t, last_activity_at = :t"), {"t": old}
        )
    await SqlMaintenance(sessions).purge_inbound_mail(90, 90)
    case = await feedback.get_case(case_id)
    assert case is not None and case.inbound_mail_id is None and case.conversation_id is None
    assert case.pseudonymisation is Pseudonymisation.DONE and case.input
    assert await SqlMailStore(sessions).get(mail_id) is None


async def test_a_budget_stop_leaves_the_case_pending_without_using_an_attempt(sessions):
    from alc.llm_usage import BudgetExceeded

    class OverBudget(FakeSpans):
        async def find(self, text):
            raise BudgetExceeded("pseudonymisation")

    _, case_id, _, _ = await _resolution_case(sessions)
    for _ in range(4):
        assert await _builder(sessions, spans=OverBudget()).process(case_id) == "paused"
    async with sessions() as s:
        row = await s.get(FeedbackCaseRow, case_id)
        assert row.pseudonymisation == "pending" and row.pseudonymisation_attempts == 0
        assert row.claimed_at is None
    assert await _builder(sessions).process(case_id) == "done"


async def test_a_finished_run_carries_the_cost_of_its_benchmark_calls(sessions):
    from decimal import Decimal

    from alc.db.llm_usage import SqlUsageStore

    await _classification_case(sessions, 1)
    usage = SqlUsageStore(sessions)

    class Metered(FakeClassifier):
        async def classify(self, subject, body_text, knowledge=None):
            for purpose, cost in (("benchmark", "0.0021"), ("classification", "0.5")):
                await usage.record(
                    purpose=purpose, model="m", input_tokens=10, cached_input_tokens=0,
                    output_tokens=5, estimated_cost_usd=Decimal(cost), conversation_id=None,
                    inbound_mail_id=None, agent_step_key=None, outcome="ok",
                )  # fmt: skip
            return Classification(Category.REKLAMATION, 0.9, "x")

    run = await _run(sessions, Metered())
    assert run.state == "finished" and run.cost_usd == Decimal("0.0021")


async def test_the_cases_of_a_conversation_are_listed_for_its_run(sessions):
    feedback, case_id, _, conversation_id = await _resolution_case(sessions)
    assert [c.id for c in await feedback.cases_for_conversation(conversation_id)] == [case_id]
    assert await feedback.cases_for_conversation(uuid.uuid4()) == []


async def test_the_retention_purge_blocks_and_clears_a_case_pending_for_a_day(sessions):
    """Compliance F2: the raw note and expected values of a case nobody pseudonymised
    (no worker running, the job message lost) are cleared by the scheduler's purge
    after 24 hours; no worker or queue takes part here. A younger case is left alone."""
    from alc.db.repositories import SqlMaintenance

    feedback, old_id, _, _ = await _resolution_case(sessions, n=1)
    _, young_id, _, _ = await _resolution_case(sessions, n=2)
    async with sessions.begin() as s:
        await s.execute(
            text("UPDATE feedback_case SET created_at = now() - interval '25 hours' WHERE id = :i"),
            {"i": old_id},
        )
    await SqlMaintenance(sessions).purge_inbound_mail(90, 90)
    old, young = await feedback.get_case(old_id), await feedback.get_case(young_id)
    assert old.pseudonymisation is Pseudonymisation.BLOCKED
    assert old.blocked_reason == "pending_too_long"
    assert young.pseudonymisation is Pseudonymisation.PENDING
    async with sessions() as s:
        row = await s.get(FeedbackCaseRow, old_id)
        assert row.pending_note is None and row.pending_expected is None
        assert (await s.get(FeedbackCaseRow, young_id)).pending_note
        audit = list(
            await s.scalars(
                select(AuditLogRow).where(AuditLogRow.action == "feedback_case_blocked")
            )
        )
    assert [(a.actor, a.subject_id, a.detail) for a in audit] == [
        ("scheduler", str(old_id), {"reason": "pending_too_long"})
    ]
    purge = await _last_purge_audit(sessions)
    assert purge.detail["feedback_cases_blocked"] == 1
    assert "Kranzhuber" not in str(purge.detail) + str(audit[0].detail)


async def _last_purge_audit(sessions):
    async with sessions() as s:
        return await s.scalar(
            select(AuditLogRow)
            .where(AuditLogRow.action == "retention_purge")
            .order_by(AuditLogRow.id.desc())
            .limit(1)
        )
