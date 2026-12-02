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
        self.events: list[dict[str, Any]] = []  # Stalled and time-skipped (audit-derived)
        self.skip_ids = 0  # stands for the newest "time_skipped" audit row id

    async def by_token(self, token):
        return next((c for c in self.conversations.values() if c.thread_token == token), None)

    async def get(self, conversation_id):
        return self.conversations.get(conversation_id)

    async def attach_mail(self, mail_id, conversation_id):
        row = self.mails.rows.get(mail_id)
        if row is None or row.conversation_id is not None or row.category is not None:
            return False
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
        (cid,) = [k for k, d in self.drafts.items() if d.id == draft_id]
        draft = self.drafts[cid]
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
        return self.drafts[cid]

    async def reply_exists(self, inbound_mail_id, kind):
        return any(r.inbound_mail_id == inbound_mail_id and r.kind == kind for r in self.replies)

    async def record_reply(self, conversation_id, inbound_mail_id, kind, **values):
        from alc.domain.orders import AgentReply

        if await self.reply_exists(inbound_mail_id, kind):
            return None
        reply = AgentReply(
            id=uuid.uuid4(),
            conversation_id=conversation_id,
            inbound_mail_id=inbound_mail_id,
            kind=kind,
            created_at=datetime.now(UTC),
            **values,
        )
        self.replies.append(reply)
        self.audit.append({"action": "agent_reply", "detail": {"kind": kind.value}})
        return reply

    async def record_outbound(
        self, draft_id, target, mode, payload, *, external_id=None, actor="agent"
    ):
        if any(o["draft_id"] == draft_id and o["target"] == target for o in self.outbound):
            return False
        self.outbound.append(
            {
                "draft_id": draft_id,
                "target": target,
                "mode": mode,
                "payload": payload,
                "external_id": external_id,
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

    async def send(self, reply):
        from alc.adapters.sendgrid import SendResult
        from alc.domain.replies import banner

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

    async def extract(self, subject, body_text, received_at):
        if self.fail:
            raise self.fail
        return self.extractions.get(subject, self.default)

    async def choose_candidate(self, hints, candidates):
        self.tie_breaks += 1
        return self.choice

    async def classify_reply(self, subject, body_text):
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
        draft_id = o["draft_id"]
        cid = next(k for k, d in self.drafts.items() if d.id == draft_id)
        return OutboundRequest(
            id=o.setdefault("id", uuid.uuid4()),
            order_draft_id=draft_id,
            conversation_id=cid,
            thread_token=self.conversations[cid].thread_token,
            target=OutboundTarget(o["target"]),
            mode=OutboundMode(o["mode"]),
            payload=o["payload"],
            created_at=o.setdefault("created_at", datetime.now(UTC)),
            external_id=o.get("external_id"),
        )

    async def inbox(self, view="all", limit=200):
        rows = []
        for m in sorted(self.mails.rows.values(), key=lambda m: m.received_at, reverse=True):
            draft = self.drafts.get(m.conversation_id) if m.conversation_id else None
            state = draft.state if draft else None
            if view == "needs-person" and state not in NEEDS_A_PERSON:
                continue
            if view == "waiting" and (
                draft is None
                or draft.awaiting_since is None
                or state in (*FINAL_STATES, DraftState.STALLED)
            ):
                continue
            if view == "confirmed" and state != DraftState.CONFIRMED:
                continue
            token = self.conversations[m.conversation_id].thread_token if draft else None
            rows.append(InboxRow(m, state, token))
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

    for f in (inbox, view, outbound_requests, agent_replies, outbound_counts, add_simulated_reply):
        setattr(FakeConversationStore, f.__name__, f)


_fake_web_reads()


def _fake_timer_store():
    """The timer pass's methods of FakeConversationStore (mirrors SqlConversationStore)."""
    from alc.domain.orders import DraftState, OutboundMode, OutboundTarget, ReplyKind
    from alc.domain.timers import WAITING_STATES

    def _events(self):
        return self.events

    def _cid(self, draft_id):
        return next(k for k, d in self.drafts.items() if d.id == draft_id)

    async def timer_candidates(self, waiting_before, limit=200):
        out = []
        for cid, d in self.drafts.items():
            waiting = d.state in WAITING_STATES and d.awaiting_since is not None
            if waiting and d.awaiting_since <= waiting_before:
                out.append(cid)
            elif d.state == DraftState.STALLED and not any(
                o["draft_id"] == d.id and o["target"] == OutboundTarget.SALESFORCE
                for o in self.outbound
            ):
                out.append(cid)
        return out[:limit]

    async def waited_on_mail(self, conversation_id):
        replies = [
            r
            for r in self.replies
            if r.conversation_id == conversation_id
            and r.inbound_mail_id is not None
            and r.kind != ReplyKind.REMINDER
        ]
        return replies[-1].inbound_mail_id if replies else None

    async def has_unhandled_mail(self, conversation_id):
        return any(
            m.conversation_id == conversation_id and m.agent_handled_at is None
            for m in self.mails.rows.values()
        )

    async def stall(self, draft_id, waiting_before, actor="scheduler"):
        cid = _cid(self, draft_id)
        d = self.drafts[cid]
        if d.state not in WAITING_STATES or d.awaiting_since is None:
            return None
        if d.awaiting_since > waiting_before:
            return None
        self.drafts[cid] = replace(d, state=DraftState.STALLED, awaiting_since=None)
        detail = {"from": d.state.value, "to": DraftState.STALLED.value}
        self.audit.append(
            {"actor": actor, "action": "draft_state", "subject_id": str(draft_id), "detail": detail}
        )
        _events(self).append(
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

    async def salesforce_counts(self):
        counts = {m.value: 0 for m in OutboundMode}
        for o in self.outbound:
            if o["target"] == OutboundTarget.SALESFORCE:
                counts[o["mode"].value] += 1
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
        _events(self).append(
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
        waited_on_mail,
        has_unhandled_mail,
        stall,
        stalled_from,
        outbound_exists,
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

    async def report_switch(self) -> None:
        self.switch_reports += 1

    async def create_case(self, payload):
        from alc.adapters.salesforce import CaseResult

        if not self.enabled:
            return CaseResult("stubbed")
        self.payloads.append(payload)
        if self.state != "created":
            return CaseResult(self.state, status_code=400, reason="HTTP 400")
        return CaseResult("created", case_id=f"500TEST{len(self.payloads):011d}", status_code=201)
