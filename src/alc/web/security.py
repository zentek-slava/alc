"""Session authentication and CSRF protection."""

from __future__ import annotations

import hmac
import secrets
import time

from fastapi import Request
from starlette.datastructures import FormData

SESSION_USER = "user"
SESSION_CSRF = "csrf"
SESSION_LOGIN_AT = "login_at"
# Absolute session lifetime from sign-in; activity does not extend it.
SESSION_LIFETIME_SECONDS = 8 * 3600

now = time.time  # replaced in tests


class NotAuthenticated(Exception):
    """Raised by `require_user`; turned into a redirect to /login."""


class CsrfFailed(Exception):
    pass


def csrf_token(request: Request) -> str:
    token = request.session.get(SESSION_CSRF)
    if not token:
        token = secrets.token_urlsafe(32)
        request.session[SESSION_CSRF] = token
    return token


def check_csrf(request: Request, form: FormData) -> None:
    expected = request.session.get(SESSION_CSRF)
    given = form.get("csrf_token")
    if not expected or not isinstance(given, str) or not hmac.compare_digest(expected, given):
        raise CsrfFailed()


def sign_in(request: Request, username: str) -> None:
    request.session.clear()  # new session on sign-in
    request.session[SESSION_USER] = username
    request.session[SESSION_LOGIN_AT] = int(now())


def current_user(request: Request) -> str | None:
    user = request.session.get(SESSION_USER)
    if not user:
        return None
    login_at = request.session.get(SESSION_LOGIN_AT)
    if not isinstance(login_at, int) or now() - login_at > SESSION_LIFETIME_SECONDS:
        request.session.clear()  # expired, or from before the lifetime existed
        return None
    return user


def require_user(request: Request) -> str:
    user = current_user(request)
    if not user:
        raise NotAuthenticated()
    return user


def safe_next(target: str | None) -> str:
    if (
        target
        and target.startswith("/")
        and not target.startswith("//")
        and "\\" not in target
        and target.isprintable()
        and not any(ch.isspace() for ch in target)
    ):
        return target
    return "/inbox"
