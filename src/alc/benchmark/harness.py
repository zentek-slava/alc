"""The dry-run harness: replays one Feedback Case through the agent's real code.

Classification goes through the classifier exactly as the worker calls it; extraction,
Customer Resolution, order details and reply interpretation run the Order Draft loop's
own nodes (alc.agent.graph.OrderDraftSteps) with the real model adapter and knowledge
retrieval, but with dry-run dependencies:

- the Conversation store is an in-memory Order Draft: no write to any table. It keeps
  the live store's rules (a final Draft State is never left: DraftIsFinal) and has no
  other mail: no later mail waits (the case's mail is the latest), none is detached;
- the mail sender never sends; it answers as if sent, so a node that asks the Sender
  goes on as it would live (the reply is only noted as "would have asked");
- Outbound Requests are only noted; Zentek Connect is not consulted;
- the Location directory and order history are served from the case's pseudonymised
  candidate snapshot (scored like the SQL search, alc.domain.trigram);
- knowledge use is not recorded against any mail; a step that live gets only some kinds
  of Knowledge Entries (reading the answer: definitions) gets only those here too;
- the agent's clock is the mail's received time, so dates are read, and checked for
  having passed, as they were then;
- a mail that was a Sender reply (`is_reply`) is presented as one, so the nodes strip
  its quoted part exactly as they do live (alc.domain.quoting).

What is scored is what the agent decided, not the model's raw answer: for reading the
answer to a summary, the intent after the deterministic confirmation backstop
(OrderDraftSteps.answer_intent); for Customer Resolution, the Location the strict rule,
the cited-order check or the tie-break chose.

The nodes are the current ones (whatever the review fixes changed in them); only their
dependencies are replaced. Model calls go through the adapters given, which the worker
meters under the purpose `benchmark` (alc.llm_usage.Purpose; alc.jobs).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, date, datetime
from types import SimpleNamespace

from alc.adapters.sendgrid import SendResult
from alc.agent.graph import AgentDeps, OrderDraftSteps
from alc.domain import InboundMail
from alc.domain.directory import (
    Candidate,
    DirectoryEntry,
    OrderRow,
    rank_candidates,
    score_found,
)
from alc.domain.feedback import Stage, candidate_key
from alc.domain.knowledge import AppliesTo, query_text
from alc.domain.orders import (
    FINAL_STATES,
    Conversation,
    DraftIsFinal,
    DraftState,
    Hints,
    OrderDraft,
    ReplyKind,
)
from alc.domain.trigram import (
    SIMILARITY_THRESHOLD,
    WORD_SIMILARITY_THRESHOLD,
    similarity,
    word_similarity,
)

DRY_RUN_TOKEN = "ALC-DRYRUN"  # noqa: S105 - a thread token, not a secret
# Locations a search takes before scoring, as alc.db.directory.SEARCH_LOCATIONS.
SEARCH_LOCATIONS = 40


@dataclass
class Replay:
    observed: dict
    knowledge: list[dict] = field(default_factory=list)  # entry ids/versions per step
    calls: int = 0


# --- dry-run dependencies ---------------------------------------------------------------


class DryRunMails:
    def __init__(self, mail: InboundMail) -> None:
        self._mail = mail

    async def get(self, mail_id):
        return self._mail


class DryRunStore:
    """The Order Draft in memory; replies and Outbound Requests are only noted.

    Implements what the Order Draft loop's nodes and alc.reply_sending ask of the
    Conversation store (alc.db.conversations.SqlConversationStore), without any I/O."""

    def __init__(self, draft: OrderDraft) -> None:
        self.draft_ = draft
        self.replies: list[ReplyKind] = []
        self.outbound: list[str] = []
        self._fields = {f.name for f in fields(OrderDraft)}
        self._rows: dict = {}  # (mail id, kind) -> the noted reply

    async def get(self, conversation_id):
        now = datetime.now(UTC)
        return Conversation(self.draft_.conversation_id, DRY_RUN_TOKEN, now, now)

    async def draft(self, conversation_id) -> OrderDraft:
        return self.draft_

    async def update_draft(self, draft_id, **values) -> None:
        if self.draft_.state in FINAL_STATES and any(
            # as SqlConversationStore: a final draft keeps its state and every field
            not (name == "awaiting_since" and value is None)
            and value != getattr(self.draft_, name, value)
            for name, value in values.items()
        ):
            raise DraftIsFinal(self.draft_.state.value)
        self.draft_ = replace(self.draft_, **{k: v for k, v in values.items() if k in self._fields})

    async def later_mail_pending(self, conversation_id, mail_id) -> bool:
        return False  # the case's mail is the latest one

    async def earlier_mail_pending(self, conversation_id, mail_id, max_attempts) -> bool:
        return False

    async def detach_follow_up(self, mail_id, conversation_id) -> bool:
        return False

    async def unconfirmed_waits(self) -> int:
        return 0

    async def reply_exists(self, inbound_mail_id, kind) -> bool:
        return (inbound_mail_id, ReplyKind(kind)) in self._rows

    async def reply_for(self, inbound_mail_id, kind):
        return self._rows.get((inbound_mail_id, ReplyKind(kind)))

    async def reply_count(self, conversation_id, kind, *, exclude_mail=None, summary_hash=None):
        return sum(
            1
            for (mail_id, k), row in self._rows.items()
            if k == ReplyKind(kind)
            and mail_id != exclude_mail
            and (summary_hash is None or row.summary_hash == summary_hash)
        )

    async def summary_confirmable(self, conversation_id, summary_hash, before) -> bool:
        # A case about reading the answer to a summary: that summary had reached the Sender.
        return True

    async def mail_count(self, conversation_id) -> int:
        return 1

    async def sender_address(self, conversation_id) -> str | None:
        return None

    async def record_reply(self, conversation_id, mail_id, kind, **values):
        kind = ReplyKind(kind)
        self.replies.append(kind)
        row = SimpleNamespace(
            id=uuid.uuid4(), state=values.get("state"), summary_hash=values.get("summary_hash")
        )
        self._rows[(mail_id, kind)] = row
        return row

    async def finish_reply(self, reply_id, *, state, **_) -> None:
        for row in self._rows.values():
            if row.id == reply_id:
                row.state = state

    async def mark_reply_unconfirmed(self, reply_id, actor: str = "agent") -> None:
        return None

    async def retry_reply(self, reply_id, **_):
        return None

    async def record_outbound(self, draft_id, target, mode, payload) -> None:
        self.outbound.append(str(target))


class NullSender:
    """Never sends anything. Answers `sent` (no recipient, no provider id), so a node that
    asks the Sender goes on as live instead of failing the run (ReplyNotSent)."""

    async def send(self, reply) -> SendResult:
        return SendResult("sent", None, None, reply.subject, reply.body, reason="dry run")


class NullZentek:
    configured = False

    async def has_order(self, order_number: str) -> bool:
        return False


class NullStatus:
    async def report(self, *args, **kwargs) -> None:
        return None


class SnapshotDirectory:
    """The Location directory, served from a case's candidate snapshot."""

    def __init__(self, entries: list[DirectoryEntry]) -> None:
        self._entries = entries

    async def upsert(self, entries, seen_at) -> int:
        return 0

    async def location_entries(self, customer_number, location_id) -> list[DirectoryEntry]:
        return sorted(
            (
                e
                for e in self._entries
                if (e.customer_number or None) == (customer_number or None)
                and (e.location_id or None) == (location_id or None)
            ),
            key=lambda e: e.service_point,
        )

    async def search(
        self, company=None, street=None, postcode=None, city=None, free_text=None
    ) -> list[Candidate]:
        """The SQL search of alc.db.directory, over the snapshot: the same rows found,
        grouped into Locations before the limit, then scored by the same function
        (alc.domain.directory.score_found, with the strict flags)."""
        q = {k: " ".join((v or "").split())[:200] or None for k, v in (
            ("company", company), ("street", street), ("postcode", postcode),
            ("city", city), ("free", free_text),
        )}  # fmt: skip
        if not any(q.values()):
            return []
        found = []
        for e in self._entries:
            names = (e.customer_name or "", e.customer_name_2 or "", e.location_name or "")
            matches = (
                (q["company"] and any(
                    word_similarity(q["company"], n) >= WORD_SIMILARITY_THRESHOLD for n in names
                ))
                or (q["free"] and word_similarity(q["free"], e.location_name or "")
                    >= WORD_SIMILARITY_THRESHOLD)
                or (q["street"] and word_similarity(q["street"], e.location_street or "")
                    >= WORD_SIMILARITY_THRESHOLD)
                or (q["postcode"] and e.location_postcode == q["postcode"])
                or (q["city"] and similarity(q["city"], e.location_city or "")
                    >= SIMILARITY_THRESHOLD)
            )  # fmt: skip
            if not matches:
                continue
            s_company = None
            if q["company"] is not None or q["free"] is not None:
                c, f = q["company"] or "", q["free"] or ""
                s_company = max(
                    word_similarity(c, e.customer_name or ""),
                    word_similarity(c, e.customer_name_2 or ""),
                    word_similarity(c, e.location_name or ""),
                    word_similarity(f, e.location_name or ""),
                    word_similarity(f, e.customer_name or ""),
                )
            s_street = (
                None
                if q["street"] is None
                else word_similarity(q["street"], e.location_street or "")
            )
            s_postcode = (
                None
                if q["postcode"] is None
                else (1.0 if e.location_postcode == q["postcode"] else 0.0)
            )
            s_city = None if q["city"] is None else similarity(q["city"], e.location_city or "")
            raw = (
                0.5 * (s_company or 0) + 0.25 * (s_street or 0)
                + 0.15 * (s_postcode or 0) + 0.1 * (s_city or 0)
            )  # fmt: skip
            found.append((e, raw, s_street, s_postcode, s_city))
        best: dict[tuple[str, str], float] = {}
        for e, raw, *_ in found:
            key = (e.customer_number or "", e.location_id or "")
            best[key] = max(best.get(key, 0.0), raw)
        kept = set(sorted(best, key=lambda k: (-best[k], k))[:SEARCH_LOCATIONS])
        return rank_candidates(
            score_found(
                e,
                company=q["company"],
                street=q["street"],
                free=q["free"],
                s_street=s_street,
                s_postcode=s_postcode,
                s_city=s_city,
            )
            for e, _, s_street, s_postcode, s_city in found
            if (e.customer_number or "", e.location_id or "") in kept
        )


class SnapshotHistory:
    """Order history lookups of cited orders, served from the snapshot."""

    def __init__(self, entries: list[DirectoryEntry]) -> None:
        self._entries = entries

    async def orders_matching(self, pattern: str) -> list[OrderRow]:
        wanted = pattern.upper()
        return [
            OrderRow(
                order_number=e.last_order_number,
                order_date=e.last_order_date,
                action=e.last_order_action,
                planned_quantity=e.last_planned_quantity,
                customer_number=e.customer_number,
                customer_name=e.customer_name,
                customer_name_2=e.customer_name_2,
                location_id=e.location_id,
                location_number=e.location_number,
                location_name=e.location_name,
                location_street=e.location_street,
                location_postcode=e.location_postcode,
                location_city=e.location_city,
                service_point=e.service_point,
                container=e.container,
                waste_type=e.waste_type,
                avv_description=e.avv_description,
            )
            for e in self._entries
            if (e.last_order_number or "").upper() == wanted
        ]


class RecordingModel:
    """The real model adapter; remembers what it answered and counts the calls."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.calls = 0
        self.intents: list[str] = []
        self.hints = None

    async def extract(self, *args, **kwargs):
        self.calls += 1
        self.hints = await self._inner.extract(*args, **kwargs)
        return self.hints

    async def choose_candidate(self, *args, **kwargs):
        self.calls += 1
        return await self._inner.choose_candidate(*args, **kwargs)

    async def classify_reply(self, *args, **kwargs):
        self.calls += 1
        intent = await self._inner.classify_reply(*args, **kwargs)
        self.intents.append(intent)
        return intent


class ReplaySteps(OrderDraftSteps):
    """The agent's own nodes; only notes how it read the Sender's answer."""

    answer: str | None = None

    async def answer_intent(self, mail, draft: OrderDraft) -> str:
        self.answer = await super().answer_intent(mail, draft)
        return self.answer


class DryRunKnowledge:
    """KnowledgeBase.for_mail without recording the use against a mail."""

    def __init__(self, retriever) -> None:
        self._retriever = retriever  # alc.knowledge.KnowledgeBase (any store)
        self.used: list[dict] = []

    async def for_mail(self, mail, applies_to: AppliesTo, k: int = 4, kinds=None):
        if self._retriever is None:
            return []
        entries = await self._retriever.retrieve(
            query_text(mail.subject, mail.body_text), applies_to, k
        )
        if kinds is not None:  # as KnowledgeBase.for_mail
            entries = [e for e in entries if e.kind in kinds]
        self.used += [
            {"entry_id": str(e.id), "version": e.version, "step": applies_to.value} for e in entries
        ]
        return entries


# --- building the case's world ---------------------------------------------------------------


def _mail(case_input: dict) -> InboundMail:
    m = case_input.get("mail") or {}
    received = datetime.fromisoformat(m.get("received_at") or datetime.now(UTC).isoformat())
    mail_id = uuid.uuid4()
    return InboundMail(
        id=mail_id,
        graph_id="dry-run",
        internet_message_id=f"<dry-run-{mail_id}@alc.invalid>",
        graph_conversation_id=None,
        sender_address=None,
        sender_name=None,
        subject=m.get("subject") or "",
        body_text=m.get("body") or "",
        received_at=received,
        category=None,
        category_confidence=None,
        category_reason=None,
        classified_at=None,
        created_at=received,
    )


def _entries(case_input: dict) -> list[DirectoryEntry]:
    return [DirectoryEntry.from_dict(d) for d in case_input.get("candidates") or []]


def _draft(case_input: dict, state: DraftState, resolved: bool) -> OrderDraft:
    d = case_input.get("draft") or {}
    requested = d.get("requested_date")
    return OrderDraft(
        id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        state=state,
        customer_number=d.get("customer_number") if resolved else None,
        customer_name=d.get("customer_name") if resolved else None,
        location_id=d.get("location_id") if resolved else None,
        location_name=d.get("location_name") if resolved else None,
        location_address=d.get("location_address") if resolved else None,
        service_point=d.get("service_point") if state is DraftState.AWAITING_CONFIRMATION else None,
        action=d.get("action") if state is DraftState.AWAITING_CONFIRMATION else None,
        container=d.get("container") if state is DraftState.AWAITING_CONFIRMATION else None,
        waste_type=d.get("waste_type") if state is DraftState.AWAITING_CONFIRMATION else None,
        quantity=d.get("quantity") if state is DraftState.AWAITING_CONFIRMATION else None,
        requested_date=date.fromisoformat(requested)
        if requested and state is DraftState.AWAITING_CONFIRMATION
        else None,
        confirmation_rounds=int(d.get("confirmation_rounds") or 0),
    )


def _fields(draft: OrderDraft) -> dict:
    return {
        "action": draft.action,
        "container": draft.container,
        "waste_type": draft.waste_type,
        "quantity": draft.quantity,
        "requested_date": draft.requested_date.isoformat() if draft.requested_date else None,
    }


async def replay(stage: Stage | str, case_input: dict, *, classifier, model, retriever) -> Replay:
    """Replay one case's stage and return what the agent would do now."""
    stage = Stage(stage)
    mail = _mail(case_input)
    knowledge = DryRunKnowledge(retriever)
    if stage is Stage.CLASSIFICATION:
        entries = await knowledge.for_mail(mail, AppliesTo.CLASSIFICATION)
        result = await classifier.classify(mail.subject, mail.body_text, knowledge=entries)
        return Replay({"category": result.category.value}, knowledge.used, 1)

    recording = RecordingModel(model)
    entries = _entries(case_input)
    if stage is Stage.RESOLUTION:
        draft = _draft(case_input, DraftState.RESOLVING_CUSTOMER, resolved=False)
    elif stage is Stage.REPLY_INTERPRETATION:
        draft = _draft(case_input, DraftState.AWAITING_CONFIRMATION, resolved=True)
    elif stage is Stage.DETAILS:
        draft = _draft(case_input, DraftState.COLLECTING_DETAILS, resolved=True)
    else:
        draft = _draft(case_input, DraftState.RESOLVING_CUSTOMER, resolved=False)
    store = DryRunStore(draft)
    steps = ReplaySteps(
        AgentDeps(
            store=store,
            mails=DryRunMails(mail),
            directory=SnapshotDirectory(entries),
            history=SnapshotHistory(entries),
            model=recording,
            sender=NullSender(),
            zentek=NullZentek(),
            status=NullStatus(),
            clock=lambda: mail.received_at,
            knowledge=knowledge,
        )
    )
    # A Sender reply was not the Conversation's first mail: the nodes then read only its
    # own text (the quoted part stripped), as they did live.
    is_reply = bool((case_input.get("mail") or {}).get("is_reply"))
    state: dict = {
        "conversation_id": str(draft.conversation_id),
        "mail_id": str(mail.id),
        "hints": {},
        "consumed": [str(uuid.uuid4()), str(mail.id)] if is_reply else [str(mail.id)],
    }

    if stage is Stage.REPLY_INTERPRETATION:
        state["waiting_for"] = "confirmation"
        await steps.interpret(state)
        # The intent the agent acted on: the model's reading after the confirmation
        # backstop (a "Ja, aber erst Mittwoch" read as confirm is a change).
        return Replay({"intent": steps.answer}, knowledge.used, recording.calls)

    state.update(await steps.extract(state))
    if stage is Stage.EXTRACTION:
        hints = recording.hints or Hints()  # no text of its own to read: nothing extracted
        observed = {
            "fields": {
                "action": hints.action,
                "container": hints.container,
                "waste_type": hints.waste_type,
                "quantity": hints.quantity,
                "requested_date": hints.requested_date,
            },
            "asks": hints.action is None or hints.requested_date is None,
        }
        return Replay(observed, knowledge.used, recording.calls)

    if state["route"] == "resolve":
        state.update(await steps.resolve(state))
    if stage is Stage.RESOLUTION:
        d = store.draft_
        resolved = bool(d.customer_number or d.location_id)
        observed = {
            "candidate": candidate_key(d.customer_number, d.location_id) if resolved else None
        }
        return Replay(observed, knowledge.used, recording.calls)

    # Order details: collect on the resolved Location.
    if state["route"] == "collect":
        state.update(await steps.collect(state))
    observed = {"fields": _fields(store.draft_), "asks": ReplyKind.DETAILS in store.replies}
    return Replay(observed, knowledge.used, recording.calls)
