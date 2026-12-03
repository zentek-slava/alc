"""The Knowledge page (Knowledge Entries and Knowledge Proposals) and the internal API
for the improvement skill.

UI routes need a session, and every form post a CSRF token. The API under
/api/knowledge is authenticated by its own bearer token (SKILL_API_TOKEN), is switched
off (404) while that token is empty or shorter than 32 characters, can only read entries
and create proposals, and is rate-limited per process once authenticated; callers
without the token are limited per client and audited in aggregate (SkillApiGate).
Entry text is shown escaped and never logged or audited.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from alc.db.knowledge import AlreadyDecided, NotFound, StaleEntry
from alc.domain.knowledge import (
    APPLIES_TO_NAMES,
    BODY_MAX,
    KIND_NAMES,
    RATIONALE_MAX,
    REASON_MAX,
    SOURCE_REF_MAX,
    TITLE_MAX,
    AppliesTo,
    EntryStatus,
    Kind,
    KnowledgeProposal,
    ProposalSource,
    ProposalStatus,
    clean_reason,
    validate_entry,
    word_diff,
)
from alc.logging import get_logger
from alc.web.api_input import parse_json
from alc.web.security import check_csrf, require_user

log = get_logger(__name__)

TABS = (("entries", "Entries"), ("proposals", "Proposals"))
SKILL_ACTOR = "improvement_skill"
API_RATE_LIMIT = 60  # calls per API_RATE_WINDOW seconds, per web process
API_RATE_WINDOW = 60.0
API_MAX_BODY = 32 * 1024
# Callers without the token: ANON_RATE_LIMIT per API_RATE_WINDOW per client address,
# for at most ANON_MAX_CLIENTS addresses; their refusals go into one audit row at most
# every REFUSED_AUDIT_EVERY seconds.
ANON_RATE_LIMIT = 10
ANON_MAX_CLIENTS = 1024
REFUSED_AUDIT_EVERY = 60.0
# A shorter SKILL_API_TOKEN switches the API off, as if it were unset.
SKILL_TOKEN_MIN_LENGTH = 32

SEARCHABLE_SOON = "It becomes searchable once the worker has embedded it."
DONE_MESSAGES = {
    "created": (f"Knowledge Entry created. {SEARCHABLE_SOON}", "green"),
    "saved": (f"Changes saved. {SEARCHABLE_SOON}", "green"),
    "archived": ("Knowledge Entry archived. The agent no longer uses it.", "green"),
    "restored": ("Knowledge Entry restored. The agent uses it again.", "green"),
    "approved": ("Knowledge Proposal approved and applied to the Knowledge Entry.", "green"),
    "rejected": ("Knowledge Proposal rejected.", "green"),
    "decided": ("This Knowledge Proposal was already decided.", "amber"),
    "checked": ("Embedding model checked. The result is under “Embedding model”.", "green"),
    "check_pending": (
        "Check requested. No worker answered yet; one answers within about 15 seconds. "
        "Reload this page to see the result.",
        "amber",
    ),
    "stale": (
        "The Knowledge Entry changed after this proposal was made. "
        "Reject it and ask for a new one.",
        "red",
    ),
}
SOURCE_NAMES = {
    ProposalSource.PERSON: "Person",
    ProposalSource.IMPROVEMENT_SKILL: "Improvement skill",
}


@dataclass(frozen=True)
class DiffRow:
    label: str
    current: object  # DiffSide or None (a new entry)
    proposed: object
    changed: bool


@dataclass(frozen=True)
class ProposalView:
    proposal: KnowledgeProposal
    entry: object  # KnowledgeEntry or None
    rows: tuple[DiffRow, ...]


def _proposal_view(proposal: KnowledgeProposal, entry) -> ProposalView:
    def row(label: str, old: str | None, new: str) -> DiffRow:
        if old is None:
            _, right = word_diff("", new)
            return DiffRow(label, None, right, True)
        left, right = word_diff(old, new)
        return DiffRow(label, left, right, old != new)

    is_new = entry is None or proposal.entry_id is None
    old = None if is_new else entry
    rows = (
        row("Title", old.title if old else None, proposal.title),
        row("Kind", KIND_NAMES[old.kind] if old else None, KIND_NAMES[proposal.kind]),
        row(
            "Applies to",
            APPLIES_TO_NAMES[old.applies_to] if old else None,
            APPLIES_TO_NAMES[proposal.applies_to],
        ),
        row("Text", old.body if old else None, proposal.body),
    )
    return ProposalView(proposal, entry, rows)


class RateLimit:
    """A crude sliding window per process."""

    def __init__(self, limit: int, window: float, clock=time.monotonic) -> None:
        self.limit, self.window, self.clock = limit, window, clock
        self.calls: deque[float] = deque()

    def allow(self, now: float | None = None) -> bool:
        now = self.clock() if now is None else now
        while self.calls and self.calls[0] <= now - self.window:
            self.calls.popleft()
        if len(self.calls) >= self.limit:
            return False
        self.calls.append(now)
        return True


class SkillApiGate:
    """Who may call the Skill API, and how often.

    The bearer token is checked first, so callers without it cannot use up the skill's
    per-process limit. Unauthenticated callers get their own, smaller limit per client
    address, kept for at most `max_clients` addresses (least recently seen dropped
    first). Addresses are held only as keyed hashes with a per-process random key, as
    the login throttle does (checklist A1). Refusals are counted, not audited one by
    one: `refusal()` says when an aggregated audit row is due.
    """

    def __init__(
        self, token: str, *, clock=time.monotonic, max_clients: int = ANON_MAX_CLIENTS
    ) -> None:
        self.token = token.encode()
        self.clock = clock
        self.max_clients = max_clients
        self.authenticated = RateLimit(API_RATE_LIMIT, API_RATE_WINDOW)
        self.clients: OrderedDict[str, RateLimit] = OrderedDict()
        self._key = secrets.token_bytes(32)
        self._refused = 0
        self._last_audit: float | None = None

    def authenticated_request(self, authorization: str) -> bool:
        scheme, _, given = authorization.partition(" ")
        same = hmac.compare_digest(given.strip().encode(), self.token)
        return scheme.lower() == "bearer" and same

    def allow_authenticated(self) -> bool:
        return self.authenticated.allow(self.clock())

    def allow_anonymous(self, client: str) -> bool:
        key = hmac.new(self._key, client.encode(), hashlib.sha256).hexdigest()
        limit = self.clients.pop(key, None) or RateLimit(ANON_RATE_LIMIT, API_RATE_WINDOW)
        self.clients[key] = limit
        while len(self.clients) > self.max_clients:
            self.clients.popitem(last=False)
        return limit.allow(self.clock())

    def refusal(self) -> int:
        """Count one refused request. Returns the number of refusals to audit now (all
        since the last audit row), or 0 while the last row is younger than
        REFUSED_AUDIT_EVERY."""
        self._refused += 1
        now = self.clock()
        if self._last_audit is not None and now - self._last_audit < REFUSED_AUDIT_EVERY:
            return 0
        count, self._refused, self._last_audit = self._refused, 0, now
        return count


CHECK_WAIT_SECONDS = 20.0  # how long "Check again now" waits for a worker's answer
CHECK_POLL_SECONDS = 0.5
CHECK_OUTCOMES = {
    "available": "Available (HTTP {http})",
    "refused": "Refused by OpenAI (HTTP {http}): this API project may not use the embedding model",
    "failed": "Failed ({http_words}): tried again automatically",
    "budget": "Not checked: today's language-model budget is used up",
}


def _when(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def embedding_view(state: dict[str, Any], now: datetime) -> dict[str, Any]:
    """The Knowledge page's "Embedding model" section from the shared state
    (alc.knowledge): whether the model is used now, a pending request, the last check."""
    paused = _when(state.get("paused_until"))
    last = state.get("last_check") or None
    requested = state.get("check_requested_at")
    words = None
    if last:
        http = last.get("http") or "no answer"
        http_words = f"HTTP {http}" if http.endswith("xx") else http
        template = CHECK_OUTCOMES.get(last.get("outcome"), "{http_words}")
        words = template.format(http=http, http_words=http_words)
    return {
        "paused_until": paused if paused and paused > now else None,
        "reason": state.get("reason"),
        "pending_since": _when(requested)
        if requested and requested != (last or {}).get("requested_at")
        else None,
        "requested_by": state.get("check_requested_by"),
        "last": {**last, "at": _when(last.get("at")), "words": words} if last else None,
    }


def add_knowledge_routes(app: FastAPI, *, settings, render, svc):
    """Adds the Knowledge routes; returns the skill API guard (shared with /api/feedback)."""

    def page(request: Request, name: str, status_code: int = 200, **context) -> Response:
        return render(
            request,
            name,
            status_code=status_code,
            kind_names=KIND_NAMES,
            applies_names=APPLIES_TO_NAMES,
            **context,
        )

    def store(request: Request):
        knowledge = svc(request).knowledge
        if knowledge is None:
            raise HTTPException(status_code=404)
        return knowledge

    def toast_for(request: Request):
        return DONE_MESSAGES.get(request.query_params.get("done", ""))

    def form_context(values=None, errors=None, entry=None, **extra):
        return {
            "values": values or {},
            "errors": errors or {},
            "entry": entry,
            "kinds": [(k.value, KIND_NAMES[k]) for k in Kind],
            "applies": [(a.value, APPLIES_TO_NAMES[a]) for a in AppliesTo],
            "title_max": TITLE_MAX,
            "body_max": BODY_MAX,
            **extra,
        }

    # --- pages -----------------------------------------------------------------------

    @app.get("/knowledge")
    async def knowledge_page(
        request: Request, tab: str = "entries", q: str = "", user: str = Depends(require_user)
    ) -> Response:
        kb = store(request)
        tab = tab if tab in dict(TABS) else "entries"
        q = " ".join(q.split())[:200]
        open_count = await kb.count_open_proposals()
        tabs = [
            ("entries", "Entries"),
            ("proposals", f"Proposals ({open_count} open)" if open_count else "Proposals"),
        ]
        context = {"tab": tab, "tabs": tabs, "q": q, "notice": toast_for(request)}
        if tab == "entries":
            health = svc(request).embeddings
            if health is not None:
                try:
                    state = await health.get()
                    context["embeddings"] = embedding_view(state, datetime.now(UTC))
                except Exception as exc:  # the section is informational
                    log.warning("embedding_health_unavailable", error=type(exc).__name__)
            context["entries"] = await kb.list_entries(q)
            context["total"] = len(context["entries"]) if not q else await kb.count_entries()
        else:
            open_proposals = await kb.list_proposals(ProposalStatus.OPEN)
            views = []
            for p in open_proposals:
                entry = await kb.get_entry(p.entry_id) if p.entry_id else None
                views.append(_proposal_view(p, entry))
            context["open"] = views
            context["decided"] = await kb.list_proposals(None, limit=100)
            context["source_names"] = SOURCE_NAMES
            context["reason_max"] = REASON_MAX
        return page(request, "knowledge.html", **context)

    @app.post("/knowledge/embeddings/check")
    async def check_embeddings(request: Request, user: str = Depends(require_user)) -> Response:
        """Ask the workers to clear the embedding back-off and test the model (they hold
        the OpenAI key; the web does not). Waits briefly for the answer."""
        store(request)
        health = svc(request).embeddings
        if health is None:
            raise HTTPException(status_code=404)
        form = await request.form()
        check_csrf(request, form)
        requested = await health.request_check(user)
        log.info("knowledge_embedding_check_requested")
        deadline = time.monotonic() + CHECK_WAIT_SECONDS
        while time.monotonic() < deadline:
            await asyncio.sleep(CHECK_POLL_SECONDS)
            state = await health.get()
            if (state.get("last_check") or {}).get("requested_at") == requested:
                return RedirectResponse("/knowledge?done=checked", status_code=303)
        return RedirectResponse("/knowledge?done=check_pending", status_code=303)

    @app.get("/knowledge/new")
    async def new_entry_form(request: Request, user: str = Depends(require_user)) -> Response:
        store(request)
        values = {"kind": Kind.DEFINITION.value, "applies_to": AppliesTo.ALL.value}
        return page(request, "knowledge_form.html", **form_context(values))

    @app.post("/knowledge/new")
    async def create_entry(request: Request, user: str = Depends(require_user)) -> Response:
        kb = store(request)
        form = await request.form()
        check_csrf(request, form)
        values = {k: str(form.get(k) or "") for k in ("title", "body", "kind", "applies_to")}
        draft, errors = validate_entry(**values)
        if draft is None:
            return page(
                request, "knowledge_form.html", status_code=400, **form_context(values, errors)
            )
        entry_id = await kb.create_entry(draft, user)
        log.info("knowledge_entry_created", entry_id=str(entry_id))
        return RedirectResponse(f"/knowledge/entries/{entry_id}?done=created", status_code=303)

    @app.get("/knowledge/entries/{entry_id}")
    async def entry_page(
        request: Request, entry_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        kb = store(request)
        entry = await kb.get_entry(entry_id)
        if entry is None:
            return _not_found(request)
        return page(
            request,
            "knowledge_entry.html",
            entry=entry,
            versions=await kb.versions(entry_id),
            notice=toast_for(request),
        )

    def _not_found(request: Request):
        return render(
            request,
            "error.html",
            status_code=404,
            title="Knowledge Entry not found",
            message="This Knowledge Entry does not exist. Go back to Knowledge and pick another.",
        )

    @app.get("/knowledge/entries/{entry_id}/edit")
    async def edit_form(
        request: Request, entry_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        kb = store(request)
        entry = await kb.get_entry(entry_id)
        if entry is None:
            return _not_found(request)
        values = {
            "title": entry.title,
            "body": entry.body,
            "kind": entry.kind.value,
            "applies_to": entry.applies_to.value,
            "version": str(entry.version),
        }
        return page(request, "knowledge_form.html", **form_context(values, entry=entry))

    @app.post("/knowledge/entries/{entry_id}/edit")
    async def save_entry(
        request: Request, entry_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        kb = store(request)
        form = await request.form()
        check_csrf(request, form)
        entry = await kb.get_entry(entry_id)
        if entry is None:
            return _not_found(request)
        values = {k: str(form.get(k) or "") for k in ("title", "body", "kind", "applies_to")}
        values["version"] = str(form.get("version") or "")
        draft, errors = validate_entry(
            values["title"], values["body"], values["kind"], values["applies_to"]
        )
        if draft is None:
            return page(
                request,
                "knowledge_form.html",
                status_code=400,
                **form_context(values, errors, entry=entry),
            )
        try:
            expected = int(values["version"])
        except ValueError:
            expected = -1
        try:
            await kb.update_entry(entry_id, draft, user, expected)
        except StaleEntry:
            values["version"] = str(entry.version)
            return page(
                request,
                "knowledge_form.html",
                status_code=409,
                **form_context(
                    values,
                    entry=entry,
                    stale=True,
                ),
            )
        log.info("knowledge_entry_edited", entry_id=str(entry_id))
        return RedirectResponse(f"/knowledge/entries/{entry_id}?done=saved", status_code=303)

    async def _set_status(request: Request, entry_id: uuid.UUID, user: str, status: EntryStatus):
        kb = store(request)
        form = await request.form()
        check_csrf(request, form)
        try:
            await kb.set_status(entry_id, status, user)
        except NotFound:
            return _not_found(request)
        done = "archived" if status is EntryStatus.ARCHIVED else "restored"
        return RedirectResponse(f"/knowledge/entries/{entry_id}?done={done}", status_code=303)

    @app.post("/knowledge/entries/{entry_id}/archive")
    async def archive_entry(
        request: Request, entry_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        return await _set_status(request, entry_id, user, EntryStatus.ARCHIVED)

    @app.post("/knowledge/entries/{entry_id}/restore")
    async def restore_entry(
        request: Request, entry_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        return await _set_status(request, entry_id, user, EntryStatus.ACTIVE)

    @app.post("/knowledge/proposals/{proposal_id}/approve")
    async def approve_proposal(
        request: Request, proposal_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        kb = store(request)
        form = await request.form()
        check_csrf(request, form)
        try:
            entry_id = await kb.approve(proposal_id, user)
        except NotFound:
            return _proposal_missing(request)
        except AlreadyDecided:
            return RedirectResponse("/knowledge?tab=proposals&done=decided", status_code=303)
        except StaleEntry:
            return RedirectResponse("/knowledge?tab=proposals&done=stale", status_code=303)
        log.info("knowledge_proposal_approved", proposal_id=str(proposal_id))
        return RedirectResponse(f"/knowledge/entries/{entry_id}?done=approved", status_code=303)

    @app.post("/knowledge/proposals/{proposal_id}/reject")
    async def reject_proposal(
        request: Request, proposal_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        kb = store(request)
        form = await request.form()
        check_csrf(request, form)
        reason = clean_reason(form.get("reason"), REASON_MAX)
        try:
            await kb.reject(proposal_id, user, reason)
        except NotFound:
            return _proposal_missing(request)
        except AlreadyDecided:
            return RedirectResponse("/knowledge?tab=proposals&done=decided", status_code=303)
        log.info("knowledge_proposal_rejected", proposal_id=str(proposal_id))
        return RedirectResponse("/knowledge?tab=proposals&done=rejected", status_code=303)

    def _proposal_missing(request: Request):
        return render(
            request,
            "error.html",
            status_code=404,
            title="Knowledge Proposal not found",
            message="This Knowledge Proposal does not exist. Go back to Knowledge and pick one.",
        )

    # --- internal API for the improvement skill ----------------------------------------

    token = settings.skill_api_token.get_secret_value()
    if token and len(token) < SKILL_TOKEN_MIN_LENGTH:
        log.warning("skill_api_token_too_short")
        token = ""
    gate = app.state.skill_api_gate = SkillApiGate(token)

    async def skill_caller(request: Request) -> None:
        if not token or svc(request).knowledge is None:
            raise HTTPException(status_code=404)
        if gate.authenticated_request(request.headers.get("authorization", "")):
            if not gate.allow_authenticated():
                raise HTTPException(status_code=429, detail="Too many requests. Wait a minute.")
            return
        allowed = gate.allow_anonymous(request.client.host if request.client else "unknown")
        count = gate.refusal()
        if count:
            await svc(request).audit.record(
                "anonymous", "skill_api_refused", detail={"count": count}
            )
            log.info("skill_api_refused", count=count)
        if not allowed:
            raise HTTPException(status_code=429, detail="Too many requests. Wait a minute.")
        raise HTTPException(
            status_code=401,
            detail="Missing or wrong bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.get("/api/knowledge/entries", dependencies=[Depends(skill_caller)])
    async def api_entries(request: Request, status: str = "active") -> JSONResponse:
        kb = svc(request).knowledge
        chosen = None
        if status != "all":
            chosen = EntryStatus.ARCHIVED if status == "archived" else EntryStatus.ACTIVE
        entries = await kb.list_entries("", chosen)
        await svc(request).audit.record(
            SKILL_ACTOR, "skill_api_entries_read", detail={"count": len(entries)}
        )
        return JSONResponse(
            {
                "entries": [
                    {
                        "id": str(e.id),
                        "title": e.title,
                        "body": e.body,
                        "kind": e.kind.value,
                        "applies_to": e.applies_to.value,
                        "status": e.status.value,
                        "version": e.version,
                        "updated_at": e.updated_at.isoformat(),
                        "searchable": e.searchable,
                    }
                    for e in entries
                ]
            }
        )

    @app.post("/api/knowledge/proposals", dependencies=[Depends(skill_caller)])
    async def api_create_proposal(request: Request) -> JSONResponse:
        kb = svc(request).knowledge
        raw = await request.body()
        if len(raw) > API_MAX_BODY:
            return JSONResponse({"detail": "Request body too large."}, status_code=413)
        data = parse_json(raw)
        if not isinstance(data, dict):
            return JSONResponse({"detail": "Send a JSON object."}, status_code=422)
        wrong = [
            k
            for k in ("title", "body", "kind", "applies_to", "rationale", "source_ref", "entry_id")
            if data.get(k) is not None and not isinstance(data[k], str)
        ]
        if wrong:
            errors = {k: f"{k} must be a string." for k in wrong}
            return JSONResponse({"detail": "Invalid proposal.", "errors": errors}, status_code=422)
        draft, errors = validate_entry(
            data.get("title"), data.get("body"), data.get("kind"), data.get("applies_to")
        )
        rationale = clean_reason(data.get("rationale"), RATIONALE_MAX + 1)
        if not rationale:
            errors["rationale"] = "Say why this change is proposed."
        elif len(rationale) > RATIONALE_MAX:
            errors["rationale"] = f"Keep the rationale to {RATIONALE_MAX} characters or fewer."
        source_ref = data.get("source_ref")
        if source_ref is not None and (
            not isinstance(source_ref, str) or not 0 < len(source_ref) <= SOURCE_REF_MAX
        ):
            errors["source_ref"] = f"source_ref is a string of at most {SOURCE_REF_MAX} characters."
        entry_id = None
        if data.get("entry_id") is not None:
            try:
                entry_id = uuid.UUID(str(data["entry_id"]))
            except ValueError:
                errors["entry_id"] = "entry_id is not a Knowledge Entry id."
        if errors or draft is None:
            return JSONResponse({"detail": "Invalid proposal.", "errors": errors}, status_code=422)
        try:
            proposal_id = await kb.create_proposal(
                draft,
                entry_id=entry_id,
                rationale=rationale,
                source=ProposalSource.IMPROVEMENT_SKILL,
                source_ref=source_ref,
                actor=SKILL_ACTOR,
            )
        except NotFound:
            return JSONResponse(
                {"detail": "Invalid proposal.", "errors": {"entry_id": "No such entry."}},
                status_code=422,
            )
        log.info("skill_api_proposal_created", proposal_id=str(proposal_id))
        return JSONResponse({"id": str(proposal_id), "status": "open"}, status_code=201)

    return skill_caller
