"""Zentek Connect adapter — read-only by construction (ADR-0004).

ALC only asks whether a Customer's previous order exists in Zentek Connect, which tells
it that the Customer uses that self-service channel. The one request this module can
issue is `GET {base}/public-api/order-by-mynature-number/{order number}` with HTTP Basic
auth; it has no method that creates or changes anything there.
"""

from __future__ import annotations

import httpx

from alc.adapters import url_problem
from alc.domain.directory import is_order_number

TIMEOUT_SECONDS = 30.0  # the default of Settings.zentek_connect_timeout_seconds


class ZentekConnectError(Exception):
    """The lookup failed. The message never contains response bodies."""


class ZentekConnectReader:
    def __init__(
        self,
        *,
        base_url: str,
        username: str,
        password: str,
        http: httpx.AsyncClient | None = None,
        timeout_seconds: float = TIMEOUT_SECONDS,
    ) -> None:
        self._base = (base_url or "").rstrip("/")
        self._auth = httpx.BasicAuth(username or "", password or "")
        self._reason = url_problem(base_url) if username and password else "not configured"
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds))

    @property
    def not_configured_reason(self) -> str | None:
        """Why no lookup can be made ("not configured", "URL must use https"), or None."""
        return self._reason

    @property
    def configured(self) -> bool:
        return self._reason is None

    async def aclose(self) -> None:
        await self._http.aclose()

    async def has_order(self, order_number: str) -> bool:
        """True if Zentek Connect knows the order with this MyNature order number."""
        if not is_order_number(order_number):
            raise ValueError("order number must be EN + 8 digits")
        if self._reason:
            raise ZentekConnectError(f"Lookup failed ({self._reason})")
        url = f"{self._base}/public-api/order-by-mynature-number/{order_number}"
        try:
            response = await self._http.get(
                url, auth=self._auth, headers={"Accept": "application/json"}
            )
        except httpx.HTTPError as exc:
            raise ZentekConnectError(f"Lookup failed ({type(exc).__name__})") from None
        if response.status_code == 404:
            return False
        if response.status_code != 200:
            raise ZentekConnectError(f"Lookup failed (HTTP {response.status_code})")
        try:
            body = response.json()
        except ValueError:
            raise ZentekConnectError("Lookup failed (invalid JSON)") from None
        if isinstance(body, list):
            return len(body) > 0
        if isinstance(body, dict):
            return bool(body)
        raise ZentekConnectError("Lookup failed (unexpected shape)")
