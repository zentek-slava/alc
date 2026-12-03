"""Salesforce Cases for Stalled Order Drafts (plain httpx, no SDK).

This is the second of the two Real writes ADR-0004 allows. Its guards live here, where
no caller can go around them:

- The switch SALESFORCE_CASE_ENABLED (off by default) is checked in `create_case`. While
  it is off nothing is sent: the result is `stubbed` and the caller records the payload
  as "would have been sent".
- The adapter can do exactly two things: get a token (OAuth2 client credentials at
  `{base}/services/oauth2/token`) and create one Case
  (`POST {base}/services/data/v64.0/sobjects/Case`). No update, no query, no other
  sObject; every request goes through `_post`, which only knows these two paths.
- The base URL must be https on a `<my-domain>.sandbox.my.salesforce.com` host, matched
  in full (the owner authorised writes to the sandbox only) unless
  SALESFORCE_ALLOW_NON_SANDBOX is true. The token response's `instance_url` is ignored:
  requests go to the checked host, and a redirect is never followed. `_post` checks the
  switch, the path and the host again before every request.
- The Case payload may only carry the fields in alc.domain.cases.CASE_FIELDS.

Errors carry the HTTP status and Salesforce's error code, never a response body.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from alc.adapters import may_have_left
from alc.domain.cases import CASE_FIELDS
from alc.logging import get_logger
from alc.ports import StatusStore
from alc.status import components as c

log = get_logger(__name__)

TOKEN_PATH = "/services/oauth2/token"  # noqa: S105 - a URL path, not a secret
CASE_PATH = "/services/data/v64.0/sobjects/Case"
ALLOWED_PATHS = (TOKEN_PATH, CASE_PATH)
TIMEOUT_SECONDS = 20.0
SWITCH_INSTANCE = "switch"  # component_status instance that carries the switch state


class SalesforceGuardViolation(Exception):
    """A request the adapter must never make. Nothing was sent."""


@dataclass(frozen=True, slots=True)
class CaseResult:
    state: str  # stubbed | created | refused | failed | unconfirmed (never repeated)
    case_id: str | None = None
    status_code: int | None = None
    reason: str = ""

    @property
    def recorded(self) -> bool:
        """Whether the caller records an Outbound Request (stubbed or created)."""
        return self.state in ("stubbed", "created")


_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
# A sandbox My Domain host is one label (`mydomain--sandbox`) before the suffix; the
# whole host must match, in ASCII, so no look-alike or smuggled character gets through.
SANDBOX_HOST = re.compile(rf"{_LABEL}\.sandbox\.my\.salesforce\.com", re.ASCII)
ANY_HOST = re.compile(rf"(?:{_LABEL}\.)+{_LABEL}", re.ASCII)


def checked_host(base_url: str, allow_non_sandbox: bool = False) -> tuple[str | None, str | None]:
    """The host requests go to and None, or None and why `base_url` is refused."""
    if not base_url or not base_url.strip():
        return None, "not configured"
    raw = base_url.strip()
    if any(ch.isspace() or not ch.isprintable() for ch in raw):
        return None, "URL invalid"
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return None, "URL invalid"
    if parts.scheme != "https":
        return None, "not https"
    if parts.username or parts.password or parts.query or parts.fragment:
        return None, "URL invalid"
    if parts.path not in ("", "/") or port not in (None, 443):
        return None, "URL invalid"
    host = (parts.hostname or "").lower()
    if not ANY_HOST.fullmatch(host):
        return None, "URL invalid"
    if not allow_non_sandbox and not SANDBOX_HOST.fullmatch(host):
        return None, "not a sandbox"
    return host, None


def base_url_refusal(base_url: str, allow_non_sandbox: bool = False) -> str | None:
    """Why requests to `base_url` are refused, or None."""
    return checked_host(base_url, allow_non_sandbox)[1]


def _error_code(response: httpx.Response) -> str:
    """Salesforce's error code (`errorCode` or OAuth `error`), never its message."""
    try:
        data = response.json()
    except ValueError:
        return ""
    if isinstance(data, list) and data and isinstance(data[0], dict):
        data = data[0]
    if not isinstance(data, dict):
        return ""
    code = data.get("errorCode") or data.get("error") or ""
    return code if isinstance(code, str) and code.replace("_", "").isalnum() else ""


class SalesforceCaseCreator:
    def __init__(
        self,
        *,
        enabled: bool,
        base_url: str,
        client_id: str,
        client_secret: str,
        status: StatusStore,
        allow_non_sandbox: bool = False,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._enabled = bool(enabled)
        self._base_url = (base_url or "").strip().rstrip("/")
        self._client_id = client_id or ""
        self._client_secret = client_secret or ""
        self._allow_non_sandbox = bool(allow_non_sandbox)
        self._status = status
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(TIMEOUT_SECONDS))

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def aclose(self) -> None:
        await self._http.aclose()

    def refusal(self) -> str | None:
        """Why a Case would be refused while the switch is on, or None."""
        why = base_url_refusal(self._base_url, self._allow_non_sandbox)
        if why:
            return why
        if not self._client_id or not self._client_secret:
            return "not configured"
        return None

    async def report_switch(self) -> None:
        """Tell the Architecture page whether Cases are sent or only recorded, and, with
        the switch on, a configuration every Case would be refused for: on every timer
        pass, so it shows before the first Stalled draft and never expires (review O5,
        alc.status.refusals)."""
        detail = "Switch on" if self._enabled else "Switch off"
        await self._report(SWITCH_INSTANCE, "online", detail)
        why = self.refusal() if self._enabled else None
        if why:
            await self._report(c.SINGLETON, "degraded", f"Case refused ({why})", ok=False)
            log.warning("configuration_refused", component=c.SALESFORCE, reason=why)

    async def _report(self, instance: str, state: str, detail: str, ok: bool = True) -> None:
        """Tell the Architecture page. Informational only: a failing status store is
        logged by its error class and never changes a Case's result (S6), so a Case
        that was created is never left `sending` (later `unconfirmed`) by it."""
        try:
            await self._status.report(c.SALESFORCE, instance, state, detail, ok=ok)
        except Exception as exc:
            log.warning("salesforce_status_report_failed", error=type(exc).__name__)

    async def _post(self, path: str, **kwargs) -> httpx.Response:
        """The adapter's only way out: a POST to one of the two allowed paths of the
        checked host, only while the switch is on, never following a redirect."""
        if not self._enabled:
            raise SalesforceGuardViolation("switch off")
        if path not in ALLOWED_PATHS:
            raise SalesforceGuardViolation("path not allowed")
        host, why = checked_host(self._base_url, self._allow_non_sandbox)
        if why:
            raise SalesforceGuardViolation(why)
        return await self._http.post(f"https://{host}{path}", follow_redirects=False, **kwargs)

    async def _token(self) -> str:
        response = await self._post(
            TOKEN_PATH,
            data={
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            },
        )
        if response.status_code != 200:
            raise _Failed(response.status_code, _error_code(response), "token")
        try:
            token = response.json().get("access_token")
        except (ValueError, AttributeError):
            token = None
        if not isinstance(token, str) or not token:
            raise _Failed(response.status_code, "no access token", "token")
        return token

    async def create_case(self, payload: dict) -> CaseResult:
        """Create one Case, or only say that it would have been (switch off)."""
        unknown = set(payload) - CASE_FIELDS
        if unknown:
            raise SalesforceGuardViolation("unexpected Case field")
        if not self._enabled:
            log.info("salesforce_case_stubbed")
            return CaseResult("stubbed")
        why = self.refusal()
        if why:
            await self._report(c.SINGLETON, "degraded", f"Case refused ({why})", ok=False)
            log.warning("salesforce_case_refused", reason=why)
            return CaseResult("refused", reason=why)
        try:
            token = await self._token()
            try:
                response = await self._post(
                    CASE_PATH, headers={"Authorization": f"Bearer {token}"}, json=payload
                )
            except httpx.HTTPError as exc:
                if not may_have_left(exc):
                    raise
                # The Case request may have reached Salesforce: the Case may exist, so it
                # is never repeated; a person checks (review O8).
                why = type(exc).__name__
                await self._report(
                    c.SINGLETON, "offline", f"Last Case unconfirmed ({why})", ok=False
                )
                log.warning("salesforce_case_unconfirmed", error=why)
                return CaseResult("unconfirmed", reason=why)
            if response.status_code != 201:
                raise _Failed(response.status_code, _error_code(response), "case")
            try:
                case_id = response.json().get("id")
            except (ValueError, AttributeError):
                case_id = None
            if not isinstance(case_id, str) or not case_id.isalnum():
                raise _Failed(response.status_code, "no Case id", "case")
        except _Failed as exc:
            why = f"HTTP {exc.status_code}" + (f" {exc.code}" if exc.code else "")
            # The status line keeps the HTTP code only (phrased on the Architecture
            # page); Salesforce's error code goes to the log and the result.
            await self._report(
                c.SINGLETON, "offline", f"Last Case failed (HTTP {exc.status_code})", ok=False
            )
            log.warning(
                "salesforce_case_failed", step=exc.step, status_code=exc.status_code, code=exc.code
            )
            return CaseResult("failed", status_code=exc.status_code, reason=why)
        except httpx.HTTPError as exc:
            why = type(exc).__name__
            await self._report(c.SINGLETON, "offline", f"Last Case failed ({why})", ok=False)
            log.warning("salesforce_case_failed", error=why)
            return CaseResult("failed", reason=why)
        await self._report(c.SINGLETON, "online", "Last Case created")
        log.info("salesforce_case_created", status_code=response.status_code)
        return CaseResult("created", case_id=case_id, status_code=response.status_code)


class _Failed(Exception):
    def __init__(self, status_code: int, code: str, step: str) -> None:
        super().__init__(f"HTTP {status_code} {code}")
        self.status_code = status_code
        self.code = code
        self.step = step
