"""Order-history adapter (the "Snowflake" component) — read-only by construction (ADR-0004).

The service answers one request shape: `POST {url}` with header `X-API-Key` and body
`{"en_number": "<pattern>"}`, where the pattern is an order number or a SQL-LIKE prefix
such as `EN2621%`. It returns `{"result": [rows]}`, at most 400 rows, one per order
position. This module issues that one POST to that one URL and nothing else.

Rows are minimised at this boundary (alc.domain.directory.minimise_row): contact persons,
Disposer e-mail addresses, phone numbers and postal addresses never leave this module.
"""

from __future__ import annotations

import httpx

from alc.adapters import url_problem
from alc.domain.directory import OrderRow, is_pattern, minimise_row

TIMEOUT_SECONDS = 60.0


class OrderHistoryError(Exception):
    """A call failed. The message never contains response bodies."""


class HttpOrderHistory:
    def __init__(self, *, url: str, api_key: str, http: httpx.AsyncClient | None = None) -> None:
        self._url = url
        self._api_key = api_key
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(TIMEOUT_SECONDS))

    @property
    def not_configured_reason(self) -> str | None:
        """Why no call can be made ("not configured", "URL must use https"), or None."""
        if not self._api_key:
            return "not configured"
        return url_problem(self._url)

    @property
    def configured(self) -> bool:
        return self.not_configured_reason is None

    async def aclose(self) -> None:
        await self._http.aclose()

    async def orders_matching(self, pattern: str) -> list[OrderRow]:
        """Order positions whose order number matches `pattern` (exact, or prefix + '%')."""
        if not is_pattern(pattern) or len(pattern) < 4:
            raise ValueError("pattern must be EN + digits, optionally ending in %")
        reason = self.not_configured_reason
        if reason:
            raise OrderHistoryError(f"Order history not configured ({reason})")
        try:
            response = await self._http.post(
                self._url, headers={"X-API-Key": self._api_key}, json={"en_number": pattern}
            )
        except httpx.HTTPError as exc:
            raise OrderHistoryError(f"Order history unreachable ({type(exc).__name__})") from None
        if response.status_code != 200:
            raise OrderHistoryError(f"Order history call failed (HTTP {response.status_code})")
        try:
            body = response.json()
        except ValueError:
            raise OrderHistoryError("Order history call failed (invalid JSON)") from None
        rows = body.get("result") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise OrderHistoryError("Order history call failed (unexpected shape)")
        return [minimise_row(r) for r in rows if isinstance(r, dict)]
