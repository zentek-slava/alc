"""In-memory fakes for the ports in alc.ports. All data is synthetic."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from alc.domain import Category, Classification, FetchedMail, InboundMail

BASE_TIME = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


def fetched_mail(n: int, minutes: int = 0, **overrides: Any) -> FetchedMail:
    values: dict[str, Any] = {
        "graph_id": f"graph-{n}",
        "internet_message_id": f"<msg-{n}@example.test>",
        "graph_conversation_id": f"conv-{n}",
        "sender_address": f"disponent{n}@beispiel-gmbh.example",
        "sender_name": f"Erika Beispiel {n}",
        "subject": f"Bitte Abholung Container {n}",
        "body_text": (
            "Guten Tag,\n\nbitte holen Sie am Freitag den 7m³ Container Bauschutt "
            "an unserer Baustelle ab.\n\nMit freundlichen Grüßen\nErika Beispiel"
        ),
        "received_at": BASE_TIME + timedelta(minutes=minutes),
    }
    values.update(overrides)
    return FetchedMail(**values)


class FakeMailSource:
    def __init__(self, mails: list[FetchedMail] | None = None, error: Exception | None = None):
        self.mails = mails or []
        self.error = error
        self.calls: list[datetime] = []
        self.last_read_cut_short: str | None = None

    async def list_inbox_since(self, since: datetime) -> list[FetchedMail]:
        self.calls.append(since)
        if self.error:
            raise self.error
        return [m for m in self.mails if m.received_at >= since]


class FakeMailStore:
    """Mirrors SqlMailStore, including the claim columns (claimed_at, classify_attempts)."""

    def __init__(self) -> None:
        self.rows: dict[uuid.UUID, InboundMail] = {}
        self.audit: list[dict[str, Any]] = []
        self.claimed_at: dict[uuid.UUID, datetime | None] = {}
        self.released: dict[uuid.UUID, timedelta] = {}
        self.fail_insert = False
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)

    async def latest_received_at(self) -> datetime | None:
        return max((m.received_at for m in self.rows.values()), default=None)

    async def insert_new(self, mails: Sequence[FetchedMail]) -> list[uuid.UUID]:
        if self.fail_insert:
            raise RuntimeError("database down")
        known = {m.internet_message_id for m in self.rows.values()}
        new_ids = []
        for mail in mails:
            if mail.internet_message_id in known:
                continue
            known.add(mail.internet_message_id)
            mail_id = uuid.uuid4()
            self.rows[mail_id] = InboundMail(
                id=mail_id,
                graph_id=mail.graph_id,
                internet_message_id=mail.internet_message_id,
                graph_conversation_id=mail.graph_conversation_id,
                sender_address=mail.sender_address,
                sender_name=mail.sender_name,
                subject=mail.subject,
                body_text=mail.body_text,
                received_at=mail.received_at,
                category=None,
                category_confidence=None,
                category_reason=None,
                classified_at=None,
                created_at=self.now(),
            )
            self.claimed_at[mail_id] = None
            new_ids.append(mail_id)
        return new_ids

    async def get(self, mail_id: uuid.UUID) -> InboundMail | None:
        return self.rows.get(mail_id)

    async def list_recent(self, limit: int = 100) -> list[InboundMail]:
        return sorted(self.rows.values(), key=lambda m: m.received_at, reverse=True)[:limit]

    async def unclassified_ids(self) -> list[uuid.UUID]:
        return [m.id for m in self.rows.values() if m.category is None]

    def _claimable(self, mail_id: uuid.UUID, max_attempts: int, stale_after: timedelta) -> bool:
        row = self.rows[mail_id]
        claimed = self.claimed_at[mail_id]
        return (
            row.category is None
            and row.classify_attempts < max_attempts
            and (claimed is None or claimed < self.now() - stale_after)
        )

    async def claim(
        self, mail_id: uuid.UUID, max_attempts: int, stale_after: timedelta
    ) -> InboundMail | None:
        if mail_id not in self.rows or not self._claimable(mail_id, max_attempts, stale_after):
            return None
        row = replace(
            self.rows[mail_id], classify_attempts=self.rows[mail_id].classify_attempts + 1
        )
        self.rows[mail_id] = row
        self.claimed_at[mail_id] = self.now()
        return row

    async def release(self, mail_id: uuid.UUID, claim_ttl: timedelta, retry_in: timedelta) -> None:
        self.released[mail_id] = retry_in
        if mail_id in self.rows and self.rows[mail_id].category is None:
            self.claimed_at[mail_id] = self.now() - claim_ttl + retry_in

    def expire_claim(self, mail_id: uuid.UUID) -> None:
        self.claimed_at[mail_id] = None

    async def recoverable(
        self, max_attempts: int, min_age: timedelta, stale_after: timedelta, limit: int = 500
    ) -> list[tuple[uuid.UUID, int]]:
        return [
            (m.id, m.classify_attempts)
            for m in sorted(self.rows.values(), key=lambda m: m.received_at)
            if self._claimable(m.id, max_attempts, stale_after)
            and m.created_at < self.now() - min_age
        ][:limit]

    async def count_exhausted(self, max_attempts: int) -> int:
        return sum(
            1
            for m in self.rows.values()
            if m.category is None and m.classify_attempts >= max_attempts
        )

    async def store_classification(
        self, mail_id: uuid.UUID, classification: Classification, at: datetime
    ) -> bool:
        row = self.rows[mail_id]
        if row.category is not None:
            return False
        self.claimed_at[mail_id] = None
        self.rows[mail_id] = replace(
            row,
            category=classification.category,
            category_confidence=classification.confidence,
            category_reason=classification.reason,
            classified_at=at,
        )
        self.audit.append(
            {
                "actor": "agent",
                "action": "classify",
                "subject_type": "inbound_mail",
                "subject_id": str(mail_id),
                "detail": {
                    "category": classification.category.value,
                    "confidence": classification.confidence,
                },
            }
        )
        return True

    def set_category(self, mail_id: uuid.UUID, category: Category) -> None:
        self.rows[mail_id] = replace(
            self.rows[mail_id],
            category=category,
            category_confidence=0.9,
            category_reason="The Sender asks for a container pickup.",
            classified_at=datetime.now(UTC),
        )


class FakePublisher:
    def __init__(self) -> None:
        self.published: list[tuple[uuid.UUID, str | None]] = []
        self.fail = False

    async def publish_mail(self, mail_id: uuid.UUID, dedup_id: str | None = None) -> None:
        if self.fail:
            raise RuntimeError("nats down")
        self.published.append((mail_id, dedup_id))

    @property
    def ids(self) -> list[uuid.UUID]:
        return [i for i, _ in self.published]


class FakeStatusStore:
    def __init__(self) -> None:
        self.reports: list[dict[str, Any]] = []

    async def report(
        self, component: str, instance: str, state: str, detail: str = "", ok: bool = True
    ) -> None:
        self.reports.append(
            {
                "component": component,
                "instance": instance,
                "state": state,
                "detail": detail,
                "ok": ok,
            }
        )

    def last(self, component: str) -> dict[str, Any] | None:
        matching = [r for r in self.reports if r["component"] == component]
        return matching[-1] if matching else None


class FakeAuditLog:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def record(
        self,
        actor: str,
        action: str,
        subject_type: str | None = None,
        subject_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        self.rows.append(
            {
                "actor": actor,
                "action": action,
                "subject_type": subject_type,
                "subject_id": subject_id,
                "detail": detail or {},
            }
        )


class FakeClassifier:
    def __init__(
        self,
        result: Classification | None = None,
        error: Exception | None = None,
        configured: bool = True,
    ):
        self.result = result or Classification(
            Category.NEW_ORDER_REQUEST, 0.92, "The Sender asks for a container pickup."
        )
        self.error = error
        self._configured = configured
        self.calls: list[tuple[str, str]] = []

    @property
    def configured(self) -> bool:
        return self._configured

    async def classify(self, subject: str, body_text: str) -> Classification:
        self.calls.append((subject, body_text))
        if self.error:
            raise self.error
        return self.result


class FakeLoginThrottle:
    """Mirrors SqlLoginThrottle; `at` comes from `now` so tests can move time."""

    def __init__(self) -> None:
        self.attempts: list[tuple[str, datetime]] = []
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)

    async def failures(self, keys: Sequence[str], window: timedelta) -> int:
        since = self.now() - window
        counts = [sum(1 for k, at in self.attempts if k == key and at > since) for key in keys]
        return max(counts, default=0)

    async def record_failure(self, keys: Sequence[str]) -> None:
        self.attempts.extend((key, self.now()) for key in keys)

    async def clear(self, key: str) -> None:
        self.attempts = [(k, at) for k, at in self.attempts if k != key]


# --- order history and the Location directory --------------------------------------


class FakeOrderHistory:
    """Answers patterns from a synthetic set of raw rows, capped like the real service."""

    def __init__(self, raw_rows=None, cap: int = 400, fail: Exception | None = None):
        self.raw_rows = list(raw_rows or [])
        self.cap = cap
        self.fail = fail
        self.fail_times = 0
        self.patterns: list[str] = []

    async def orders_matching(self, pattern: str):
        from alc.domain.directory import minimise_row

        self.patterns.append(pattern)
        if self.fail is not None and (
            self.fail_times == 0 or len(self.patterns) <= self.fail_times
        ):
            raise self.fail
        prefix = pattern.rstrip("%")
        exact = not pattern.endswith("%")
        hits = [
            r
            for r in self.raw_rows
            if (r["AUFTRAG_NR"] == prefix if exact else r["AUFTRAG_NR"].startswith(prefix))
        ]
        return [minimise_row(r) for r in hits[: self.cap]]


class FakeDirectory:
    """Mirrors SqlLocationDirectory with plain substring scoring."""

    def __init__(self) -> None:
        from alc.domain.directory import ScanCursor

        self.entries: dict[str, Any] = {}
        self.cursor = ScanCursor()
        self.cursor_saves = 0
        self.last_success_at = None
        self.last_error = None
        self.searches: list[dict] = []

    async def upsert(self, entries, seen_at):
        from dataclasses import replace as _replace
        from datetime import date as _date

        for e in entries:
            old = self.entries.get(e.service_point)
            key = lambda x: (x.last_order_date or _date.min, x.last_order_number or "")  # noqa: E731
            if old is None or key(e) >= key(old):
                self.entries[e.service_point] = _replace(e, last_seen_at=seen_at)
            else:
                self.entries[e.service_point] = _replace(old, last_seen_at=seen_at)
        return len(entries)

    async def search(self, company=None, street=None, postcode=None, city=None, free_text=None):
        from alc.domain.directory import ScoredEntry, rank_candidates

        self.searches.append(
            {"company": company, "street": street, "postcode": postcode, "city": city}
        )

        def sim(needle, *hay):
            if needle is None:
                return None
            n = needle.lower()
            return 1.0 if any(h and (n in h.lower() or h.lower() in n) for h in hay) else 0.0

        scored = []
        for e in self.entries.values():
            s = ScoredEntry(
                entry=e,
                company=sim(
                    company or free_text, e.customer_name, e.customer_name_2, e.location_name
                ),
                street=sim(street, e.location_street),
                postcode=None if postcode is None else float(e.location_postcode == postcode),
                city=sim(city, e.location_city),
            )
            if s.score > 0:
                scored.append(s)
        return rank_candidates(scored)

    async def location_entries(self, customer_number, location_id):
        return sorted(
            (
                e
                for e in self.entries.values()
                if e.customer_number == customer_number and e.location_id == location_id
            ),
            key=lambda e: e.service_point,
        )

    async def purge_unseen(self, older_than):
        return 0

    async def load_cursor(self):
        return self.cursor

    async def save_cursor(self, cursor, *, success_at=None, error=None, run_at=None):
        self.cursor = cursor
        self.cursor_saves += 1
        if success_at is not None:
            self.last_success_at = success_at
        if error is not None:
            self.last_error = error
