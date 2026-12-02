"""What the web app needs from the rest of the system, as one replaceable bundle."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from alc.db.repositories import StoredUser
from alc.domain import InboundMail
from alc.ports import AuditLog
from alc.status.derive import ComponentView
from alc.web.throttle import LoginThrottle


class MailReader(Protocol):
    async def get(self, mail_id: uuid.UUID) -> InboundMail | None: ...

    async def list_recent(self, limit: int = 100) -> list[InboundMail]: ...


class UserReader(Protocol):
    async def get(self, username: str) -> StoredUser | None: ...

    async def set_password_hash(self, username: str, password_hash: str) -> None: ...


@dataclass
class WebServices:
    mails: MailReader
    users: UserReader
    audit: AuditLog
    throttle: LoginThrottle
    components: Callable[[], Awaitable[list[ComponentView]]]
    readiness: Callable[[], Awaitable[dict[str, bool]]]
