"""In-memory fakes for the ports in alc.ports. All data is synthetic."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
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
        self.deferred: list[uuid.UUID] = []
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

    async def defer(self, mail_id: uuid.UUID, claim_ttl: timedelta, retry_in: timedelta) -> None:
        row = self.rows.get(mail_id)
        if row is not None and row.category is None:
            self.claimed_at[mail_id] = self.now() - claim_ttl + retry_in
            self.rows[mail_id] = replace(row, classify_attempts=max(row.classify_attempts - 1, 0))
            self.deferred.append(mail_id)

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
        not_configured_reason: str | None = None,
    ):
        self.not_configured_reason = (
            None if configured else not_configured_reason or "not configured"
        )
        self.result = result or Classification(
            Category.NEW_ORDER_REQUEST, 0.92, "The Sender asks for a container pickup."
        )
        self.error = error
        self._configured = configured
        self.calls: list[tuple[str, str]] = []
        self.knowledge: list[Any] = []  # the entries passed with each call, if any

    @property
    def configured(self) -> bool:
        return self._configured

    async def classify(self, subject: str, body_text: str, knowledge=None) -> Classification:
        self.calls.append((subject, body_text))
        if knowledge is not None:
            self.knowledge.append(list(knowledge))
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
        from alc.domain.directory import (
            ScoredEntry,
            company_agreement,
            company_exact,
            house_numbers_agree,
            rank_candidates,
        )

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
                company=company_agreement(
                    company or free_text, e.customer_name, e.customer_name_2, e.location_name
                ),
                street=sim(street, e.location_street),
                postcode=None if postcode is None else float(e.location_postcode == postcode),
                city=sim(city, e.location_city),
                company_exact=company_exact(
                    company, e.customer_name, e.customer_name_2, e.location_name
                ),
                house_number_agrees=house_numbers_agree(street, e.location_street),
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


class FakeConversationStore:
    """Mirrors SqlConversationStore over a FakeMailStore's rows."""

    def __init__(self, mails: FakeMailStore) -> None:
        self.mails = mails
        self.conversations: dict[uuid.UUID, Any] = {}
        self.drafts: dict[uuid.UUID, Any] = {}  # by conversation id
        self.replies: list[Any] = []
        self.outbound: list[Any] = []
        self.audit: list[dict[str, Any]] = []
        self.agent_claimed: dict[uuid.UUID, datetime | None] = {}
        self.locked: set[uuid.UUID] = set()
        self.crash_on_finish_reply: Exception | None = None  # raised once by finish_reply
        # Raised once by update_draft after the values are stored (a commit, then a crash).
        self.crash_after_update: Callable[[dict], Any] | None = None
        self.steps: list[dict[str, Any]] = []
        self.clock: Callable[[], datetime] = lambda: datetime.now(UTC)
        self.deferred: list[uuid.UUID] = []
        self.events: list[dict[str, Any]] = []  # Stalled and time-skipped (audit-derived)
        self.skip_ids = 0  # stands for the newest "time_skipped" audit row id

    async def by_token(self, token):
        return next((c for c in self.conversations.values() if c.thread_token == token), None)

    async def get(self, conversation_id):
        return self.conversations.get(conversation_id)

    async def attach_mail(self, mail_id, conversation_id):
        from alc.domain.orders import FINAL_STATES

        row = self.mails.rows.get(mail_id)
        if row is None or row.conversation_id is not None or row.category is not None:
            return False
        draft = self.drafts.get(conversation_id)
        if draft is None or draft.state in FINAL_STATES:
            return False  # a finished Conversation is never resumed
        self.mails.rows[mail_id] = replace(row, conversation_id=conversation_id)
        self.audit.append({"action": "mail_attached", "subject_id": str(conversation_id)})
        return True

    async def start_for_mail(self, mail_id):
        from alc.domain.orders import Conversation, DraftState, OrderDraft, new_thread_token

        row = self.mails.rows.get(mail_id)
        if row is None:
            return None
        if row.conversation_id is not None:
            return self.conversations[row.conversation_id]
        now = datetime.now(UTC)
        conversation = Conversation(uuid.uuid4(), new_thread_token(), now, now)
        self.conversations[conversation.id] = conversation
        self.drafts[conversation.id] = OrderDraft(
            id=uuid.uuid4(), conversation_id=conversation.id, state=DraftState.RESOLVING_CUSTOMER
        )
        self.mails.rows[mail_id] = replace(row, conversation_id=conversation.id)
        self.audit.append({"action": "conversation_started", "subject_id": str(conversation.id)})
        self.audit.append(
            {"action": "draft_state", "detail": {"from": None, "to": "Resolving Customer"}}
        )
        return conversation

    async def draft(self, conversation_id):
        return self.drafts[conversation_id]

    async def sender_address(self, conversation_id):
        mails = sorted(
            (m for m in self.mails.rows.values() if m.conversation_id == conversation_id),
            key=lambda m: (m.simulated, m.received_at),
        )
        return mails[0].sender_address if mails else None

    async def update_draft(self, draft_id, *, state=None, actor="agent", **values):
        from alc.domain.orders import FINAL_STATES, DraftIsFinal

        (cid,) = [k for k, d in self.drafts.items() if d.id == draft_id]
        draft = self.drafts[cid]
        changes_field = any(
            not (k == "awaiting_since" and v is None) and getattr(draft, k) != v
            for k, v in values.items()
        )
        if draft.state in FINAL_STATES and (
            (state is not None and state != draft.state) or changes_field
        ):
            raise DraftIsFinal(draft.state.value)
        if state is not None and draft.state != state:
            self.audit.append(
                {
                    "action": "draft_state",
                    "subject_id": str(draft_id),
                    "detail": {"from": draft.state.value, "to": state.value},
                }
            )
            values["state"] = state
        self.drafts[cid] = replace(draft, **values)
        if self.crash_after_update is not None and self.crash_after_update(values):
            self.crash_after_update = None
            from tests.test_agent_loop import Crash

            raise Crash("worker killed after the commit")
        return self.drafts[cid]

    async def reply_exists(self, inbound_mail_id, kind):
        return any(r.inbound_mail_id == inbound_mail_id and r.kind == kind for r in self.replies)

    async def record_reply(self, conversation_id, inbound_mail_id, kind, actor="agent", **values):
        from alc.domain.orders import AgentReply

        if await self.reply_exists(inbound_mail_id, kind):
            return None
        reply = AgentReply(
            id=uuid.uuid4(),
            conversation_id=conversation_id,
            inbound_mail_id=inbound_mail_id,
            kind=kind,
            created_at=self.clock(),
            **values,
        )
        self.replies.append(reply)
        self.audit.append({"actor": actor, "action": "agent_reply", "detail": {"kind": kind.value}})
        return reply

    async def retry_reply(self, reply_id, *, subject, body_text, summary_hash=None):
        from alc.domain.orders import ReplyState

        for i, r in enumerate(self.replies):
            if r.id == reply_id and r.state in (ReplyState.FAILED, ReplyState.REFUSED):
                self.replies[i] = replace(
                    r,
                    state=ReplyState.SENDING,
                    subject=subject,
                    body_text=body_text,
                    summary_hash=summary_hash,
                    created_at=self.clock(),
                )
                self.audit.append({"action": "agent_reply_retry", "detail": {"kind": r.kind}})
                return self.replies[i]
        return None

    async def reply_count(self, conversation_id, kind, *, exclude_mail=None, summary_hash=None):
        return sum(
            1
            for r in self.replies
            if r.conversation_id == conversation_id
            and r.kind == kind
            and (exclude_mail is None or r.inbound_mail_id != exclude_mail)
            and (summary_hash is None or r.summary_hash == summary_hash)
        )

    async def summary_confirmable(self, conversation_id, summary_hash, before):
        from alc.domain.orders import SUMMARY_REPLY_KINDS, ReplyState

        return any(
            r.conversation_id == conversation_id
            and r.kind in SUMMARY_REPLY_KINDS
            and r.state == ReplyState.SENT
            and r.summary_hash == summary_hash
            and r.created_at < before
            for r in self.replies
        )

    async def mail_count(self, conversation_id):
        return sum(1 for m in self.mails.rows.values() if m.conversation_id == conversation_id)

    async def participants(self, conversation_id):
        sender = await self.sender_address(conversation_id)
        found = {sender} | {
            r.actual_recipient for r in self.replies if r.conversation_id == conversation_id
        }
        return {a.strip().lower() for a in found if a}

    def _in_conversation(self, conversation_id, mail_id):
        this = self.mails.rows[mail_id]
        others = [
            m
            for m in self.mails.rows.values()
            if m.conversation_id == conversation_id
            and m.id != mail_id
            and m.agent_handled_at is None
        ]
        return this, others

    async def later_mail_pending(self, conversation_id, mail_id):
        this, others = self._in_conversation(conversation_id, mail_id)
        return any(m.received_at > this.received_at for m in others)

    async def earlier_mail_pending(self, conversation_id, mail_id, max_attempts):
        this, others = self._in_conversation(conversation_id, mail_id)
        return any(
            m.received_at < this.received_at and m.agent_attempts < max_attempts for m in others
        )

    async def detach_follow_up(self, mail_id, conversation_id):
        row = self.mails.rows.get(mail_id)
        if row is None or row.conversation_id != conversation_id or row.category is not None:
            return False
        self.mails.rows[mail_id] = replace(
            row, conversation_id=None, follows_conversation_id=conversation_id
        )
        self.agent_claimed[mail_id] = None
        self.audit.append({"action": "mail_detached", "subject_id": str(conversation_id)})
        return True

    async def link_follow_up(self, mail_id, conversation_id):
        row = self.mails.rows.get(mail_id)
        if row is None or row.follows_conversation_id is not None:
            return False
        self.mails.rows[mail_id] = replace(row, follows_conversation_id=conversation_id)
        self.audit.append({"action": "mail_follows", "subject_id": str(conversation_id)})
        return True

    async def record_token_mismatch(self, mail_id, conversation_id):
        self.audit.append(
            {
                "action": "token_sender_mismatch",
                "subject_id": str(conversation_id),
                "detail": {"inbound_mail_id": str(mail_id)},
            }
        )

    async def record_step(self, conversation_id, **values):
        self.steps.append({"conversation_id": conversation_id, "id": len(self.steps) + 1, **values})

    async def reply_for(self, inbound_mail_id, kind):
        return next(
            (r for r in self.replies if r.inbound_mail_id == inbound_mail_id and r.kind == kind),
            None,
        )

    def _settle(self, reply_id, action, actor="agent", **values):
        from alc.domain.orders import ReplyState

        for i, r in enumerate(self.replies):
            if r.id == reply_id and r.state == ReplyState.SENDING:
                self.replies[i] = replace(r, **values)
                self.audit.append(
                    {"actor": actor, "action": action, "detail": {"kind": r.kind.value}}
                )

    async def finish_reply(self, reply_id, *, state, actor="agent", **values):
        if self.crash_on_finish_reply is not None:
            crash, self.crash_on_finish_reply = self.crash_on_finish_reply, None
            raise crash
        self._settle(reply_id, "agent_reply", actor, state=state, **values)

    async def mark_reply_unconfirmed(self, reply_id, actor="agent"):
        from alc.domain.orders import ReplyState

        self._settle(reply_id, "agent_reply_unconfirmed", actor, state=ReplyState.UNCONFIRMED)

    async def record_outbound(
        self, draft_id, target, mode, payload, *, external_id=None, actor="agent"
    ):
        if any(o["draft_id"] == draft_id and o["target"] == target for o in self.outbound):
            return False
        from alc.domain.orders import OutboundState

        self.outbound.append(
            {
                "id": uuid.uuid4(),
                "draft_id": draft_id,
                "target": target,
                "mode": mode,
                "payload": payload,
                "external_id": external_id,
                "state": OutboundState.RECORDED,
                "attempts": 0,
                "next_attempt_at": None,
                "last_error": None,
                "created_at": self.clock(),
            }
        )
        self.audit.append(
            {
                "actor": actor,
                "action": "outbound_request",
                "detail": {"target": target.value, "mode": mode.value},
            }
        )
        return True

    async def claim_agent(self, mail_id, max_attempts, stale_after):
        row = self.mails.rows.get(mail_id)
        if row is None or row.conversation_id is None or row.agent_handled_at is not None:
            return None
        claimed = self.agent_claimed.get(mail_id)
        if row.agent_attempts >= max_attempts:
            return None
        if claimed is not None and claimed > datetime.now(UTC) - stale_after:
            return None
        row = replace(row, agent_attempts=row.agent_attempts + 1)
        self.mails.rows[mail_id] = row
        self.agent_claimed[mail_id] = datetime.now(UTC)
        return row

    async def release_agent(self, mail_id, claim_ttl, retry_in):
        self.agent_claimed[mail_id] = None

    async def defer_agent(self, mail_id, claim_ttl, retry_in):
        row = self.mails.rows[mail_id]
        self.mails.rows[mail_id] = replace(row, agent_attempts=max(row.agent_attempts - 1, 0))
        self.agent_claimed[mail_id] = datetime.now(UTC) - claim_ttl + retry_in
        self.deferred.append(mail_id)

    async def mark_handled(self, mail_id):
        self.mails.rows[mail_id] = replace(
            self.mails.rows[mail_id], agent_handled_at=datetime.now(UTC)
        )
        self.agent_claimed[mail_id] = None

    def lock(self, conversation_id):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def held():
            if conversation_id in self.locked:
                yield False
                return
            self.locked.add(conversation_id)
            try:
                yield True
            finally:
                self.locked.discard(conversation_id)

        return held()

    async def recoverable_agent_work(
        self, max_attempts, min_age, stale_after, start_max_age, limit=200
    ):
        pending = [
            (m.id, f"a{m.agent_attempts}")
            for m in self.mails.rows.values()
            if m.conversation_id is not None
            and m.agent_handled_at is None
            and m.agent_attempts < max_attempts
        ]
        unstarted = [
            (m.id, "start")
            for m in self.mails.rows.values()
            if m.category == Category.NEW_ORDER_REQUEST and m.conversation_id is None
        ]
        return (pending + unstarted)[:limit]


class FakeMailSender:
    """Records what the agent asked to send; mirrors the guard's redirect."""

    def __init__(self, state: str = "sent", allowlisted: str = "allowed@example.test"):
        self.sent: list[Any] = []
        self.state = state
        self.allowlisted = allowlisted
        self.crash: Exception | None = None  # raised once, before anything is sent

    async def send(self, reply):
        from alc.adapters.sendgrid import SendResult
        from alc.domain.replies import banner

        if self.crash is not None:
            crash, self.crash = self.crash, None
            raise crash
        self.sent.append(reply)
        body = f"{banner(reply.intended_recipient or 'unknown')}\n\n{reply.body}"
        actual = self.allowlisted if self.state != "refused" else None
        return SendResult(
            self.state, reply.intended_recipient, actual, reply.subject, body, "msg-1", 202
        )


class FakeZentekConnect:
    def __init__(self, known: set[str] | None = None, fail: Exception | None = None):
        self.known = known or set()
        self.fail = fail
        self.lookups: list[str] = []
        self.configured = True
        self.not_configured_reason: str | None = None

    def refuse(self, reason: str) -> None:
        self.configured, self.not_configured_reason = False, reason

    async def has_order(self, order_number):
        self.lookups.append(order_number)
        if self.fail:
            raise self.fail
        return order_number in self.known


class FakeAgentModel:
    """Scripted extraction per mail subject; classification and tie-break by attribute."""

    def __init__(self) -> None:
        from alc.domain.orders import Hints

        self.extractions: dict[str, Any] = {}
        self.default = Hints()
        self.intents: list[str] = []
        self.choice: int | None = None
        self.tie_breaks = 0
        self.fail: Exception | None = None
        self.knowledge: list[tuple[str, list[Any]]] = []  # (call, entries) when given

    def _saw(self, call: str, knowledge) -> None:
        if knowledge is not None:
            self.knowledge.append((call, list(knowledge)))

    async def extract(self, subject, body_text, received_at, knowledge=None):
        self._saw("extract", knowledge)
        if self.fail:
            raise self.fail
        return self.extractions.get(subject, self.default)

    async def choose_candidate(self, hints, candidates, knowledge=None):
        self._saw("choose_candidate", knowledge)
        self.tie_breaks += 1
        return self.choice

    async def classify_reply(self, subject, body_text, knowledge=None):
        self._saw("classify_reply", knowledge)
        if self.fail:
            raise self.fail
        return self.intents.pop(0) if self.intents else "unclear"


def _fake_web_reads():
    """The web's read methods of FakeConversationStore (mirrors SqlConversationStore)."""
    from alc.db.conversations import ConversationEvent, ConversationView, InboxRow, SentReplyRow
    from alc.domain.orders import (
        FINAL_STATES,
        NEEDS_A_PERSON,
        DraftState,
        OutboundMode,
        OutboundRequest,
        OutboundTarget,
    )

    def _outbound(self, o):
        from alc.domain.orders import OutboundState

        o.setdefault("id", uuid.uuid4())
        o.setdefault("created_at", datetime.now(UTC))
        for key, value in (
            ("external_id", None),
            ("state", OutboundState.RECORDED),
            ("attempts", 0),
            ("next_attempt_at", None),
            ("last_error", None),
        ):
            o.setdefault(key, value)
        draft_id = o["draft_id"]
        cid = next(k for k, d in self.drafts.items() if d.id == draft_id)
        return OutboundRequest(
            id=o["id"],
            order_draft_id=draft_id,
            conversation_id=cid,
            thread_token=self.conversations[cid].thread_token,
            target=OutboundTarget(o["target"]),
            mode=OutboundMode(o["mode"]),
            payload=o["payload"],
            created_at=o["created_at"],
            external_id=o["external_id"],
            state=OutboundState(o["state"]),
            attempts=o["attempts"],
            next_attempt_at=o["next_attempt_at"],
            last_error=o["last_error"],
        )

    def _unconfirmed_wait(self, conversation_id) -> bool:
        from alc.domain.orders import FINAL_STATES, ReplyState

        draft = self.drafts.get(conversation_id)
        own = [r for r in self.replies if r.conversation_id == conversation_id]
        return (
            draft is not None
            and draft.state not in FINAL_STATES
            and bool(own)
            and own[-1].state == ReplyState.UNCONFIRMED
        )

    async def unconfirmed_waits(self):
        return sum(self._unconfirmed_wait(c) for c in self.drafts)

    def _needs_a_person(self, conversation_id) -> bool:
        """Mirrors alc.db.conversations.needs_a_person."""
        draft = self.drafts.get(conversation_id) if conversation_id else None
        return draft is not None and (
            draft.state in NEEDS_A_PERSON or self._unconfirmed_wait(conversation_id)
        )

    async def inbox(self, view="all", limit=200):
        rows = []
        for m in sorted(self.mails.rows.values(), key=lambda m: m.received_at, reverse=True):
            draft = self.drafts.get(m.conversation_id) if m.conversation_id else None
            state = draft.state if draft else None
            needs = self._needs_a_person(m.conversation_id)
            if view == "needs-person" and not needs:
                continue
            if view == "waiting" and (
                draft is None
                or draft.awaiting_since is None
                or state in (*FINAL_STATES, DraftState.STALLED)
            ):
                continue
            if view == "confirmed" and state != DraftState.CONFIRMED:
                continue
            if view == "conversations" and m.conversation_id is None:
                continue
            if view.startswith("state-") and (
                state is None or state.value.lower().replace(" ", "-") != view[6:]
            ):
                continue
            token = self.conversations[m.conversation_id].thread_token if draft else None
            followed = self.conversations.get(m.follows_conversation_id)
            follows = followed.thread_token if followed else None
            rows.append(InboxRow(m, state, token, follows, needs))
        return rows[:limit]

    async def view(self, conversation_id):
        conversation = self.conversations.get(conversation_id)
        if conversation is None:
            return None
        draft = self.drafts[conversation_id]
        return ConversationView(
            conversation=conversation,
            draft=draft,
            mails=sorted(
                (m for m in self.mails.rows.values() if m.conversation_id == conversation_id),
                key=lambda m: m.received_at,
            ),
            replies=[r for r in self.replies if r.conversation_id == conversation_id],
            outbound=[_outbound(self, o) for o in self.outbound if o["draft_id"] == draft.id],
            events=[
                ConversationEvent(e["at"], e["kind"], e["detail"])
                for e in self.events
                if e["conversation_id"] == conversation_id
            ],
        )

    async def outbound_requests(self, target=None, limit=200):
        out = [_outbound(self, o) for o in self.outbound]
        if target is not None:
            out = [o for o in out if o.target == target]
        return list(reversed(out))[:limit]

    async def agent_replies(self, limit=200):
        return [
            SentReplyRow(r, self.conversations[r.conversation_id].thread_token)
            for r in reversed(self.replies)
        ][:limit]

    async def outbound_counts(self):
        counts: dict[str, int] = {}
        for o in self.outbound:
            counts[o["target"].value] = counts.get(o["target"].value, 0) + 1
        return counts

    async def add_simulated_reply(self, conversation_id, body_text, actor):
        conversation = self.conversations.get(conversation_id)
        if conversation is None:
            return None
        sender = await self.sender_address(conversation_id)
        mail_id = uuid.uuid4()
        self.mails.rows[mail_id] = InboundMail(
            id=mail_id,
            graph_id=f"simulated-{mail_id}",
            internet_message_id=f"<simulated-{mail_id}@alc.invalid>",
            graph_conversation_id=None,
            sender_address=sender,
            sender_name=None,
            subject=f"Re: [{conversation.thread_token}] Simulated Sender reply",
            body_text=body_text,
            received_at=datetime.now(UTC),
            category=None,
            category_confidence=None,
            category_reason=None,
            classified_at=None,
            created_at=datetime.now(UTC),
            conversation_id=conversation_id,
            simulated=True,
        )
        self.mails.claimed_at[mail_id] = None
        self.audit.append(
            {
                "actor": actor,
                "action": "simulated_sender_reply",
                "subject_id": str(conversation_id),
                "detail": {"inbound_mail_id": str(mail_id), "simulated": True},
            }
        )
        return mail_id

    for f in (
        _unconfirmed_wait,
        unconfirmed_waits,
        _needs_a_person,
        inbox,
        view,
        outbound_requests,
        agent_replies,
        outbound_counts,
        add_simulated_reply,
    ):
        setattr(FakeConversationStore, f.__name__, f)


_fake_web_reads()


class FakeAgentLog:
    """Mirrors alc.db.agent_steps.SqlAgentLog over a FakeConversationStore."""

    def __init__(self, store: FakeConversationStore) -> None:
        self.store = store
        self.usage: dict[uuid.UUID, dict] = {}  # conversation -> step key -> StepUsage
        self.totals: dict[uuid.UUID, Any] = {}
        self.knowledge: dict[uuid.UUID, dict] = {}  # conversation -> step key -> [KnowledgeUsed]

    def _ref(self, conversation_id):
        from alc.agent.inspect import ConversationRef

        c = self.store.conversations[conversation_id]
        d = self.store.drafts[conversation_id]
        return ConversationRef(
            c.id, c.thread_token, d.state, c.last_activity_at, d.handed_over_reason
        )

    def _records(self, conversation_id=None):
        from alc.agent.inspect import StepRecord

        return [
            StepRecord(**{k: v for k, v in s.items() if k != "id"}, id=s["id"])
            for s in self.store.steps
            if conversation_id is None or s["conversation_id"] == conversation_id
        ]

    async def conversation(self, conversation_id):
        return self._ref(conversation_id) if conversation_id in self.store.conversations else None

    async def steps(self, conversation_id):
        return self._records(conversation_id)

    async def step_usage(self, conversation_id):
        from alc.agent.inspect import StepUsage

        return dict(self.usage.get(conversation_id, {})), self.totals.get(
            conversation_id, StepUsage(0, Decimal(0), 0)
        )

    async def step_knowledge(self, conversation_id):
        return dict(self.knowledge.get(conversation_id, {}))

    async def end_state_counts(self):
        from alc.domain.orders import FINAL_STATES, DraftState

        counts: dict[str, int] = {}
        for d in self.store.drafts.values():
            if d.state in FINAL_STATES or d.state == DraftState.STALLED:
                counts[d.state.value] = counts.get(d.state.value, 0) + 1
        return counts

    async def active(self):
        from alc.domain.orders import FINAL_STATES, DraftState

        out = []
        for cid, d in self.store.drafts.items():
            if d.state in FINAL_STATES or d.state == DraftState.STALLED:
                continue
            records = self._records(cid)
            out.append((self._ref(cid), records[-1] if records else None))
        return out

    async def finished_since(self, since, limit=200):
        return [r for r in self._records() if r.outcome == "done" and r.finished_at > since][:limit]

    async def replies(self, conversation_id):
        from alc.agent.inspect import ReplySent

        return [
            ReplySent(r.created_at, str(r.kind), str(r.state))
            for r in self.store.replies
            if r.conversation_id == conversation_id
        ]

    async def events(self, conversation_id):
        from alc.agent.inspect import case_event, skip_event
        from alc.domain.orders import OutboundMode, OutboundState

        out = [
            skip_event(e["at"], e["detail"].get("days", "?"))
            for e in getattr(self.store, "events", [])
            if e.get("kind") == "time_skipped" and e.get("conversation_id") == conversation_id
        ]
        draft = self.store.drafts.get(conversation_id)
        for o in self.store.outbound:
            if draft is not None and o["draft_id"] == draft.id and o["target"] == "salesforce":
                out.append(
                    case_event(
                        o["created_at"],
                        mode=OutboundMode(o["mode"]),
                        state=OutboundState(o["state"]),
                        external_id=o.get("external_id"),
                        attempts=o.get("attempts", 0),
                        last_error=o.get("last_error"),
                        next_attempt_at=o.get("next_attempt_at"),
                    )
                )
        return out

    async def recent(self, limit=20):
        refs = [self._ref(cid) for cid in self.store.conversations]
        return sorted(refs, key=lambda r: r.last_activity_at, reverse=True)[:limit]


# --- Knowledge Entries ---------------------------------------------------------------


class FakeEmbedder:
    """Deterministic bag-of-words embedding: texts sharing words are similar."""

    def __init__(self, fail: Exception | None = None, configured: bool = True) -> None:
        self.fail = fail
        self._configured = configured
        self.calls: list[list[str]] = []

    @property
    def configured(self) -> bool:
        return self._configured

    @staticmethod
    def vector(text: str) -> list[float]:
        import hashlib
        import math
        import re

        from alc.domain.knowledge import EMBEDDING_DIMS

        v = [0.0] * EMBEDDING_DIMS
        for word in re.findall(r"\w+", text.lower()):
            digest = hashlib.sha256(word.encode()).digest()
            v[int.from_bytes(digest[:4], "big") % EMBEDDING_DIMS] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    async def embed(self, texts):
        self.calls.append(list(texts))
        if self.fail:
            raise self.fail
        return [self.vector(t) for t in texts]


class FakeEmbeddingHealth:
    """Mirrors alc.db.knowledge.SqlEmbeddingHealth: one shared JSON value."""

    def __init__(self) -> None:
        self.value: dict[str, Any] = {}
        self.fail = False
        self.audit: list[dict[str, Any]] = []

    async def get(self):
        if self.fail:
            raise ConnectionError("database gone")
        return dict(self.value)

    async def update(self, patch):
        if self.fail:
            raise ConnectionError("database gone")
        self.value.update(patch)

    async def request_check(self, actor, at=None):
        at = at or datetime.now(UTC)
        self.value.update(check_requested_at=at.isoformat(), check_requested_by=actor)
        self.audit.append({"actor": actor, "action": "embedding_check_requested"})
        return self.value["check_requested_at"]


def knowledge_entry(title="KX-Tausch", body="Synthetic definition.", **overrides):
    from alc.domain.knowledge import AppliesTo, EntryStatus, Kind, KnowledgeEntry

    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "title": title,
        "body": body,
        "kind": Kind.DEFINITION,
        "applies_to": AppliesTo.ALL,
        "status": EntryStatus.ACTIVE,
        "version": 1,
        "created_by": "admin",
        "created_at": BASE_TIME,
        "updated_at": BASE_TIME,
        "searchable": True,
    }
    values.update(overrides)
    return KnowledgeEntry(**values)


class FakeKnowledge:
    """Stands in for alc.knowledge.KnowledgeBase in the worker and the agent graph."""

    def __init__(self, entries=None) -> None:
        self.entries = list(entries or [])
        self.uses: list[tuple[uuid.UUID, str, list[tuple[uuid.UUID, int]]]] = []

    async def for_mail(self, mail, applies_to, k: int = 4, kinds=None):
        chosen = [e for e in self.entries if e.applies_to.value in (applies_to.value, "all")][:k]
        if kinds is not None:
            chosen = [e for e in chosen if e.kind in kinds]
        if chosen:
            self.uses.append((mail.id, applies_to.value, [(e.id, e.version) for e in chosen]))
        return chosen


# --- language-model usage (issue #12) --------------------------------------------------


class FakeAppSettings:
    """Mirrors alc.db.llm_usage.SqlAppSettings; `audit` holds the audit rows."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}
        self.audit: list[dict[str, Any]] = []

    async def get_many(self, keys):
        return {k: self.values[k] for k in keys if k in self.values}

    async def set(self, key, value, actor, previous=None):
        before = self.values.get(key, previous)
        self.values[key] = value
        self.audit.append(
            {"actor": actor, "at": datetime.now(UTC), "key": key, "from": before, "to": value}
        )

    async def changes(self, limit=5):
        return list(reversed(self.audit))[:limit]


class FakeUsageStore:
    """Mirrors alc.db.llm_usage.SqlUsageStore over a list of rows."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.clock: Callable[[], datetime] = lambda: datetime.now(UTC)
        self.thread_tokens: dict[uuid.UUID, str] = {}

    def add(self, at, purpose="classification", cost="0.001", tokens=(1000, 100), **links):
        self.rows.append(
            {
                "at": at,
                "purpose": purpose,
                "model": "gpt-5.4",
                "input_tokens": tokens[0],
                "cached_input_tokens": 0,
                "output_tokens": tokens[1],
                "estimated_cost_usd": Decimal(cost) if cost is not None else None,
                "conversation_id": links.get("conversation_id"),
                "inbound_mail_id": links.get("inbound_mail_id"),
                "agent_step_key": links.get("agent_step_key"),
                "outcome": "ok",
            }
        )

    async def record(self, **values):
        self.rows.append({"at": self.clock(), **values})

    @staticmethod
    def _spend(rows):
        from alc.llm_usage import Spend

        return Spend(
            cost_usd=sum((r["estimated_cost_usd"] or Decimal(0) for r in rows), Decimal(0)),
            tokens=sum(r["input_tokens"] + r["output_tokens"] for r in rows),
            calls=len(rows),
            unpriced_calls=sum(1 for r in rows if r["estimated_cost_usd"] is None),
        )

    async def spend_since(self, since):
        return self._spend([r for r in self.rows if r["at"] >= since])

    async def summary(self, now, days=14):
        from datetime import timedelta as td

        from alc.db.llm_usage import ConversationCost, DaySpend, UsageSummary
        from alc.domain.orders import berlin_date
        from alc.llm_usage import berlin_day_start

        start = berlin_day_start(now)

        def since(d):
            return self._spend([r for r in self.rows if r["at"] >= d])

        first = berlin_date(now) - td(days=days - 1)
        filled = [
            DaySpend(
                first + td(days=i),
                self._spend([r for r in self.rows if berlin_date(r["at"]) == first + td(days=i)]),
            )
            for i in range(days)
        ]
        month = [r for r in self.rows if r["at"] >= start - td(days=29)]
        purposes = {r["purpose"] for r in month}
        per: dict[uuid.UUID, list] = {}
        for r in self.rows:
            if r["conversation_id"] is not None:
                per.setdefault(r["conversation_id"], []).append(r)
        costs = {cid: self._spend(rs) for cid, rs in per.items()}
        top = max(costs.items(), key=lambda kv: (kv[1].cost_usd, kv[1].tokens), default=None)
        return UsageSummary(
            today=since(start),
            last_7_days=since(start - td(days=6)),
            last_30_days=since(start - td(days=29)),
            total=self._spend(self.rows),
            since=min((r["at"] for r in self.rows), default=None),
            days=filled,
            by_purpose={p: self._spend([r for r in month if r["purpose"] == p]) for p in purposes},
            conversations=len(costs),
            average_per_conversation=(
                (sum((s.cost_usd for s in costs.values()), Decimal(0)) / len(costs)).quantize(
                    Decimal("0.000001")
                )
                if costs
                else None
            ),
            most_expensive=(
                ConversationCost(
                    top[0], self.thread_tokens.get(top[0]), top[1].cost_usd, top[1].tokens
                )
                if top
                else None
            ),
        )


def _fake_timer_store():
    """The timer pass's methods of FakeConversationStore (mirrors SqlConversationStore)."""
    from alc.domain.orders import (
        TIMER_REPLY_KINDS,
        DraftState,
        OutboundMode,
        OutboundRequest,
        OutboundState,
        OutboundTarget,
        parse_thread_token,
    )
    from alc.domain.timers import WAITING_STATES

    def _cid(self, draft_id):
        return next(k for k, d in self.drafts.items() if d.id == draft_id)

    def _case(self, draft_id):
        return next(
            (
                o
                for o in self.outbound
                if o["draft_id"] == draft_id and o["target"] == OutboundTarget.SALESFORCE
            ),
            None,
        )

    async def timer_candidates(self, reminder_before, stall_before, limit=200):
        from alc.domain.orders import ReplyState

        out = []
        for cid, d in self.drafts.items():
            waiting = d.state in WAITING_STATES and d.awaiting_since is not None
            if not waiting or d.awaiting_since > reminder_before:
                continue
            waited_on = await waited_on_mail(self, cid)
            reminded = any(
                r.inbound_mail_id == waited_on
                and r.kind in TIMER_REPLY_KINDS
                and r.state != ReplyState.SENDING
                for r in self.replies
            )
            if d.awaiting_since <= stall_before or (waited_on is not None and not reminded):
                out.append(cid)
        return out[:limit]

    async def case_candidates(self, now, limit=200):
        out = []
        for cid, d in self.drafts.items():
            if d.state == DraftState.STALLED:
                case = _case(self, d.id)
                due = case is not None and (
                    case["state"] == OutboundState.SENDING
                    or (
                        case["state"] == OutboundState.FAILED
                        and case["next_attempt_at"] is not None
                        and case["next_attempt_at"] <= now
                    )
                )
                if case is None or due:
                    out.append(cid)
        return out[:limit]

    async def waited_on_mail(self, conversation_id):
        replies = [
            r
            for r in self.replies
            if r.conversation_id == conversation_id
            and r.inbound_mail_id is not None
            and r.kind not in TIMER_REPLY_KINDS
        ]
        return replies[-1].inbound_mail_id if replies else None

    def _pending(self, conversation_id):
        token = self.conversations[conversation_id].thread_token
        for m in self.mails.rows.values():
            if m.conversation_id == conversation_id and m.agent_handled_at is None:
                return True
            unattached = m.conversation_id is None and m.category is None
            attempts_left = m.classify_attempts < 5  # CLASSIFY_MAX_ATTEMPTS
            if unattached and m.follows_conversation_id is None and attempts_left:
                if parse_thread_token(m.subject) == token:
                    return True
        return False

    async def sender_mail_pending(self, conversation_id):
        return _pending(self, conversation_id)

    async def stall(self, draft_id, waiting_before, actor="scheduler"):
        cid = _cid(self, draft_id)
        d = self.drafts[cid]
        if d.state not in WAITING_STATES or d.awaiting_since is None:
            return None
        if d.awaiting_since > waiting_before or _pending(self, cid):
            return None
        self.drafts[cid] = replace(d, state=DraftState.STALLED, awaiting_since=None)
        detail = {"from": d.state.value, "to": DraftState.STALLED.value}
        self.audit.append(
            {"actor": actor, "action": "draft_state", "subject_id": str(draft_id), "detail": detail}
        )
        self.events.append(
            {"conversation_id": cid, "at": datetime.now(UTC), "kind": "stalled", "detail": detail}
        )
        return d.state

    async def stalled_from(self, draft_id):
        for a in reversed(self.audit):
            detail = a.get("detail") or {}
            if a.get("subject_id") == str(draft_id) and detail.get("to") == "Stalled":
                return DraftState(detail["from"])
        return None

    async def outbound_exists(self, draft_id, target):
        return any(o["draft_id"] == draft_id and o["target"] == target for o in self.outbound)

    def _request(self, o):
        cid = _cid(self, o["draft_id"])
        return OutboundRequest(
            id=o["id"],
            order_draft_id=o["draft_id"],
            conversation_id=cid,
            thread_token=self.conversations[cid].thread_token,
            target=o["target"],
            mode=o["mode"],
            payload=o["payload"],
            created_at=o["created_at"],
            external_id=o["external_id"],
            state=o["state"],
            attempts=o["attempts"],
            next_attempt_at=o["next_attempt_at"],
            last_error=o["last_error"],
        )

    async def outbound_for(self, draft_id, target):
        o = next(
            (o for o in self.outbound if o["draft_id"] == draft_id and o["target"] == target),
            None,
        )
        return _request(self, o) if o is not None else None

    async def begin_outbound(self, draft_id, target, payload, *, actor="agent"):
        if not await self.record_outbound(
            draft_id, target, OutboundMode.REAL, payload, actor=actor
        ):
            return None
        o = self.outbound[-1]
        o.update(state=OutboundState.SENDING, attempts=1)
        return _request(self, o)

    async def retry_outbound(self, request_id, payload, *, actor="agent"):
        for o in self.outbound:
            if o["id"] == request_id and o["state"] == OutboundState.FAILED:
                o.update(
                    state=OutboundState.SENDING,
                    mode=OutboundMode.REAL,
                    payload=payload,
                    attempts=o["attempts"] + 1,
                    next_attempt_at=None,
                )
                self.audit.append({"actor": actor, "action": "outbound_request_retry"})
                return _request(self, o)
        return None

    async def settle_outbound(self, request_id, *, state, actor="agent", **values):
        for o in self.outbound:
            if o["id"] == request_id and o["state"] == OutboundState.SENDING:
                o.update(state=state, **values)
                self.audit.append(
                    {"actor": actor, "action": "outbound_request", "detail": {"state": state}}
                )

    async def salesforce_counts(self):
        counts = {m.value: 0 for m in OutboundMode}
        counts.update(failed=0, unconfirmed=0, retrying=0)
        for o in self.outbound:
            if o["target"] != OutboundTarget.SALESFORCE:
                continue
            if o["mode"] == OutboundMode.STUBBED:
                counts["stubbed"] += 1
            elif o["state"] == OutboundState.SENT:
                counts["real"] += 1
            elif o["state"] == OutboundState.UNCONFIRMED:
                counts["unconfirmed"] += 1
            elif o["state"] == OutboundState.FAILED:
                counts["retrying" if o["next_attempt_at"] else "failed"] += 1
        return counts

    async def skip_time(self, conversation_id, days, actor):
        d = self.drafts.get(conversation_id)
        if d is None:
            return "not_found"
        if d.state not in WAITING_STATES or d.awaiting_since is None:
            return "not_waiting"
        self.drafts[conversation_id] = replace(
            d, awaiting_since=d.awaiting_since - timedelta(days=days)
        )
        detail = {"order_draft_id": str(d.id), "days": days, "simulated": True}
        self.audit.append(
            {
                "actor": actor,
                "action": "time_skipped",
                "subject_id": str(conversation_id),
                "detail": detail,
            }
        )
        self.events.append(
            {
                "conversation_id": conversation_id,
                "at": datetime.now(UTC),
                "kind": "time_skipped",
                "detail": detail,
            }
        )
        self.skip_ids = self.skip_ids + 1
        return "skipped"

    async def latest_time_skip(self, within=None):
        return self.skip_ids

    for f in (
        timer_candidates,
        case_candidates,
        waited_on_mail,
        sender_mail_pending,
        stall,
        stalled_from,
        outbound_exists,
        outbound_for,
        begin_outbound,
        retry_outbound,
        settle_outbound,
        salesforce_counts,
        skip_time,
        latest_time_skip,
    ):
        setattr(FakeConversationStore, f.__name__, f)


_fake_timer_store()


class FakeCaseCreator:
    """Mirrors SalesforceCaseCreator: stubbed while the switch is off, else a Case id."""

    def __init__(self, enabled: bool = False, state: str = "created") -> None:
        self.enabled = enabled
        self.state = state
        self.payloads: list[dict] = []  # what reached Salesforce (switch on only)
        self.switch_reports = 0
        # Raised once after Salesforce got the request (the scheduler was killed mid-call).
        self.crash: Exception | None = None

    async def report_switch(self) -> None:
        self.switch_reports += 1

    async def create_case(self, payload):
        from alc.adapters.salesforce import CaseResult

        if not self.enabled:
            return CaseResult("stubbed")
        self.payloads.append(payload)
        if self.crash is not None:
            crash, self.crash = self.crash, None
            raise crash
        if self.state != "created":
            return CaseResult(self.state, status_code=400, reason="HTTP 400")
        return CaseResult("created", case_id=f"500TEST{len(self.payloads):011d}", status_code=201)


class FakeSpanFinder:
    """The model pass of Feedback Case pseudonymisation (alc.adapters.spans).

    Like the real finder it takes at most `max_chars` characters per call (more is an
    error, never a silent cut) and returns (text, kind) spans. It plays the model by
    "finding" each of `words` that occurs in the text it is shown (in any case, returned
    as written in `words`), and returns the fixed
    `spans` on every call. `texts` records what each call saw."""

    def __init__(
        self,
        spans: Sequence[tuple[str, str]] = (),
        *,
        words: dict[str, str] | None = None,
        configured: bool = True,
        fail: Exception | None = None,
        max_chars: int = 12_000,
    ) -> None:
        self._spans = list(spans)
        self._words = dict(words or {})
        self._configured = configured
        self._fail = fail
        self.max_chars = max_chars
        self.texts: list[str] = []

    @property
    def configured(self) -> bool:
        return self._configured

    async def find(self, text: str) -> list[tuple[str, str]]:
        if len(text) > self.max_chars:
            raise ValueError("text longer than one model pass")
        self.texts.append(text)
        if self._fail:
            raise self._fail
        found = [(w, kind) for w, kind in self._words.items() if w.casefold() in text.casefold()]
        return self._spans + found
