"""The Feedback page (Feedback Cases and the Benchmark), "Mark as incorrect" on an
Inbound Mail and a Conversation, and the improvement skill's API for both.

UI routes need a session and every form post a CSRF token. The web stores what a person
reported and queues the case; the worker pseudonymises it (the web has no model
access) and runs the Benchmark. The skill API (same bearer guard as /api/knowledge)
reads only pseudonymised cases, queues or records Benchmark runs (one in-cluster run at
a time, at most API_RUNS_PER_DAY a day) and marks a case addressed only with a run that
proves it; it cannot approve proposals, edit entries,
dismiss or create cases, or read any mail.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from alc.benchmark import prompt_version
from alc.db.feedback import NotAllowed, NotFound
from alc.domain import Category
from alc.domain.feedback import (
    DETAIL_FIELDS,
    DETAIL_NAMES,
    DISMISS_REASON_NAMES,
    DISMISS_REASONS,
    INTENT_NAMES,
    NONE_OF_THESE,
    NOTE_MAX,
    SHOULD_BE_UNCLEAR,
    STAGE_NAMES,
    STATUS_NAMES,
    STATUS_TONES,
    WHAT_WRONG_NAMES,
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
    options_for,
    percent,
    stage_for,
    summarise,
)
from alc.domain.knowledge import ProposalStatus, word_diff
from alc.domain.orders import ACTIONS
from alc.jobs import BENCHMARK_SUBJECT, FEEDBACK_SUBJECT, publish_job
from alc.llm_usage import berlin_day_start
from alc.logging import get_logger
from alc.web.api_input import parse_json
from alc.web.security import check_csrf, require_user

log = get_logger(__name__)

SKILL_ACTOR = "improvement_skill"
API_MAX_RUN_BODY = 512 * 1024
API_MAX_DETAIL = 8 * 1024
HISTORY_RUNS = 15
# Benchmark runs the skill API may create per calendar day (Europe/Berlin), queued and
# recorded together; an in-cluster run is also refused while another is queued or running.
API_RUNS_PER_DAY = 20

STATUS_FILTERS = (
    ("open", "Open"),
    ("addressed", "Addressed"),
    ("dismissed", "Dismissed"),
    ("all", "All"),
)
STAGE_FILTERS = (("all", "All stages"), *((s.value, STAGE_NAMES[s]) for s in Stage))
DONE_MESSAGES = {
    "created": (
        "Feedback Case saved. The worker replaces names, addresses and numbers before it is shown.",
        "green",
    ),
    "dismissed": ("Feedback Case dismissed.", "green"),
    "addressed": ("Feedback Case marked addressed.", "green"),
    "reopened": ("Feedback Case reopened.", "green"),
    "run_queued": ("Benchmark run queued. Its progress shows below.", "green"),
    "run_busy": ("A Benchmark run is already in progress; wait for it to finish.", "amber"),
    "no_cases": ("There is no Feedback Case to replay yet.", "amber"),
}
RESULT_NAMES = {
    **DETAIL_NAMES,
    "category": "Category",
    "candidate": "Customer and Location",
    "outcome": "Outcome",
    "intent": "Reply understood as",
    "asks": "Asking",
}
ASKS_NAMES = {True: "Asked the Sender", False: "Did not ask the Sender"}


@dataclass(frozen=True)
class CandidateChoice:
    key: str
    label: str
    resolved: bool  # the one the agent chose


@dataclass(frozen=True)
class CompareRow:
    label: str
    actual: object  # DiffSide
    expected: object
    changed: bool


@dataclass(frozen=True)
class RunRow:
    run: object  # BenchmarkRun
    previous: object | None
    regressions: list
    delta_passed: int | None
    delta_points: int | None


def _candidate_label(entries: list[dict], key: str | None) -> str:
    if not key:
        return "None (the agent asked or handed over)"
    cn, _, lid = key.partition("/")
    for e in entries:
        if (e.get("customer_number") or "") == cn and (e.get("location_id") or "") == lid:
            town = " ".join(p for p in (e.get("location_postcode"), e.get("location_city")) if p)
            where = ", ".join(p for p in (e.get("location_street"), town) if p)
            name = e.get("customer_name") or ""
            return f"{name} · {e.get('location_name') or ''}, {where} ({key})"
    return key


def _show(key: str, value, case_input: dict) -> str:
    if value is None:
        return "(none)"
    if key == "candidate":
        return _candidate_label(case_input.get("candidates") or [], value)
    if key == "intent":
        return INTENT_NAMES.get(value, str(value))
    if key == "asks":
        return ASKS_NAMES.get(bool(value), str(value))
    return str(value)


def _expected_candidate(expected: dict, case_input: dict) -> str:
    if expected.get("outcome") == SHOULD_BE_UNCLEAR:
        return "Unclear: ask the Sender"
    if expected.get("outcome") == NONE_OF_THESE:
        return "None of these candidates"
    return _show("candidate", expected.get("candidate"), case_input)


def compare_rows(case: FeedbackCase) -> list[CompareRow]:
    """What the agent did next to what would have been right, field by field."""
    actual, expected, case_input = case.actual or {}, case.expected or {}, case.input or {}
    rows: list[tuple[str, str, str]] = []
    if case.stage is Stage.CLASSIFICATION:
        rows.append(
            (
                "Category",
                _show("", actual.get("category"), case_input),
                _show("", expected.get("category"), case_input),
            )
        )
    elif case.stage is Stage.RESOLUTION:
        rows.append(
            (
                "Customer and Location",
                _show("candidate", actual.get("candidate"), case_input),
                _expected_candidate(expected, case_input),
            )
        )
    elif case.stage in (Stage.DETAILS, Stage.EXTRACTION):
        have, want = actual.get("fields") or {}, expected.get("fields") or {}
        for name in DETAIL_FIELDS:
            if name in want:
                rows.append(
                    (
                        DETAIL_NAMES[name],
                        _show(name, have.get(name), case_input),
                        _show(name, want.get(name), case_input),
                    )
                )
        if expected.get("asks") is not None:
            rows.append(
                (
                    "Asking",
                    _show("asks", actual.get("asks"), case_input),
                    _show("asks", expected.get("asks"), case_input),
                )
            )
    elif case.stage is Stage.REPLY_INTERPRETATION:
        rows.append(
            (
                "Reply understood as",
                _show("intent", actual.get("intent"), case_input),
                _show("intent", expected.get("intent"), case_input),
            )
        )
    out = []
    for label, have, want in rows:
        left, right = word_diff(have, want)
        out.append(CompareRow(label, left, right, have != want))
    return out


def case_json(case: FeedbackCase, latest=None) -> dict:
    """A case as the skill API returns it: pseudonymised content only, no source ids."""
    done = case.pseudonymisation is Pseudonymisation.DONE
    out = {
        "id": str(case.id),
        "short_id": case.short_id,
        "created_at": case.created_at.isoformat(),
        "stage": case.stage.value,
        "what_wrong": case.what_wrong.value,
        "status": case.status.value,
        "pseudonymisation": case.pseudonymisation.value,
        "input": case.input if done else None,
        "actual": case.actual if done else None,
        "expected": case.expected if done else None,
        "note": case.note if done else None,
        "knowledge_used": case.knowledge_used,
        "prompt_version": case.prompt_version,
        "latest_result": None,
    }
    if latest is not None:
        run_id, passed, detail = latest
        out["latest_result"] = {"run_id": str(run_id), "passed": passed, "detail": detail}
    return out


_DETAIL_KEYS = {"fields", "observed", "knowledge", "calls", "error"}
_FIELD_KEYS = {"ok", "expected", "observed"}
_SNAPSHOT_KEYS = {"entries", "proposals", "working_copy"}
_SCALAR = (str, int, float, bool, type(None))


def detail_problem(detail: object) -> str | None:
    """Why an external result's detail cannot be stored, or None. Its shape is what
    alc.benchmark.runner.score_case writes, so the case page can show it."""
    if not isinstance(detail, dict):
        return "must be an object"
    if set(detail) - _DETAIL_KEYS:
        return f"only {', '.join(sorted(_DETAIL_KEYS))}"
    if len(json.dumps(detail)) > API_MAX_DETAIL:
        return "too large"
    error = detail.get("error")
    if error is not None and (not isinstance(error, str) or len(error) > 64):
        return "error is a short string"
    fields = detail.get("fields", {})
    if not isinstance(fields, dict):
        return "fields is an object"
    for f in fields.values():
        if not isinstance(f, dict) or set(f) - _FIELD_KEYS or not isinstance(f.get("ok"), bool):
            return "each field is {ok, expected, observed}"
        if not all(isinstance(f.get(k), _SCALAR) for k in ("expected", "observed")):
            return "expected and observed are plain values"
    if not isinstance(detail.get("observed", {}), dict):
        return "observed is an object"
    knowledge = detail.get("knowledge", [])
    if not isinstance(knowledge, list) or not all(isinstance(k, dict) for k in knowledge):
        return "knowledge is a list of objects"
    calls = detail.get("calls", 0)
    if not isinstance(calls, int) or isinstance(calls, bool) or calls < 0:
        return "calls is a count"
    return None


def snapshot_problem(snapshot: object) -> str | None:
    if not isinstance(snapshot, dict):
        return "must be an object"
    if set(snapshot) - _SNAPSHOT_KEYS:
        return f"only {', '.join(sorted(_SNAPSHOT_KEYS))}"
    if len(json.dumps(snapshot)) > API_MAX_DETAIL * 2:
        return "too large"
    entries = snapshot.get("entries", [])
    if not isinstance(entries, list) or not all(
        isinstance(e, dict)
        and set(e) == {"id", "version"}
        and isinstance(e["id"], str)
        and isinstance(e["version"], int)
        for e in entries
    ):
        return "entries is a list of {id, version}"
    proposals = snapshot.get("proposals", [])
    if not isinstance(proposals, list) or not all(isinstance(p, str) for p in proposals):
        return "proposals is a list of ids"
    if not isinstance(snapshot.get("working_copy", False), bool):
        return "working_copy is true or false"
    return None


def add_feedback_routes(app: FastAPI, *, settings, render, svc, skill_caller) -> None:
    def store(request: Request):
        feedback = svc(request).feedback
        if feedback is None:
            raise HTTPException(status_code=404)
        return feedback

    def page(request: Request, name: str, status_code: int = 200, **context) -> Response:
        return render(
            request,
            name,
            status_code=status_code,
            stage_names=STAGE_NAMES,
            status_names=STATUS_NAMES,
            status_tones=STATUS_TONES,
            what_names=WHAT_WRONG_NAMES,
            percent=percent,
            **context,
        )

    def not_found(request: Request, title: str, message: str):
        return render(request, "error.html", status_code=404, title=title, message=message)

    def burst_refused(request: Request):
        # Burst mail is synthetic load-test mail: never a Feedback Case (nor the Benchmark).
        return render(
            request,
            "error.html",
            status_code=409,
            title="Test mail",
            message="This Inbound Mail is burst mail from the load test; it cannot be marked "
            "as incorrect. Go back to the Inbox and pick another.",
        )

    async def queue_job(request: Request, subject: str, job_id: uuid.UUID) -> None:
        publisher = await svc(request).publisher()
        if publisher is None:
            log.warning("job_not_queued", reason="queue unavailable")  # the sweep finds it
            return
        try:
            await publish_job(publisher, subject, job_id)
        except Exception as exc:  # the worker's sweep picks it up
            log.warning("job_not_queued", error=type(exc).__name__)

    # --- "Mark as incorrect" ------------------------------------------------------------

    async def _choices(request: Request, view) -> list[CandidateChoice]:
        if view is None:
            return []
        services = svc(request)
        d = view.draft
        keys = [(cn, lid) for cn, lid, _ in await store(request).candidates_seen(d.conversation_id)]
        resolved = (d.customer_number or "", d.location_id or "")
        if (d.customer_number or d.location_id) and resolved not in keys:
            keys.insert(0, resolved)
        out = []
        for cn, lid in keys:
            candidate = None
            if services.directory is not None:
                candidate = await services.directory.candidate_for(cn or None, lid or None)
            if candidate is not None:
                label = (
                    f"{candidate.customer_name or ''} · {candidate.location_name or ''}, "
                    f"{candidate.address} ({cn}/{lid})"
                )
            else:
                label = f"Customer {cn}, Location {lid}"
            out.append(CandidateChoice(candidate_key(cn, lid), label, (cn, lid) == resolved))
        return out

    async def _form(
        request: Request,
        *,
        action: str,
        mail,
        view,
        mails: list,
        status_code: int = 200,
        values: dict | None = None,
        errors: dict | None = None,
    ) -> Response:
        options = options_for(view is not None)
        what_raw = (values or {}).get("what") or request.query_params.get("what") or ""
        what = WhatWrong(what_raw) if what_raw in {o.value for o in options} else None
        choices = await _choices(request, view) if what is WhatWrong.CUSTOMER_LOCATION else []
        return page(
            request,
            "feedback_form.html",
            status_code=status_code,
            action=action,
            mail=mail,
            view=view,
            mails=mails,
            options=[(o.value, WHAT_WRONG_NAMES[o]) for o in options],
            what=what,
            values=values or {},
            errors=errors or {},
            categories=[(c.value, c.value) for c in Category],
            actions=[("", "Leave as it was"), *((a, a) for a in ACTIONS)],
            intents=list(INTENT_NAMES.items()),
            candidates=choices,
            note_max=NOTE_MAX,
            none_of_these=NONE_OF_THESE,
            should_be_unclear=SHOULD_BE_UNCLEAR,
        )

    async def _submit(request: Request, user: str, *, action: str, mail, view, mails) -> Response:
        form = await request.form()
        check_csrf(request, form)
        values = {k: str(v) for k, v in form.items() if k != "csrf_token"}
        options = options_for(view is not None)
        what_raw = values.get("what", "")
        if what_raw not in {o.value for o in options}:
            return await _form(
                request,
                action=action,
                mail=mail,
                view=view,
                mails=mails,
                status_code=400,
                values=values,
                errors={"what": "Choose what was wrong."},
            )
        what = WhatWrong(what_raw)
        if view is not None:
            # the mail the form named; else the reply for a reply case, the first mail otherwise
            default = mails[-1] if what is WhatWrong.REPLY_UNDERSTANDING else mails[0]
            chosen = next((m for m in mails if str(m.id) == values.get("mail")), None)
            mail = chosen or default
        if mail is not None and mail.load_test:
            return burst_refused(request)
        choices = await _choices(request, view) if what is WhatWrong.CUSTOMER_LOCATION else []
        expected, errors = expected_from_form(what, values, [c.key for c in choices])
        note, note_error = clean_note(values.get("note"))
        if note_error:
            errors["note"] = note_error
        if errors or expected is None:
            return await _form(
                request,
                action=action,
                mail=mail,
                view=view,
                mails=mails,
                status_code=400,
                values=values,
                errors=errors,
            )
        resolved = bool(view and (view.draft.customer_number or view.draft.location_id))
        case_id = await store(request).create_case(
            stage=stage_for(what, resolved),
            what_wrong=what,
            inbound_mail_id=mail.id if mail else None,
            conversation_id=view.conversation.id if view else None,
            expected=expected,
            note=note,
            actor=user,
        )
        log.info("feedback_case_created", feedback_case_id=str(case_id))
        await queue_job(request, FEEDBACK_SUBJECT, case_id)
        return RedirectResponse(f"/feedback/cases/{case_id}?done=created", status_code=303)

    async def _mail_context(request: Request, mail_id: uuid.UUID):
        services = svc(request)
        mail = await services.mails.get(mail_id)
        if mail is None:
            return None, None, []
        view = None
        if mail.conversation_id is not None and services.conversations is not None:
            view = await services.conversations.view(mail.conversation_id)
        return mail, view, [mail]

    @app.get("/inbound-mail/{mail_id}/feedback")
    async def mail_feedback_form(
        request: Request, mail_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        store(request)
        mail, view, mails = await _mail_context(request, mail_id)
        if mail is None:
            return not_found(
                request,
                "Inbound Mail not found",
                "This Inbound Mail does not exist. Go back to the Inbox and pick another.",
            )
        if mail.load_test:
            return burst_refused(request)
        return await _form(
            request, action=f"/inbound-mail/{mail_id}/feedback", mail=mail, view=view, mails=mails
        )

    @app.post("/inbound-mail/{mail_id}/feedback")
    async def mail_feedback(
        request: Request, mail_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        check_csrf(request, await request.form())  # before anything is looked up
        store(request)
        mail, view, mails = await _mail_context(request, mail_id)
        if mail is None:
            return not_found(
                request,
                "Inbound Mail not found",
                "This Inbound Mail does not exist. Go back to the Inbox and pick another.",
            )
        return await _submit(
            request,
            user,
            action=f"/inbound-mail/{mail_id}/feedback",
            mail=mail,
            view=view,
            mails=mails,
        )

    async def _conversation_context(request: Request, conversation_id: uuid.UUID):
        services = svc(request)
        view = None
        if services.conversations is not None:
            view = await services.conversations.view(conversation_id)
        if view is None or not view.mails:
            return None, None, []
        what = request.query_params.get("what")
        default = view.mails[-1] if what == WhatWrong.REPLY_UNDERSTANDING.value else view.mails[0]
        chosen = request.query_params.get("mail")
        mail = next((m for m in view.mails if str(m.id) == chosen), default)
        return mail, view, list(view.mails)

    @app.get("/conversations/{conversation_id}/feedback")
    async def conversation_feedback_form(
        request: Request, conversation_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        store(request)
        mail, view, mails = await _conversation_context(request, conversation_id)
        if view is None:
            return not_found(
                request,
                "Conversation not found",
                "This Conversation does not exist. Go back to the Inbox and pick another.",
            )
        if mail.load_test:
            return burst_refused(request)
        return await _form(
            request,
            action=f"/conversations/{conversation_id}/feedback",
            mail=mail,
            view=view,
            mails=mails,
        )

    @app.post("/conversations/{conversation_id}/feedback")
    async def conversation_feedback(
        request: Request, conversation_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        check_csrf(request, await request.form())  # before anything is looked up
        store(request)
        mail, view, mails = await _conversation_context(request, conversation_id)
        if view is None:
            return not_found(
                request,
                "Conversation not found",
                "This Conversation does not exist. Go back to the Inbox and pick another.",
            )
        return await _submit(
            request,
            user,
            action=f"/conversations/{conversation_id}/feedback",
            mail=mail,
            view=view,
            mails=mails,
        )

    # --- the Feedback page -------------------------------------------------------------

    async def _history(request: Request) -> list[RunRow]:
        fb = store(request)
        runs = await fb.list_runs(HISTORY_RUNS)
        rows = []
        for run in runs:
            previous, regressed, d_passed, d_points = None, [], None, None
            if run.state == "finished":
                previous = await fb.previous_run(run)
                if previous is not None:
                    regressed = await fb.regressions(run)
                    now_t, before_t = run.totals or {}, previous.totals or {}
                    if now_t.get("passed") is not None and before_t.get("passed") is not None:
                        d_passed = now_t["passed"] - before_t["passed"]
                    if now_t.get("score") is not None and before_t.get("score") is not None:
                        d_points = round((now_t["score"] - before_t["score"]) * 100)
            rows.append(RunRow(run, previous, regressed, d_passed, d_points))
        return rows

    async def _benchmark_context(request: Request) -> dict:
        fb = store(request)
        cases = await fb.benchmark_cases()
        return {
            "history": await _history(request),
            "active": await fb.active_run(),
            "replayable": len(cases),
            "calls": expected_calls(c.stage for c in cases),
        }

    @app.get("/feedback")
    async def feedback_page(
        request: Request,
        status: str = "open",
        stage: str = "all",
        user: str = Depends(require_user),
    ) -> Response:
        fb = store(request)
        status = status if status in dict(STATUS_FILTERS) else "open"
        stage = stage if stage in dict(STAGE_FILTERS) else "all"
        cases = await fb.list_cases(
            None if status == "all" else CaseStatus(status),
            None if stage == "all" else Stage(stage),
        )
        latest = await fb.latest_results([c.id for c in cases])
        counts = await fb.counts()
        status_filters = [
            (v, f"{label} ({counts.get(v, 0)})" if v != "all" else label)
            for v, label in STATUS_FILTERS
        ]
        return page(
            request,
            "feedback.html",
            cases=cases,
            latest=latest,
            status=status,
            stage=stage,
            status_filters=status_filters,
            stage_filters=STAGE_FILTERS,
            notice=DONE_MESSAGES.get(request.query_params.get("done", "")),
            **await _benchmark_context(request),
        )

    @app.get("/feedback/benchmark")
    async def benchmark_panel(request: Request, user: str = Depends(require_user)) -> Response:
        return page(request, "_benchmark_panel.html", **await _benchmark_context(request))

    @app.post("/feedback/benchmark")
    async def start_benchmark(request: Request, user: str = Depends(require_user)) -> Response:
        fb = store(request)
        form = await request.form()
        check_csrf(request, form)
        if not await fb.benchmark_cases():
            return RedirectResponse("/feedback?done=no_cases#benchmark", status_code=303)
        if await fb.active_run() is not None:
            return RedirectResponse("/feedback?done=run_busy#benchmark", status_code=303)
        run_id = await fb.create_run(trigger="ui", actor=user)
        await queue_job(request, BENCHMARK_SUBJECT, run_id)
        log.info("benchmark_run_requested", run_id=str(run_id))
        return RedirectResponse("/feedback?done=run_queued#benchmark", status_code=303)

    @app.get("/feedback/cases/{case_id}")
    async def case_page(
        request: Request, case_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        fb = store(request)
        case = await fb.get_case(case_id)
        if case is None:
            return not_found(
                request,
                "Feedback Case not found",
                "This Feedback Case does not exist. Go back to Feedback and pick another.",
            )
        latest = (await fb.latest_results([case.id])).get(case.id)
        latest_run = await fb.get_run(latest[0]) if latest else None
        return page(
            request,
            "feedback_case.html",
            case=case,
            rows=compare_rows(case) if case.pseudonymisation is Pseudonymisation.DONE else [],
            latest=latest,
            latest_run=latest_run,
            current_prompts=prompt_version(),
            dismiss_reasons=list(DISMISS_REASONS.items()),
            reason_names=DISMISS_REASON_NAMES,
            detail_names=RESULT_NAMES,
            notice=DONE_MESSAGES.get(request.query_params.get("done", "")),
        )

    async def _status(
        request: Request, case_id: uuid.UUID, user: str, status: CaseStatus, done: str
    ) -> Response:
        fb = store(request)
        form = await request.form()
        check_csrf(request, form)
        reason = None
        if status is CaseStatus.DISMISSED:
            reason = str(form.get("reason") or "")
            if reason not in DISMISS_REASONS:
                return render(
                    request,
                    "error.html",
                    status_code=400,
                    title="Reason missing",
                    message="Choose why the case is dismissed. Go back and pick a reason.",
                )
        # Dismissed or addressed only from open: a dismissed case is reopened first.
        expected = None if status is CaseStatus.OPEN else CaseStatus.OPEN
        try:
            await fb.set_status(case_id, status, user, reason=reason, expected=expected)
        except NotFound:
            return not_found(
                request,
                "Feedback Case not found",
                "This Feedback Case does not exist. Go back to Feedback and pick another.",
            )
        except NotAllowed as exc:
            return render(
                request, "error.html", status_code=409, title="Not possible", message=str(exc)
            )
        return RedirectResponse(f"/feedback/cases/{case_id}?done={done}", status_code=303)

    @app.post("/feedback/cases/{case_id}/dismiss")
    async def dismiss_case(
        request: Request, case_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        return await _status(request, case_id, user, CaseStatus.DISMISSED, "dismissed")

    @app.post("/feedback/cases/{case_id}/addressed")
    async def address_case(
        request: Request, case_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        return await _status(request, case_id, user, CaseStatus.ADDRESSED, "addressed")

    @app.post("/feedback/cases/{case_id}/reopen")
    async def reopen_case(
        request: Request, case_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        return await _status(request, case_id, user, CaseStatus.OPEN, "reopened")

    # --- the improvement skill's API ----------------------------------------------------

    def api_store(request: Request):
        fb = svc(request).feedback
        if fb is None:
            raise HTTPException(status_code=404)
        return fb

    async def _audit(request: Request, action: str, **detail) -> None:
        await svc(request).audit.record(SKILL_ACTOR, action, detail=detail or None)

    @app.get("/api/feedback/cases", dependencies=[Depends(skill_caller)])
    async def api_cases(request: Request, status: str = "open") -> JSONResponse:
        fb = api_store(request)
        statuses = {s.value: s for s in CaseStatus}
        chosen = None if status == "all" else statuses.get(status, CaseStatus.OPEN)
        cases = await fb.list_cases(chosen, done_only=True)
        latest = await fb.latest_results([c.id for c in cases])
        await _audit(request, "skill_api_feedback_read", count=len(cases))
        return JSONResponse({"cases": [case_json(c, latest.get(c.id)) for c in cases]})

    @app.get("/api/feedback/cases/{case_id}", dependencies=[Depends(skill_caller)])
    async def api_case(request: Request, case_id: uuid.UUID) -> JSONResponse:
        fb = api_store(request)
        case = await fb.get_case(case_id)
        if case is None:
            return JSONResponse({"detail": "No such Feedback Case."}, status_code=404)
        latest = (await fb.latest_results([case.id])).get(case.id)
        await _audit(request, "skill_api_feedback_read", count=1)
        return JSONResponse(case_json(case, latest))

    @app.post("/api/feedback/cases/{case_id}/addressed", dependencies=[Depends(skill_caller)])
    async def api_addressed(request: Request, case_id: uuid.UUID) -> JSONResponse:
        fb = api_store(request)
        data = await _json_body(request, 4 * 1024)
        if not isinstance(data, dict):
            return JSONResponse({"detail": "Send a JSON object with run_id."}, status_code=422)
        try:
            run_id = uuid.UUID(str(data.get("run_id")))
        except ValueError:
            return JSONResponse({"detail": "run_id is not a Benchmark run id."}, status_code=422)
        try:
            await fb.mark_addressed_by_run(case_id, run_id, SKILL_ACTOR)
        except NotFound:
            return JSONResponse({"detail": "No such Feedback Case."}, status_code=404)
        except NotAllowed as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409)
        log.info("skill_api_case_addressed", feedback_case_id=str(case_id), run_id=str(run_id))
        return JSONResponse({"id": str(case_id), "status": "addressed", "run_id": str(run_id)})

    async def _json_body(request: Request, limit: int):
        raw = await request.body()
        if len(raw) > limit:
            raise HTTPException(status_code=413, detail="Request body too large.")
        return parse_json(raw)

    async def _open_proposals(request: Request, ids) -> list[str] | None:
        if not isinstance(ids, list) or len(ids) > 20:
            return None
        kb = svc(request).knowledge
        out = []
        for raw in ids:
            try:
                proposal = await kb.get_proposal(uuid.UUID(str(raw)))
            except ValueError:
                return None
            if proposal is None or proposal.status is not ProposalStatus.OPEN:
                return None
            out.append(str(proposal.id))
        return out

    @app.post("/api/benchmark/runs", dependencies=[Depends(skill_caller)])
    async def api_start_run(request: Request) -> JSONResponse:
        fb = api_store(request)
        data = await _json_body(request, API_MAX_RUN_BODY)
        if not isinstance(data, dict):
            return JSONResponse({"detail": "Send a JSON object."}, status_code=422)
        proposals = await _open_proposals(request, data.get("proposal_ids") or [])
        if proposals is None:
            return JSONResponse(
                {"detail": "proposal_ids must list open Knowledge Proposals (at most 20)."},
                status_code=422,
            )
        used = await fb.runs_created_since(berlin_day_start(datetime.now(UTC)), trigger="skill")
        if used >= API_RUNS_PER_DAY:
            return JSONResponse(
                {"detail": f"At most {API_RUNS_PER_DAY} Benchmark runs per day through the API."},
                status_code=429,
            )
        if "results" in data:
            return await _record_external(request, fb, data, proposals)
        if not await fb.benchmark_cases():
            return JSONResponse({"detail": "No Feedback Case to replay."}, status_code=409)
        if await fb.active_run() is not None:
            return JSONResponse(
                {"detail": "A Benchmark run is already in progress; wait for it to finish."},
                status_code=409,
            )
        run_id = await fb.create_run(trigger="skill", actor=SKILL_ACTOR, proposal_ids=proposals)
        await queue_job(request, BENCHMARK_SUBJECT, run_id)
        return JSONResponse({"id": str(run_id), "state": "queued"}, status_code=202)

    async def _record_external(request: Request, fb, data: dict, proposals) -> JSONResponse:
        version = data.get("prompt_version")
        results = data.get("results")
        if not isinstance(version, str) or not 0 < len(version) <= 64:
            return JSONResponse({"detail": "prompt_version is required."}, status_code=422)
        if not isinstance(results, list) or not results:
            return JSONResponse({"detail": "results must be a non-empty list."}, status_code=422)
        known = {c.id: c for c in await fb.benchmark_cases()}
        parsed: list[tuple[uuid.UUID, bool | None, dict]] = []
        scored: list[CaseResult] = []
        for item in results:
            try:
                case_id = uuid.UUID(str(item.get("case_id")))
            except (AttributeError, ValueError):
                return JSONResponse({"detail": "Each result needs a case_id."}, status_code=422)
            passed, detail = item.get("passed"), item.get("detail")
            detail = {} if detail is None else detail
            if case_id not in known or (passed is not None and not isinstance(passed, bool)):
                return JSONResponse(
                    {"detail": f"Result for {case_id} is not valid."}, status_code=422
                )
            if any(case_id == seen for seen, _, _ in parsed):
                return JSONResponse(
                    {"detail": f"More than one result for {case_id}."}, status_code=422
                )
            problem = detail_problem(detail)
            if problem:
                return JSONResponse({"detail": f"detail: {problem}"}, status_code=422)
            parsed.append((case_id, passed, detail))
            scored.append(CaseResult(case_id, known[case_id].stage, passed, detail))
        snapshot = data.get("knowledge_snapshot") or {}
        problem = snapshot_problem(snapshot)
        if problem:
            return JSONResponse({"detail": f"knowledge_snapshot: {problem}"}, status_code=422)
        run_id = await fb.record_external_run(
            actor=SKILL_ACTOR,
            prompt_version=version,
            knowledge_snapshot=snapshot,
            proposal_ids=proposals,
            results=parsed,
            totals=summarise(scored),
        )
        return JSONResponse(await _run_json(fb, await fb.get_run(run_id)), status_code=201)

    async def _run_json(fb, run) -> dict:
        previous = await fb.previous_run(run) if run.state == "finished" else None
        results = await fb.results(run.id)
        cases = {c.id: c for c in await fb.list_cases(None, done_only=True)}
        return {
            "id": str(run.id),
            "state": run.state,
            "trigger": run.trigger,
            "mode": run.mode,
            "what_if": run.what_if,
            "created_at": run.created_at.isoformat(),
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "prompt_version": run.prompt_version,
            "proposal_ids": run.proposal_ids,
            "knowledge_snapshot": run.knowledge_snapshot,
            "totals": run.totals,
            "progress": {"done": run.progress_done, "total": run.progress_total},
            "error": run.error,
            "previous_run_id": str(previous.id) if previous else None,
            "previous_totals": previous.totals if previous else None,
            "regressions": [str(c) for c in await fb.regressions(run)] if previous else [],
            "results": [
                {
                    "case_id": str(cid),
                    "stage": cases[cid].stage.value if cid in cases else None,
                    "passed": passed,
                    "detail": detail,
                }
                for cid, (passed, detail) in results.items()
            ],
        }

    @app.get("/api/benchmark/runs", dependencies=[Depends(skill_caller)])
    async def api_runs(request: Request) -> JSONResponse:
        fb = api_store(request)
        runs = await fb.list_runs(20)
        await _audit(request, "skill_api_runs_read", count=len(runs))
        return JSONResponse(
            {
                "runs": [
                    {
                        "id": str(r.id),
                        "state": r.state,
                        "trigger": r.trigger,
                        "mode": r.mode,
                        "what_if": r.what_if,
                        "created_at": r.created_at.isoformat(),
                        "totals": r.totals,
                    }
                    for r in runs
                ]
            }
        )

    @app.get("/api/benchmark/runs/{run_id}", dependencies=[Depends(skill_caller)])
    async def api_run(request: Request, run_id: uuid.UUID) -> JSONResponse:
        fb = api_store(request)
        run = await fb.get_run(run_id)
        if run is None:
            return JSONResponse({"detail": "No such Benchmark run."}, status_code=404)
        await _audit(request, "skill_api_runs_read", count=1)
        return JSONResponse(await _run_json(fb, run))

    @app.get("/api/knowledge/proposals", dependencies=[Depends(skill_caller)])
    async def api_proposals(request: Request, status: str = "open") -> JSONResponse:
        """Open Knowledge Proposals (for what-if runs outside the cluster). Read-only."""
        kb = svc(request).knowledge
        chosen = ProposalStatus.OPEN if status == "open" else None
        proposals = await kb.list_proposals(chosen, limit=200)
        await _audit(request, "skill_api_proposals_read", count=len(proposals))
        return JSONResponse(
            {
                "proposals": [
                    {
                        "id": str(p.id),
                        "entry_id": str(p.entry_id) if p.entry_id else None,
                        "base_version": p.base_version,
                        "title": p.title,
                        "body": p.body,
                        "kind": p.kind.value,
                        "applies_to": p.applies_to.value,
                        "status": p.status.value,
                        "source_ref": p.source_ref,
                    }
                    for p in proposals
                ]
            }
        )
