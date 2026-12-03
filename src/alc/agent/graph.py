"""The Order Draft loop as a LangGraph graph: one thread per Conversation.

The nodes are thin: each loads what it needs, calls the pure decisions in
alc.domain.orders / alc.domain.directory and records the result (Draft State changes,
Agent Replies, Outbound Requests) through the ConversationStore. The graph parks in the
`wait` node (a LangGraph interrupt) whenever it needs the Sender; the next Inbound Mail
in the Conversation resumes it there.

Mail content is untrusted: it only feeds extraction (search terms and order details)
and the reply classification. Recipients come from the Conversation's first mail, the
confirmation step cannot be skipped, and no mail chooses what the agent does next.

Every side effect is idempotent per answered Inbound Mail (one Agent Reply of a kind per
mail, one Outbound Request per Order Draft and target), so a node that runs again after
a crash or a redelivery does not send twice.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, TypedDict

from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from alc.directory_refresh import reason_of
from alc.domain.answers import checked_intent
from alc.domain.directory import (
    Candidate,
    DirectoryEntry,
    cited_contradicted,
    decide_resolution,
    entries_from_rows,
    group_by_location,
)
from alc.domain.knowledge import AppliesTo, Kind
from alc.domain.orders import (
    FINAL_STATES,
    MAX_CONVERSATION_MAILS,
    DraftIsFinal,
    DraftState,
    HandOverReason,
    Hints,
    OrderDraft,
    OutboundMode,
    OutboundTarget,
    ReplyKind,
    ReplyState,
    choose_service_point,
    fill_details,
    merge_hints,
    missing_details,
    plausible_requested_date,
    summary_fingerprint,
)
from alc.domain.outbound import mynature_payload, zentek_connect_payload
from alc.domain.quoting import strip_quoted
from alc.domain.replies import (
    ReplyDraft,
    clarification_reply,
    confirmation_request_reply,
    confirmed_reply,
    declined_reply,
    details_reply,
    handed_over_reply,
)
from alc.llm_usage import attributed
from alc.logging import get_logger
from alc.reply_sending import send_reply_once
from alc.status import components as c
from alc.status.refusals import is_refusal, report_refusal

log = get_logger(__name__)

MAX_DETAILS_ROUNDS = 3  # details replies before the Order Draft is Handed to Human
MAX_CLARIFICATIONS = 1  # clarification replies in Customer Resolution
MAX_UNCLEAR_CONFIRMATIONS = 1  # times the summary is sent again after an unclear answer
# A cited order's live lookup inside an agent run; the directory refresh keeps the
# adapter's longer timeout. Keeps the worst-case run short (N8).
CITED_LOOKUP_SECONDS = 20.0


class ReplyNotSent(Exception):
    """An Agent Reply that asks the Sender something (summary, clarification, details)
    did not leave (failed or refused). The run fails, so the worker tries again later
    instead of waiting for an answer to a mail the Sender never got; after the last
    attempt the draft is Handed to Human ("Could not send the reply")."""


class DraftEnded(Exception):
    """A node was entered for an Order Draft that is already final and was not ended by
    this node itself (given up, Stalled, or ended by another step). Nothing is done; the
    service ends the graph (alc.agent.service)."""


# The ends each node makes itself, as (Draft State, hand-over reason). Entered again for
# a draft it ended (a crash before its last reply), a node only finishes that reply.
OWN_ENDS: dict[str, frozenset[tuple[DraftState, str | None]]] = {
    "resolve": frozenset({(DraftState.HANDED_TO_HUMAN, HandOverReason.CUSTOMER_UNCLEAR.value)}),
    "collect": frozenset({(DraftState.HANDED_TO_HUMAN, HandOverReason.DETAILS_INCOMPLETE.value)}),
    "interpret": frozenset(
        {
            (DraftState.DECLINED, None),
            (DraftState.HANDED_TO_HUMAN, HandOverReason.CONFIRMATION_UNCLEAR.value),
            (DraftState.HANDED_TO_HUMAN, HandOverReason.TOO_MANY_MAILS.value),
        }
    ),
    "finalise": frozenset(
        {
            (DraftState.CONFIRMED, None),
            (DraftState.HANDED_TO_HUMAN, HandOverReason.SERVICE_POINT_GONE.value),
            (DraftState.HANDED_TO_HUMAN, HandOverReason.DATE_PASSED.value),
        }
    ),
}


def ended_by(node: str, draft: OrderDraft) -> bool:
    """Whether `node` itself ended this (final) Order Draft."""
    return (draft.state, draft.handed_over_reason) in OWN_ENDS.get(node, frozenset())


class AgentState(TypedDict, total=False):
    conversation_id: str
    mail_id: str  # the Inbound Mail being answered (the latest one from the Sender)
    hints: dict[str, Any]
    waiting_for: str | None  # clarification | details | confirmation
    consumed: list[str]  # Inbound Mails the graph has taken in, in order
    route: str
    candidates: int  # how many Customer/Location candidates the last resolution found


# --- what each step is, for people (the Agent page) ------------------------------------


@dataclass(frozen=True)
class StepInfo:
    label: str  # short, plain language
    description: str  # one line
    uses_model: bool = False  # calls the language model
    reads: tuple[str, ...] = ()  # external systems it reads
    sends_reply: bool = False  # may send an Agent Reply
    waits: bool = False  # a waiting point: parked until the Sender answers
    reminds: bool = False  # the scheduler's timer pass reminds the Sender here
    may_hand_over: bool = False  # may hand the Order Draft to a person


STEPS: dict[str, StepInfo] = {
    "extract": StepInfo(
        "Read the mail",
        "Extracts company, address and order details from the Sender's newest mail.",
        uses_model=True,
    ),
    "resolve": StepInfo(
        "Find the Customer",
        "Matches the mail to a Customer and Location: cited orders from order history, "
        "otherwise the Location directory. Asks the Sender once if it stays unclear.",
        uses_model=True,
        reads=("Order history",),
        sends_reply=True,
        may_hand_over=True,
    ),
    "collect": StepInfo(
        "Collect the details",
        "Chooses the service point and checks action and date; asks for what is missing.",
        sends_reply=True,
        may_hand_over=True,
    ),
    "confirm": StepInfo(
        "Send the summary",
        "Sends the German summary of the Order Draft and asks the Sender to confirm it.",
        sends_reply=True,
    ),
    "wait": StepInfo(
        "Wait for the Sender",
        "Parked until the Sender answers; the next mail resumes here. The scheduler "
        "reminds the Sender after 3 days and marks the draft Stalled after 7.",
        waits=True,
        reminds=True,
    ),
    "interpret": StepInfo(
        "Read the answer",
        "Understands the answer to the summary: confirm, decline, change or unclear. A "
        "confirmation counts only for a summary that was sent and still matches the draft.",
        uses_model=True,
        sends_reply=True,
        may_hand_over=True,
    ),
    "finalise": StepInfo(
        "Record the order",
        "Records the Stubbed Outbound Requests, checks Zentek Connect and confirms to the Sender.",
        reads=("Zentek Connect",),
        sends_reply=True,
        may_hand_over=True,
    ),
}

# Where a step's route to the graph's end leads, as Draft States.
END_STATES: dict[str, tuple[DraftState, ...]] = {
    "resolve": (DraftState.HANDED_TO_HUMAN,),
    "collect": (DraftState.HANDED_TO_HUMAN,),
    "interpret": (DraftState.DECLINED, DraftState.HANDED_TO_HUMAN),
    "finalise": (DraftState.CONFIRMED, DraftState.HANDED_TO_HUMAN),
}

# When each transition is taken, in a few words ("end" transitions by end state).
TRANSITIONS: dict[tuple[str, str], str] = {
    (START, "extract"): "New Order Request",
    ("extract", "resolve"): "Customer unknown",
    ("extract", "collect"): "Customer known",
    ("resolve", "collect"): "found",
    ("resolve", "wait"): "asked to clarify",
    ("resolve", DraftState.HANDED_TO_HUMAN.value): "still unclear",
    ("collect", "confirm"): "details complete",
    ("collect", "wait"): "asked for details",
    ("collect", DraftState.HANDED_TO_HUMAN.value): "details still missing",
    ("confirm", "wait"): "summary sent",
    ("wait", "extract"): "more details",
    ("wait", "interpret"): "answer",
    ("interpret", "finalise"): "confirmed",
    ("interpret", "extract"): "change requested",
    ("interpret", "confirm"): "unclear or unseen: asks again",
    ("interpret", DraftState.DECLINED.value): "declined",
    ("interpret", DraftState.HANDED_TO_HUMAN.value): "unclear twice, too many mails",
    ("finalise", DraftState.CONFIRMED.value): "recorded",
    ("finalise", DraftState.HANDED_TO_HUMAN.value): "service point gone",
}

# Transitions made outside the compiled graph by the scheduler's timer pass (alc.timers):
# a draft that waited too long leaves the waiting step for Stalled. Logged in the step
# log like the graph's own (trigger "timer") and drawn on the Agent page with them.
TIMER_TRANSITIONS: dict[tuple[str, str], str] = {
    ("wait", DraftState.STALLED.value): "no answer for {stall_days} days",
}


# --- the step log (what the Agent page shows live) ---------------------------------------

# What started the current run of the graph, set by ConversationAgent for each mail.
RUN_ID: ContextVar[uuid.UUID | None] = ContextVar("agent_run_id", default=None)
RUN_TRIGGER: ContextVar[str] = ContextVar("agent_run_trigger", default="unknown")

# Order Draft fields a step log row may hold: structured values only. Notes are free
# text taken from the mail and are kept out (their length only).
STEP_DRAFT_FIELDS = (
    "customer_number",
    "customer_name",
    "location_name",
    "location_address",
    "service_point",
    "action",
    "container",
    "waste_type",
    "quantity",
    "requested_date",
    "clarification_attempts",
    "details_rounds",
    "confirmation_rounds",
    "handed_over_reason",
)


def draft_snapshot(draft: OrderDraft) -> dict[str, Any]:
    snap: dict[str, Any] = {"state": draft.state.value}
    for name in STEP_DRAFT_FIELDS:
        value = getattr(draft, name)
        snap[name] = value.isoformat() if hasattr(value, "isoformat") else value
    snap["notes_length"] = len(draft.notes or "")
    return snap


@dataclass
class AgentDeps:
    store: Any  # ConversationStore (alc.db.conversations.SqlConversationStore)
    mails: Any  # MailStore
    directory: Any  # LocationDirectory
    history: Any  # OrderHistory
    model: Any  # OpenAIAgentModel
    sender: Any  # MailSender
    zentek: Any  # ZentekConnect reader
    status: Any  # StatusStore
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    # alc.knowledge.KnowledgeBase; None: the model is called without knowledge.
    knowledge: Any = None


class OrderDraftSteps:
    """The graph's nodes. Each returns a partial state with the next `route`."""

    def __init__(self, deps: AgentDeps) -> None:
        self.d = deps

    # --- helpers ---------------------------------------------------------------------

    @staticmethod
    def _ids(state: AgentState) -> tuple[uuid.UUID, uuid.UUID]:
        return uuid.UUID(state["conversation_id"]), uuid.UUID(state["mail_id"])

    async def _reply(
        self, state: AgentState, draft: ReplyDraft, summary_hash: str | None = None
    ) -> ReplyState:
        """Send one Agent Reply answering the current mail, at most once per kind
        (record before send; alc.reply_sending). Returns the reply's state afterwards."""
        conversation_id, mail_id = self._ids(state)
        return await send_reply_once(
            self.d.store,
            self.d.sender,
            conversation_id,
            mail_id,
            draft,
            summary_hash=summary_hash,
        )

    async def _ask(self, state: AgentState, draft: ReplyDraft, summary_hash: str | None = None):
        """Send a reply that asks the Sender something; one that did not leave fails the
        run (ReplyNotSent). `unconfirmed` (may have left) is waited on and shown in the
        Inbox's "Needs a person" view."""
        sent = await self._reply(state, draft, summary_hash)
        if sent in (ReplyState.FAILED, ReplyState.REFUSED):
            raise ReplyNotSent(sent.value)
        return sent

    async def _sender_text(self, state: AgentState, mail) -> str:
        """The mail's own text: a Sender reply loses its quoted part (S9)."""
        first = state.get("consumed", [])[:1]
        if first == [state["mail_id"]]:
            return mail.body_text
        return strip_quoted(mail.body_text)

    async def _token(self, state: AgentState) -> str:
        conversation = await self.d.store.get(uuid.UUID(state["conversation_id"]))
        return conversation.thread_token

    async def _knowledge(self, mail, step: AppliesTo) -> dict:
        """Knowledge Entries for one LLM call about `mail`, as call keyword arguments.

        Knowledge only informs the model's reading of the mail; recipients, the
        confirmation step and what happens next are decided here, in code. Reading the
        answer to a summary gets definitions (vocabulary) only: no rule or example may
        change what counts as agreement."""
        if self.d.knowledge is None or mail is None:
            return {}
        if step == AppliesTo.REPLY_INTERPRETATION:
            entries = await self.d.knowledge.for_mail(mail, step, kinds=(Kind.DEFINITION,))
        else:
            entries = await self.d.knowledge.for_mail(mail, step)
        return {"knowledge": entries}

    async def _draft(self, state: AgentState) -> OrderDraft:
        return await self.d.store.draft(uuid.UUID(state["conversation_id"]))

    async def _hand_over(self, state: AgentState, draft: OrderDraft, why: HandOverReason) -> dict:
        await self.d.store.update_draft(
            draft.id,
            state=DraftState.HANDED_TO_HUMAN,
            awaiting_since=None,
            handed_over_reason=why.value,
        )
        await self._reply(state, handed_over_reply(await self._token(state)))
        log.info("handed_to_human", conversation_id=state["conversation_id"], reason=why.value)
        return {"route": "end", "waiting_for": None}

    async def _park(self, state: AgentState, draft: OrderDraft, waiting_for: str, **values):
        await self.d.store.update_draft(draft.id, awaiting_since=self.d.clock(), **values)
        return {"route": "wait", "waiting_for": waiting_for}

    async def give_up(
        self, conversation_id: uuid.UUID, mail_id: uuid.UUID, why: HandOverReason, notify: bool
    ) -> None:
        """Hand the Order Draft to a person after the last processing attempt (outside the
        graph). Tells the Sender unless sending replies is what keeps failing."""
        draft = await self.d.store.draft(conversation_id)
        if draft.state in FINAL_STATES:
            return
        try:
            await self.d.store.update_draft(
                draft.id,
                state=DraftState.HANDED_TO_HUMAN,
                awaiting_since=None,
                handed_over_reason=why.value,
            )
        except DraftIsFinal:
            return  # ended meanwhile (another worker, the timer pass)
        if notify:
            state: AgentState = {
                "conversation_id": str(conversation_id),
                "mail_id": str(mail_id),
            }
            try:
                await self._reply(state, handed_over_reply(await self._token(state)))
            except Exception as exc:  # the hand-over itself is recorded either way
                log.warning("handed_over_reply_failed", error=type(exc).__name__)

    async def finish(self, name: str, state: AgentState, draft: OrderDraft) -> dict:
        """Entered again for a draft this node ended (a crash between the Draft State
        change and its reply): send only that end's reply, once. Nothing else runs."""
        token = await self._token(state)
        if draft.state == DraftState.CONFIRMED:
            await self._reply(state, confirmed_reply(token))
        elif draft.state == DraftState.DECLINED:
            await self._reply(state, declined_reply(token))
        else:
            await self._reply(state, handed_over_reply(token))
        return {"route": "end", "waiting_for": None}

    async def _later_mail_waiting(self, state: AgentState) -> bool:
        """A Sender mail received after the one being answered is attached and not
        processed yet: it is read next, so this one's final answer does not count."""
        conversation_id, mail_id = self._ids(state)
        return await self.d.store.later_mail_pending(conversation_id, mail_id)

    def _date_passed(self, draft: OrderDraft) -> bool:
        """The draft's date is no longer possible (Europe/Berlin today of processing)."""
        return (
            draft.requested_date is not None
            and plausible_requested_date(draft.requested_date, self.d.clock()) is None
        )

    # --- nodes -----------------------------------------------------------------------

    async def extract(self, state: AgentState) -> dict:
        mail = await self.d.mails.get(uuid.UUID(state["mail_id"]))
        text = await self._sender_text(state, mail)
        new = (
            await self.d.model.extract(
                mail.subject,
                text,
                mail.received_at,
                **await self._knowledge(mail, AppliesTo.EXTRACTION),
            )
            if text
            else Hints()
        )
        hints = merge_hints(Hints.from_dict(state.get("hints")), new)
        draft = await self._draft(state)
        resolved = draft.customer_number is not None and draft.location_id is not None
        return {"hints": hints.to_dict(), "route": "collect" if resolved else "resolve"}

    async def _cited_candidates(self, hints: Hints) -> list[Candidate]:
        """Customer and Location of the orders the Sender cites (live lookup)."""
        entries: list[DirectoryEntry] = []
        for number in hints.cited_orders:
            try:
                async with asyncio.timeout(CITED_LOOKUP_SECONDS):
                    rows = await self.d.history.orders_matching(number)
            except Exception as exc:  # the directory search is the fallback
                await self.d.status.report(
                    c.SNOWFLAKE, "lookup", "degraded", f"Lookup failed ({reason_of(exc)})", ok=False
                )
                log.warning("order_lookup_failed", error=type(exc).__name__)
                continue
            await self.d.status.report(c.SNOWFLAKE, "lookup", "online", "Last lookup succeeded")
            entries.extend(entries_from_rows(rows))
        if not entries:
            return []
        await self.d.directory.upsert(entries, self.d.clock())
        candidates = []
        for group in group_by_location(entries):
            known = await self.d.directory.location_entries(
                group.customer_number, group.location_id
            )
            candidates.append(Candidate.from_entries(known or list(group.service_points)))
        return candidates

    async def _cited_agrees(self, hints: Hints, cited: Candidate) -> bool:
        """A cited order decides alone, unless the same mail says something about the
        Customer or Location that contradicts it (S4, review 4: cited_contradicted, a
        company must match exactly). Then only a decisive directory match for that same
        Location (exact company and agreeing postcode or street) keeps it."""
        if not cited_contradicted(
            cited,
            company=hints.company,
            street=hints.street,
            postcode=hints.postcode,
            city=hints.city,
        ):
            return True
        found = await self.d.directory.search(
            company=hints.company,
            street=hints.street,
            postcode=hints.postcode,
            city=hints.city,
            free_text=hints.site_name,
        )
        return any(
            c.strong
            and (c.customer_number, c.location_id) == (cited.customer_number, cited.location_id)
            for c in found
        )

    async def resolve(self, state: AgentState) -> dict:
        """Customer Resolution (ADR-0003)."""
        hints = Hints.from_dict(state.get("hints"))
        draft = await self._draft(state)
        chosen: Candidate | None = None
        cited = await self._cited_candidates(hints)
        contradicted = False
        if len(cited) > 1:
            # Cited orders at different Customers or Locations: the Sender says which
            # (review 4); neither the model nor the directory picks one of them.
            contradicted = True
            log.info("cited_orders_disagree", conversation_id=state["conversation_id"])
        elif len(cited) == 1:
            if await self._cited_agrees(hints, cited[0]):
                chosen = cited[0]
            else:
                contradicted = True  # ask the Sender rather than trust either side
                log.info("cited_order_contradicted", conversation_id=state["conversation_id"])
        else:
            candidates = await self.d.directory.search(
                company=hints.company,
                street=hints.street,
                postcode=hints.postcode,
                city=hints.city,
                free_text=hints.site_name,
            )
            decision = decide_resolution(candidates)
            chosen = decision.resolved
            if chosen is None and decision.needs_tie_break:
                mail = await self.d.mails.get(uuid.UUID(state["mail_id"]))
                pick = await self.d.model.choose_candidate(
                    hints,
                    decision.needs_tie_break,
                    **await self._knowledge(mail, AppliesTo.RESOLUTION),
                )
                if pick is not None:
                    chosen = decision.needs_tie_break[pick]
            log.info(
                "customer_resolution",
                conversation_id=state["conversation_id"],
                candidates=len(candidates),
                resolved=chosen is not None,
            )
        if contradicted:
            found = {"candidates": 0}
        else:
            found = {"candidates": 1 if cited else len(candidates)}
        if chosen is not None:
            await self.d.store.update_draft(
                draft.id,
                state=DraftState.COLLECTING_DETAILS,
                customer_number=chosen.customer_number,
                customer_name=chosen.customer_name,
                location_id=chosen.location_id,
                location_name=chosen.location_name,
                location_address=chosen.address,
                awaiting_since=None,
            )
            return {"route": "collect", **found}
        conversation_id, mail_id = self._ids(state)
        asked = await self.d.store.reply_count(
            conversation_id, ReplyKind.CLARIFICATION, exclude_mail=mail_id
        )
        if asked < MAX_CLARIFICATIONS:
            await self._ask(state, clarification_reply(await self._token(state)))
            parked = await self._park(
                state, draft, "clarification", clarification_attempts=asked + 1
            )
            return {**parked, **found}
        return {**await self._hand_over(state, draft, HandOverReason.CUSTOMER_UNCLEAR), **found}

    async def collect(self, state: AgentState) -> dict:
        """Collect Details: service point, action and requested date."""
        hints = Hints.from_dict(state.get("hints"))
        draft = await self._draft(state)
        entries = await self.d.directory.location_entries(draft.customer_number, draft.location_id)
        point = choose_service_point(entries, hints)
        if point is None and draft.service_point:
            point = next((e for e in entries if e.service_point == draft.service_point), None)
        if point is not None:
            details = fill_details(point, hints)
        else:
            details = fill_details(DirectoryEntry(service_point=""), hints)
            details.update(service_point=None, container=None, waste_type=None)
        if details["requested_date"] is None and draft.requested_date is not None:
            details["requested_date"] = draft.requested_date
        # A date taken in earlier may have passed meanwhile: then it is asked for again.
        details["requested_date"] = plausible_requested_date(
            details["requested_date"], self.d.clock()
        )
        missing = missing_details(
            details["service_point"], details["action"], details["requested_date"]
        )
        if not missing:
            # Notes are not kept: no Outbound Request or reply uses them (review 12).
            await self.d.store.update_draft(
                draft.id, state=DraftState.AWAITING_CONFIRMATION, **details
            )
            return {"route": "confirm"}
        conversation_id, mail_id = self._ids(state)
        rounds = await self.d.store.reply_count(
            conversation_id, ReplyKind.DETAILS, exclude_mail=mail_id
        )
        if rounds >= MAX_DETAILS_ROUNDS:
            return await self._hand_over(state, draft, HandOverReason.DETAILS_INCOMPLETE)
        known = {k: v for k, v in details.items() if v is not None}
        await self.d.store.update_draft(draft.id, state=DraftState.COLLECTING_DETAILS, **known)
        token = await self._token(state)
        await self._ask(state, details_reply(token, missing, entries))
        return await self._park(state, draft, "details", details_rounds=rounds + 1)

    async def confirm(self, state: AgentState) -> dict:
        """Send the German summary and wait for the Sender's confirmation.

        Not while a newer Sender mail waits to be read: that mail answers first (the
        loop parks without a reply and is resumed by it). Not for a date that has
        passed meanwhile: the Sender is asked for a new date instead."""
        draft = await self._draft(state)
        if await self._later_mail_waiting(state):
            log.info("summary_deferred_to_newer_mail", conversation_id=state["conversation_id"])
            return await self._park(state, draft, "confirmation")
        if self._date_passed(draft):
            return await self._ask_new_date(state, draft)
        location = ", ".join(p for p in (draft.location_name, draft.location_address) if p)
        sent = await self._reply(
            state,
            confirmation_request_reply(
                await self._token(state),
                location=location,
                container=draft.container,
                waste_type=draft.waste_type,
                action=draft.action,
                quantity=draft.quantity,
                requested_date=draft.requested_date,
            ),
            summary_hash=summary_fingerprint(draft),
        )
        if sent in (ReplyState.FAILED, ReplyState.REFUSED):
            raise ReplyNotSent(sent.value)
        return await self._park(state, draft, "confirmation")

    async def _ask_new_date(self, state: AgentState, draft: OrderDraft) -> dict:
        """The requested date passed before the Order Draft was confirmed: back to
        Collecting Details, the date cleared, and the Sender asked for a new one."""
        log.info("requested_date_passed", conversation_id=state["conversation_id"])
        await self.d.store.update_draft(
            draft.id,
            state=DraftState.COLLECTING_DETAILS,
            requested_date=None,
            confirmation_rounds=0,
        )
        entries = await self.d.directory.location_entries(draft.customer_number, draft.location_id)
        await self._ask(state, details_reply(await self._token(state), ["requested_date"], entries))
        return await self._park(state, draft, "details", details_rounds=draft.details_rounds + 1)

    async def wait(self, state: AgentState) -> dict:
        """Park until the Sender answers; resumed with {"mail_id": ...}."""
        answer = interrupt({"waiting_for": state.get("waiting_for")})
        mail_id = str(answer["mail_id"])
        draft = await self._draft(state)
        await self.d.store.update_draft(draft.id, awaiting_since=None)
        route = "interpret" if state.get("waiting_for") == "confirmation" else "extract"
        return {
            "mail_id": mail_id,
            "consumed": [*state.get("consumed", []), mail_id],
            "route": route,
        }

    async def answer_intent(self, mail, draft: OrderDraft) -> str:
        """How the agent reads the Sender's answer to the summary: the model's reading
        (definition Knowledge Entries only) of the Sender's own text, then the
        deterministic backstop: a confirmation must also read as a plain agreement
        (alc.domain.answers). The Benchmark scores exactly this (alc.benchmark.harness)."""
        text = strip_quoted(mail.body_text)
        intent = (
            await self.d.model.classify_reply(
                mail.subject,
                text,
                **await self._knowledge(mail, AppliesTo.REPLY_INTERPRETATION),
            )
            if text
            else "unclear"
        )
        return checked_intent(intent, text, draft.requested_date)

    async def interpret(self, state: AgentState) -> dict:
        """Classify the Sender's answer to the summary.

        A confirmation counts only for a summary that left (`sent`; `unconfirmed` is not
        enough), before the answer was received, and that shows the Order Draft as it is
        now. Otherwise the summary is sent (again) and the loop waits for its answer.
        """
        conversation_id, mail_id = self._ids(state)
        mail = await self.d.mails.get(mail_id)
        draft = await self._draft(state)
        intent = await self.answer_intent(mail, draft)
        log.info("confirmation_answer", conversation_id=state["conversation_id"], intent=intent)
        fingerprint = summary_fingerprint(draft)
        if intent in ("confirm", "decline") and await self._later_mail_waiting(state):
            # Mails are read in the order received; a newer one, received before this
            # answer was acted on, has the last word. Wait for it (no reply now).
            log.info("answer_superseded", conversation_id=state["conversation_id"])
            return {"route": "confirm"}
        if intent == "confirm":
            if self._date_passed(draft):
                return {"route": "confirm"}  # asks for a new date there
            if await self.d.store.summary_confirmable(
                conversation_id, fingerprint, mail.received_at
            ):
                return {"route": "finalise", "waiting_for": None}
            log.info("confirmation_without_summary", conversation_id=state["conversation_id"])
            return {"route": "confirm"}
        if intent == "decline":
            await self.d.store.update_draft(draft.id, state=DraftState.DECLINED)
            await self._reply(state, declined_reply(await self._token(state)))
            return {"route": "end", "waiting_for": None}
        if await self.d.store.mail_count(conversation_id) >= MAX_CONVERSATION_MAILS:
            return await self._hand_over(state, draft, HandOverReason.TOO_MANY_MAILS)
        if intent == "change":
            await self.d.store.update_draft(
                draft.id, state=DraftState.COLLECTING_DETAILS, confirmation_rounds=0
            )
            return {"route": "extract", "waiting_for": None}
        # Summaries of this very draft sent so far: each one after the first answered an
        # unclear answer (counted from the reply rows, so a re-run never counts twice).
        asked = await self.d.store.reply_count(
            conversation_id,
            ReplyKind.CONFIRMATION_REQUEST,
            exclude_mail=mail_id,
            summary_hash=fingerprint,
        )
        if asked <= MAX_UNCLEAR_CONFIRMATIONS:
            await self.d.store.update_draft(draft.id, confirmation_rounds=asked)
            return {"route": "confirm"}
        return await self._hand_over(state, draft, HandOverReason.CONFIRMATION_UNCLEAR)

    async def finalise(self, state: AgentState) -> dict:
        """Confirmed: record the Stubbed Outbound Requests, then tell the Sender."""
        conversation_id = uuid.UUID(state["conversation_id"])
        draft = await self._draft(state)
        token = await self._token(state)
        if self._date_passed(draft):
            # Only after a crash between the answer and here, across midnight: the
            # graph cannot go back from here, so a person takes over.
            return await self._hand_over(state, draft, HandOverReason.DATE_PASSED)
        entries = await self.d.directory.location_entries(draft.customer_number, draft.location_id)
        live = next((e for e in entries if e.service_point == draft.service_point), None)
        if live is None:
            return await self._hand_over(state, draft, HandOverReason.SERVICE_POINT_GONE)
        point = confirmed_point(draft, live)
        order = {
            "conversation_id": conversation_id,
            "thread_token": token,
            "service_point": point,
            "action": draft.action,
            "quantity": draft.quantity,
            "requested_date": draft.requested_date,
        }
        await self.d.store.record_outbound(
            draft.id, OutboundTarget.MYNATURE, OutboundMode.STUBBED, mynature_payload(**order)
        )
        if await self._known_to_zentek_connect(point):
            await self.d.store.record_outbound(
                draft.id,
                OutboundTarget.ZENTEK_CONNECT,
                OutboundMode.STUBBED,
                zentek_connect_payload(**order),
            )
        await self.d.store.update_draft(
            draft.id, state=DraftState.CONFIRMED, confirmed_at=self.d.clock(), awaiting_since=None
        )
        await self._reply(state, confirmed_reply(token))
        return {"route": "end", "waiting_for": None}

    async def _known_to_zentek_connect(self, point: DirectoryEntry) -> bool:
        """Whether the service point's last order exists in Zentek Connect (GET only)."""
        if not point.last_order_number:
            return False
        if not self.d.zentek.configured:
            reason = getattr(self.d.zentek, "not_configured_reason", None)
            if is_refusal(reason):  # a URL without https: visible, not skipped silently (B9)
                await report_refusal(self.d.status, c.ZENTEK_CONNECT, "lookup", reason)
            return False
        try:
            found = await self.d.zentek.has_order(point.last_order_number)
        except Exception as exc:
            why = f"Lookup failed ({reason_of(exc)})"
            await self.d.status.report(c.ZENTEK_CONNECT, "lookup", "degraded", why, ok=False)
            log.warning("zentek_connect_lookup_failed", error=type(exc).__name__)
            return False
        await self.d.status.report(c.ZENTEK_CONNECT, "lookup", "online", "Last lookup succeeded")
        return found


def confirmed_point(draft: OrderDraft, live: DirectoryEntry) -> DirectoryEntry:
    """The service point as the Sender confirmed it: what the summary showed comes from
    the confirmed Order Draft, not from today's directory entry. The directory's codes
    for container and waste type (numbers, AVV) are kept only while the entry still
    names the confirmed container and waste type; otherwise they are left out rather
    than sent with a name they do not belong to."""
    same_container = live.container == draft.container
    same_waste = live.waste_type == draft.waste_type
    return replace(
        live,
        customer_number=draft.customer_number,
        location_id=draft.location_id,
        location_name=draft.location_name or live.location_name,
        service_point=draft.service_point,
        container=draft.container,
        container_number=live.container_number if same_container else None,
        waste_type=draft.waste_type,
        waste_type_number=live.waste_type_number if same_waste else None,
        avv_code=live.avv_code if same_waste else None,
    )


def _route(state: AgentState) -> str:
    return state.get("route", "end")


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def _logged(name: str, step: Callable, steps: OrderDraftSteps) -> Callable:
    """Run a node and add a row to the step log: done, or parked at an interrupt."""

    async def node(state: AgentState) -> dict:
        started = datetime.now(UTC)
        # Model calls and knowledge use inside the step are recorded under this key.
        key = uuid.uuid4()
        with attributed(
            conversation_id=_uuid(state.get("conversation_id")),
            inbound_mail_id=_uuid(state.get("mail_id")),
            agent_step_key=key,
        ):
            draft = await steps.d.store.draft(uuid.UUID(state["conversation_id"]))
            if draft.state in FINAL_STATES:
                # No final Draft State is ever left: only the node that ended the draft
                # may run again, and then only to send its last reply.
                if not ended_by(name, draft):
                    raise DraftEnded(draft.state.value)
                out = await steps.finish(name, state, draft)
                await _record_step(steps, state, name, started, "done", "end", key)
                return out
            try:
                out = await step(state)
            except GraphInterrupt:
                await _record_step(steps, state, name, started, "parked", None, key)
                raise
        await _record_step(steps, state, name, started, "done", out.get("route"), key)
        return out

    node.__name__ = name
    return node


async def _record_step(
    steps: OrderDraftSteps,
    state: AgentState,
    name: str,
    started: datetime,
    outcome: str,
    route: str | None,
    key: uuid.UUID | None = None,
) -> None:
    """Best effort: the Agent page is an observer; a failed write never stops the loop."""
    try:
        conversation_id = uuid.UUID(state["conversation_id"])
        draft = await steps.d.store.draft(conversation_id)
        nxt = draft.state.value if route == "end" else route
        await steps.d.store.record_step(
            conversation_id,
            run_id=RUN_ID.get() or uuid.uuid4(),
            node=name,
            outcome=outcome,
            next=nxt,
            trigger=RUN_TRIGGER.get(),
            started_at=started,
            finished_at=datetime.now(UTC),
            draft=draft_snapshot(draft),
            step_key=key,
        )
    except Exception as exc:
        log.warning("agent_step_not_recorded", node=name, error=type(exc).__name__)


def build_graph(steps: OrderDraftSteps, checkpointer):
    g = StateGraph(AgentState)
    for name in STEPS:
        g.add_node(name, _logged(name, getattr(steps, name), steps))
    g.add_edge(START, "extract")
    g.add_conditional_edges("extract", _route, {"resolve": "resolve", "collect": "collect"})
    g.add_conditional_edges("resolve", _route, {"collect": "collect", "wait": "wait", "end": END})
    g.add_conditional_edges("collect", _route, {"confirm": "confirm", "wait": "wait", "end": END})
    g.add_conditional_edges("confirm", _route, {"wait": "wait"})
    g.add_conditional_edges("wait", _route, {"extract": "extract", "interpret": "interpret"})
    g.add_conditional_edges(
        "interpret",
        _route,
        {"finalise": "finalise", "extract": "extract", "confirm": "confirm", "end": END},
    )
    g.add_conditional_edges("finalise", _route, {"end": END})
    return g.compile(checkpointer=checkpointer)
