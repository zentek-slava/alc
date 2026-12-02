"""FastAPI web app: login, Inbox, Inbound Mail detail, Architecture, health probes.

Run with `uvicorn alc.web.app:app --host 0.0.0.0 --port 8000`.
"""

from __future__ import annotations

import asyncio
import mimetypes
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from alc import auth
from alc.config import Settings, get_settings
from alc.domain import category_tone
from alc.logging import get_logger
from alc.status import components as c
from alc.status.derive import DESCRIPTIONS, NAMES, ORDER, ComponentView
from alc.status.graph import build_graph
from alc.web import throttle
from alc.web.graph_layout import GraphLayout, layout_graph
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


def _graph(components: list[ComponentView] | None) -> GraphLayout | None:
    return layout_graph(build_graph(components)) if components else None


def _replica_summary(components: list[ComponentView] | None) -> str:
    parts = [
        f"{v.name} {v.replicas.ready} of {v.replicas.desired} ready"
        for v in components or []
        if v.key in c.INTERNAL_SERVICES and v.replicas is not None
    ]
    return f"Replicas: {', '.join(parts)}." if parts else ""


def make_templates() -> Jinja2Templates:
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    env = templates.env
    env.filters["local_time"] = _local_time
    env.filters["relative_time"] = _relative_time
    env.filters["percent"] = _percent
    env.globals["category_tone"] = category_tone
    return templates


def create_app(settings: Settings | None = None, services: WebServices | None = None) -> FastAPI:
    settings = settings or get_settings()
    secret = settings.session_secret.get_secret_value()
    if not secret:
        raise RuntimeError("SESSION_SECRET must be set")
    templates = make_templates()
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

    def render(request: Request, name: str, status_code: int = 200, **context) -> HTMLResponse:
        context.setdefault("user", current_user(request))
        context["csrf_token"] = csrf_token(request)
        context["path"] = request.url.path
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

    @app.get("/inbox", response_class=HTMLResponse)
    async def inbox(request: Request, user: str = Depends(require_user)) -> Response:
        mails = await svc(request).mails.list_recent(INBOX_LIMIT)
        return render(request, "inbox.html", mails=mails)

    @app.get("/inbox/rows", response_class=HTMLResponse)
    async def inbox_rows(request: Request, user: str = Depends(require_user)) -> Response:
        mails = await svc(request).mails.list_recent(INBOX_LIMIT)
        return render(request, "_inbox_rows.html", mails=mails)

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
        return render(request, "mail_detail.html", mail=mail)

    async def _components(request: Request):
        try:
            async with asyncio.timeout(8):
                return await svc(request).components()
        except Exception as exc:
            log.warning("components_failed", error=type(exc).__name__)
            return None

    @app.get("/architecture", response_class=HTMLResponse)
    async def architecture(request: Request, user: str = Depends(require_user)) -> Response:
        components = await _components(request)
        return render(
            request,
            "architecture.html",
            components=components,
            graph=_graph(components),
            replica_summary=_replica_summary(components),
            roles=ROLES,
        )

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
            # the edge layer (and its running dots) is only replaced when it would change
            send_edges=graph is None or layout != graph.key,
        )

    return app


def __getattr__(name: str):
    # `uvicorn alc.web.app:app` — built lazily so importing this module needs no env.
    if name == "app":
        from alc.logging import configure_logging

        configure_logging("web")
        globals()["app"] = application = create_app()
        return application
    raise AttributeError(name)
