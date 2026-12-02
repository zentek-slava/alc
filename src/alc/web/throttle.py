"""Sign-in throttling: at most LIMIT failed sign-ins per username and per client IP
within WINDOW. Checked before the password is hashed, so a flood costs no argon2 work.

Keys are keyed hashes (HMAC-SHA256 with the session secret) of the lower-cased username
and of the client IP; the raw values are never stored (checklist A1).
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Sequence
from datetime import timedelta
from typing import Protocol

WINDOW = timedelta(minutes=15)
LIMIT = 5


class LoginThrottle(Protocol):
    async def failures(self, keys: Sequence[str], window: timedelta) -> int: ...

    async def record_failure(self, keys: Sequence[str]) -> None: ...

    async def clear(self, key: str) -> None: ...


def _key(secret: bytes, kind: str, value: str) -> str:
    digest = hmac.new(secret, f"{kind}\0{value}".encode(), hashlib.sha256).hexdigest()
    return f"{kind}:{digest}"


def throttle_keys(secret: str, username: str, client_ip: str | None) -> tuple[str, str]:
    """(username key, IP key)."""
    salt = secret.encode()
    return (
        _key(salt, "user", username.strip().lower()),
        _key(salt, "ip", client_ip or "unknown"),
    )
