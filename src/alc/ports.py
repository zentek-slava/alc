"""Small interfaces between the services and their adapters, so tests can use fakes."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

from alc.domain import Classification, FetchedMail, InboundMail

if TYPE_CHECKING:
    from alc.adapters.salesforce import CaseResult
    from alc.adapters.sendgrid import OutgoingReply, SendResult
    from alc.domain.directory import Candidate, DirectoryEntry, OrderRow, ScanCursor


class MailSource(Protocol):
    """Read-only access to the mailbox (ADR-0004)."""

    # Why the last read stopped early (a guard refused to continue), or None.
    last_read_cut_short: str | None

    async def list_inbox_since(self, since: datetime) -> list[FetchedMail]: ...


class MailStore(Protocol):
    async def latest_received_at(self) -> datetime | None: ...

    async def insert_new(self, mails: Sequence[FetchedMail]) -> list[uuid.UUID]:
        """Insert mails not yet stored (by internet_message_id); return ids of new rows."""
        ...

    async def get(self, mail_id: uuid.UUID) -> InboundMail | None: ...

    async def list_recent(self, limit: int = 100) -> list[InboundMail]: ...

    async def unclassified_ids(self) -> list[uuid.UUID]: ...

    async def claim(
        self, mail_id: uuid.UUID, max_attempts: int, stale_after: timedelta
    ) -> InboundMail | None:
        """Atomically claim an Unclassified mail for one classify attempt.

        Succeeds (returning the mail with its attempt count already incremented) only if
        the mail is Unclassified, has attempts left and no other claim younger than
        `stale_after` is held. None means: skip it, without calling the LLM.
        """
        ...

    async def release(self, mail_id: uuid.UUID, claim_ttl: timedelta, retry_in: timedelta) -> None:
        """Give a failed claim back so that it becomes claimable again after `retry_in`."""
        ...

    async def recoverable(
        self, max_attempts: int, min_age: timedelta, stale_after: timedelta, limit: int = 500
    ) -> list[tuple[uuid.UUID, int]]:
        """Unclassified mails nobody is working on: (id, attempts so far), oldest first."""
        ...

    async def count_exhausted(self, max_attempts: int) -> int:
        """Unclassified mails that used up their classify attempts."""
        ...

    async def store_classification(
        self, mail_id: uuid.UUID, classification: Classification, at: datetime
    ) -> bool:
        """Store the Category and write the audit row in one transaction.

        Returns False if the mail was already classified (nothing changed).
        """
        ...


class Publisher(Protocol):
    async def publish_mail(self, mail_id: uuid.UUID, dedup_id: str | None = None) -> None: ...


class Classifier(Protocol):
    @property
    def configured(self) -> bool: ...

    async def classify(self, subject: str, body_text: str) -> Classification: ...


class StatusStore(Protocol):
    async def report(
        self,
        component: str,
        instance: str,
        state: str,
        detail: str = "",
        ok: bool = True,
    ) -> None:
        """Upsert a component_status row. ok=True also moves last_ok_at to now."""
        ...


class Maintenance(Protocol):
    """Deletes what is past its retention (checklist A3); run by the scheduler."""

    async def purge_inbound_mail(self, retention_days: int) -> int: ...

    async def prune_audit_log(self, older_than: timedelta) -> int: ...

    async def prune_component_status(self, older_than: timedelta) -> int: ...

    async def prune_login_attempts(self, older_than: timedelta) -> int: ...


class AuditLog(Protocol):
    async def record(
        self,
        actor: str,
        action: str,
        subject_type: str | None = None,
        subject_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None: ...


# --- Order history and the Location directory (ADR-0005) -------------------------------


class OrderHistory(Protocol):
    """Read-only order history: order positions by order number or prefix."""

    async def orders_matching(self, pattern: str) -> list[OrderRow]: ...


class LocationDirectory(Protocol):
    async def upsert(self, entries: Sequence[DirectoryEntry], seen_at: datetime) -> int: ...

    async def search(
        self,
        company: str | None = None,
        street: str | None = None,
        postcode: str | None = None,
        city: str | None = None,
        free_text: str | None = None,
    ) -> list[Candidate]: ...

    async def location_entries(
        self, customer_number: str | None, location_id: str | None
    ) -> list[DirectoryEntry]: ...

    async def purge_unseen(self, older_than: timedelta) -> int: ...

    async def load_cursor(self) -> ScanCursor: ...

    async def save_cursor(
        self,
        cursor: ScanCursor,
        *,
        success_at: datetime | None = None,
        error: str | None = None,
        run_at: datetime | None = None,
    ) -> None: ...


# --- Agent Replies and read-only lookups (ADR-0004) -------------------------------------


class MailSender(Protocol):
    """Sends Agent Replies. The allowlist guard lives inside the implementation."""

    async def send(self, reply: OutgoingReply) -> SendResult: ...


class ZentekConnect(Protocol):
    @property
    def configured(self) -> bool: ...

    async def has_order(self, order_number: str) -> bool: ...


# --- Knowledge Entries (ADR-0002) -------------------------------------------------------


class Embedder(Protocol):
    """Turns text into a fixed-width embedding (alc.domain.knowledge.EMBEDDING_DIMS)."""

    @property
    def configured(self) -> bool: ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


# --- Salesforce (ADR-0004) -------------------------------------------------------------


class CaseCreator(Protocol):
    """Creates one Salesforce Case for a Stalled Order Draft (ADR-0004). The switch and
    the sandbox guard live inside the implementation: while the switch is off it sends
    nothing and answers `stubbed`."""

    @property
    def enabled(self) -> bool: ...

    async def create_case(self, payload: dict) -> CaseResult: ...

    async def report_switch(self) -> None: ...
