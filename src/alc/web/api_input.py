"""Untrusted input to the skill API (/api/*): a body-size limit applied before anything is
buffered, and a strict JSON reader.

Every body sent to /api/* is refused with 413 once it exceeds API_BODY_LIMIT: by its
Content-Length before reading, and by counting while it streams (chunked uploads have
none). This runs before the bearer gate, so an unauthenticated caller cannot make the web
buffer a large body. `parse_json` returns None (the route answers 422) for anything a
store could not take or a page could not show: invalid UTF-8, NaN or Infinity, nesting
deeper than MAX_DEPTH, a NUL character or a lone surrogate in any key or string.
"""

from __future__ import annotations

import json

from starlette.types import ASGIApp, Message, Receive, Scope, Send

API_PREFIX = "/api/"
API_BODY_LIMIT = 512 * 1024  # the largest route limit (an external Benchmark run)
MAX_DEPTH = 16


class _TooLarge(Exception):
    pass


class ApiBodyLimit:
    """ASGI middleware: 413 for an /api/* body over `limit` bytes, before it is buffered."""

    def __init__(self, app: ASGIApp, limit: int = API_BODY_LIMIT) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(API_PREFIX):
            await self.app(scope, receive, send)
            return
        length = dict(scope.get("headers") or []).get(b"content-length")
        if length is not None:
            try:
                too_large = int(length) > self.limit
            except ValueError:
                too_large = True
            if too_large:
                await _refuse(send)
                return
        seen = 0
        started = False

        async def counted() -> Message:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.limit:
                    raise _TooLarge()
            return message

        async def tracked(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted, tracked)
        except _TooLarge:
            if not started:
                await _refuse(send)


async def _refuse(send: Send) -> None:
    body = b'{"detail":"Request body too large."}'
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def _no_constants(name: str):
    raise ValueError(f"{name} is not JSON")


def _clean(value, depth: int) -> bool:
    if depth > MAX_DEPTH:
        return False
    if isinstance(value, str):
        if "\x00" in value:
            return False
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:  # a lone surrogate
            return False
        return True
    if isinstance(value, dict):
        return all(_clean(k, depth) and _clean(v, depth + 1) for k, v in value.items())
    if isinstance(value, list):
        return all(_clean(v, depth + 1) for v in value)
    return True


def parse_json(raw: bytes) -> object | None:
    """The parsed body, or None when it is not JSON a store and a page can take."""
    try:
        data = json.loads(raw or b"null", parse_constant=_no_constants)
    except (ValueError, RecursionError):
        return None
    return data if _clean(data, 0) else None
