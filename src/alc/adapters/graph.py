"""Microsoft Graph mailbox adapter — read-only by construction (ADR-0004).

The only non-GET request this module issues is the client-credentials token POST
to login.microsoftonline.com. There is deliberately no method that moves, flags,
deletes or marks a message as read.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from alc.domain import FetchedMail
from alc.logging import get_logger

log = get_logger(__name__)

GRAPH_BASE = "https://graph.microsoft.com/v1.0"
LOGIN_BASE = "https://login.microsoftonline.com"
SCOPE = "https://graph.microsoft.com/.default"
# Only what ALC stores (data minimisation, checklist A1): no recipients, no attachments.
SELECT_FIELDS = "id,internetMessageId,conversationId,receivedDateTime,from,sender,subject,body"
PAGE_SIZE = 50
TOKEN_REFRESH_MARGIN = timedelta(minutes=5)
MAX_PAGES = 200


class GraphError(Exception):
    """A Graph or token call failed. The message never contains response bodies."""


@dataclass(slots=True)
class _Token:
    value: str
    expires_at: datetime


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Malformed(Exception):
    """One Graph message cannot be mapped; it is skipped (by Graph id) and logged."""


def _text(value: Any, field: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _Malformed(field)
    return value


def _object(value: Any, field: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise _Malformed(field)
    return value


def _address(msg: dict[str, Any]) -> tuple[str | None, str | None]:
    for field in ("from", "sender"):
        email = _object(_object(msg.get(field), field).get("emailAddress"), field)
        address = _text(email.get("address"), field)
        if address:
            return address, _text(email.get("name"), field) or None
    return None, None


def _received_at(value: Any) -> datetime:
    if not isinstance(value, str):
        raise _Malformed("receivedDateTime")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise _Malformed("receivedDateTime") from None
    if parsed.tzinfo is None:
        raise _Malformed("receivedDateTime")
    return parsed.astimezone(UTC)


def _json_object(response: httpx.Response, what: str) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        raise GraphError(f"{what} returned invalid JSON") from None
    if not isinstance(body, dict):
        raise GraphError(f"{what} returned an unexpected shape")
    return body


class GraphMailSource:
    def __init__(
        self,
        *,
        tenant_id: str,
        client_id: str,
        client_secret: str,
        mailbox: str,
        http: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._tenant_id = tenant_id
        self._client_id = client_id
        self._client_secret = client_secret
        self._mailbox = mailbox
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        self._clock = clock
        self._token: _Token | None = None
        # Set when the last read was cut short by a guard (B9): shown on the Architecture page.
        self.last_read_cut_short: str | None = None

    async def aclose(self) -> None:
        await self._http.aclose()

    async def list_inbox_since(self, since: datetime) -> list[FetchedMail]:
        """All Inbox messages received at or after `since`, oldest first."""
        url: str | None = f"{GRAPH_BASE}/users/{self._mailbox}/mailFolders/inbox/messages"
        params: dict[str, str] | None = {
            "$select": SELECT_FIELDS,
            "$filter": f"receivedDateTime ge {_utc_iso(since)}",
            "$orderby": "receivedDateTime asc",
            "$top": str(PAGE_SIZE),
        }
        mails: list[FetchedMail] = []
        pages = 0
        self.last_read_cut_short = None
        while url:
            if pages >= MAX_PAGES:
                # The rest is read next cycle (the watermark is the newest stored mail).
                log.warning("graph_page_cap_reached", pages=pages, fetched=len(mails))
                self.last_read_cut_short = "Page cap reached; the rest is read next cycle"
                break
            data = await self._get(url, params)
            params = None  # nextLink already carries the query
            pages += 1
            items = data.get("value", [])
            if not isinstance(items, list):
                raise GraphError("Graph list request returned an unexpected shape")
            for raw in items:
                mail = self._to_mail(raw)
                if mail is not None:
                    mails.append(mail)
            url = data.get("@odata.nextLink")
            if url is not None and not (isinstance(url, str) and url.startswith(GRAPH_BASE + "/")):
                # Never send the bearer token anywhere but the Graph API.
                log.warning("graph_next_link_refused", pages=pages)
                self.last_read_cut_short = "Next page link refused"
                break
        return mails

    def _to_mail(self, raw: Any) -> FetchedMail | None:
        graph_id = raw.get("id") if isinstance(raw, dict) else None
        graph_id = graph_id if isinstance(graph_id, str) else None
        try:
            if not isinstance(raw, dict):
                raise _Malformed("item")
            internet_message_id = raw.get("internetMessageId")
            if not graph_id or not internet_message_id or not isinstance(internet_message_id, str):
                log.warning("graph_message_skipped", graph_id=graph_id, reason="missing id")
                return None
            address, name = _address(raw)
            return FetchedMail(
                graph_id=graph_id,
                internet_message_id=internet_message_id,
                graph_conversation_id=_text(raw.get("conversationId"), "conversationId") or None,
                sender_address=address,
                sender_name=name,
                subject=_text(raw.get("subject"), "subject"),
                body_text=_text(_object(raw.get("body"), "body").get("content"), "body"),
                received_at=_received_at(raw.get("receivedDateTime")),
            )
        except _Malformed as exc:
            # Log the Graph id and the offending field name only, never content.
            log.warning("graph_message_skipped", graph_id=graph_id, reason=f"malformed {exc}")
            return None

    async def _get(self, url: str, params: dict[str, str] | None) -> dict[str, Any]:
        for attempt in (1, 2):
            token = await self._access_token(force=attempt == 2)
            try:
                response = await self._http.get(
                    url,
                    params=params,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Prefer": 'outlook.body-content-type="text"',
                    },
                )
            except httpx.HTTPError as exc:
                raise GraphError(f"Graph unreachable ({type(exc).__name__})") from None
            if response.status_code == 401 and attempt == 1:
                continue
            if response.status_code != 200:
                raise GraphError(f"Graph list request failed (HTTP {response.status_code})")
            return _json_object(response, "Graph list request")
        raise GraphError("Graph list request failed (unauthorised)")  # pragma: no cover

    async def _access_token(self, force: bool = False) -> str:
        now = self._clock()
        if not force and self._token and now < self._token.expires_at - TOKEN_REFRESH_MARGIN:
            return self._token.value
        try:
            response = await self._http.post(
                f"{LOGIN_BASE}/{self._tenant_id}/oauth2/v2.0/token",
                data={
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "scope": SCOPE,
                    "grant_type": "client_credentials",
                },
            )
        except httpx.HTTPError as exc:
            raise GraphError(f"Token endpoint unreachable ({type(exc).__name__})") from None
        if response.status_code != 200:
            self._token = None
            raise GraphError(f"Token request failed (HTTP {response.status_code})")
        body = _json_object(response, "Token request")
        token = body.get("access_token")
        try:
            lifetime = int(body.get("expires_in", 3600))
        except (TypeError, ValueError):
            raise GraphError("Token request returned an invalid expiry") from None
        if not isinstance(token, str) or not token:
            raise GraphError("Token request returned no access token")
        self._token = _Token(value=token, expires_at=now + timedelta(seconds=lifetime))
        return self._token.value
