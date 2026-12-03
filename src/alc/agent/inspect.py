"""What the Agent page shows: where Conversations are in the Order Draft loop, and how one
Conversation's run went, step by step.

A run is built from the LangGraph checkpoint history (`aget_state_history`: which node
ran when, and how the graph state changed) and the step log (agent_step rows: what
triggered each run and the Order Draft's structured fields after each step). Either
alone is enough for a timeline; with neither (a purged Conversation's checkpoints, or
one from before the step log) the page says so.

The scheduler's timer pass (alc.timers) adds its own step log rows on the waiting step
(trigger "timer"): a reminder or the summary sent again on day 3, and Stalled on day 7.
They are shown as markers on that step, not as steps of their own, together with the
"Skip time" developer tool's simulated jumps and the stalled draft's Salesforce Case
(`events`, read by the step log reader).

A value reaches the page only when it is one of the Order Draft's resolved values taken
from the Location directory (Customer, Location, service point, its container and waste
type) or comes from a fixed vocabulary (Draft State, the action list, dates, numbers,
counters). Anything the extraction took from mail as free text (company, address, site
name, container, waste type, notes, an action or date that is not one, any other string
hint), mail text and reply bodies are shown as "hidden" with their length at most
(checklist A1, A7).
"""

from __future__ import annotations

import itertools
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from langgraph.graph import START

from alc.agent.graph import STEPS
from alc.domain.orders import (
    ACTION_NAMES,
    FINAL_STATES,
    DraftState,
    OutboundMode,
    OutboundState,
    hand_over_words,
)
from alc.logging import get_logger

log = get_logger(__name__)

# Where a hand-over happened, for Order Drafts handed over before the reason was recorded.
INFERRED_REASONS = {
    "resolve": "customer_unclear",
    "collect": "details_incomplete",
    "interpret": "confirmation_unclear",
    "finalise": "service_point_gone",
}

TRIGGERS = {
    "new_mail": "New Inbound Mail",
    "sender_reply": "Sender reply",
    "simulated_reply": "Sender reply (simulated)",
    "retry": "Retry: re-queued by the scheduler or the queue",
    "timer": "Timer: the scheduler's pass",
    "unknown": "Unknown",
}

WAITING_FOR = {
    "clarification": "the Sender to clarify the Customer",
    "details": "the missing details",
    "confirmation": "the Sender's confirmation",
}

# Order Draft fields in the step log, in the order they are shown.
DRAFT_FIELDS = (
    ("state", "Draft State"),
    ("customer", "Customer"),
    ("location", "Location"),
    ("service_point", "Service point"),
    ("action", "Action"),
    ("container", "Container"),
    ("waste_type", "Waste type"),
    ("quantity", "Quantity"),
    ("requested_date", "Requested date"),
    ("clarification_attempts", "Clarifications asked"),
    ("details_rounds", "Detail requests sent"),
    ("confirmation_rounds", "Summary sent again"),
    ("handed_over_reason", "Hand-over reason"),
    ("notes_length", "Notes"),
)
# Extracted hints: shown when the value is from a fixed vocabulary (an action from the
# list, a date, a number), else only by length; free text from the mail always by length.
HINTS_SHOWN = (
    ("action", "Extracted action"),
    ("quantity", "Extracted quantity"),
    ("requested_date", "Extracted date"),
)
HINTS_HIDDEN = (
    ("company", "Extracted company"),
    ("street", "Extracted street"),
    ("postcode", "Extracted postcode"),
    ("city", "Extracted city"),
    ("site_name", "Extracted site name"),
    ("container", "Extracted container"),
    ("waste_type", "Extracted waste type"),
    ("notes", "Extracted notes"),
)


@dataclass(frozen=True)
class StepRecord:
    """One agent_step row."""

    conversation_id: uuid.UUID
    run_id: uuid.UUID
    node: str
    outcome: str  # done | parked | reminded | summary_resent (the last two: timer pass)
    next: str | None
    trigger: str
    started_at: datetime
    finished_at: datetime
    draft: dict[str, Any]
    id: int = 0
    step_key: uuid.UUID | None = None  # links llm_usage and knowledge_use rows


@dataclass(frozen=True)
class ConversationRef:
    id: uuid.UUID
    thread_token: str
    state: DraftState
    last_activity_at: datetime
    handed_over_reason: str | None = None
    awaiting_since: datetime | None = None


@dataclass(frozen=True)
class Change:
    field: str
    old: str | None
    new: str | None


@dataclass(frozen=True)
class RunEvent:
    """A marker on a step: something the timer pass, the developer tools or the Salesforce
    Case did while the agent waited. `tone`: neutral | green | amber | red."""

    at: datetime
    kind: str  # reminded | summary_resent | stalled | time_skipped | case
    label: str
    simulated: bool = False
    tone: str = "neutral"
    days: float = 0  # a "Skip time" jump's days (added to the shown waiting time)


REPLY_KINDS = {
    "clarification": "asks which Customer is meant",
    "details": "asks for the missing details",
    "confirmation_request": "the summary, asking for a confirmation",
    "confirmed": "the confirmation",
    "declined": "confirms that nothing is ordered",
    "handed_over": "says that a person takes over",
    "reminder": "a reminder",
    "summary_resent": "the summary again",
}
REPLY_STATES = {
    "sending": ("being sent", "blue"),
    "sent": ("sent", "green"),
    "refused": ("not sent: refused by the allowlist", "amber"),
    "failed": ("not sent: the mail provider failed", "red"),
    "unconfirmed": ("handed over, not confirmed sent", "amber"),
}
# Replies of the timer pass are shown as markers on the waiting step (RunEvent).
_TIMER_REPLIES = {"reminder", "summary_resent"}


@dataclass(frozen=True)
class ReplySent:
    """An Agent Reply made in a step: its kind and send state in plain words, never its
    text or recipient."""

    at: datetime
    kind: str
    state: str

    @property
    def words(self) -> str:
        return REPLY_KINDS.get(self.kind, "an Agent Reply")

    @property
    def state_words(self) -> str:
        return REPLY_STATES.get(self.state, ("state unknown", "sand"))[0]

    @property
    def tone(self) -> str:
        return REPLY_STATES.get(self.state, ("", "sand"))[1]


@dataclass(frozen=True)
class TimelineStep:
    node: str
    label: str
    at: datetime
    duration: timedelta | None
    trigger: str | None  # shown where a run starts
    changes: tuple[Change, ...] = ()
    waited: timedelta | None = None  # how long the agent was parked here
    waiting_now: bool = False
    in_progress: bool = False
    next: str | None = None
    step_key: uuid.UUID | None = None
    cost: StepUsage | None = None  # language-model calls made in this step
    knowledge: tuple[KnowledgeUsed, ...] = ()  # entries given to those calls
    events: tuple[RunEvent, ...] = ()  # markers while waiting here
    gap: bool = False  # the step ran (checkpoints) but its step log row is missing
    replies: tuple[ReplySent, ...] = ()  # Agent Replies made in this step


@dataclass(frozen=True)
class StepUsage:
    tokens: int
    cost_usd: Decimal
    calls: int
    unpriced_calls: int = 0


@dataclass(frozen=True)
class KnowledgeUsed:
    title: str
    version: int


@dataclass(frozen=True)
class AgentRun:
    conversation: ConversationRef
    steps: tuple[TimelineStep, ...]
    path: tuple[tuple[str, str], ...]  # transitions taken, in order
    visited: frozenset[str]
    current: str
    source: str  # "checkpoints" | "step log" | "none"
    hand_over: str | None = None  # the reason in plain words
    total_cost: StepUsage | None = None  # every model call for the Conversation
    history_cut: bool = False  # over HISTORY_LIMIT checkpoints: the oldest are not shown

    @property
    def final(self) -> bool:
        """The Conversation ended: nothing will change, so the page stops polling."""
        return self.conversation.state in FINAL_STATES

    @property
    def key(self) -> str:
        return f"{self.current}:{len(self.steps)}:{self.steps[-1].next if self.steps else ''}"


@dataclass(frozen=True)
class Activity:
    """How many Conversations are at each node or end state right now."""

    counts: dict[str, int] = field(default_factory=dict)

    @property
    def waiting(self) -> int:
        return self.counts.get("wait", 0)

    @property
    def active(self) -> int:
        return sum(n for k, n in self.counts.items() if k not in _END_KEYS)


_END_KEYS = {s.value for s in (*FINAL_STATES, DraftState.STALLED)}


# A step log row belongs to the checkpoint step it started within: after the checkpoint
# that scheduled the node and before the next one (the node writes both in one process).
# Checkpoints read for one run; a Conversation is capped at a dozen mails, so this is
# far above a real run and only bounds a pathological one.
HISTORY_LIMIT = 500

_WAITING_OUTCOMES = {"parked", "reminded", "summary_resent"}
TIMER_TRIGGER = "timer"


def position(conversation: ConversationRef, last: StepRecord | None) -> str:
    """The node a Conversation is at (or the end state it reached)."""
    if conversation.state in FINAL_STATES or conversation.state == DraftState.STALLED:
        return conversation.state.value
    if last is None:
        return "wait" if conversation.awaiting_since else "extract"
    if last.outcome in _WAITING_OUTCOMES:
        return "wait"
    return last.next or "extract"


# --- showing values -------------------------------------------------------------------


_COUNTERS = {"clarification_attempts", "details_rounds", "confirmation_rounds"}


def _day(value: Any) -> str | None:
    """A date as dd.mm.yyyy; anything that is not a date only by its length."""
    if value in (None, ""):
        return None
    text = str(value)
    try:
        day = date.fromisoformat(text)
    except ValueError:
        try:
            day = datetime.fromisoformat(text).date()
        except ValueError:
            return _hidden(value)
    return day.strftime("%d.%m.%Y")


def _action(value: Any) -> str | None:
    """An action from the fixed list in plain words; anything else only by its length."""
    if value in (None, ""):
        return None
    return (
        ACTION_NAMES[value] if isinstance(value, str) and value in ACTION_NAMES else _hidden(value)
    )


def _number(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return _hidden(value)


_FIXED = {"action": _action, "requested_date": _day, "quantity": _number}


def _draft_value(name: str, snap: dict[str, Any]) -> str | None:
    if name == "customer":
        if not snap.get("customer_number"):
            return None
        return f"{snap.get('customer_name') or ''} ({snap['customer_number']})".strip()
    if name == "location":
        parts = [snap.get("location_name"), snap.get("location_address")]
        return ", ".join(p for p in parts if p) or None
    value = snap.get(name)
    if value in (None, "") or (name in _COUNTERS and not value):
        return None
    if name in _FIXED:
        return _FIXED[name](value)
    if name in _COUNTERS:
        return _number(value)
    if name == "handed_over_reason":
        return hand_over_words(value)
    if name == "notes_length":
        return f"hidden ({value} characters)" if value else None
    return str(value)


def draft_changes(before: dict[str, Any] | None, after: dict[str, Any]) -> list[Change]:
    out = []
    for name, label in DRAFT_FIELDS:
        old = _draft_value(name, before) if before else None
        new = _draft_value(name, after)
        if old != new:
            out.append(Change(label, old, new))
    return out


def _hidden(value: Any) -> str | None:
    return f"hidden ({len(str(value))} characters)" if value not in (None, "") else None


def state_changes(before: dict[str, Any], after: dict[str, Any]) -> list[Change]:
    """Changes in the graph state, without mail text."""
    out = []
    old_h, new_h = before.get("hints") or {}, after.get("hints") or {}
    for name, label in HINTS_SHOWN:
        old, new = _FIXED[name](old_h.get(name)), _FIXED[name](new_h.get(name))
        if old != new:
            out.append(Change(label, old, new))
    for name, label in HINTS_HIDDEN:
        if old_h.get(name) != new_h.get(name):
            out.append(Change(label, _hidden(old_h.get(name)), _hidden(new_h.get(name))))
    old_n, new_n = len(old_h.get("order_numbers") or []), len(new_h.get("order_numbers") or [])
    if old_n != new_n:
        out.append(Change("Cited order numbers", str(old_n), str(new_n)))
    if before.get("candidates") != after.get("candidates") and "candidates" in after:
        found = _s(before.get("candidates")), _s(after["candidates"])
        out.append(Change("Candidates found", *found))
    if before.get("waiting_for") != after.get("waiting_for"):
        out.append(
            Change(
                "Waiting for",
                WAITING_FOR.get(before.get("waiting_for") or "", None),
                WAITING_FOR.get(after.get("waiting_for") or "", None),
            )
        )
    if before.get("mail_id") != after.get("mail_id") and after.get("mail_id"):
        out.append(Change("Answering", None, "a new Inbound Mail (mail text hidden)"))
    if len(before.get("consumed") or []) != len(after.get("consumed") or []):
        out.append(
            Change(
                "Mails taken in",
                _s(len(before.get("consumed") or [])) if before else None,
                _s(len(after.get("consumed") or [])),
            )
        )
    return out


def _s(value: Any) -> str | None:
    return None if value in (None, "") else str(value)


def _when(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


# --- building a run --------------------------------------------------------------------


def build_run(
    conversation: ConversationRef,
    history: list[Any],
    records: list[StepRecord],
    now: datetime,
    events: Sequence[RunEvent] = (),
) -> AgentRun:
    """`history`: checkpoint snapshots oldest first; `records`: step log rows in order;
    `events`: markers from outside the step log (Skip time, the Salesforce Case)."""
    timer = [r for r in records if r.trigger == TIMER_TRIGGER]
    last_any = records[-1] if records else None
    records = [r for r in records if r.trigger != TIMER_TRIGGER]
    done = [r for r in records if r.outcome == "done"]
    steps: list[TimelineStep] = []
    nodes: list[str] = []
    if history:
        source = "checkpoints"
        matched = 0
        prev_draft: dict[str, Any] | None = None
        prev_run = None
        for i, snap in enumerate(history):
            if not snap.next or snap.next[0] == START:
                continue
            node = snap.next[0]
            after = history[i + 1] if i + 1 < len(history) else None
            at = _when(snap.created_at)
            # The step log row of this step started between this checkpoint and the next
            # one; a missing row leaves a visible gap instead of shifting later rows.
            record = None
            lo = at
            hi = _when(after.created_at) if after is not None else None
            for j in range(matched, len(done)):
                if hi is not None and done[j].started_at > hi:
                    break
                if done[j].node == node and done[j].started_at >= lo:
                    record, matched = done[j], j + 1
                    break
            trigger = None
            if record is not None and record.run_id != prev_run:
                trigger = TRIGGERS.get(record.trigger, record.trigger)
                prev_run = record.run_id
            elif record is None and not steps:
                trigger = TRIGGERS["new_mail"]
            elif record is None and node == "wait" and after is not None:
                trigger = TRIGGERS["sender_reply"]  # the reply that ended the wait
            nodes.append(node)
            if after is None:
                waiting = node == "wait" and bool(snap.interrupts)
                steps.append(
                    TimelineStep(
                        node,
                        _label(node),
                        at,
                        None,
                        trigger,
                        waited=now - at if waiting else None,
                        waiting_now=waiting,
                        in_progress=not waiting,
                    )
                )
                continue
            changes = []
            if record is not None:
                changes += draft_changes(prev_draft, record.draft)
                prev_draft = record.draft
            changes += state_changes(snap.values or {}, after.values or {})
            duration = _when(after.created_at) - at
            nxt = (after.next[0] if after.next else None) or (
                record.next if record is not None else None
            )
            if nxt is None and conversation.state in FINAL_STATES:
                nxt = conversation.state.value
            steps.append(
                TimelineStep(
                    node,
                    _label(node),
                    at,
                    duration,
                    trigger,
                    tuple(changes),
                    waited=duration if node == "wait" else None,
                    next=nxt,
                    step_key=record.step_key if record is not None else None,
                    gap=record is None and bool(done),
                )
            )
    elif records:
        source = "step log"
        prev_draft = None
        prev_run = None
        parked: StepRecord | None = None
        for r in records:
            trigger = None
            if r.run_id != prev_run:
                trigger, prev_run = TRIGGERS.get(r.trigger, r.trigger), r.run_id
            if r.outcome == "parked":
                parked = r
                continue
            waited = r.started_at - parked.started_at if parked and r.node == "wait" else None
            at = parked.started_at if waited is not None and parked else r.started_at
            parked = None
            nodes.append(r.node)
            steps.append(
                TimelineStep(
                    r.node,
                    _label(r.node),
                    at,
                    r.finished_at - at,
                    trigger,
                    tuple(draft_changes(prev_draft, r.draft)),
                    waited=waited,
                    next=r.next,
                    step_key=r.step_key,
                )
            )
            prev_draft = r.draft
        if parked is not None:
            nodes.append("wait")
            steps.append(
                TimelineStep(
                    "wait",
                    _label("wait"),
                    parked.started_at,
                    None,
                    None,
                    waited=now - parked.started_at,
                    waiting_now=True,
                )
            )
    else:
        source = "none"

    ended = conversation.state in FINAL_STATES or conversation.state == DraftState.STALLED
    stall = next((r for r in timer if r.next == DraftState.STALLED.value), None)
    if conversation.state == DraftState.STALLED:
        steps = _stalled(steps, stall)
    marks = [m for m in (_timer_event(r) for r in timer) if m is not None]
    steps = _with_events(steps, [*marks, *events])

    current = position(conversation, last_any)
    if source == "checkpoints" and steps and not ended:
        current = "wait" if steps[-1].waiting_now else steps[-1].node
    sequence = [START, *nodes] if nodes else []
    if sequence and ended:
        sequence.append(conversation.state.value)
    path = tuple(dict.fromkeys(itertools.pairwise(sequence)))
    hand_over = None
    if conversation.state == DraftState.HANDED_TO_HUMAN:
        hand_over = hand_over_words(conversation.handed_over_reason)
        guess = INFERRED_REASONS.get(nodes[-1]) if nodes else None
        if conversation.handed_over_reason is None and guess is not None:
            hand_over = f"{hand_over_words(guess)} (from the path; not recorded)"
    return AgentRun(
        conversation,
        tuple(steps),
        path,
        frozenset(sequence),
        current,
        source,
        hand_over,
    )


def _stalled(steps: list[TimelineStep], stall: StepRecord | None) -> list[TimelineStep]:
    """The last wait ended in Stalled (the timer pass), not in an answer."""
    if not steps or steps[-1].node != "wait":
        return steps
    last = steps[-1]
    waited = (stall.started_at - last.at) if stall is not None else last.waited
    if waited is not None and waited < timedelta(0):
        waited = None  # clocks that disagree (checkpoints vs. a test or skipped clock)
    return [
        *steps[:-1],
        replace(
            last,
            duration=waited,
            waited=waited,
            waiting_now=False,
            in_progress=False,
            next=DraftState.STALLED.value,
        ),
    ]


def _with_events(steps: list[TimelineStep], events: list[RunEvent]) -> list[TimelineStep]:
    """Each marker goes on the last wait step that began before it (else the first)."""
    waits = [i for i, s in enumerate(steps) if s.node == "wait"]
    if not waits or not events:
        return steps
    out = list(steps)
    for event in sorted(events, key=lambda e: e.at):
        target = waits[0]
        for i in waits:
            if steps[i].at <= event.at:
                target = i
        out[target] = replace(out[target], events=(*out[target].events, event))
    return out


def with_replies(steps: Sequence[TimelineStep], replies: Sequence[ReplySent]) -> list:
    """Each Agent Reply goes on the last step that began before it and is not a waiting
    step (the step that parked sent it); the timer pass's replies are markers already."""
    out = list(steps)
    acting = [i for i, s in enumerate(out) if s.node != "wait"]
    if not acting:
        return out
    for reply in sorted(replies, key=lambda r: r.at):
        if reply.kind in _TIMER_REPLIES:
            continue
        target = acting[0]
        for i in acting:
            if out[i].at <= reply.at:
                target = i
        out[target] = replace(out[target], replies=(*out[target].replies, reply))
    return out


_REPLY_WORDS = {
    "sending": ("handed over, not confirmed sent", "amber"),
    "unconfirmed": ("handed over, not confirmed sent", "amber"),
    "failed": ("not sent: the mail provider failed", "red"),
    "refused": ("not sent: refused by the allowlist", "amber"),
}


def _timer_event(r: StepRecord) -> RunEvent | None:
    if r.next == DraftState.STALLED.value:
        return RunEvent(r.started_at, "stalled", "Stalled: the Sender did not answer", tone="amber")
    if r.outcome not in ("reminded", "summary_resent"):
        return None
    what = "Reminder" if r.outcome == "reminded" else "Summary"
    state = r.draft.get("timer_reply") or "sent"
    if state in _REPLY_WORDS:
        words, tone = _REPLY_WORDS[state]
        return RunEvent(r.started_at, r.outcome, f"{what} {words}", tone=tone)
    sent = "Reminder sent to the Sender" if what == "Reminder" else "Summary sent again"
    return RunEvent(r.started_at, r.outcome, sent)


def skip_event(at: datetime, days: Any) -> RunEvent:
    """A "Skip time" developer tool use: simulated, never real waiting."""
    try:
        amount = float(days)
    except (TypeError, ValueError):
        amount = 0
    label = f"Skipped {days} days (simulated)"
    return RunEvent(at, "time_skipped", label, simulated=True, tone="amber", days=amount)


def case_event(
    at: datetime,
    *,
    mode: OutboundMode,
    state: OutboundState,
    external_id: str | None,
    attempts: int,
    last_error: str | None,
    next_attempt_at: datetime | None,
) -> RunEvent:
    """The stalled draft's Salesforce Case, in plain words (ADR-0004)."""
    if mode == OutboundMode.STUBBED:
        return RunEvent(at, "case", "Salesforce Case recorded (Stubbed, not sent)")
    if state == OutboundState.SENT:
        return RunEvent(at, "case", f"Salesforce Case created: {external_id}", tone="green")
    if state == OutboundState.UNCONFIRMED:
        label = "Salesforce Case handed over, not confirmed: check in Salesforce"
        return RunEvent(at, "case", label, tone="amber")
    if state == OutboundState.FAILED:
        why = f" ({last_error})" if last_error else ""
        if next_attempt_at is None:
            tries = f"{attempts} attempt{'s' if attempts != 1 else ''}"
            return RunEvent(
                at, "case", f"Salesforce Case failed after {tries}{why}: check by hand", tone="red"
            )
        label = f"Salesforce Case failed{why}: tried again from {next_attempt_at:%d.%m. %H:%M}"
        return RunEvent(at, "case", label, tone="amber")
    return RunEvent(at, "case", "Salesforce Case being created")


def _label(node: str) -> str:
    info = STEPS.get(node)
    return info.label if info else node


# --- the inspector the web app uses ----------------------------------------------------


def thread_config(conversation_id: uuid.UUID) -> dict:
    return {"configurable": {"thread_id": str(conversation_id)}}


class AgentInspector:
    """Reads the step log (db.agent_steps.SqlAgentLog) and, when a checkpointer is
    available, the compiled graph's checkpoint history."""

    def __init__(self, log, graph=None, clock=lambda: datetime.now(UTC)) -> None:
        self._log = log
        self._graph = graph
        self._clock = clock

    async def activity(self) -> Activity:
        counts: dict[str, int] = dict(await self._log.end_state_counts())
        for conversation, last in await self._log.active():
            key = position(conversation, last)
            counts[key] = counts.get(key, 0) + 1
        return Activity(counts)

    async def moves(
        self, since: datetime, conversation_id: uuid.UUID | None = None
    ) -> list[tuple[str, str]]:
        """Transitions Conversations took since `since` (for travelling dots), oldest
        first; only one Conversation's when `conversation_id` is given."""
        return [
            (r.node, r.next)
            for r in await self._log.finished_since(since)
            if r.next and (conversation_id is None or r.conversation_id == conversation_id)
        ]

    async def recent(self, limit: int = 20) -> list[ConversationRef]:
        return await self._log.recent(limit)

    async def run(self, conversation_id: uuid.UUID) -> AgentRun | None:
        conversation = await self._log.conversation(conversation_id)
        if conversation is None:
            return None
        records = await self._log.steps(conversation_id)
        history: list[Any] = []
        if self._graph is not None:
            try:
                async for snap in self._graph.aget_state_history(
                    thread_config(conversation_id), limit=HISTORY_LIMIT + 1
                ):
                    history.append(snap)
            except Exception:  # the checkpoints are optional for this page
                history = []
        cut = len(history) > HISTORY_LIMIT
        history = history[:HISTORY_LIMIT]  # newest first: the oldest are dropped
        history.reverse()
        try:
            events = await self._log.events(conversation_id)
        except Exception as exc:  # markers are optional for this page
            log.warning("agent_run_events_unavailable", error=type(exc).__name__)
            events = []
        run = build_run(conversation, history, records, self._clock(), events)
        run = replace(run, history_cut=cut)
        reader = getattr(self._log, "replies", None)
        if reader is not None:
            try:
                run = replace(
                    run, steps=tuple(with_replies(run.steps, await reader(conversation_id)))
                )
            except Exception as exc:  # the replies are optional for this page
                log.warning("agent_run_replies_unavailable", error=type(exc).__name__)
        return await self._with_usage(run)

    async def _with_usage(self, run: AgentRun) -> AgentRun:
        """Tokens, cost and Knowledge Entries per step, from llm_usage and knowledge_use
        (matched by step key); the page still shows the run when they cannot be read."""
        conversation_id = run.conversation.id
        try:
            costs, total = await self._log.step_usage(conversation_id)
            used = await self._log.step_knowledge(conversation_id)
        except Exception as exc:
            log.warning("agent_run_usage_unavailable", error=type(exc).__name__)
            return run
        steps = tuple(
            replace(
                step,
                cost=costs.get(step.step_key),
                knowledge=tuple(used.get(step.step_key, ())),
            )
            if step.step_key is not None
            else step
            for step in run.steps
        )
        return replace(run, steps=steps, total_cost=total if total.calls else None)
