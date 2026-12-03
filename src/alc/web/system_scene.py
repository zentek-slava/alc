"""The Architecture pages as scenes (docs/ui-guidelines.md "Illustration system").

One isometric map of ALC's components is drawn three ways:

- `live_document`: every component with its status now, one small block per Worker
  replica, the queue's depth and traffic on the lines (Architecture — Live);
- `walkthrough_document`: the guided tour, one component per step, with the statuses of
  the moment so a degraded component shows as such during the tour;
- `scaling_document`: the six-step scaling demonstration on a smaller map, either a
  recorded sequence (invented numbers, labelled as such) or, after the developer tool
  sent a burst, the numbers observed right now.

The map's lines are the component-to-component connections of the system graph
(`alc.status.graph.build_graph`); a connection added there without a route here fails
tests/test_scene_layout.py. Pure: built from the derived component views, no I/O.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from alc.runtime import STOPPING
from alc.status import components as c
from alc.status.derive import NAMES, STARTING, ComponentView
from alc.status.graph import (
    BUSY,
    FLOWING,
    LATER,
    MAIL,
    READ,
    RUSH,
    STUBBED,
    SystemGraph,
    build_graph,
)
from alc.status.scaling import ScalingView
from alc.web.scene import (
    Callout,
    LegendItem,
    Link,
    Note,
    Packet,
    SceneDocument,
    SceneEdge,
    SceneObject,
    SceneState,
    Step,
    Tile,
)

STAFF = "staff"
MAX_TILES = 9  # replicas drawn as blocks; more are only counted
QUEUE_SLOTS = 5
STATUS_WORDS = {
    "online": "Online",
    "degraded": "Degraded",
    "offline": "Offline",
    "unknown": "Unknown",
    "stubbed": "Stubbed",
}
# Targets whose Outbound Requests are only recorded: without a health state of their own
# they show the presentation-only "Stubbed".
STUBBED_TARGETS = (c.MYNATURE, c.ZENTEK_CONNECT)

WX = 7.6  # the column of Worker, database and Web
# Grid units; x runs down-right, y down-left. The pipeline zigzags left to right; what
# the Worker calls hangs off one trunk line (y = -3.6), what the Scheduler calls off a
# second one (y = 3.6); what both call stands between the two.
PLACES: dict[str, tuple[str, float, float, str, str]] = {
    c.GRAPH: ("external", 0, 0, "amber", "mail"),
    c.POLLER: ("box", 3.6, 0, "green", "poll"),
    c.NATS: ("queue", 3.6, -3.6, "paper", ""),
    c.WORKER: ("pad", WX, -3.6, "paper", ""),
    c.POSTGRES: ("cyl", WX, -7.4, "blue", ""),
    c.WEB: ("screen", WX, -11, "paper", ""),
    c.KUBERNETES: ("external", 3.8, -11, "sand", "gear"),
    c.OPENAI: ("external", 11.2, -7.2, "lilac", "spark"),
    c.MYNATURE: ("external", 14.2, -7.2, "sand", "leaf"),
    c.ZENTEK_CONNECT: ("external", 18.6, -3.6, "sand", "link"),
    c.SNOWFLAKE: ("external", 12.6, 0, "blue", "history"),
    c.SENDGRID: ("external", 15.6, 0, "green", "send"),
    c.SCHEDULER: ("box", 9.8, 3.6, "peach", "clock"),
    c.SALESFORCE: ("external", 18.6, 3.6, "peach", "case"),
}
STAFF_PLACE = (11.2, -11)
ROUTES: dict[tuple[str, str], tuple[tuple[float, float], ...]] = {
    (c.GRAPH, c.POLLER): (),
    (c.POLLER, c.NATS): (),
    (c.POLLER, c.POSTGRES): ((5.4, 0), (5.4, -7.4)),
    (c.NATS, c.WORKER): (),
    (c.WORKER, c.POSTGRES): (),
    (c.WORKER, c.OPENAI): ((11.2, -3.6),),
    (c.WORKER, c.SNOWFLAKE): ((12.6, -3.6),),
    (c.WORKER, c.MYNATURE): ((14.2, -3.6),),
    (c.WORKER, c.SENDGRID): ((15.6, -3.6),),
    (c.WORKER, c.ZENTEK_CONNECT): (),
    (c.WEB, c.POSTGRES): (),
    (c.WEB, c.KUBERNETES): (),
    (c.SCHEDULER, c.POSTGRES): ((9.8, -7.4),),
    (c.SCHEDULER, c.SNOWFLAKE): ((12.6, 3.6),),
    (c.SCHEDULER, c.SENDGRID): ((15.6, 3.6),),
    (c.SCHEDULER, c.SALESFORCE): (),
    (STAFF, c.WEB): (),
}
LEGEND = (
    LegendItem("Inbound Mail", "amber"),
    LegendItem("Agent Reply", "green"),
    LegendItem("read or write", "blue", "dot"),
    LegendItem("language model", "lilac", "dot"),
    LegendItem("Stubbed: recorded, not sent", "sand", dashed=True),
)
LIVE_TILES = (
    Tile("online", "Online", "green"),
    Tile("attention", "Need attention", "red"),
    Tile("waiting", "Waiting in queue", "amber"),
    Tile("replicas", "Worker replicas", "blue", "text"),
)
TOUR_TILES = (
    Tile("components", "Components", "green"),
    Tile("external", "External systems", "blue"),
    Tile("readonly", "Read-only", "amber"),
    Tile("stubbed", "Stubbed", "sand"),
)
EXTERNALS = (
    c.GRAPH,
    c.OPENAI,
    c.SNOWFLAKE,
    c.SENDGRID,
    c.MYNATURE,
    c.SALESFORCE,
    c.ZENTEK_CONNECT,
    c.KUBERNETES,
)
READ_ONLY = (c.GRAPH, c.SNOWFLAKE, c.KUBERNETES)
PACKET_GAPS = {FLOWING: 2600, BUSY: 1200, RUSH: 450}

# KEDA's rule for the Worker (infra/helm/alc/values.yaml; tests keep these equal).
LAG_THRESHOLD = 5
POLLING_SECONDS = 10
SCALE_DOWN_SECONDS = 300


def edge_id(source: str, target: str) -> str:
    return f"{source}>{target}"


def tile_ids(n: int) -> tuple[str, ...]:
    return tuple(f"w{i}" for i in range(1, n + 1))


def tile_count(ceiling: int | None, running: int = 0) -> int:
    """How many replica blocks the Worker's base plate has room for."""
    return max(2, min(MAX_TILES, max(ceiling or 0, running, 4)))


def _tile_grid(n: int, cols: int) -> tuple[list[tuple[float, float]], float, float]:
    rows = math.ceil(n / cols)
    step = 1.1
    spots = [
        ((i % cols - (cols - 1) / 2) * step, (i // cols - (rows - 1) / 2) * step) for i in range(n)
    ]
    return spots, cols * 0.55 + 0.1, rows * 0.55 + 0.1


def _worker_objects(x: float, y: float, n: int, cols: int) -> list[SceneObject]:
    spots, a, b = _tile_grid(n, cols)
    out = [SceneObject(c.WORKER, "pad", x, y, "paper", NAMES[c.WORKER], a=a, b=b, h=6, status=True)]
    out += [
        SceneObject(f"w{i}", "tile", x + dx, y + dy, "green", lift=6, a=0.4, b=0.4, h=24)
        for i, (dx, dy) in enumerate(spots, start=1)
    ]
    return out


def component_pairs(graph: SystemGraph) -> dict[tuple[str, str], list]:
    """The system graph's edges grouped by (source component, target component)."""
    component = {n.id: n.component for n in graph.nodes}
    pairs: dict[tuple[str, str], list] = {}
    for e in graph.edges:
        pairs.setdefault((component[e.source], component[e.target]), []).append(e)
    return pairs


def system_map(
    graph: SystemGraph | None, tiles: int
) -> tuple[tuple[SceneObject, ...], tuple[SceneEdge, ...]]:
    """Objects and lines of the Architecture map. A connection of the system graph
    without a hand-drawn route still gets a plain corner route. Without a graph (the
    status is not available) the map has every hand-drawn connection."""
    cols = 2 if tiles <= 4 else 3
    objects: list[SceneObject] = []
    for key, (kind, x, y, pal, icon) in PLACES.items():
        if key == c.WORKER:
            objects += _worker_objects(x, y, tiles, cols)
            continue
        slots = QUEUE_SLOTS if kind == "queue" else 0
        objects.append(
            SceneObject(
                key,
                kind,
                x,
                y,
                pal,
                NAMES[key],
                icon,
                dashed=key in STUBBED_TARGETS,
                slots=slots,
                status=True,
            )
        )
    objects.append(SceneObject(STAFF, "person", *STAFF_PLACE, "green", "Zentek staff"))
    placed = {o.id: o for o in objects}
    edges = []
    if graph is not None:
        pairs = component_pairs(graph)
    else:
        pairs = {k: [] for k in ROUTES if k[0] != STAFF}
    for (source, target), group in (*pairs.items(), ((STAFF, c.WEB), [])):
        via = ROUTES.get((source, target))
        if via is None:
            a, b = placed[source], placed[target]
            via = () if a.x == b.x or a.y == b.y else ((b.x, a.y),)
        stub = all(e.kind in (STUBBED, LATER) for e in group) if group else target == c.MYNATURE
        edges.append(
            SceneEdge(edge_id(source, target), source, target, via, "stub" if stub else "")
        )
    return tuple(objects), tuple(edges)


def shown_status(view: ComponentView) -> str:
    if view.key in STUBBED_TARGETS and view.state == "unknown":
        return "stubbed"
    return view.state


def _statuses(components: Sequence[ComponentView]) -> dict[str, str]:
    return {v.key: shown_status(v) for v in components if v.key in PLACES}


def _replica_pal(instance) -> str:
    if instance.label == STARTING:
        return "amber"
    if instance.label == STOPPING:
        return "sand"
    return {"online": "green", "degraded": "amber", "offline": "red"}.get(instance.state, "paper")


def _packet(source: str, target: str, kind: str, traffic: str) -> tuple[Packet, ...]:
    gap = PACKET_GAPS[traffic]
    key = edge_id(source, target)
    if target == c.OPENAI:
        return (
            Packet(key, "model", "dot", gap=gap),
            Packet(key, "model", "dot", reverse=True, gap=gap),
        )
    if target == c.SENDGRID:
        return (Packet(key, "reply", gap=gap),)
    if kind == READ:
        return (Packet(key, "read", "dot", reverse=True, gap=gap),)
    if target == c.POSTGRES:
        return (Packet(key, "read", "dot", gap=gap),)
    return (Packet(key, "mail", gap=gap),)


def _slots(depth: int | None, slots: int = QUEUE_SLOTS, per: int = 3) -> int:
    return min(slots, math.ceil((depth or 0) / per))


def _replica_words(view: ComponentView | None) -> str:
    if view is None or view.replicas is None:
        return f"{len(view.instances)} replicas" if view and view.instances else "replicas unknown"
    r = view.replicas
    if r.ready == r.desired:
        return f"{r.ready} replica{'' if r.ready == 1 else 's'}"
    return f"{r.ready} of {r.desired} replicas"


def live_state(
    components: Sequence[ComponentView],
    graph: SystemGraph,
    objects: Sequence[SceneObject],
    edges: Sequence[SceneEdge],
) -> SceneState:
    views = {v.key: v for v in components}
    ids = [o.id for o in objects]
    tiles = [i for i in ids if i.startswith("w") and i[1:].isdigit()]
    instances = views[c.WORKER].instances if c.WORKER in views else ()
    shown = tiles[: len(instances)]
    pal = {tile: _replica_pal(inst) for tile, inst in zip(shown, instances, strict=False)}
    modes: dict[str, str] = {}
    packets: list[Packet] = []
    pairs = component_pairs(graph)
    for e in edges:
        group = pairs.get((e.source, e.target), [])
        if e.source == STAFF:
            modes[e.id] = "past"
            continue
        moving = [g for g in group if g.traffic in PACKET_GAPS]
        if moving:
            modes[e.id] = "active"
            best = min(moving, key=lambda g: (RUSH, BUSY, FLOWING).index(g.traffic))
            if best.kind in (MAIL, READ):
                packets += _packet(e.source, e.target, best.kind, best.traffic)
        elif e.kind == "stub" or any(g.traffic != "off" for g in group):
            modes[e.id] = "past"
        else:
            modes[e.id] = "ghost"
    depth = views[c.NATS].queue_depth if c.NATS in views else None
    callouts = []
    if depth is not None:
        callouts.append(
            Callout(c.NATS, f"{depth} waiting", "amber" if depth else "paper", key="depth")
        )
    if c.WORKER in views:
        extra = len(instances) - len(shown)
        words = _replica_words(views[c.WORKER]) + (f" (+{extra} not drawn)" if extra > 0 else "")
        callouts.append(Callout(c.WORKER, words[:28], "green", key="replicas", dy=-24))
    return SceneState(
        show=tuple(i for i in ids if i not in tiles or i in shown),
        edges=modes,
        slots={c.NATS: _slots(depth)},
        status=_statuses(components),
        callouts=tuple(callouts),
        packets=tuple(packets),
        pal=pal,
    )


def live_tiles(components: Sequence[ComponentView]) -> dict[str, int | str]:
    views = {v.key: v for v in components}
    return {
        "online": sum(1 for v in components if v.state == "online"),
        "attention": sum(1 for v in components if v.state in ("degraded", "offline")),
        "waiting": (views[c.NATS].queue_depth or 0) if c.NATS in views else 0,
        "replicas": _replica_words(views.get(c.WORKER))
        .replace(" replicas", "")
        .replace(" replica", ""),
    }


LIVE_DESCRIPTION = (
    "ALC as an isometric map: the shared mailbox, the Poller, the queue, the Worker "
    "replicas, the database, the Web interface, the Scheduler and the external systems, "
    "each with its status, and mail travelling along the lines."
)


def live_document(components: Sequence[ComponentView] | None, ceiling: int | None) -> SceneDocument:
    """`components` None: the status is not available; the map is drawn without it."""
    if not components:
        objects, edges = system_map(None, tile_count(ceiling))
        ground = tuple(o.id for o in objects if not o.lift)
        state = SceneState(show=ground, edges={e.id: "past" for e in edges})
        return SceneDocument(
            LIVE_DESCRIPTION, objects, edges, tiles=LIVE_TILES, legend=LEGEND, state=state
        )
    graph = build_graph(components)
    worker = next((v for v in components if v.key == c.WORKER), None)
    running = len(worker.instances) if worker else 0
    objects, edges = system_map(graph, tile_count(ceiling, running))
    return SceneDocument(
        LIVE_DESCRIPTION,
        objects,
        edges,
        tiles=LIVE_TILES,
        legend=LEGEND,
        state=live_state(components, graph, objects, edges),
        tile_values=live_tiles(components),
    )


def live_update(
    components: Sequence[ComponentView], ceiling: int | None
) -> tuple[SceneState, dict]:
    """What a refresh of the Live page sends: the state and the tile values. The objects
    stay those of the page (same ceiling, so the same replica blocks)."""
    document = live_document(components, ceiling)
    assert document.state is not None
    return document.state, document.tile_values


# --- the walkthrough ---------------------------------------------------------------------

# (short, title, kind, kind tone, focus, objects added, lines drawn, sentences, facts,
#  callout (text, palette, below) or None, packets)
_P = Packet
TOUR: tuple[tuple, ...] = (
    (
        "Mailbox",
        "The shared mailbox",
        "External",
        "amber",
        (c.GRAPH,),
        (c.GRAPH,),
        (),
        (
            "Customers write to one shared mailbox. ALC reaches it through Microsoft Graph "
            "and only ever reads from it.",
            "Nothing in the mailbox is changed, moved or sent by ALC.",
        ),
        (("Direction", "read-only"), ("Carries", "Inbound Mails")),
        ("read-only", "amber", False),
        (),
    ),
    (
        "Poller",
        "The Poller reads the mail",
        "Component",
        "green",
        (c.POLLER,),
        (c.POLLER,),
        ((c.GRAPH, c.POLLER),),
        (
            "Every minute the Poller reads the new Inbound Mails, without changing the mailbox.",
            "It stores each one and puts its id in the queue.",
        ),
        (("Runs", "every minute"),),
        ("every minute", "green", False),
        (_P(edge_id(c.GRAPH, c.POLLER)),),
    ),
    (
        "Queue",
        "The queue holds what is waiting",
        "Component",
        "sand",
        (c.NATS,),
        (c.NATS,),
        ((c.POLLER, c.NATS),),
        (
            "NATS JetStream is the queue between the Poller and the Workers.",
            "It holds only Inbound Mail ids, never mail text; its depth is how many are waiting.",
        ),
        (("Holds", "Inbound Mail ids"),),
        None,
        (_P(edge_id(c.POLLER, c.NATS)),),
    ),
    (
        "Workers",
        "Workers do the work",
        "Component",
        "green",
        (c.WORKER,),
        (c.WORKER,),
        ((c.NATS, c.WORKER),),
        (
            "A Worker takes an Inbound Mail from the queue, assigns its Category and runs "
            "the Order Draft loop for New Order Requests and the Sender's replies.",
            "A fixed number of replicas always runs; more are added while mail is waiting.",
        ),
        (("Scales on", "queue depth"),),
        None,
        (_P(edge_id(c.NATS, c.WORKER)),),
    ),
    (
        "Model",
        "The language model",
        "External",
        "lilac",
        (c.OPENAI,),
        (c.OPENAI,),
        ((c.WORKER, c.OPENAI),),
        (
            "OpenAI suggests an Inbound Mail's Category, extracts the order details and "
            "reads the Sender's answer to a summary.",
            "What it may cost per day is capped by the Daily budget; when that is reached "
            "the agent pauses.",
        ),
        (("Direction", "request and answer"), ("Limit", "Daily budget")),
        ("Daily budget", "lilac", False),
        (
            _P(edge_id(c.WORKER, c.OPENAI), "model", "dot"),
            _P(edge_id(c.WORKER, c.OPENAI), "model", "dot", True),
        ),
    ),
    (
        "History",
        "Order history, read-only",
        "External",
        "blue",
        (c.SNOWFLAKE,),
        (c.SNOWFLAKE,),
        ((c.WORKER, c.SNOWFLAKE),),
        (
            "Snowflake holds the order history. It fills the Location directory used for "
            "Customer Resolution and looks up orders a Sender cites.",
            "ALC never writes to it.",
        ),
        (("Direction", "read-only"), ("Feeds", "Location directory")),
        ("read-only", "blue", True),
        (_P(edge_id(c.WORKER, c.SNOWFLAKE), "read", "dot", True),),
    ),
    (
        "Database",
        "The database remembers",
        "Component",
        "blue",
        (c.POSTGRES,),
        (c.POSTGRES,),
        ((c.WORKER, c.POSTGRES), (c.POLLER, c.POSTGRES)),
        (
            "PostgreSQL stores Inbound Mails, Conversations with their Order Drafts, Agent "
            "Replies and Outbound Requests.",
            "It also keeps the Location directory, the audit log and the status of every "
            "component.",
        ),
        (("Written by", "Poller, Worker, Scheduler, Web"), ("Read by", "Web")),
        None,
        (_P(edge_id(c.WORKER, c.POSTGRES), "read", "dot"), _P(edge_id(c.POLLER, c.POSTGRES))),
    ),
    (
        "Mail out",
        "Agent Replies go out",
        "Real, allowlisted",
        "green",
        (c.SENDGRID,),
        (c.SENDGRID,),
        ((c.WORKER, c.SENDGRID),),
        (
            "SendGrid really sends the Agent Replies: the Worker's, and the Scheduler's reminders.",
            "Every reply is redirected to the first allowlisted address: nothing reaches a Sender.",
        ),
        (("Mode", "Real"), ("Recipient", "allowlisted address only")),
        ("allowlisted", "green", True),
        (_P(edge_id(c.WORKER, c.SENDGRID), "reply"),),
    ),
    (
        "Orders out",
        "Order systems, recorded only",
        "Stubbed",
        "sand",
        (c.MYNATURE, c.ZENTEK_CONNECT),
        (c.MYNATURE, c.ZENTEK_CONNECT),
        ((c.WORKER, c.MYNATURE), (c.WORKER, c.ZENTEK_CONNECT)),
        (
            "MyNature and Zentek Connect would receive the order of a Confirmed Order Draft.",
            "Both order-creating Outbound Requests are Stubbed: recorded in the Outbox and "
            "never sent. Zentek Connect is also asked, read-only, whether an order exists.",
        ),
        (("Mode", "Stubbed"), ("Shown in", "Outbox")),
        None,
        (
            _P(edge_id(c.WORKER, c.MYNATURE), "stubbed"),
            _P(edge_id(c.WORKER, c.ZENTEK_CONNECT), "read", "dot", True),
        ),
    ),
    (
        "Timers",
        "The Scheduler keeps time",
        "Component",
        "peach",
        (c.SCHEDULER,),
        (c.SCHEDULER,),
        ((c.SCHEDULER, c.POSTGRES), (c.SCHEDULER, c.SENDGRID), (c.SCHEDULER, c.SNOWFLAKE)),
        (
            "The Scheduler re-queues work nobody is doing, reminds a Sender who has not "
            "answered and marks the Order Draft Stalled when the answer never comes.",
            "It also refreshes the Location directory from order history and deletes mail "
            "content after the retention period.",
        ),
        (),
        None,
        (
            _P(edge_id(c.SCHEDULER, c.SENDGRID), "reply"),
            _P(edge_id(c.SCHEDULER, c.SNOWFLAKE), "read", "dot", True),
        ),
    ),
    (
        "Case out",
        "A Case for a person",
        "Switched",
        "peach",
        (c.SALESFORCE,),
        (c.SALESFORCE,),
        ((c.SCHEDULER, c.SALESFORCE),),
        (
            "When an Order Draft is Stalled, Salesforce receives a Case in the test org so "
            "that a person follows up.",
            "Only while its switch is on; otherwise the Case is recorded as Stubbed.",
        ),
        (("Trigger", "an Order Draft is Stalled"),),
        None,
        (),
    ),
    (
        "Web",
        "The interface you are looking at",
        "Component",
        "sand",
        (c.WEB,),
        (c.WEB, STAFF, c.KUBERNETES),
        ((c.WEB, c.POSTGRES), (STAFF, c.WEB), (c.WEB, c.KUBERNETES)),
        (
            "Web serves the Inbox, Conversations, Outbox, Knowledge, Feedback and this "
            "page, all read from the database. The Kubernetes API tells it how many "
            "replicas of each service run.",
            "Zentek staff sign in; every sign-in is recorded in the audit log.",
        ),
        (("Reads", "PostgreSQL, Kubernetes API"), ("Access", "signed-in Zentek staff")),
        None,
        (_P(edge_id(c.WEB, c.POSTGRES), "read", "dot", True),),
    ),
)
RECAP_TEXT = (
    "Mailbox, Poller, queue, Worker, database: that is the path of every Inbound Mail, "
    "with the language model and order history consulted on the way.",
    "Only SendGrid sends for real, and only to the allowlisted address. Switch to Live to "
    "watch it run.",
)
RECAP_PACKETS = (
    _P(edge_id(c.GRAPH, c.POLLER)),
    _P(edge_id(c.POLLER, c.NATS)),
    _P(edge_id(c.NATS, c.WORKER)),
    _P(edge_id(c.WORKER, c.OPENAI), "model", "dot"),
    _P(edge_id(c.WORKER, c.POSTGRES), "read", "dot"),
    _P(edge_id(c.WORKER, c.SENDGRID), "reply"),
)
WALKTHROUGH_DESCRIPTION = (
    "ALC as an isometric map, built up one component per step: the shared mailbox, the "
    "Poller, the queue, the Workers, the language model, order history, the database, "
    "the mail and order targets, the Scheduler and the Web interface."
)


def _status_parts(view: ComponentView) -> tuple[tuple[str, str], Note | None]:
    """The "Status now" fact of a component and, when it is not well, a note."""
    state = shown_status(view)
    words = STATUS_WORDS[state]
    fact = ("Status now", f"{words} · {view.label}" if view.label else words)
    if view.state in ("degraded", "offline"):
        detail = "; ".join(x for x in (view.label, *view.notes) if x)
        tone = "red" if view.state == "offline" else "amber"
        return fact, Note("Right now", f"{view.name} is {words}: {detail}"[:240], tone)
    return fact, None


def walkthrough_document(
    components: Sequence[ComponentView] | None,
    *,
    reminder_days: float = 3,
    stall_days: float = 7,
    floor: int | None = None,
) -> SceneDocument:
    """The guided tour. `components`: the statuses of the moment (None: not available,
    every status then shows as Unknown)."""
    views = {v.key: v for v in components or ()}
    graph = build_graph(components) if components else None
    worker = views.get(c.WORKER)
    running = len(worker.instances) if worker else 0
    objects, edges = system_map(graph, tile_count(None, running))
    shown_tiles = tile_ids(max(running, floor or 2))[: tile_count(None, running)]
    status = _statuses(components or ())
    depth = views[c.NATS].queue_depth if c.NATS in views else None
    all_edges = {e.id for e in edges}

    shown: list[str] = []
    drawn: list[str] = []
    steps: list[Step] = []
    for short, title, kind, tone, focus, adds, lines, text, facts, callout, packets in TOUR:
        for key in adds:
            shown.append(key)
            if key == c.WORKER:
                shown += shown_tiles
        ids = [edge_id(a, b) for a, b in lines if edge_id(a, b) in all_edges]
        modes = {e: "past" for e in drawn}
        modes.update({e: "active" for e in ids})
        drawn += [e for e in ids if e not in drawn]
        facts = list(facts)
        notes: list[Note] = []
        if c.NATS in focus:
            words = f"{depth} waiting" if depth is not None else "unknown"
            facts.append(("Depth now", words))
            callout = (words, "amber", False) if depth is not None else None
        if c.WORKER in focus:
            facts.insert(0, ("Replicas now", _replica_words(worker)))
            if floor:
                facts.insert(1, ("Floor", f"{floor} replicas"))
            callout = (_replica_words(worker)[:28], "green", False) if worker else None
        if c.SCHEDULER in focus:
            facts += [
                ("Reminder", f"after {_plain_days(reminder_days)}"),
                ("Stalled", f"after {_plain_days(stall_days)}"),
            ]
        if c.SALESFORCE in focus and c.SALESFORCE in views:
            on = views[c.SALESFORCE].switch_on
            mode = "Real: the switch is on" if on else "Stubbed: the switch is off"
            facts.insert(0, ("Mode", mode if on is not None else "switch state unknown"))
            callout = ("switch: on", "peach", False) if on else ("switch: off", "sand", False)
        for key in focus:
            if key in views:
                fact, note = _status_parts(views[key])
                facts.append(fact if len(focus) == 1 else (f"{views[key].name} now", fact[1]))
                if note:
                    notes.append(note)
        bad = any(views[k].state in ("degraded", "offline") for k in focus if k in views)
        steps.append(
            Step(
                title=title,
                short=short,
                kind=kind,
                kind_tone=tone,
                tone="amber" if bad else "",
                text=text,
                facts=tuple(facts),
                notes=tuple(notes),
                state=SceneState(
                    show=tuple(shown),
                    focus=focus,
                    near=tuple(dict.fromkeys(a for a, _ in lines)),
                    edges=modes,
                    slots={c.NATS: _slots(depth) if c.NATS in shown else 0},
                    status=status,
                    callouts=(
                        Callout(
                            focus[0],
                            callout[0],
                            callout[1],
                            callout[2],
                            dy=-24 if focus[0] == c.WORKER else 0,
                        ),
                    )
                    if callout
                    else (),
                    packets=tuple(p for p in packets if p.edge in all_edges),
                ),
                tiles=_tour_totals(shown),
                key=short,
            )
        )
    ids = tuple(o.id for o in objects if not o.lift or o.id in shown_tiles)
    attention = [v.name for v in views.values() if v.state in ("degraded", "offline")]
    recap_note = None
    if attention:
        recap_note = Note(
            "Right now", "Not well at the moment: " + ", ".join(attention) + ".", "amber"
        )
    steps.append(
        Step(
            title="One mail, end to end",
            short="Recap",
            kind="Recap",
            kind_tone="green",
            text=RECAP_TEXT,
            facts=(
                ("Real", "SendGrid, Salesforce (while switched on)"),
                ("Stubbed", "MyNature, Zentek Connect orders"),
                ("Read-only", "Microsoft Graph, Snowflake, Kubernetes API"),
            ),
            note=recap_note,
            state=SceneState(
                show=ids,
                edges={e.id: "active" for e in edges},
                slots={c.NATS: _slots(depth)},
                status=status,
                packets=tuple(p for p in RECAP_PACKETS if p.edge in all_edges),
            ),
            tiles=_tour_totals(list(ids)),
            links=(Link("Watch it live", "/architecture"),),
            key="Recap",
        )
    )
    return SceneDocument(WALKTHROUGH_DESCRIPTION, objects, edges, tuple(steps), TOUR_TILES, LEGEND)


def _plain_days(n: float) -> str:
    n = int(n) if float(n).is_integer() else n
    return f"{n} day" if n == 1 else f"{n} days"


def _tour_totals(shown: Sequence[str]) -> dict[str, int]:
    return {
        "components": sum(1 for k in shown if k in PLACES),
        "external": sum(1 for k in shown if k in EXTERNALS),
        "readonly": sum(1 for k in shown if k in READ_ONLY),
        "stubbed": sum(1 for k in shown if k in STUBBED_TARGETS),
    }


# --- the scaling demonstration --------------------------------------------------------------

BURST = "burst"
KEDA = "keda"
SCALING_TILES = (
    Tile("depth", "Queue depth", "amber"),
    Tile("replicas", "Replicas", "green", "text"),
    Tile("processed", "Processed", "blue", "text"),
    Tile("mode", "Numbers", "", "text"),
)
SCALING_LEGEND = (
    LegendItem("Inbound Mail", "amber"),
    LegendItem("a reading or a write", "blue", "dot"),
    LegendItem("replica at the floor", "green"),
    LegendItem("added replica", "blue"),
)
SCALING_EDGES = (
    SceneEdge(edge_id(BURST, c.NATS), BURST, c.NATS),
    SceneEdge(edge_id(c.NATS, c.WORKER), c.NATS, c.WORKER),
    SceneEdge(edge_id(c.NATS, KEDA), c.NATS, KEDA, ((-0.4, 0),)),
    SceneEdge(edge_id(KEDA, c.WORKER), KEDA, c.WORKER),
    SceneEdge(edge_id(c.WORKER, c.POSTGRES), c.WORKER, c.POSTGRES),
)
E_BURST, E_TAKE, E_READ, E_SCALE, E_STORE = (e.id for e in SCALING_EDGES)
RECORDED_BURST = 50
SCALING_DESCRIPTION = (
    "The burst tool, the queue, KEDA, the Worker replicas and the database as an "
    "isometric map: a burst fills the queue, KEDA adds Workers, the queue drains and "
    "the added Workers leave again."
)
# (short, kind, tone, focus, near, edge modes, packets)
_SCALING_STEPS = (
    ("Idle at the floor", "Calm", "green", c.WORKER, (c.NATS,), {E_BURST: "ghost"}, ()),
    (
        "Send a burst",
        "Burst",
        "amber",
        BURST,
        (c.NATS,),
        {E_BURST: "active"},
        (_P(E_BURST, gap=250), _P(E_BURST, gap=250)),
    ),
    (
        "Queue fills",
        "Backlog",
        "amber",
        c.NATS,
        (c.WORKER,),
        {E_TAKE: "active", E_READ: "active"},
        (_P(E_TAKE, gap=600), _P(E_READ, "read", "dot", gap=1200)),
    ),
    (
        "Workers scale up",
        "Scaling up",
        "blue",
        c.WORKER,
        (KEDA, c.NATS),
        {E_TAKE: "active", E_STORE: "active", E_SCALE: "active"},
        (_P(E_SCALE, "read", "dot", gap=1400), _P(E_TAKE, gap=300), _P(E_TAKE, gap=300)),
    ),
    (
        "Queue drains",
        "Draining",
        "green",
        c.NATS,
        (c.WORKER, c.POSTGRES),
        {E_TAKE: "active", E_STORE: "active"},
        (_P(E_TAKE, gap=200), _P(E_TAKE, gap=200), _P(E_STORE, "read", "dot", gap=300)),
    ),
    (
        "Scale back down",
        "Calm",
        "green",
        c.WORKER,
        (KEDA,),
        {E_SCALE: "active"},
        (_P(E_SCALE, "read", "dot", gap=2000),),
    ),
)
SCALING_TITLES = (
    "Idle at the floor",
    "Send a burst",
    "The queue fills",
    "Workers scale up",
    "The queue drains",
    "Scale back down",
)


def scaling_objects(ceiling: int) -> tuple[SceneObject, ...]:
    n = max(2, min(MAX_TILES, ceiling))
    workers = _worker_objects(3.8, -4.6, n, 3)
    workers[0] = replace(workers[0], status=False)
    return (
        SceneObject(BURST, "box", 3.8, 3.8, "amber", "Burst tool", "burst"),
        SceneObject(c.NATS, "queue", 3.8, 0, "paper", NAMES[c.NATS], a=1.5, slots=6),
        SceneObject(KEDA, "box", -0.4, -4.6, "peach", "KEDA", "gear"),
        *workers,
        SceneObject(c.POSTGRES, "cyl", 8.4, -4.6, "blue", NAMES[c.POSTGRES]),
    )


def scaling_phase(
    depth: int | None,
    ready: int | None,
    desired: int | None,
    floor: int,
    ceiling: int | None = None,
) -> int:
    """The step (0-based) the observed numbers correspond to after a burst was sent.

    Workers are still being added while fewer are ready than Kubernetes asks for, or than
    the scaling rule will ask for at this queue depth (`ceiling` given): from a floor of 0
    KEDA first asks for one Worker and only then for the rest, and for that moment
    "ready = asked for" does not mean the scale-up is over."""
    ready, desired = ready or 0, desired or 0
    if depth:
        if ready <= floor and desired <= floor:
            return 2
        if ceiling is not None:
            desired = max(desired, _wanted(depth, floor, ceiling))
        return 3 if ready < desired else 4
    return 5


def burst_window(samples: Sequence[Any], floor: int) -> list[Any]:
    """The samples of the latest burst: from the last quiet sample before it (nothing
    waiting, no Worker above the floor) to the newest one. The charts then show the burst,
    not the quiet half hour before it. Samples have `queue_depth` and `workers`."""

    def quiet(sample: Any) -> bool:
        return not (sample.queue_depth or 0) and (sample.workers or 0) <= floor

    end = len(samples)
    while end > 0 and quiet(samples[end - 1]):
        end -= 1  # the quiet tail after the burst stays in the picture
    start = end
    while start > 0 and not quiet(samples[start - 1]):
        start -= 1
    return list(samples[max(0, start - 1) :])


def _wanted(depth: int, floor: int, ceiling: int) -> int:
    return max(floor, min(ceiling, math.ceil(depth / LAG_THRESHOLD)))


def _scaling_state(
    index: int,
    ids: Sequence[str],
    tiles: Sequence[str],
    depth: int,
    ready: int,
    starting: int,
    floor: int,
) -> SceneState:
    _, _, _, focus, near, modes, packets = _SCALING_STEPS[index]
    shown = list(tiles[: ready + starting])
    pal = {t: "blue" for t in shown[floor:ready]}
    pal.update({t: "amber" for t in shown[ready:]})
    edges = {e.id: "past" for e in SCALING_EDGES}
    edges.update(modes)
    words = f"{ready} replicas" if not starting else f"{ready} of {ready + starting} replicas"
    return SceneState(
        show=(*(i for i in ids if i not in tiles), *shown),
        focus=(focus,),
        near=near,
        edges=edges,
        slots={c.NATS: _slots(depth, 6, 6)},
        callouts=(
            Callout(c.NATS, f"{depth} waiting", "amber" if depth else "paper", key="depth"),
            Callout(c.WORKER, words, "blue" if ready > floor else "green", key="replicas", dy=-24),
        ),
        packets=packets,
        pal=pal,
    )


def scaling_document(
    floor: int | None,
    ceiling: int | None,
    *,
    live: ScalingView | None = None,
    sent: int | None = None,
    can_send: bool = False,
    replayed: bool = False,
) -> SceneDocument:
    """The six steps. Without `live` (and `sent`) the numbers are a recorded sequence:
    invented, shaped by the real rule. With them every step shows what is observed now;
    the page moves on when `scaling_phase` does."""
    floor = floor if floor is not None else 2
    ceiling = max(ceiling if ceiling is not None else 6, floor)
    objects = scaling_objects(ceiling)
    ids = [o.id for o in objects]
    tiles = [o.id for o in objects if o.lift]
    cap = len(tiles)
    burst = sent or RECORDED_BURST
    peak = round(burst * 0.9)
    wanted = _wanted(peak, floor, ceiling)
    rule = f"1 replica per {LAG_THRESHOLD} waiting"
    observed = live is not None and sent is not None

    # (depth, ready, starting, processed) per step of the recorded sequence
    recorded = (
        (0, floor, 0, 0),
        (round(burst * 0.7), floor, 0, 0),
        (peak, floor, 0, burst - peak),
        (round(burst * 0.68), wanted, 0, round(burst * 0.32)),
        (0, wanted, 0, burst),
        (0, floor, 0, burst),
    )
    texts = (
        (
            f"Nothing is waiting. {floor} Workers run anyway: that is the floor, so the "
            "first mail never waits for a start.",
            f"KEDA reads the queue depth every {POLLING_SECONDS} seconds and has nothing to do.",
        ),
        (
            f"The burst tool puts {burst} synthetic Inbound Mails into the queue within seconds.",
            "They are categorised by a stand-in and go no further: no language model, no "
            "Conversation, no Agent Reply.",
        ),
        (
            "The Workers at the floor cannot keep up: mail is waiting.",
            "KEDA's next reading sees the depth and works out how many replicas it should ask for.",
        ),
        (
            "KEDA asks for more replicas, up to the ceiling. New Workers start within "
            "seconds and take mail as soon as they are ready.",
            "The replicas at the floor are green; the added ones are blue, and amber "
            "while they are still starting.",
        ),
        (
            "More Workers empty the queue faster than the floor could.",
            "Every burst mail is stored with its Category.",
        ),
        (
            f"Once nothing has been waiting for {SCALE_DOWN_SECONDS} seconds, the "
            "scale-down window, the added Workers leave.",
            "The replicas at the floor stay: ALC is back where it started.",
        ),
    )
    facts = (
        (("Floor", f"{floor} replicas"), ("Ceiling", f"{ceiling} replicas"), ("Rule", rule)),
        (("Sent", f"{burst} Inbound Mails"), ("Within", "a few seconds")),
        (
            ("Waiting", str(peak)),
            (
                "Wanted",
                f"{peak} ÷ {LAG_THRESHOLD} → {math.ceil(peak / LAG_THRESHOLD)}, at most {ceiling}",
            ),
        ),
        (("Replicas", f"{floor} → {wanted}"), ("Read every", f"{POLLING_SECONDS} s")),
        (("Processed", f"{burst} of {burst}"),),
        (
            ("Replicas", f"{wanted} → {floor}"),
            ("Window", f"{SCALE_DOWN_SECONDS} s without backlog"),
        ),
    )
    steps = []
    for i, (short, kind, tone, *_rest) in enumerate(_SCALING_STEPS):
        depth, ready, starting, processed = recorded[i]
        step_facts = facts[i]
        notes: tuple[Note, ...] = ()
        if observed:
            depth = live.queue_depth or 0
            ready = live.ready if live.ready is not None else floor
            desired = live.desired if live.desired is not None else ready
            starting = max(0, desired - ready)
            processed = max(0, burst - depth)
            step_facts = (
                ("Waiting now", str(depth)),
                (
                    "Running now",
                    f"{ready} of {desired} wanted"
                    if live.ready is not None
                    else "unknown: replica counts are not available",
                ),
                ("Floor / ceiling", f"{floor} / {ceiling}"),
                ("Rule", rule),
            )
            label = "Replayed recording" if replayed else "Observed now"
            notes = (Note(label, live.phrase, "amber" if replayed else "blue", "i"),)
        elif i == 0:
            notes = (
                Note(
                    "Recorded sequence",
                    "These numbers are invented to show the rule; they are not this "
                    "system's numbers. "
                    + (
                        "Send a burst in step 2 to see the real ones."
                        if can_send
                        else "The Live page shows the real ones."
                    ),
                    "sand",
                    "i",
                ),
            )
        ready, starting = min(ready, cap), min(starting, max(0, cap - ready))
        steps.append(
            Step(
                title=SCALING_TITLES[i],
                short=short,
                kind=kind,
                kind_tone=tone,
                tone="amber" if i in (1, 2) else "",
                text=texts[i],
                facts=step_facts,
                notes=notes,
                state=_scaling_state(i, ids, tiles, depth, ready, starting, floor),
                tiles={
                    "depth": depth,
                    "replicas": f"{ready}" if not starting else f"{ready} of {ready + starting}",
                    "processed": f"{processed} of {burst}",
                    "mode": ("replayed" if replayed else "observed now")
                    if observed
                    else "recorded",
                },
                links=(Link("Worker scaling, live", "/architecture#scaling"),) if i == 5 else (),
                key=short,
            )
        )
    return SceneDocument(
        SCALING_DESCRIPTION,
        objects,
        SCALING_EDGES,
        tuple(steps),
        SCALING_TILES,
        SCALING_LEGEND,
        max_zoom=1.35,
    )


def recorded_series(floor: int, ceiling: int, burst: int = RECORDED_BURST) -> dict:
    """The recorded sequence as two series for the demo's charts, and the time of each
    step: seconds since the start. Invented, shaped by the real rule."""
    peak = round(burst * 0.9)
    wanted = _wanted(peak, floor, ceiling)
    end = 130 + SCALE_DOWN_SECONDS
    return {
        "depth": [
            [0, 0],
            [20, 0],
            [25, round(burst * 0.35)],
            [30, round(burst * 0.7)],
            [40, peak],
            [60, round(burst * 0.68)],
            [80, round(burst * 0.3)],
            [100, round(burst * 0.05)],
            [110, 0],
            [end + 20, 0],
        ],
        "replicas": [
            [0, floor],
            [45, floor],
            [50, wanted],
            [end, wanted],
            [end + 1, floor],
            [end + 20, floor],
        ],
        "times": [20, 30, 40, 60, 110, end + 10],
        "max_depth": burst,
        "max_replicas": ceiling,
        "floor": floor,
    }


# --- a recorded burst, replayed (developer tool and tests) ---------------------------------

REPLAY_STEP_SECONDS = 5  # one frame per refresh of the page
# (share of the burst still waiting, replicas ready, replicas wanted); "floor" / "want"
# stand for the configured floor and what the rule asks for at the burst's peak.
REPLAY_FRAMES: tuple[tuple[float, str, str], ...] = (
    (0.9, "floor", "floor"),  # the burst waits; nothing asked for yet
    (0.96, "floor", "want"),  # KEDA asked for more
    (0.8, "half", "want"),  # some have started
    (0.62, "want", "want"),  # all ready: the queue drains
    (0.3, "want", "want"),
    (0.06, "want", "want"),
    (0.0, "want", "want"),  # empty: the scale-down window runs
    (0.0, "want", "want"),
    (0.0, "floor", "floor"),  # back at the floor
)


@dataclass(frozen=True)
class ReplaySample:
    """One frame as a scaling sample: seconds since the burst, depth, running Workers."""

    seconds: int
    queue_depth: int
    workers: int


def replay_frame(frame: int, floor: int, ceiling: int, burst: int) -> tuple[int, int, int]:
    """(waiting, ready, wanted) of one frame of the recorded burst. Deterministic."""
    share, ready, wanted = REPLAY_FRAMES[max(0, min(frame, len(REPLAY_FRAMES) - 1))]
    want = _wanted(round(burst * 0.96), floor, ceiling)
    counts = {"floor": floor, "want": want, "half": floor + max(1, (want - floor) // 2)}
    return round(burst * share), min(counts[ready], want), counts[wanted]


def replay_view(frame: int, floor: int, ceiling: int, burst: int) -> ScalingView:
    """The frame as the strip's view, with the same phrases as the real one."""
    from alc.status.scaling import _phrase

    depth, ready, wanted = replay_frame(frame, floor, ceiling, burst)
    phrase, tone = _phrase(ready, wanted, floor, ceiling, depth)
    return ScalingView(ready, wanted, floor, ceiling, depth, phrase, tone)


def replay_samples(frame: int, floor: int, ceiling: int, burst: int) -> list[ReplaySample]:
    """The samples up to and including `frame`, one per REPLAY_STEP_SECONDS, after a
    calm one before the burst."""
    last = max(0, min(frame, len(REPLAY_FRAMES) - 1))
    out = [ReplaySample(0, 0, floor)]
    for i in range(last + 1):
        depth, ready, _ = replay_frame(i, floor, ceiling, burst)
        out.append(ReplaySample((i + 1) * REPLAY_STEP_SECONDS, depth, ready))
    return out
