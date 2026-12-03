"""How a Feedback Case changes status: dismissed only with a fixed reason (no free text
on a table the purge never empties), marked addressed only from open, and by the skill
only with the newest Benchmark run of what is in effect in which the case passed and no
case that passed in an earlier such run fails. All data is invented."""

from __future__ import annotations

import pytest
from sqlalchemy import select, text

from alc.db.feedback import NotAllowed, SqlFeedbackStore
from alc.db.models import AuditLogRow
from alc.domain import Category, Classification
from alc.domain.feedback import DISMISS_REASONS, CaseStatus
from tests.fakes import FakeClassifier
from tests.integration.test_feedback import (
    _builder,
    _classification_case,
    _csrf,
    _in_db,
    _login,
    _resolution_case,
    _run,
    web,  # noqa: F401 - fixture
)
from tests.integration.test_schema import _fresh_database


def says(category):
    return FakeClassifier(Classification(category, 0.9, "x"))


async def test_running_again_after_a_regression_does_not_clear_it(sessions):
    feedback = SqlFeedbackStore(sessions)
    complaint = await _classification_case(sessions, 1, "Reklamation")
    inquiry = await _classification_case(sessions, 2, "General Inquiry")
    await _run(sessions, says(Category.GENERAL_INQUIRY))  # inquiry passes
    regressed = await _run(sessions, says(Category.REKLAMATION))
    assert await feedback.regressions(regressed) == [inquiry]
    again = await _run(sessions, says(Category.REKLAMATION))  # nothing changed
    with pytest.raises(NotAllowed, match="regress"):
        await feedback.mark_addressed_by_run(complaint, again.id, "improvement_skill")
    assert (await feedback.get_case(complaint)).status is CaseStatus.OPEN


async def test_only_the_newest_run_of_what_is_in_effect_marks_a_case_addressed(sessions):
    feedback = SqlFeedbackStore(sessions)
    complaint = await _classification_case(sessions, 1, "Reklamation")
    old = await _run(sessions, says(Category.REKLAMATION))
    await _run(sessions, says(Category.GENERAL_INQUIRY))  # fails now
    with pytest.raises(NotAllowed, match="newest"):
        await feedback.mark_addressed_by_run(complaint, old.id, "improvement_skill")
    assert (await feedback.get_case(complaint)).status is CaseStatus.OPEN
    newest = await _run(sessions, says(Category.REKLAMATION))
    await feedback.mark_addressed_by_run(complaint, newest.id, "improvement_skill")
    assert (await feedback.get_case(complaint)).status is CaseStatus.ADDRESSED


async def test_a_dismissed_case_is_not_marked_addressed_without_reopening(sessions):
    feedback = SqlFeedbackStore(sessions)
    complaint = await _classification_case(sessions, 1, "Reklamation")
    await feedback.set_status(
        complaint, CaseStatus.DISMISSED, "admin", reason="not_a_mistake", expected=CaseStatus.OPEN
    )
    with pytest.raises(NotAllowed, match="open"):
        await feedback.set_status(
            complaint, CaseStatus.ADDRESSED, "someone", expected=CaseStatus.OPEN
        )
    case = await feedback.get_case(complaint)
    assert case.status is CaseStatus.DISMISSED and case.status_reason == "not_a_mistake"
    with pytest.raises(ValueError):
        await feedback.set_status(complaint, CaseStatus.DISMISSED, "admin", reason="Herr X irrte")


def test_dismissing_takes_one_of_the_fixed_reasons_and_no_free_text(web):  # noqa: F811
    client, settings = web

    async def seed(sessions):
        _, case_id, _, _ = await _resolution_case(sessions)
        await _builder(sessions).process(case_id)
        return case_id

    case_id = client.portal.call(_in_db(settings, seed))
    _login(client)
    page = client.get(f"/feedback/cases/{case_id}").text
    for label in DISMISS_REASONS.values():
        assert label in page
    token = _csrf(page)
    free = client.post(
        f"/feedback/cases/{case_id}/dismiss",
        data={"csrf_token": token, "reason": "Frau Quandtmeier hat sich geirrt"},
    )
    assert free.status_code == 400
    r = client.post(
        f"/feedback/cases/{case_id}/dismiss",
        data={"csrf_token": token, "reason": "duplicate"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    page = client.get(f"/feedback/cases/{case_id}").text
    assert DISMISS_REASONS["duplicate"] in page
    assert 'action="/feedback/cases/' + str(case_id) + '/addressed"' not in page
    # dismissed -> addressed only after reopening, also when posted directly
    r = client.post(f"/feedback/cases/{case_id}/addressed", data={"csrf_token": token})
    assert r.status_code == 409

    async def check(sessions):
        case = await SqlFeedbackStore(sessions).get_case(case_id)
        async with sessions() as s:
            audit = [
                a.detail
                for a in await s.scalars(
                    select(AuditLogRow).where(AuditLogRow.action == "feedback_case_dismissed")
                )
            ]
        return case, audit

    case, audit = client.portal.call(_in_db(settings, check))
    assert case.status is CaseStatus.DISMISSED and case.status_reason == "duplicate"
    assert audit == [{"reason": "duplicate"}]


async def test_upgrade_replaces_free_text_dismiss_reasons_with_a_code(postgres_url):
    from alembic import command

    from alc.db.session import make_engine
    from alc.migrate import alembic_config

    url = await _fresh_database(postgres_url, "from_0013_reasons")
    engine = make_engine(url)

    def migrate(target: str, down: bool = False):
        def run(sync_conn):
            cfg = alembic_config()
            cfg.attributes["connection"] = sync_conn
            (command.downgrade if down else command.upgrade)(cfg, target)

        return run

    try:
        async with engine.begin() as conn:
            await conn.run_sync(migrate("0013"))
            await conn.execute(
                text(
                    "INSERT INTO feedback_case (id, created_by, stage, what_wrong, status, "
                    "status_reason) VALUES "
                    "('00000000-0000-0000-0000-000000000031', 'admin', 'classification', "
                    "'category', 'dismissed', 'Frau Quandtmeier meinte etwas anderes'), "
                    "('00000000-0000-0000-0000-000000000032', 'admin', 'classification', "
                    "'category', 'open', NULL)"
                )
            )
        async with engine.begin() as conn:
            await conn.run_sync(migrate("head"))
            rows = (
                await conn.execute(text("SELECT status_reason FROM feedback_case ORDER BY id"))
            ).all()
            assert [r for (r,) in rows] == ["other", None]
        with pytest.raises(Exception, match="status_reason"):
            async with engine.begin() as conn:
                await conn.execute(text("UPDATE feedback_case SET status_reason = 'free text'"))
        async with engine.begin() as conn:
            await conn.run_sync(migrate("0013", down=True))
            await conn.run_sync(migrate("head"))
    finally:
        await engine.dispose()


# --- burst (load-test) mail never becomes a Feedback Case ------------------------------------


async def _burst_mail(sessions):
    from sqlalchemy import update

    from alc.db.models import InboundMailRow
    from alc.db.repositories import SqlMailStore
    from tests.fakes import fetched_mail

    (mail_id,) = await SqlMailStore(sessions).insert_new([fetched_mail(77, subject="Burst 77")])
    async with sessions.begin() as s:
        await s.execute(
            update(InboundMailRow)
            .where(InboundMailRow.id == mail_id)
            .values(load_test=True, simulated=True)
        )
    return mail_id


def test_burst_mail_cannot_be_marked_incorrect(web):  # noqa: F811
    client, settings = web
    mail_id = client.portal.call(_in_db(settings, _burst_mail))
    _login(client)
    page = client.get(f"/inbound-mail/{mail_id}").text
    assert f"/inbound-mail/{mail_id}/feedback" not in page
    form = client.get(f"/inbound-mail/{mail_id}/feedback")
    assert form.status_code == 409
    token = _csrf(client.get("/feedback").text)
    r = client.post(
        f"/inbound-mail/{mail_id}/feedback",
        data={"csrf_token": token, "what": "category", "expected_category": "Reklamation"},
        follow_redirects=False,
    )
    assert r.status_code == 409

    async def cases(sessions):
        return await SqlFeedbackStore(sessions).list_cases()

    assert client.portal.call(_in_db(settings, cases)) == []


async def test_a_case_about_burst_mail_is_blocked_by_the_worker(sessions):
    from alc.domain.feedback import Stage, WhatWrong

    mail_id = await _burst_mail(sessions)
    feedback = SqlFeedbackStore(sessions)
    case_id = await feedback.create_case(
        stage=Stage.CLASSIFICATION,
        what_wrong=WhatWrong.CATEGORY,
        inbound_mail_id=mail_id,
        conversation_id=None,
        expected={"category": "Reklamation"},
        note="",
        actor="admin",
    )
    builder = _builder(sessions)
    assert await builder.process(case_id) == "blocked"
    case = await feedback.get_case(case_id)
    assert case.blocked_reason == "load_test" and case.input is None
    assert builder._spans.texts == []  # nothing of it reached the model
