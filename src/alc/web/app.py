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
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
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
    NEEDS_A_PERSON,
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
from alc.web.agent_layout import AgentPicture, agent_picture
from alc.web.feedback import add_feedback_routes
from alc.web.graph_layout import GraphLayout, layout_graph
from alc.web.knowledge import add_knowledge_routes
from alc.web.nav import REFRESH_SECONDS, STATE_VIEWS, CachedCounts, build_nav, search_entries
from alc.web.nav import SEARCH_CONVERSATIONS as NAV_SEARCH_LIMIT
from alc.web.scene import demo_document, json_island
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

log = get_logger(__name__)

HERE = Path(__file__).parent
mimetypes.add_type("font/woff2", ".woff2")
BERLIN = ZoneInfo("Europe/Berlin")
INBOX_LIMIT = 200
SESSION_MAX_AGE = SESSION_LIFETIME_SECONDS  # cookie lifetime; the hard cap is server-side

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
    "form-action 'self'"
)


def _local_time(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.astimezone(BERLIN).strftime("%d.%m.%Y %H:%M")


def _local_time_seconds(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.astimezone(BERLIN).strftime("%d.%m.%Y %H:%M:%S")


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


def _days(value: float) -> str:
    """'1 day', '3 days', '2.5 days' (whole days without a decimal)."""
    value = round(float(value), 1)
    text = str(int(value)) if value.is_integer() else f"{value:.1f}"
    return f"{text} day" if value == 1 else f"{text} days"


def _waited_days(draft) -> float:
    """How long the Order Draft has waited for the Sender, in days (0 if not waiting)."""
    if draft.awaiting_since is None:
        return 0.0
    return max((datetime.now(UTC) - draft.awaiting_since).total_seconds(), 0) / 86400


def _duration(value: timedelta | None) -> str:
    """'0.4 s', '12 s', '3 min', '2 h 13 min', '3 days 4 h'."""
    if value is None:
        return ""
    seconds = max(value.total_seconds(), 0)
    if seconds < 10:
        return f"{seconds:.1f} s"
    if seconds < 60:
        return f"{seconds:.0f} s"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    days, hours = divmod(hours, 24)
    day_word = "day" if days == 1 else "days"
    return f"{days} {day_word} {hours} h" if hours else f"{days} {day_word}"


def _relative_time(value: datetime | None, now: datetime | None = None) -> str:
    """'4 min ago', 'Yesterday', … for the Inbox; the exact time is always shown with it."""
    if value is None:
        return ""
    now = now or datetime.now(BERLIN)
    seconds = (now - value).total_seconds()
    if seconds < 60:
        return "Just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    days = (now.astimezone(BERLIN).date() - value.astimezone(BERLIN).date()).days
    if days <= 1:
        return "Yesterday"
    if days < 7:
        return f"{days} days ago"
    return value.astimezone(BERLIN).strftime("%d.%m.%Y")


def _percent(value: float | None) -> str:
    if value is None:
        return ""
    return f"{round(value * 100)} %"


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


def _usd(value) -> str:
    """Estimated US dollars: cents from $1 and for whole cents (a limit), else four
    decimals (a small spend)."""
    if value is None:
        return "unknown"
    amount = Decimal(str(value))
    if amount == 0:
        return "$0.00"
    cents = Decimal("0.01")
    places = cents if abs(amount) >= 1 or amount == amount.quantize(cents) else Decimal("0.0001")
    return f"${amount.quantize(places, rounding=ROUND_HALF_UP):,}"


def _thousands(value) -> str:
    return f"{int(value or 0):,}"


def _pretty_json(value) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, sort_keys=False, default=str)


def _graph(components: list[ComponentView] | None) -> GraphLayout | None:
    return layout_graph(build_graph(components)) if components else None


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


AGENT_NOTICES = {
    "budget": (
        "Daily limits changed. Every worker uses them within 10 seconds; the change is recorded.",
        "green",
    ),
}

AGENT_MAX_DOTS = 40
AGENT_DOT_GAP = 0.3  # seconds between dots that start in the same refresh


def _agent_picture(settings: Settings) -> AgentPicture:
    """The Agent page's picture, from the compiled graph (no checkpointer, never run),
    with the timer pass's days."""
    return agent_picture(
        build_agent_graph(OrderDraftSteps(None), None),
        reminder_days=settings.reminder_after_days,
        stall_days=settings.stall_after_days,
    )


def _dots(picture: AgentPicture, moves: list[tuple[str, str]]) -> list[tuple[object, float]]:
    """Travelling dots for transitions taken since the last refresh, one after another."""
    edges = [picture.edge(source, target) for source, target in moves[-AGENT_MAX_DOTS:]]
    return [(e, round(i * AGENT_DOT_GAP, 2)) for i, e in enumerate(x for x in edges if x)]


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
    env.globals["needs_person_states"] = NEEDS_A_PERSON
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
    picture = _agent_picture(settings)
    node_labels = {n.key: n.label for n in picture.nodes}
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

    @app.get("/architecture", response_class=HTMLResponse)
    async def architecture(request: Request, user: str = Depends(require_user)) -> Response:
        components = await _components(request)
        burst_count = await _burst_count(request)
        return render(
            request,
            "architecture.html",
            components=components,
            graph=_graph(components),
            replica_summary=_replica_summary(components),
            roles=ROLES,
            scaling=await _scaling(request, components),
            dev_tools=settings.dev_tools_enabled and svc(request).burst is not None,
            burst_choices=BURST_CHOICES,
            stand_in_note=STAND_IN_NOTE,
            burst_count=burst_count,
            sent=_int_param(request, "sent"),
            removed=_int_param(request, "removed"),
        )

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
        return RedirectResponse(f"/architecture?sent={len(ids)}#scaling", status_code=303)

    @app.post("/architecture/burst/remove", response_class=HTMLResponse)
    async def remove_burst(request: Request, user: str = Depends(require_user)) -> Response:
        _, refused = await _burst_form(request)
        if refused is not None:
            return refused
        deleted = await svc(request).burst.remove(actor=user)
        log.info("burst_mail_removed", deleted=deleted)
        return RedirectResponse(f"/architecture?removed={deleted}#scaling", status_code=303)

    @app.get("/architecture/diagram", response_class=HTMLResponse)
    async def architecture_diagram(
        request: Request, layout: str = "", user: str = Depends(require_user)
    ) -> Response:
        components = await _components(request)
        if components is None:
            # htmx keeps the last diagram and marks it stale (unknown)
            return Response(status_code=503)
        graph = _graph(components)
        return render(
            request,
            "_architecture_diagram.html",
            components=components,
            graph=graph,
            replica_summary=_replica_summary(components),
            scaling=await _scaling(request, components),
            # the edge layer (and its running dots) is only replaced when it would change
            send_edges=graph is None or layout != graph.key,
        )

    # --- the Agent page --------------------------------------------------------

    async def _agent_context(
        request: Request, conversation: str | None, since: datetime | None, full: bool
    ) -> dict:
        agent = svc(request).agent
        now = datetime.now(UTC)
        context: dict = dict(
            picture=picture,
            node_labels=node_labels,
            steps=STEPS,
            available=agent is not None,
            activity=Activity(),
            run=None,
            dots=[],
            recent=[],
            since=now.isoformat(),
            missing=False,
            conversation_id=None,
            layout_key="overview",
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
                        context["layout_key"] = (
                            f"{conversation_id}:{len(run.path)}:{run.current}:{len(run.steps)}"
                        )
                if since is not None:
                    moves = await agent.moves(since, context["conversation_id"])
                    context["dots"] = _dots(picture, moves)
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
        return render(request, "agent.html", status_code=status_code, **context)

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
            return render(request, "agent.html", status_code=400, **context)
        return RedirectResponse("/agent?done=budget", status_code=303)

    @app.get("/agent/live", response_class=HTMLResponse)
    async def agent_live(
        request: Request,
        conversation: str | None = None,
        since: str = "",
        layout: str = "",
        user: str = Depends(require_user),
    ) -> Response:
        context = await _agent_context(request, conversation, _since(since), full=False)
        if context["missing"]:
            return Response(status_code=404)  # htmx keeps the last view, marked stale
        if not context["available"]:
            return Response(status_code=503)
        context["send_edges"] = layout != context["layout_key"]
        # 286 tells htmx to stop polling: an ended Conversation does not change any more.
        final = context["run"] is not None and context["run"].final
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
