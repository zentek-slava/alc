"""The Agent pages as scenes (docs/ui-guidelines.md "Illustration system").

`agent_map` turns the compiled LangGraph into the objects and lines of an isometric map:
every node, every transition and every end state of the compiled graph is on it, plus the
scheduler's timer transitions (alc.agent.graph.TIMER_TRANSITIONS). Places and routes are
hand-drawn (`POSITIONS`, `ROUTES`); a node or transition added to the graph without one
still appears (a spare place, a plain corner route) and fails tests/test_agent_page.py.

`overview_document` is the map with how many Conversations are at each step right now;
`run_document` is one Conversation's run as a step-through, one step per entry of
`alc.agent.inspect.AgentRun.steps`.

Only what `alc.agent.inspect` already cleared reaches a document: resolved directory
values, fixed vocabularies, numbers, times. Mail text, reply text and anything the
extraction took from a mail as free text are never passed in.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from langgraph.graph import END, START

from alc.agent.graph import END_STATES, STEPS, TIMER_TRANSITIONS, TRANSITIONS
from alc.agent.inspect import Activity, AgentRun, TimelineStep
from alc.domain.orders import DraftState
from alc.web.formats import _days, _duration, _local_time_seconds, _thousands, _usd
from alc.web.scene import (
    Callout,
    Change,
    LegendItem,
    Link,
    Mark,
    Note,
    Packet,
    SceneDocument,
    SceneEdge,
    SceneObject,
    SceneState,
    Step,
    Tile,
)

STALLED = DraftState.STALLED.value
HANDED = DraftState.HANDED_TO_HUMAN.value
CONFIRMED = DraftState.CONFIRMED.value
DECLINED = DraftState.DECLINED.value
END_KEYS = (CONFIRMED, DECLINED, HANDED, STALLED)

# Grid units; x runs down-right, y down-left. A zigzag, so the loop reads left to right on
# screen while every line stays on a grid axis.
POSITIONS: dict[str, tuple[float, float]] = {
    START: (0, 0),
    "extract": (3.6, 0),
    "resolve": (3.6, -3.6),
    "collect": (7.2, -3.6),
    "confirm": (7.2, -7.2),
    "wait": (10.8, 0),
    "interpret": (14.4, 0),
    "finalise": (14.4, -3.6),
    CONFIRMED: (18, -3.6),
    DECLINED: (18, 0),
    HANDED: (14.4, 3.6),
    STALLED: (10.8, 3.6),
}
# The corners of each line. Lines may share a stretch only where they leave the same step
# or arrive at the same one (tests/test_scene_layout.py).
ROUTES: dict[tuple[str, str], tuple[tuple[float, float], ...]] = {
    (START, "extract"): (),
    ("extract", "resolve"): (),
    ("extract", "collect"): ((3.6, -1.4), (7.2, -1.4)),
    ("resolve", "collect"): (),
    ("resolve", "wait"): ((5.4, -3.6), (5.4, -2.5), (10.8, -2.5)),
    ("resolve", HANDED): ((1.8, -3.6), (1.8, 5.4), (14.4, 5.4)),
    ("collect", "confirm"): (),
    ("collect", "wait"): ((10.8, -3.6),),
    ("collect", HANDED): ((12.3, -3.6), (12.3, 3.6)),
    ("confirm", "wait"): ((10.8, -7.2),),
    ("wait", "extract"): (),
    ("wait", "interpret"): (),
    ("wait", STALLED): (),
    ("interpret", "finalise"): (),
    ("interpret", "confirm"): ((14.4, -1.8), (13.1, -1.8), (13.1, -9), (7.2, -9)),
    ("interpret", "extract"): ((14.4, 1.8), (3.6, 1.8)),
    ("interpret", DECLINED): (),
    ("interpret", HANDED): (),
    ("finalise", CONFIRMED): (),
    ("finalise", HANDED): ((16.2, -3.6), (16.2, 3.6)),
}
ICONS = {
    "extract": "mail",
    "resolve": "find",
    "collect": "list",
    "confirm": "send",
    "wait": "wait",
    "interpret": "answer",
    "finalise": "record",
}
SHORT = {
    "extract": "Read mail",
    "resolve": "Find Customer",
    "collect": "Collect details",
    "confirm": "Send summary",
    "wait": "Wait",
    "interpret": "Read answer",
    "finalise": "Record order",
}
END_LOOK = {
    CONFIRMED: ("green", "check"),
    DECLINED: ("paper", "cross"),
    HANDED: ("red", "person"),
    STALLED: ("peach", "clock"),
}
END_TONES = {CONFIRMED: "green", DECLINED: "sand", HANDED: "red", STALLED: "peach"}
END_TEXT = {
    CONFIRMED: (
        "The Sender confirmed the summary. The Order Draft is Confirmed and its "
        "order-creating Outbound Requests are in the Outbox."
    ),
    DECLINED: "The Sender declined the summary. Nothing is ordered and nothing more is sent.",
    HANDED: (
        "The agent stopped and left this Order Draft for a person. The agent sends "
        "nothing more to the Sender."
    ),
    STALLED: (
        "The Sender did not answer in time, so the scheduler marked the Order Draft "
        "Stalled. A person follows up; an answer from the Sender would still be read."
    ),
}
LEGEND = (
    LegendItem("mail from the Sender", "amber"),
    LegendItem("Order Draft moving on", "blue", "dot"),
    LegendItem("uses the language model", "lilac", "dot"),
    LegendItem("may send an Agent Reply", "green", "dot"),
    LegendItem("may hand over", "red", "dot"),
)
RUN_TILES = (
    Tile("step", "Step", "", "text"),
    Tile("elapsed", "Elapsed", "amber", "text"),
    Tile("replies", "Agent Replies", "green"),
    Tile("tokens", "Tokens", "lilac"),
    Tile("cost", "≈ Cost", "lilac", "usd"),
)
OVERVIEW_TILES = (
    Tile("active", "In progress", "blue"),
    Tile("waiting", "Waiting for Sender", "amber"),
    Tile("confirmed", "Confirmed", "green"),
    Tile("declined", "Declined", "sand"),
    Tile("handed", "Handed to Human", "red"),
    Tile("stalled", "Stalled", "peach"),
)
SENDER_TRIGGERS = ("New Inbound Mail", "Sender reply")
FOLLOW_BELOW = 0.62  # drawn smaller than this, the camera follows the current step


@dataclass(frozen=True)
class AgentMap:
    objects: tuple[SceneObject, ...]
    edges: tuple[SceneEdge, ...]
    nodes: tuple[str, ...]  # node names of the compiled graph, START first
    ends: tuple[str, ...]
    transitions: tuple[tuple[str, str], ...]  # compiled, with END spelled as end states
    timer: tuple[tuple[str, str], ...]
    unplaced: tuple[str, ...] = ()  # nodes without a hand-drawn place
    unrouted: tuple[tuple[str, str], ...] = ()  # transitions without a hand-drawn route
    # When each transition is taken, in a few words (shown as a step's "Because").
    reasons: dict[tuple[str, str], str] = field(default_factory=dict)

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(o.id for o in self.objects)

    def edge(self, source: str, target: str) -> str | None:
        key = edge_id(source, target)
        return key if any(e.id == key for e in self.edges) else None

    def label(self, key: str) -> str:
        return next((o.label for o in self.objects if o.id == key), key)


def edge_id(source: str, target: str) -> str:
    return f"{source}>{target}"


def _marks(key: str, reminder_days: float) -> tuple[Mark, ...]:
    info = STEPS.get(key)
    if info is None:
        return ()
    out = []
    if info.uses_model:
        out.append(Mark("model", "Uses the language model"))
    out += [Mark("read", f"Reads {system}") for system in info.reads]
    if info.sends_reply:
        out.append(Mark("reply", "May send an Agent Reply"))
    if info.may_hand_over:
        out.append(Mark("hand", "May hand over to a person"))
    if info.waits:
        words = "Waits for the Sender"
        if info.reminds and reminder_days:
            words += f"; a reminder after {_days(reminder_days)}"
        out.append(Mark("wait", words))
    return tuple(out)


def _whole(n: float) -> float | int:
    return int(n) if float(n).is_integer() else n


def agent_map(compiled, reminder_days: float = 3, stall_days: float = 7) -> AgentMap:
    """The compiled graph as scene objects and edges, with the timer pass's transitions."""
    g = compiled.get_graph()
    names = [n for n in g.nodes if n != END]
    transitions: list[tuple[str, str]] = []
    for e in g.edges:
        if e.target == END:
            for state in END_STATES.get(e.source, (DraftState.HANDED_TO_HUMAN,)):
                transitions.append((e.source, state.value))
        else:
            transitions.append((e.source, e.target))
    transitions = list(dict.fromkeys(transitions))
    timer = [t for t in TIMER_TRANSITIONS if t not in transitions]
    ends = sorted({t for _, t in (*transitions, *timer) if t in END_KEYS}, key=END_KEYS.index)

    objects: list[SceneObject] = []
    unplaced: list[str] = []
    spare = 0.0
    for key in (*names, *ends):
        if key in POSITIONS:
            x, y = POSITIONS[key]
        else:
            unplaced.append(key)
            x, y, spare = spare, 7.6, spare + 3.6
        if key == START:
            objects.append(SceneObject(key, "person", x, y, "amber", "Sender"))
        elif key in END_KEYS:
            pal, icon = END_LOOK[key]
            objects.append(SceneObject(key, "pad", x, y, pal, key, icon))
        else:
            info = STEPS.get(key)
            label = info.label if info else key
            marks = _marks(key, reminder_days)
            if info and info.waits:
                objects.append(
                    SceneObject(
                        key, "pad", x, y, "amber", label, "wait", 0.9, 0.9, dashed=True, marks=marks
                    )
                )
            else:
                icon = ICONS.get(key, "gear")
                objects.append(SceneObject(key, "box", x, y, "blue", label, icon, marks=marks))

    placed = {o.id: o for o in objects}
    edges: list[SceneEdge] = []
    reasons: dict[tuple[str, str], str] = {}
    unrouted: list[tuple[str, str]] = []
    for source, target in (*transitions, *timer):
        via = ROUTES.get((source, target))
        if via is None or source not in POSITIONS or target not in POSITIONS:
            unrouted.append((source, target))
            a, b = placed[source], placed[target]
            via = () if a.x == b.x or a.y == b.y else ((b.x, a.y),)
        label = TRANSITIONS.get((source, target)) or TIMER_TRANSITIONS.get((source, target), "")
        reasons[(source, target)] = label.format(stall_days=_whole(stall_days))
        edges.append(SceneEdge(edge_id(source, target), source, target, tuple(via)))
    return AgentMap(
        tuple(objects),
        tuple(edges),
        tuple(names),
        tuple(ends),
        tuple(transitions),
        tuple(timer),
        tuple(unplaced),
        tuple(unrouted),
        reasons,
    )


# --- the overview ----------------------------------------------------------------------


def overview_tiles(activity: Activity) -> dict[str, int]:
    counts = activity.counts
    return {
        "active": activity.active,
        "waiting": activity.waiting,
        "confirmed": counts.get(CONFIRMED, 0),
        "declined": counts.get(DECLINED, 0),
        "handed": counts.get(HANDED, 0),
        "stalled": counts.get(STALLED, 0),
    }


def overview_state(amap: AgentMap, activity: Activity | None) -> SceneState:
    """Every step and line, with how many Conversations are at each step now. The waiting
    count is the one that matters most, so it is the amber one."""
    callouts = []
    counts = activity.counts if activity is not None else {}
    for key in amap.ids:
        n = counts.get(key, 0)
        if not n:
            continue
        if key == "wait":
            callouts.append(Callout(key, f"{n} waiting", "amber", key=key))
        elif key in END_KEYS:
            callouts.append(Callout(key, str(n), END_LOOK[key][0], key=key))
        else:
            callouts.append(Callout(key, f"{n} here", "blue", key=key))
    return SceneState(
        show=amap.ids,
        edges={e.id: "past" for e in amap.edges},
        callouts=tuple(callouts),
    )


def overview_document(amap: AgentMap, activity: Activity | None) -> SceneDocument:
    return SceneDocument(
        description=(
            "The Order Draft loop as an isometric map: the steps of the agent, the waiting "
            "point and the end states, with the number of Conversations at each step."
        ),
        objects=amap.objects,
        edges=amap.edges,
        tiles=OVERVIEW_TILES,
        legend=LEGEND,
        state=overview_state(amap, activity),
        tile_values=overview_tiles(activity) if activity is not None else {},
    )


def move_packets(amap: AgentMap, moves: Sequence[tuple[str, str]], limit: int = 40) -> list[dict]:
    """One packet per transition a Conversation took since the last refresh."""
    out = []
    for source, target in moves[-limit:]:
        key = amap.edge(source, target)
        if key is not None:
            out.append({"edge": key, "kind": "read", "shape": "dot"})
    return out


# --- one Conversation's run --------------------------------------------------------------


def _took(step: TimelineStep) -> timedelta:
    return step.waited or step.duration or timedelta(0)


def _skipped(step: TimelineStep) -> float:
    return sum(e.days for e in step.events if e.simulated)


def _facts(step: TimelineStep, labels, reason: str = "") -> tuple[tuple[str, str], ...]:
    facts: list[tuple[str, str]] = []
    if step.trigger:
        facts.append(("Started by", step.trigger))
    if reason:
        facts.append(("Because", reason))
    facts.append(("At", _local_time_seconds(step.at)))
    skipped = _skipped(step)
    plus = f" (plus {_days(skipped)} skipped, simulated)" if skipped else ""
    if step.waiting_now:
        facts.append(("Waiting", f"{_duration(step.waited)} so far, for the Sender{plus}"))
    elif step.in_progress:
        facts.append(("Took", "running now"))
    elif step.waited is not None:
        facts.append(("Waited", f"{_duration(step.waited)} for the Sender{plus}"))
    else:
        facts.append(("Took", _duration(step.duration)))
    if step.cost:
        words = f"{_thousands(step.cost.tokens)} tokens · ≈ {_usd(step.cost.cost_usd)}"
        if step.cost.calls > 1:
            words += f" · {step.cost.calls} calls"
        if step.cost.unpriced_calls:
            words += f" ({step.cost.unpriced_calls} without a price)"
        facts.append(("Model", words))
    elif step.node != "wait":
        facts.append(("Model", "not used in this step"))
    if step.knowledge:
        facts.append(("Knowledge", ", ".join(f"{k.title} v{k.version}" for k in step.knowledge)))
    if step.next:
        end = step.next in END_KEYS
        facts.append(("Then", f"Ended: {step.next}" if end else labels(step.next)))
    return tuple(facts)


_EVENT_LABELS = {
    "reminded": ("Reminder", "↗"),
    "summary_resent": ("Reminder", "↗"),
    "stalled": ("Stalled", "!"),
    "time_skipped": ("Skip time", "»"),
    "case": ("Salesforce Case", "⇥"),
}
_EVENT_TONES = {"neutral": "sand", "green": "green", "amber": "amber", "red": "red"}


def _notes(step: TimelineStep, run: AgentRun, reminder_days: float, stall_days: float) -> tuple:
    notes: list[Note] = []
    if step.gap:
        notes.append(
            Note(
                "Gap in the step log",
                "Step log row missing: what changed in the Order Draft here is not known.",
                "amber",
                "?",
            )
        )
    if step.next == HANDED and run.hand_over:
        notes.append(Note("Why a person", run.hand_over, "red"))
    for reply in step.replies:
        notes.append(
            Note(
                "Agent Reply",
                f"To the Sender: {reply.words}. The text is on the Conversation page.",
                reply.tone,
                "↗",
                chip=reply.state_words,
            )
        )
    for event in step.events:
        label, mark = _EVENT_LABELS.get(event.kind, ("Marker", "!"))
        notes.append(
            Note(
                label,
                f"{event.label} · {_local_time_seconds(event.at)}",
                _EVENT_TONES.get(event.tone, "sand"),
                mark,
                simulated=event.simulated,
            )
        )
    if step.node == "wait":
        notes.append(
            Note(
                "Waiting point",
                "Nothing runs and nothing is spent here. The scheduler reminds the Sender "
                f"after {_days(reminder_days)}; after {_days(stall_days)} the Order Draft "
                "is marked Stalled.",
                "amber",
                "…",
            )
        )
    return tuple(notes)


def _callout(step: TimelineStep) -> tuple[str, str] | None:
    if step.gap:
        return "step log row missing", "amber"
    if step.node == "wait":
        if step.next == STALLED:
            return "no answer: Stalled", "peach"
        return (_duration(step.waited) if step.waited is not None else "waiting"), "amber"
    if step.in_progress:
        return "running now", "blue"
    if step.next == HANDED:
        return "hands over", "red"
    if step.replies:
        sent = all(r.state == "sent" for r in step.replies)
        return ("Agent Reply sent", "green") if sent else ("Agent Reply: check", "amber")
    if step.cost:
        return f"{_thousands(step.cost.tokens)} tokens", "lilac"
    return None


def _changes(step: TimelineStep) -> tuple[Change, ...]:
    return tuple(
        Change(c.field, c.new or "", c.old or "", "+" if not c.old else ("=" if c.new else "-"))
        for c in step.changes
    )


def _state(
    amap: AgentMap,
    visited: set[str],
    taken: list[str],
    focus: str,
    near: str | None,
    active: str | None,
    callout: tuple[str, str] | None,
    from_sender: bool,
) -> SceneState:
    edges = {e.id: "ghost" for e in amap.edges}
    edges.update({e: "past" for e in taken})
    packets: tuple[Packet, ...] = ()
    if active is not None:
        edges[active] = "active"
        packets = (Packet(active) if from_sender else Packet(active, "read", "dot"),)
    return SceneState(
        show=amap.ids,
        ghost=tuple(i for i in amap.ids if i not in visited),
        focus=(focus,) if focus in amap.ids else (),
        near=(near,) if near and near in amap.ids else (),
        edges=edges,
        callouts=(Callout(focus, callout[0], callout[1]),) if callout and focus in amap.ids else (),
        packets=packets,
    )


def run_document(
    amap: AgentMap, run: AgentRun, reminder_days: float = 3, stall_days: float = 7
) -> SceneDocument:
    """One Conversation's run: a step per entry of `run.steps`, and a last one for the end
    state once the Conversation ended. Without any step history the map is shown with the
    place the Conversation is at."""
    description = (
        "The Order Draft loop as an isometric map: the steps of the agent, the waiting "
        "point and the end states. The path this Conversation took is drawn in ink."
    )
    conversation = f"/conversations/{run.conversation.id}"
    if not run.steps:
        here = run.current if run.current in amap.ids else None
        state = SceneState(
            show=amap.ids,
            ghost=tuple(i for i in amap.ids if i != here),
            focus=(here,) if here else (),
            edges={e.id: "ghost" for e in amap.edges},
        )
        return SceneDocument(description, amap.objects, amap.edges, legend=LEGEND, state=state)

    total = len(run.steps) + (1 if _ended(run) else 0)
    first = run.steps[0].at
    visited = {START}
    taken: list[str] = []
    prev = START
    replies = tokens = 0
    cost = Decimal(0)
    steps: list[Step] = []
    for n, s in enumerate(run.steps, start=1):
        active = amap.edge(prev, s.node)
        visited.add(s.node)
        replies += len(s.replies)
        if s.cost:
            tokens += s.cost.tokens
            cost += s.cost.cost_usd
        elapsed = (s.at + _took(s)) - first
        info = STEPS.get(s.node)
        if s.node == "wait":
            kind, kind_tone, tone = "Waiting point", "amber", "amber"
        elif s.next == HANDED:
            kind, kind_tone, tone = "Hand-over", "red", "red"
        elif s.in_progress:
            kind, kind_tone, tone = "Running now", "blue", ""
        else:
            kind, kind_tone, tone = "Step", "blue", ""
        changes = _changes(s)
        unchanged = ""
        if not changes and s.node != "wait" and not s.gap and not s.in_progress:
            unchanged = "Nothing changed in the Order Draft in this step."
        steps.append(
            Step(
                title=s.label,
                short=SHORT.get(s.node, s.label),
                kind=kind,
                kind_tone=kind_tone,
                tone=tone,
                text=(info.description,) if info else (),
                facts=_facts(s, amap.label, amap.reasons.get((prev, s.node), "")),
                changes=changes,
                state=_state(
                    amap,
                    set(visited),
                    list(taken),
                    s.node,
                    prev,
                    active,
                    _callout(s),
                    s.trigger is not None and s.trigger.startswith(SENDER_TRIGGERS),
                ),
                tiles={
                    "step": f"{n} / {total}",
                    "elapsed": _duration(elapsed),
                    "replies": replies,
                    "tokens": tokens,
                    "cost": float(cost),
                },
                notes=_notes(s, run, reminder_days, stall_days),
                changes_label="What changed in the Order Draft" if s.node != "wait" else "",
                unchanged=unchanged,
                key=f"{n}:{s.node}",
            )
        )
        if active is not None:
            taken.append(active)
        prev = s.node

    if _ended(run):
        end = run.conversation.state.value
        last = run.steps[-1]
        at = last.at + _took(last)
        active = amap.edge(prev, end)
        visited.add(end)
        facts = [("At", _local_time_seconds(at))]
        if amap.reasons.get((prev, end)):
            timer = (
                " (the scheduler's timer pass, no mail needed)" if (prev, end) in amap.timer else ""
            )
            facts.append(("Because", amap.reasons[(prev, end)] + timer))
        facts.append(("Whole run", f"{_duration(at - first)}, {len(run.steps)} steps"))
        if run.total_cost:
            t = run.total_cost
            calls = f"{t.calls} call{'' if t.calls == 1 else 's'}"
            facts.append(
                ("Model", f"{_thousands(t.tokens)} tokens · ≈ {_usd(t.cost_usd)} · {calls}")
            )
        tone = END_TONES.get(end, "sand")
        steps.append(
            Step(
                title=f"Ended: {end}",
                short=end,
                kind="End state",
                kind_tone=tone,
                tone="red" if end == HANDED else ("amber" if end == STALLED else ""),
                text=(END_TEXT.get(end, ""),),
                facts=tuple(facts),
                note=Note("Why a person", run.hand_over, "red") if run.hand_over else None,
                state=_state(amap, set(visited), list(taken), end, prev, active, None, False),
                tiles={
                    "step": f"{total} / {total}",
                    "elapsed": _duration(at - first),
                    "replies": replies,
                    "tokens": tokens,
                    "cost": float(cost),
                },
                links=(Link("Open Conversation", conversation),),
                key=f"end:{end}",
            )
        )
    return SceneDocument(
        description,
        amap.objects,
        amap.edges,
        tuple(steps),
        RUN_TILES,
        LEGEND,
        max_zoom=1.2,
        follow_below=FOLLOW_BELOW,
    )


def _ended(run: AgentRun) -> bool:
    return run.final or run.conversation.state == DraftState.STALLED
