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

import uuid
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypedDict

from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from alc.adapters.sendgrid import OutgoingReply
from alc.directory_refresh import reason_of
from alc.domain.directory import (
    Candidate,
    DirectoryEntry,
    decide_resolution,
    entries_from_rows,
    group_by_location,
)
from alc.domain.orders import (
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
)
from alc.domain.outbound import mynature_payload, zentek_connect_payload
from alc.domain.replies import (
    ReplyDraft,
    clarification_reply,
    confirmation_request_reply,
    confirmed_reply,
    declined_reply,
    details_reply,
    handed_over_reply,
)
from alc.logging import get_logger
from alc.status import components as c

log = get_logger(__name__)

MAX_DETAILS_ROUNDS = 3  # details replies before the Order Draft is Handed to Human
MAX_CLARIFICATIONS = 1  # clarification replies in Customer Resolution
MAX_UNCLEAR_CONFIRMATIONS = 1  # times the summary is sent again after an unclear answer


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
        "Parked until the Sender answers; the next mail in the Conversation resumes here.",
        waits=True,
    ),
    "interpret": StepInfo(
        "Read the answer",
        "Understands the answer to the summary: confirm, decline, change or unclear.",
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
    ("interpret", "confirm"): "unclear: asks again",
    ("interpret", DraftState.DECLINED.value): "declined",
    ("interpret", DraftState.HANDED_TO_HUMAN.value): "unclear twice",
    ("finalise", DraftState.CONFIRMED.value): "recorded",
    ("finalise", DraftState.HANDED_TO_HUMAN.value): "service point gone",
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


class OrderDraftSteps:
    """The graph's nodes. Each returns a partial state with the next `route`."""

    def __init__(self, deps: AgentDeps) -> None:
        self.d = deps

    # --- helpers ---------------------------------------------------------------------

    @staticmethod
    def _ids(state: AgentState) -> tuple[uuid.UUID, uuid.UUID]:
        return uuid.UUID(state["conversation_id"]), uuid.UUID(state["mail_id"])

    async def _reply(self, state: AgentState, draft: ReplyDraft) -> None:
        """Send one Agent Reply answering the current mail, at most once per kind.

        The reply is recorded as `sending` before it is handed to the provider and gets
        its outcome afterwards. A retry that finds it still `sending` (the worker
        stopped in between) cannot know whether it left, so it is never sent again: it
        is marked unconfirmed and the loop carries on.
        """
        conversation_id, mail_id = self._ids(state)
        kind = ReplyKind(draft.kind)
        existing = await self.d.store.reply_for(mail_id, kind)
        if existing is not None:
            if existing.state == ReplyState.SENDING:
                await self.d.store.mark_reply_unconfirmed(existing.id)
                log.warning(
                    "agent_reply_unconfirmed", conversation_id=str(conversation_id), kind=kind.value
                )
            else:
                log.info(
                    "agent_reply_exists", conversation_id=str(conversation_id), kind=kind.value
                )
            return
        intended = await self.d.store.sender_address(conversation_id)
        row = await self.d.store.record_reply(
            conversation_id,
            mail_id,
            kind,
            state=ReplyState.SENDING,
            intended_recipient=intended,
            actual_recipient=None,
            subject=draft.subject,
            body_text=draft.body,
            provider_message_id=None,
        )
        if row is None:  # recorded meanwhile by another run
            return
        result = await self.d.sender.send(OutgoingReply(intended, draft.subject, draft.body))
        await self.d.store.finish_reply(
            row.id,
            state=ReplyState(result.state),
            actual_recipient=result.actual_recipient,
            subject=result.subject,
            body_text=result.body_text,
            provider_message_id=result.provider_message_id,
        )
        log.info(
            "agent_reply",
            conversation_id=str(conversation_id),
            kind=kind.value,
            state=result.state,
        )

    async def _token(self, state: AgentState) -> str:
        conversation = await self.d.store.get(uuid.UUID(state["conversation_id"]))
        return conversation.thread_token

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

    # --- nodes -----------------------------------------------------------------------

    async def extract(self, state: AgentState) -> dict:
        mail = await self.d.mails.get(uuid.UUID(state["mail_id"]))
        new = await self.d.model.extract(mail.subject, mail.body_text, mail.received_at)
        hints = merge_hints(Hints.from_dict(state.get("hints")), new)
        draft = await self._draft(state)
        resolved = draft.customer_number is not None and draft.location_id is not None
        return {"hints": hints.to_dict(), "route": "collect" if resolved else "resolve"}

    async def _cited_candidates(self, hints: Hints) -> list[Candidate]:
        """Customer and Location of the orders the Sender cites (live lookup)."""
        entries: list[DirectoryEntry] = []
        for number in hints.cited_orders:
            try:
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

    async def resolve(self, state: AgentState) -> dict:
        """Customer Resolution (ADR-0003)."""
        hints = Hints.from_dict(state.get("hints"))
        draft = await self._draft(state)
        chosen: Candidate | None = None
        cited = await self._cited_candidates(hints)
        if len(cited) == 1:
            chosen = cited[0]
        else:
            candidates = cited or await self.d.directory.search(
                company=hints.company,
                street=hints.street,
                postcode=hints.postcode,
                city=hints.city,
                free_text=hints.site_name,
            )
            decision = decide_resolution(candidates)
            chosen = decision.resolved
            if chosen is None and decision.needs_tie_break:
                pick = await self.d.model.choose_candidate(hints, decision.needs_tie_break)
                if pick is not None:
                    chosen = decision.needs_tie_break[pick]
            log.info(
                "customer_resolution",
                conversation_id=state["conversation_id"],
                candidates=len(candidates),
                resolved=chosen is not None,
            )
        found = {"candidates": 1 if len(cited) == 1 else len(candidates)}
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
        if draft.clarification_attempts < MAX_CLARIFICATIONS:
            await self._reply(state, clarification_reply(await self._token(state)))
            parked = await self._park(
                state,
                draft,
                "clarification",
                clarification_attempts=draft.clarification_attempts + 1,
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
        missing = missing_details(
            details["service_point"], details["action"], details["requested_date"]
        )
        if not missing:
            await self.d.store.update_draft(
                draft.id, state=DraftState.AWAITING_CONFIRMATION, notes=hints.notes, **details
            )
            return {"route": "confirm"}
        if draft.details_rounds >= MAX_DETAILS_ROUNDS:
            return await self._hand_over(state, draft, HandOverReason.DETAILS_INCOMPLETE)
        known = {k: v for k, v in details.items() if v is not None}
        await self.d.store.update_draft(draft.id, state=DraftState.COLLECTING_DETAILS, **known)
        token = await self._token(state)
        await self._reply(state, details_reply(token, missing, entries))
        return await self._park(state, draft, "details", details_rounds=draft.details_rounds + 1)

    async def confirm(self, state: AgentState) -> dict:
        """Send the German summary and wait for the Sender's confirmation."""
        draft = await self._draft(state)
        location = ", ".join(p for p in (draft.location_name, draft.location_address) if p)
        await self._reply(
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
        )
        return await self._park(state, draft, "confirmation")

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

    async def interpret(self, state: AgentState) -> dict:
        """Classify the Sender's answer to the summary."""
        mail = await self.d.mails.get(uuid.UUID(state["mail_id"]))
        intent = await self.d.model.classify_reply(mail.subject, mail.body_text)
        draft = await self._draft(state)
        log.info("confirmation_answer", conversation_id=state["conversation_id"], intent=intent)
        if intent == "confirm":
            return {"route": "finalise", "waiting_for": None}
        if intent == "decline":
            await self.d.store.update_draft(draft.id, state=DraftState.DECLINED)
            await self._reply(state, declined_reply(await self._token(state)))
            return {"route": "end", "waiting_for": None}
        if intent == "change":
            await self.d.store.update_draft(
                draft.id, state=DraftState.COLLECTING_DETAILS, confirmation_rounds=0
            )
            return {"route": "extract", "waiting_for": None}
        if draft.confirmation_rounds < MAX_UNCLEAR_CONFIRMATIONS:
            await self.d.store.update_draft(
                draft.id, confirmation_rounds=draft.confirmation_rounds + 1
            )
            return {"route": "confirm"}
        return await self._hand_over(state, draft, HandOverReason.CONFIRMATION_UNCLEAR)

    async def finalise(self, state: AgentState) -> dict:
        """Confirmed: record the Stubbed Outbound Requests, then tell the Sender."""
        conversation_id = uuid.UUID(state["conversation_id"])
        draft = await self._draft(state)
        token = await self._token(state)
        entries = await self.d.directory.location_entries(draft.customer_number, draft.location_id)
        point = next((e for e in entries if e.service_point == draft.service_point), None)
        if point is None:
            return await self._hand_over(state, draft, HandOverReason.SERVICE_POINT_GONE)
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
        if not point.last_order_number or not self.d.zentek.configured:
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


def _route(state: AgentState) -> str:
    return state.get("route", "end")


def _logged(name: str, step: Callable, steps: OrderDraftSteps) -> Callable:
    """Run a node and add a row to the step log: done, or parked at an interrupt."""

    async def node(state: AgentState) -> dict:
        started = datetime.now(UTC)
        try:
            out = await step(state)
        except GraphInterrupt:
            await _record_step(steps, state, name, started, "parked", None)
            raise
        await _record_step(steps, state, name, started, "done", out.get("route"))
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
