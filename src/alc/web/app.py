"""FastAPI web app: login, Inbox, Conversations, Outbox, Architecture, Agent, health probes.

Run with `uvicorn alc.web.app:app --host 0.0.0.0 --port 8000`.
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from alc import auth
from alc.agent.graph import STEPS, OrderDraftSteps
from alc.agent.graph import build_graph as build_agent_graph
from alc.agent.inspect import Activity
from alc.config import Settings, get_settings
from alc.domain import category_tone
from alc.domain.burst import BURST_CHOICES, STAND_IN_NOTE, burst_mails
from alc.domain.feedback import STATUS_NAMES as FEEDBACK_STATUS_NAMES
from alc.domain.feedback import STATUS_TONES as FEEDBACK_STATUS_TONES
from alc.domain.orders import (
    ACTION_NAMES,
    FINAL_STATES,
    TARGET_NAMES,
    DraftState,
    OutboundMode,
    OutboundState,
    OutboundTarget,
    draft_state_tone,
    hand_over_words,
    reply_state_tone,
)
from alc.domain.timers import is_waiting
from alc.llm_usage import PURPOSE_NAMES, LimitError
from alc.logging import get_logger
from alc.queue import dedup_id
from alc.status import components as c
from alc.status.derive import DESCRIPTIONS, NAMES, ORDER, ComponentView
from alc.status.graph import build_graph
from alc.status.scaling import WINDOW as SCALING_WINDOW
from alc.status.scaling import ScalingView, scaling_view
from alc.web import throttle
from alc.web.agent_scene import (
    AgentMap,
    agent_map,
    move_packets,
    overview_document,
    overview_state,
    overview_tiles,
    run_document,
)
from alc.web.api_input import ApiBodyLimit
from alc.web.feedback import add_feedback_routes
from alc.web.formats import (
    _days,
    _duration,
    _local_time,
    _local_time_seconds,
    _percent,
    _relative_time,
    _thousands,
    _usd,
)
from alc.web.knowledge import add_knowledge_routes
from alc.web.nav import REFRESH_SECONDS, STATE_VIEWS, CachedCounts, build_nav, search_entries
from alc.web.nav import SEARCH_CONVERSATIONS as NAV_SEARCH_LIMIT
from alc.web.scene import demo_document, json_island, state_dict
from alc.web.security import (
    SESSION_LIFETIME_SECONDS,
    CsrfFailed,
    NotAuthenticated,
    check_csrf,
    csrf_token,
    current_user,
    require_user,
    safe_next,
    sign_in,
)
from alc.web.services import WebServices
from alc.web.system_scene import (
    REPLAY_FRAMES,
    REPLAY_STEP_SECONDS,
    burst_window,
    component_pairs,
    live_document,
    live_update,
    recorded_series,
    replay_samples,
    replay_view,
    scaling_document,
    scaling_phase,
    walkthrough_document,
)

log = get_logger(__name__)

HERE = Path(__file__).parent
mimetypes.add_type("font/woff2", ".woff2")
INBOX_LIMIT = 200
SESSION_MAX_AGE = SESSION_LIFETIME_SECONDS  # cookie lifetime; the hard cap is server-side

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
    "form-action 'self'"
)


def _outbound_status(o) -> tuple[str, str, str]:
    """An Outbound Request's state for the Outbox and the Conversation page: chip label,
    chip tone and one plain sentence (ADR-0004: a Real Salesforce Case)."""
    from alc.timers import CASE_MAX_ATTEMPTS

    if o.mode == OutboundMode.STUBBED:
        return "", "neutral", "would have been sent"
    why = f" ({o.last_error})" if o.last_error else ""
    if o.state == OutboundState.SENT:
        case = f"Case {o.external_id}" if o.external_id else "sent"
        return "Sent", "green", case
    if o.state == OutboundState.SENDING:
        return "Sending", "blue", "being created in Salesforce now"
    if o.state == OutboundState.UNCONFIRMED:
        return (
            "Unconfirmed",
            "amber",
            "cut off while being created: check in Salesforce whether the Case exists;"
            " it is not created again",
        )
    if o.state == OutboundState.FAILED and o.next_attempt_at is not None:
        when = _local_time(o.next_attempt_at)
        return (
            "Retrying",
            "amber",
            f"attempt {o.attempts} of {CASE_MAX_ATTEMPTS} failed{why}; tried again from {when}",
        )
    if o.state == OutboundState.FAILED:
        return (
            "Failed",
            "red",
            f"failed after {o.attempts} attempts{why}: create the Case by hand",
        )
    return "Recorded", "neutral", "recorded"


def _waited_days(draft) -> float:
    """How long the Order Draft has waited for the Sender, in days (0 if not waiting)."""
    if draft.awaiting_since is None:
        return 0.0
    return max((datetime.now(UTC) - draft.awaiting_since).total_seconds(), 0) / 86400


ROLES = [(NAMES[key], DESCRIPTIONS[key]) for key in ORDER]

INBOX_VIEWS = (
    ("all", "All"),
    ("needs-person", "Needs a person"),
    ("waiting", "Waiting for Sender"),
    ("confirmed", "Confirmed"),
)
# Views the navigation tree links to; shown as one extra filter while they are chosen.
INBOX_TREE_VIEWS = {
    "conversations": "In a Conversation",
    **{view: state.value for view, state in STATE_VIEWS.items()},
}
INBOX_COUNT_KEYS = {
    "all": "inbox.all",
    "needs-person": "inbox.needs-person",
    "waiting": "inbox.waiting",
    "confirmed": "inbox.confirmed",
}
OUTBOX_TARGETS = (("all", "All targets"), *((t.value, TARGET_NAMES[t]) for t in OutboundTarget))
SIMULATED_REPLY_MAX = 5000
AGENT_RECENT = 20
SKIP_DAYS = (1, 3, 7)  # the "Skip time" dev tool's choices


@dataclass(frozen=True)
class TimelineItem:
    """One entry of a Conversation's timeline: an Inbound Mail (left), an Agent Reply
    (right) or an event such as the Order Draft becoming Stalled (centred)."""

    side: str  # "in" | "out" | "event"
    at: datetime
    mail: object = None
    reply: object = None
    event: object = None


def _timeline(view) -> list[TimelineItem]:
    items = [TimelineItem("in", m.received_at, mail=m) for m in view.mails]
    items += [TimelineItem("out", r.created_at, reply=r) for r in view.replies]
    items += [TimelineItem("event", e.at, event=e) for e in getattr(view, "events", ())]
    return sorted(items, key=lambda i: i.at)


def _pretty_json(value) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, sort_keys=False, default=str)


def _replica_summary(components: list[ComponentView] | None) -> str:
    parts = [
        f"{v.name} {v.replicas.ready} of {v.replicas.desired} ready"
        for v in components or []
        if v.key in c.INTERNAL_SERVICES and v.replicas is not None
    ]
    return f"Replicas: {', '.join(parts)}." if parts else ""


@dataclass(frozen=True)
class _PlainRow:
    """An Inbox row without Conversation data (no conversation store wired)."""

    mail: object
    draft_state: DraftState | None = None
    thread_token: str | None = None
    needs_a_person: bool = False


AGENT_NOTICES = {
    "budget": (
        "Daily limits changed. Every worker uses them within 10 seconds; the change is recorded.",
        "green",
    ),
}


def _agent_map(settings: Settings) -> AgentMap:
    """The Agent pages' map, from the compiled graph (no checkpointer, never run), with
    the timer pass's days."""
    return agent_map(
        build_agent_graph(OrderDraftSteps(None), None),
        reminder_days=settings.reminder_after_days,
        stall_days=settings.stall_after_days,
    )


def _since(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def make_templates() -> Jinja2Templates:
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    env = templates.env
    env.filters["local_time"] = _local_time
    env.filters["relative_time"] = _relative_time
    env.filters["local_time_s"] = _local_time_seconds
    env.filters["duration"] = _duration
    env.filters["days"] = _days
    env.filters["percent"] = _percent
    env.filters["pretty_json"] = _pretty_json
    env.filters["usd"] = _usd
    env.filters["thousands"] = _thousands
    env.filters["json_island"] = json_island
    env.globals["category_tone"] = category_tone
    env.globals["draft_state_tone"] = draft_state_tone
    env.globals["reply_state_tone"] = reply_state_tone
    env.globals["outbound_status"] = _outbound_status
    env.globals["target_names"] = {t.value: n for t, n in TARGET_NAMES.items()}
    env.globals["action_names"] = ACTION_NAMES
    env.globals["hand_over_words"] = hand_over_words
    return templates


def create_app(settings: Settings | None = None, services: WebServices | None = None) -> FastAPI:
    settings = settings or get_settings()
    secret = settings.session_secret.get_secret_value()
    if not secret:
        raise RuntimeError("SESSION_SECRET must be set")
    templates = make_templates()
    amap = _agent_map(settings)
    node_labels = {o.id: o.label for o in amap.objects}
    step_marks = {o.id: o.marks for o in amap.objects}
    hash_slots = asyncio.Semaphore(auth.HASH_SLOTS)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if services is not None:
            app.state.services = services
            yield
            return
        from alc.web.wiring import production_services

        async with production_services(settings) as built:
            app.state.services = built
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        SessionMiddleware,
        secret_key=secret,
        session_cookie="alc_session",
        max_age=SESSION_MAX_AGE,
        same_site="lax",
        https_only=settings.session_cookie_secure,
    )

    app.add_middleware(ApiBodyLimit)  # /api/* bodies: 413 before anything is buffered

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    def svc(request: Request) -> WebServices:
        return request.app.state.services

    def nav_counts(request: Request) -> CachedCounts | None:
        """The navigation tree's counts, cached for a few seconds (alc.web.nav)."""
        load = svc(request).nav_counts
        if load is None:
            return None
        cache = getattr(request.app.state, "nav_counts", None)
        if cache is None:
            cache = request.app.state.nav_counts = CachedCounts(load)
        return cache

    def render(request: Request, name: str, status_code: int = 200, **context) -> HTMLResponse:
        context.setdefault("user", current_user(request))
        context["csrf_token"] = csrf_token(request)
        context["path"] = request.url.path
        # A page never waits for the tree's counts: it shows what the cache holds and
        # the tree refreshes itself from /nav/counts.
        cache = nav_counts(request)
        context["nav"] = build_nav(
            request.url.path,
            request.query_params,
            cache.peek() if cache else None,
            dev_tools=settings.dev_tools_enabled,
        )
        context["nav_refresh_seconds"] = REFRESH_SECONDS
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    @app.exception_handler(NotAuthenticated)
    async def _not_authenticated(request: Request, exc: NotAuthenticated) -> Response:
        if request.headers.get("HX-Request"):
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        target = request.url.path
        location = "/login" if target in ("/", "/inbox") else f"/login?next={quote(target)}"
        return RedirectResponse(location, status_code=303)

    @app.exception_handler(CsrfFailed)
    async def _csrf_failed(request: Request, exc: CsrfFailed) -> Response:
        return render(
            request,
            "error.html",
            status_code=403,
            title="Form expired",
            message="This form has expired. Reload the page and try again.",
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> Response:
        """An address that leads nowhere is a page for a signed-in person, not raw JSON.
        The API, htmx requests and visitors who are not signed in keep the plain answer."""
        page = (
            exc.status_code == 404
            and request.method == "GET"
            and not request.url.path.startswith(("/api/", "/static/"))
            and not request.headers.get("HX-Request")
            and "session" in request.scope
            and current_user(request)
        )
        if not page:
            return await http_exception_handler(request, exc)
        return render(
            request,
            "error.html",
            status_code=404,
            title="Page not found",
            message="Nothing is at this address. It may have been mistyped, or the page was moved.",
        )

    # --- health (unauthenticated, no data) -----------------------------------

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(request: Request) -> JSONResponse:
        # Only the database decides readiness: without the queue the web still serves
        # the Inbox and shows the queue as offline on the Architecture page.
        checks = await svc(request).readiness()
        return JSONResponse(checks, status_code=200 if checks.get("database") else 503)

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        return RedirectResponse("/static/img/favicon.svg", status_code=301)

    # --- shell: the tree's counts, the search palette's list -------------------

    @app.get("/nav/counts", response_class=HTMLResponse)
    async def nav_counts_fragment(request: Request, user: str = Depends(require_user)) -> Response:
        """The tree's counts as out-of-band spans (numbers only): the tree keeps its
        layout, its open folders and the keyboard focus while they refresh."""
        cache = nav_counts(request)
        counts = await cache.get() if cache else None
        nav = build_nav("", {}, counts, dev_tools=settings.dev_tools_enabled)
        return templates.TemplateResponse(request, "_nav_counts.html", {"nav": nav})

    @app.get("/search.json")
    async def search_list(request: Request, user: str = Depends(require_user)) -> JSONResponse:
        """What the search palette (⌘K) can open: the pages and recent Conversations by
        thread token and Draft State. Nothing from a mail is in this list."""
        conversations = []
        agent = svc(request).agent
        if agent is not None:
            try:
                conversations = await agent.recent(NAV_SEARCH_LIMIT)
            except Exception as exc:  # the pages are still searchable
                log.warning("search_conversations_unavailable", error=type(exc).__name__)
        return JSONResponse({"entries": search_entries(conversations)})

    if settings.dev_tools_enabled:

        @app.get("/dev/scene", response_class=HTMLResponse)
        async def dev_scene(request: Request, user: str = Depends(require_user)) -> Response:
            """Developer page: the scene kit drawing a synthetic scene inside the shell."""
            return render(request, "dev_scene.html", scene=demo_document().to_dict())

    # --- auth ----------------------------------------------------------------

    @app.get("/login", response_class=HTMLResponse)
    async def login_form(request: Request, next: str | None = None) -> Response:
        if current_user(request):
            return RedirectResponse(safe_next(next), status_code=303)
        return render(
            request,
            "login.html",
            next=next or "",
            signed_out=request.query_params.get("signed_out") == "1",
        )

    @app.post("/login", response_class=HTMLResponse)
    async def login(request: Request, next: str | None = None) -> Response:
        form = await request.form()
        check_csrf(request, form)
        username = str(form.get("username") or "").strip()
        password = str(form.get("password") or "")
        services = svc(request)
        client_ip = request.client.host if request.client else None
        user_key, ip_key = throttle.throttle_keys(secret, username, client_ip)
        # Before any hashing: a throttled flood costs no argon2 work and no audit rows.
        if await services.throttle.failures((user_key, ip_key), throttle.WINDOW) >= throttle.LIMIT:
            log.info("login_throttled")
            return render(
                request,
                "login.html",
                status_code=429,
                next=next or "",
                username=username,
                error="Too many failed sign-ins. Wait 15 minutes, then try again.",
            )
        stored = await services.users.get(username) if username else None
        ok = await auth.verify_password_async(
            stored.password_hash if stored else None, password, hash_slots
        )
        if not ok or stored is None:
            await services.throttle.record_failure((user_key, ip_key))
            await services.audit.record("anonymous", "login_failed")
            log.info("login_failed")
            return render(
                request,
                "login.html",
                status_code=400,
                next=next or "",
                username=username,
                error="Sign-in failed. Check your username and password and try again.",
            )
        if auth.needs_rehash(stored.password_hash):
            new_hash = await auth.hash_password_async(password, hash_slots)
            await services.users.set_password_hash(stored.username, new_hash)
        await services.throttle.clear(user_key)
        sign_in(request, stored.username)
        await services.audit.record(stored.username, "login")
        log.info("login_succeeded")
        return RedirectResponse(safe_next(next), status_code=303)

    @app.post("/logout")
    async def logout(request: Request, user: str = Depends(require_user)) -> Response:
        form = await request.form()
        check_csrf(request, form)
        await svc(request).audit.record(user, "logout")
        request.session.clear()
        return RedirectResponse("/login?signed_out=1", status_code=303)

    # --- pages ---------------------------------------------------------------

    @app.get("/")
    async def root(user: str = Depends(require_user)) -> Response:
        return RedirectResponse("/inbox", status_code=303)

    def _view_name(view: str) -> str:
        return view if view in dict(INBOX_VIEWS) or view in INBOX_TREE_VIEWS else "all"

    def _inbox_views(view: str) -> tuple[tuple[str, str], ...]:
        if view in INBOX_TREE_VIEWS:
            return (*INBOX_VIEWS, (view, INBOX_TREE_VIEWS[view]))
        return INBOX_VIEWS

    def _inbox_counts(request: Request) -> dict[str, int]:
        cache = nav_counts(request)
        counts = cache.peek() if cache else None
        if counts is None:
            return {}
        return {v: n for v, key in INBOX_COUNT_KEYS.items() if (n := counts.get(key)) is not None}

    async def _inbox_rows(request: Request, view: str):
        services = svc(request)
        if services.conversations is None:
            mails = await services.mails.list_recent(INBOX_LIMIT)
            return [_PlainRow(m) for m in mails] if view == "all" else []
        return await services.conversations.inbox(view, INBOX_LIMIT)

    @app.get("/inbox", response_class=HTMLResponse)
    async def inbox(
        request: Request, view: str = "all", user: str = Depends(require_user)
    ) -> Response:
        view = _view_name(view)
        rows = await _inbox_rows(request, view)
        cache = nav_counts(request)
        if cache is not None:
            await cache.get()  # the filter counts: at most one refresh per few seconds
        cases = unconfirmed = 0
        conversations = svc(request).conversations
        if view == "needs-person" and conversations is not None:
            try:
                counts = await conversations.salesforce_counts()
                cases = counts.get("failed", 0) + counts.get("unconfirmed", 0)
                unconfirmed = await conversations.unconfirmed_waits()
            except Exception as exc:  # a note only; the Inbox still opens
                log.warning("salesforce_counts_unavailable", error=type(exc).__name__)
        return render(
            request,
            "inbox.html",
            rows=rows,
            view=view,
            views=_inbox_views(view),
            view_counts=_inbox_counts(request),
            cases_by_hand=cases,
            unconfirmed_waits=unconfirmed,
        )

    @app.get("/inbox/rows", response_class=HTMLResponse)
    async def inbox_rows(
        request: Request, view: str = "all", user: str = Depends(require_user)
    ) -> Response:
        view = _view_name(view)
        rows = await _inbox_rows(request, view)
        return render(request, "_inbox_rows.html", rows=rows, view=view, views=_inbox_views(view))

    def _not_found(request: Request, title: str, message: str) -> HTMLResponse:
        return render(request, "error.html", status_code=404, title=title, message=message)

    async def _conversation_page(request: Request, conversation_id: uuid.UUID, **extra):
        services = svc(request)
        view = None
        if services.conversations is not None:
            view = await services.conversations.view(conversation_id)
        if view is None:
            return _not_found(
                request,
                "Conversation not found",
                "This Conversation does not exist. Go back to the Inbox and pick another.",
            )
        return render(
            request,
            "conversation.html",
            status_code=extra.pop("status_code", 200),
            view=view,
            draft=view.draft,
            items=_timeline(view),
            dev_tools=settings.dev_tools_enabled,
            final=view.draft.state in FINAL_STATES,
            waiting=is_waiting(view.draft),
            waited_days=_waited_days(view.draft),
            timer_days={
                "reminder": settings.reminder_after_days,
                "stall": settings.stall_after_days,
            },
            skip_days=SKIP_DAYS,
            **extra,
        )

    @app.get("/conversations/{conversation_id}", response_class=HTMLResponse)
    async def conversation(
        request: Request,
        conversation_id: uuid.UUID,
        skipped: int | None = None,
        user: str = Depends(require_user),
    ) -> Response:
        notice = None
        if skipped in SKIP_DAYS:
            notice = (
                f"Skipped {skipped} day{'s' if skipped > 1 else ''}. The scheduler's next "
                "timer pass, within about 10 seconds, sends the reminder or stalls the draft."
            )
        return await _conversation_page(request, conversation_id, notice=notice)

    @app.post("/conversations/{conversation_id}/skip-time", response_class=HTMLResponse)
    async def skip_time(
        request: Request, conversation_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        """Dev tool: move this Conversation's waiting clock into the past (simulated;
        the system clock is unchanged). The scheduler notices the audit row and runs its
        timer pass at once."""
        form = await request.form()
        check_csrf(request, form)
        if not settings.dev_tools_enabled:
            return _not_found(
                request, "Not available", "Developer tools are switched off in this environment."
            )
        services = svc(request)
        if services.conversations is None:
            return _not_found(request, "Not available", "Conversations are not available.")
        try:
            days = int(str(form.get("days") or ""))
        except ValueError:
            days = 0
        if days not in SKIP_DAYS:
            return await _conversation_page(
                request,
                conversation_id,
                status_code=400,
                skip_error="Choose how far to skip: 1, 3 or 7 days.",
            )
        result = await services.conversations.skip_time(conversation_id, days, user)
        if result == "not_found":
            return _not_found(
                request,
                "Conversation not found",
                "This Conversation does not exist. Go back to the Inbox and pick another.",
            )
        if result != "skipped":
            return await _conversation_page(
                request,
                conversation_id,
                status_code=409,
                skip_error="This Order Draft is not waiting for the Sender, so there is no "
                "clock to skip.",
            )
        log.info("time_skipped", conversation_id=str(conversation_id), days=days)
        return RedirectResponse(
            f"/conversations/{conversation_id}?skipped={days}#skip-time", status_code=303
        )

    @app.post("/conversations/{conversation_id}/simulate-reply", response_class=HTMLResponse)
    async def simulate_reply(
        request: Request, conversation_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        """Dev tool: a synthetic Sender reply, marked simulated, queued like real mail."""
        form = await request.form()
        check_csrf(request, form)
        if not settings.dev_tools_enabled:
            return _not_found(
                request, "Not available", "Developer tools are switched off in this environment."
            )
        services = svc(request)
        body = str(form.get("body") or "").strip()
        if not body or len(body) > SIMULATED_REPLY_MAX:
            return await _conversation_page(
                request,
                conversation_id,
                status_code=400,
                simulate_error=(
                    f"Write the Sender's reply (at most {SIMULATED_REPLY_MAX} characters)."
                ),
                simulate_body=body[:SIMULATED_REPLY_MAX],
            )
        if services.conversations is None:
            return _not_found(request, "Not available", "Conversations are not available.")
        mail_id = await services.conversations.add_simulated_reply(conversation_id, body, user)
        if mail_id is None:
            return _not_found(
                request,
                "Conversation not found",
                "This Conversation does not exist. Go back to the Inbox and pick another.",
            )
        log.info("simulated_sender_reply", conversation_id=str(conversation_id))
        publisher = await services.publisher()
        if publisher is not None:
            try:
                await publisher.publish_mail(mail_id, dedup_id=dedup_id(mail_id, 0))
            except Exception as exc:  # the scheduler's sweep queues it later
                log.warning("simulated_reply_publish_failed", error=type(exc).__name__)
        return RedirectResponse(f"/conversations/{conversation_id}?simulated=1", status_code=303)

    @app.get("/outbox", response_class=HTMLResponse)
    async def outbox(
        request: Request, target: str = "all", user: str = Depends(require_user)
    ) -> Response:
        services = svc(request)
        chosen = OutboundTarget(target) if target in {t.value for t in OutboundTarget} else None
        requests, replies = [], []
        if services.conversations is not None:
            requests = await services.conversations.outbound_requests(chosen, INBOX_LIMIT)
            replies = await services.conversations.agent_replies(INBOX_LIMIT)
        return render(
            request,
            "outbox.html",
            requests=requests,
            replies=replies,
            target=chosen.value if chosen else "all",
            targets=OUTBOX_TARGETS,
        )

    @app.get("/inbound-mail/{mail_id}", response_class=HTMLResponse)
    async def mail_detail(
        request: Request, mail_id: uuid.UUID, user: str = Depends(require_user)
    ) -> Response:
        mail = await svc(request).mails.get(mail_id)
        if mail is None:
            return render(
                request,
                "error.html",
                status_code=404,
                title="Inbound Mail not found",
                message="This Inbound Mail does not exist. Go back to the Inbox and pick another.",
            )
        follows = None
        if mail.follows_conversation_id is not None and svc(request).conversations:
            follows = await svc(request).conversations.get(mail.follows_conversation_id)
        return render(request, "mail_detail.html", mail=mail, follows=follows)

    async def _components(request: Request):
        try:
            async with asyncio.timeout(8):
                return await svc(request).components()
        except Exception as exc:
            log.warning("components_failed", error=type(exc).__name__)
            return None

    async def _scaling(request: Request, components) -> ScalingView | None:
        if components is None:
            return None
        samples: list = []
        history = svc(request).scaling_history
        if history is not None:
            try:
                async with asyncio.timeout(3):
                    samples = await history(SCALING_WINDOW)
            except Exception as exc:
                log.warning("scaling_history_failed", error=type(exc).__name__)
        return scaling_view(
            components,
            samples,
            settings.worker_min_replicas,
            settings.worker_max_replicas,
            datetime.now(UTC),
        )

    async def _burst_count(request: Request) -> int | None:
        burst = svc(request).burst
        if not settings.dev_tools_enabled or burst is None:
            return None
        try:
            async with asyncio.timeout(3):
                return await burst.count()
        except Exception as exc:
            log.warning("burst_count_failed", error=type(exc).__name__)
            return None

    def _int_param(request: Request, name: str) -> int | None:
        value = request.query_params.get(name, "")
        return int(value) if value.isdigit() else None

    def _lines(components) -> list[tuple[str, str, str, str]]:
        """What travels on each line of the map: (from, to, label, shape). Field names
        and types only, never values."""
        if not components:
            return []
        graph = build_graph(components)
        names = {v.key: v.name for v in components}
        out = []
        for (source, target), group in component_pairs(graph).items():
            seen = dict.fromkeys((e.label, e.shape) for e in group)
            out += [(names[source], names[target], label, shape) for label, shape in seen]
        return out

    def _dev_burst(request: Request) -> bool:
        return settings.dev_tools_enabled and svc(request).burst is not None

    @app.get("/architecture", response_class=HTMLResponse)
    async def architecture(request: Request, user: str = Depends(require_user)) -> Response:
        components = await _components(request)
        burst_count = await _burst_count(request)
        return render(
            request,
            "architecture.html",
            components=components,
            scene=live_document(components, settings.worker_max_replicas).to_dict(),
            replica_summary=_replica_summary(components),
            roles=ROLES,
            lines=_lines(components),
            scaling=await _scaling(request, components),
            dev_tools=_dev_burst(request),
            burst_choices=BURST_CHOICES,
            stand_in_note=STAND_IN_NOTE,
            burst_count=burst_count,
            burst_next="",
            sent=_int_param(request, "sent"),
            removed=_int_param(request, "removed"),
        )

    def _walkthrough(components) -> dict:
        return walkthrough_document(
            components,
            reminder_days=settings.reminder_after_days,
            stall_days=settings.stall_after_days,
            floor=settings.worker_min_replicas,
        ).to_dict()

    @app.get("/architecture/walkthrough", response_class=HTMLResponse)
    async def architecture_walkthrough(
        request: Request, user: str = Depends(require_user)
    ) -> Response:
        components = await _components(request)
        return render(
            request,
            "architecture_walkthrough.html",
            components=components,
            scene=_walkthrough(components),
        )

    @app.get("/architecture/walkthrough/live", response_class=HTMLResponse)
    async def architecture_walkthrough_live(
        request: Request, user: str = Depends(require_user)
    ) -> Response:
        components = await _components(request)
        if components is None:
            return Response(status_code=503)  # the tour keeps the statuses it has
        update = {"steps": _walkthrough(components)["steps"]}
        return render(request, "_scene_update.html", update=update)

    REPLAY_BURST = 50

    def _replay_frame(request: Request) -> int | None:
        """Which frame of the recorded burst to show: `frame=N` names one; `replay=<unix
        seconds>` is when the replay began, one frame per refresh. Developer tools only."""
        if not _dev_burst(request):
            return None
        frame, started = _int_param(request, "frame"), _int_param(request, "replay")
        if frame is not None:
            return min(frame, len(REPLAY_FRAMES) - 1)
        if started is None:
            return None
        elapsed = max(0, int(datetime.now(UTC).timestamp()) - started)
        return min(elapsed // REPLAY_STEP_SECONDS, len(REPLAY_FRAMES) - 1)

    async def _scaling_demo(request: Request, sent: int | None) -> dict:
        """The Scaling demo's context: the recorded sequence; after a burst was sent with
        the developer tool, what is observed now; or a recorded burst replayed frame by
        frame through the same code (developer tool: it shows the later steps where no
        Worker scales, and makes them testable)."""
        dev_tools = _dev_burst(request)
        floor = settings.worker_min_replicas if settings.worker_min_replicas is not None else 2
        ceiling = max(settings.worker_max_replicas or 6, floor)
        observed = None
        series = None
        frame = _replay_frame(request)
        if frame is not None:
            sent = REPLAY_BURST
            observed = replay_view(frame, floor, ceiling, sent)
            samples = replay_samples(frame, floor, ceiling, sent)
            series = {
                "depth": [[x.seconds, x.queue_depth] for x in samples],
                "replicas": [[x.seconds, x.workers] for x in samples],
                "max_depth": sent,
                "max_replicas": ceiling,
                "floor": floor,
            }
        elif dev_tools and sent is not None:
            components = await _components(request)
            observed = await _scaling(request, components)
            history = svc(request).scaling_history
            samples = []
            if observed is not None and history is not None:
                try:
                    async with asyncio.timeout(3):
                        samples = await history(SCALING_WINDOW)
                except Exception as exc:
                    log.warning("scaling_history_failed", error=type(exc).__name__)
            if observed is not None:
                samples = burst_window(samples, floor)
                start = samples[0].at if samples else datetime.now(UTC)
                series = {
                    "depth": [
                        [round((x.at - start).total_seconds()), x.queue_depth or 0] for x in samples
                    ],
                    "replicas": [
                        [round((x.at - start).total_seconds()), x.workers] for x in samples
                    ],
                    "max_depth": max([sent or 0, *(x.queue_depth or 0 for x in samples)]),
                    "max_replicas": ceiling,
                    "floor": floor,
                }
        live = observed is not None
        document = scaling_document(
            floor,
            ceiling,
            live=observed,
            sent=sent if live else None,
            can_send=dev_tools,
            replayed=frame is not None,
        ).to_dict()
        if live:
            phase = scaling_phase(
                observed.queue_depth, observed.ready, observed.desired, floor, ceiling
            )
        else:
            series, phase = recorded_series(floor, ceiling), None
        query = ""
        if frame is not None:
            started = _int_param(request, "replay")
            query = f"replay={started}" if started is not None else f"frame={frame}"
        elif live:
            query = f"sent={sent}"
        return dict(
            scene=document,
            series=series,
            live=live,
            replayed=frame is not None,
            replay_done=frame is not None and frame >= len(REPLAY_FRAMES) - 1,
            live_query=query,
            replay_start=int(datetime.now(UTC).timestamp()),
            phase=phase,
            observed=observed,
            sent=sent if live else None,
            dev_tools=dev_tools,
            burst_choices=BURST_CHOICES,
            stand_in_note=STAND_IN_NOTE,
            burst_count=await _burst_count(request),
            burst_next="scaling",
        )

    @app.get("/architecture/scaling", response_class=HTMLResponse)
    async def architecture_scaling(request: Request, user: str = Depends(require_user)) -> Response:
        context = await _scaling_demo(request, _int_param(request, "sent"))
        context["removed"] = _int_param(request, "removed")
        return render(request, "architecture_scaling.html", **context)

    @app.get("/architecture/scaling/live", response_class=HTMLResponse)
    async def architecture_scaling_live(
        request: Request, user: str = Depends(require_user)
    ) -> Response:
        context = await _scaling_demo(request, _int_param(request, "sent"))
        if not context["live"]:
            return Response(status_code=503 if context["dev_tools"] else 404)
        update = {
            "steps": context["scene"]["steps"],
            "series": context["series"],
            "phase": context["phase"],
        }
        # 286 ends the polling: the replayed recording has reached its last frame
        status_code = 286 if context["replay_done"] else 200
        return render(request, "_scene_update.html", status_code=status_code, update=update)

    async def _burst_form(request: Request):
        """The form of a burst action, or a 404 page while dev tools are off."""
        form = await request.form()
        check_csrf(request, form)
        if not settings.dev_tools_enabled or svc(request).burst is None:
            return form, _not_found(
                request, "Not available", "Developer tools are switched off in this environment."
            )
        return form, None

    @app.post("/architecture/burst", response_class=HTMLResponse)
    async def send_burst(request: Request, user: str = Depends(require_user)) -> Response:
        """Dev tool: synthetic burst mail, categorised by a stand-in, for the scaling proof."""
        form, refused = await _burst_form(request)
        if refused is not None:
            return refused
        count = str(form.get("count") or "")
        if not count.isdigit() or int(count) not in BURST_CHOICES:
            return render(
                request,
                "error.html",
                status_code=400,
                title="Choose a burst size",
                message="Choose 20, 50 or 100 test mails on the Architecture page.",
            )
        services = svc(request)
        mails = [m for m, _ in burst_mails(int(count), datetime.now(UTC))]
        ids = await services.burst.insert(mails, actor=user)
        queued = 0
        publisher = await services.publisher()
        if publisher is not None:
            for mail_id in ids:
                try:
                    await publisher.publish_mail(mail_id, dedup_id=dedup_id(mail_id, 0))
                except Exception as exc:  # the scheduler's sweep queues the rest
                    log.warning("burst_publish_failed", error=type(exc).__name__)
                    break
                queued += 1
        log.info("burst_mail_sent", count=len(ids), queued=queued)
        if form.get("next") == "scaling":  # sent from the Scaling demo: it goes on there
            return RedirectResponse(
                f"/architecture/scaling?sent={len(ids)}#step=3", status_code=303
            )
        return RedirectResponse(f"/architecture?sent={len(ids)}#scaling", status_code=303)

    @app.post("/architecture/burst/remove", response_class=HTMLResponse)
    async def remove_burst(request: Request, user: str = Depends(require_user)) -> Response:
        form, refused = await _burst_form(request)
        if refused is not None:
            return refused
        deleted = await svc(request).burst.remove(actor=user)
        log.info("burst_mail_removed", deleted=deleted)
        if form.get("next") == "scaling":
            return RedirectResponse(f"/architecture/scaling?removed={deleted}", status_code=303)
        return RedirectResponse(f"/architecture?removed={deleted}#scaling", status_code=303)

    @app.get("/architecture/diagram", response_class=HTMLResponse)
    async def architecture_diagram(request: Request, user: str = Depends(require_user)) -> Response:
        """The Live page's refresh: the scene's new state as data, and out of band the
        summary, the component list and the scaling strip."""
        components = await _components(request)
        if components is None:
            # htmx keeps the last picture and marks it stale (unknown)
            return Response(status_code=503)
        state, tiles = live_update(components, settings.worker_max_replicas)
        return render(
            request,
            "_architecture_live.html",
            components=components,
            update={"state": state_dict(state), "tiles": tiles},
            replica_summary=_replica_summary(components),
            scaling=await _scaling(request, components),
        )

    # --- the Agent page --------------------------------------------------------

    async def _agent_context(
        request: Request, conversation: str | None, since: datetime | None, full: bool
    ) -> dict:
        agent = svc(request).agent
        now = datetime.now(UTC)
        context: dict = dict(
            node_labels=node_labels,
            steps=STEPS,
            marks=step_marks,
            available=agent is not None,
            activity=Activity(),
            run=None,
            once=[],
            recent=[],
            since=now.isoformat(),
            missing=False,
            conversation_id=None,
            feedback_cases=None,
            status_names=FEEDBACK_STATUS_NAMES,
            status_tones=FEEDBACK_STATUS_TONES,
        )
        try:
            conversation_id = uuid.UUID(conversation) if conversation else None
        except ValueError:
            conversation_id, context["missing"] = None, True
        if agent is None:
            context["missing"] = context["missing"] or conversation_id is not None
            return context
        try:
            async with asyncio.timeout(8):
                context["activity"] = await agent.activity()
                if conversation_id is not None:
                    run = await agent.run(conversation_id)
                    if run is None:
                        context["missing"] = True
                    else:
                        context["run"] = run
                        context["conversation_id"] = conversation_id
                        context["feedback_cases"] = await _feedback_cases(request, conversation_id)
                if since is not None:
                    moves = await agent.moves(since, context["conversation_id"])
                    context["once"] = move_packets(amap, moves)
                if full:
                    context["recent"] = await agent.recent(AGENT_RECENT)
        except Exception as exc:
            log.warning("agent_page_failed", error=type(exc).__name__)
            context["available"] = False
        return context

    async def _feedback_cases(request: Request, conversation_id: uuid.UUID):
        """The Feedback Cases about this Conversation (None: Feedback not wired)."""
        feedback = svc(request).feedback
        if feedback is None:
            return None
        try:
            return await feedback.cases_for_conversation(conversation_id)
        except Exception as exc:
            log.warning("feedback_cases_failed", error=type(exc).__name__)
            return None

    async def _costs(request: Request):
        """The cost panel's numbers (None: not wired or unreadable just now)."""
        costs = svc(request).costs
        if costs is None:
            return None
        try:
            async with asyncio.timeout(5):
                return await costs.overview()
        except Exception as exc:
            log.warning("llm_cost_overview_failed", error=type(exc).__name__)
            return None

    def _run_scene(run) -> dict:
        return run_document(
            amap, run, settings.reminder_after_days, settings.stall_after_days
        ).to_dict()

    def _agent_template(context: dict) -> str:
        """Puts the page's scene into the context and names its template."""
        if context["run"] is not None:
            context["scene"] = _run_scene(context["run"])
            return "agent_run.html"
        activity = context["activity"] if context["available"] else None
        context["scene"] = overview_document(amap, activity).to_dict()
        return "agent.html"

    async def _agent_overview(request: Request, conversation: str | None) -> dict:
        context = await _agent_context(request, conversation, None, full=True)
        context["cost_wired"] = svc(request).costs is not None and context["run"] is None
        context["costs"] = await _costs(request) if context["cost_wired"] else None
        context["purpose_names"] = PURPOSE_NAMES
        context["limit_value"] = ""
        context["limit_error"] = None
        context["token_cap_value"] = ""
        context["token_cap_error"] = None
        return context

    @app.get("/agent", response_class=HTMLResponse)
    async def agent_page(
        request: Request,
        conversation: str | None = None,
        done: str = "",
        user: str = Depends(require_user),
    ) -> Response:
        context = await _agent_overview(request, conversation)
        context["notice"] = AGENT_NOTICES.get(done)
        status_code = 404 if context["missing"] else 200
        return render(request, _agent_template(context), status_code=status_code, **context)

    @app.post("/agent/budget")
    async def change_budget(request: Request, user: str = Depends(require_user)) -> Response:
        """The daily language-model limits (issue #12, review 10d): the amount in USD and
        the token cap, both validated before either is stored; each change audited and
        effective within seconds."""
        form = await request.form()
        check_csrf(request, form)
        costs = svc(request).costs
        if costs is None:
            return Response(status_code=404)
        text = str(form.get("limit") or "")[:32]
        cap_text = str(form.get("token_cap") or "")[:32]
        try:
            await costs.set_limits(text, cap_text, user)
        except LimitError as exc:
            context = await _agent_overview(request, None)
            # Fixed messages, never the input.
            context["limit_error"] = exc.errors.get("limit")
            context["token_cap_error"] = exc.errors.get("token_cap")
            context["limit_value"] = text
            context["token_cap_value"] = cap_text
            context["notice"] = None
            return render(request, _agent_template(context), status_code=400, **context)
        return RedirectResponse("/agent?done=budget", status_code=303)

    @app.get("/agent/live", response_class=HTMLResponse)
    async def agent_live(
        request: Request,
        conversation: str | None = None,
        since: str = "",
        user: str = Depends(require_user),
    ) -> Response:
        context = await _agent_context(request, conversation, _since(since), full=False)
        if context["missing"]:
            return Response(status_code=404)  # htmx keeps the last view, marked stale
        if not context["available"]:
            return Response(status_code=503)
        run = context["run"]
        if run is not None:
            document = _run_scene(run)
            update = {"steps": document["steps"]} if document["steps"] else {}
        else:
            activity = context["activity"]
            update = {
                "state": state_dict(overview_state(amap, activity)),
                "tiles": overview_tiles(activity),
                "once": context["once"],
            }
        context["update"] = update
        # 286 tells htmx to stop polling: an ended Conversation does not change any more.
        final = run is not None and run.final
        return render(request, "_agent_live.html", status_code=286 if final else 200, **context)

    skill_caller = add_knowledge_routes(app, settings=settings, render=render, svc=svc)
    add_feedback_routes(app, settings=settings, render=render, svc=svc, skill_caller=skill_caller)
    return app


def __getattr__(name: str):
    # `uvicorn alc.web.app:app` — built lazily so importing this module needs no env.
    if name == "app":
        from alc.logging import configure_logging

        configure_logging("web")
        globals()["app"] = application = create_app()
        return application
    raise AttributeError(name)
