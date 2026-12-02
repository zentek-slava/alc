"""Where the system graph's nodes, edges and labels go on the Architecture page.

Coordinates are in graph units on a canvas WIDTH units wide (the SVG viewBox). The
stylesheet maps them to positions with `gx-N` / `gy-N` classes (N = units / 10) and
`--graph-unit: calc(100cqw / WIDTH)`, so no element needs a `style` attribute (the CSP
forbids inline styles). Pure: no I/O.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace

from alc.status import components as c
from alc.status.derive import NOT_BUILT
from alc.status.graph import BUSY, FLOWING, GraphEdge, GraphNode, SystemGraph

WIDTH = 1220
GRID = 10
NODE_W = 150
HALF_W = NODE_W // 2
HALF_H = 40  # nominal; tiles size to their content and edges end underneath them
PITCH = 130  # vertical distance between stacked replicas
SALESFORCE_DROP = 190  # Scheduler to Salesforce (room for the label between them)

COL = (80, 320, 560, 800, 1040)
TOP = 100  # centre line of the top band (externals, OpenAI)
BRACKET_X = 1180  # control x of the brackets on the right of the database
LABEL_RIGHT_X = 1170
POPOVER_ROOM = 280  # labels closer than this to the bottom open their popover upwards

# Every edge has its own label. Labels are placed greedily on their own curve: the
# preferred point first, then points further along it, until one keeps clear of the
# labels already placed and of the tiles. Sizes in graph units (a label's 40 px target).
LABEL_W = 100
LABEL_H = 44
CURVE_STEPS = (0.5, 0.4, 0.6, 0.3, 0.7, 0.35, 0.65, 0.25, 0.75, 0.2, 0.8)

# Dots per edge and seconds per trip.
DOTS = {FLOWING: (2, 3.0), BUSY: (3, 1.5)}

STAGES = (
    ("Mailbox", (c.GRAPH,)),
    ("Poller", (c.POLLER,)),
    ("Queue", (c.NATS,)),
    ("Workers", (c.WORKER, c.OPENAI)),
    ("Database", (c.POSTGRES,)),
    ("UI", (c.WEB, c.KUBERNETES)),
    ("Background jobs", (c.SCHEDULER,)),
    ("External systems", (c.SNOWFLAKE, c.SENDGRID, c.MYNATURE, c.ZENTEK_CONNECT, c.SALESFORCE)),
    *((("Later", NOT_BUILT),) if NOT_BUILT else ()),
)

# The top band, left to right: drawn above the Workers, reached by a fan from Worker 1.
# It starts one slot in, where the first slot was Salesforce's before it moved under
# the Scheduler (its Case comes from the Scheduler's timer pass).
TOP_BAND = (*NOT_BUILT, c.MYNATURE, c.ZENTEK_CONNECT, c.SENDGRID)
TOP_BAND_START = 1 - len(NOT_BUILT)


@dataclass(frozen=True)
class Point:
    x: float
    y: float


@dataclass(frozen=True)
class PlacedNode:
    node: GraphNode
    x: int
    y: int

    @property
    def position(self) -> str:
        return f"gx-{self.x // GRID} gy-{self.y // GRID}"


@dataclass(frozen=True)
class Dot:
    begin: str  # SMIL begin offset, e.g. "-1.5s"


@dataclass(frozen=True)
class PlacedEdge:
    edge: GraphEdge
    d: str
    label_x: int
    label_y: int
    source_name: str
    target_name: str
    dur: str = ""
    dots: tuple[Dot, ...] = ()
    opens_up: bool = False  # near the bottom of the canvas the popover opens upwards

    @property
    def position(self) -> str:
        return f"gx-{self.label_x // GRID} gy-{self.label_y // GRID}"

    @property
    def align(self) -> str:
        """Which way the payload popover opens, so it stays on the canvas."""
        if self.label_x > WIDTH * 0.62:
            return "end"
        if self.label_x < WIDTH * 0.22:
            return "start"
        return "center"

    @property
    def classes(self) -> str:
        up = " glabel--up" if self.opens_up else ""
        return f"glabel--{self.edge.kind} glabel--{self.align}{up} {self.position}"


@dataclass(frozen=True)
class Stage:
    title: str
    nodes: tuple[PlacedNode, ...]


@dataclass(frozen=True)
class GraphLayout:
    width: int
    height: int
    stages: tuple[Stage, ...]
    edges: tuple[PlacedEdge, ...]
    key: str  # changes whenever the edge layer would render differently

    @property
    def nodes(self) -> tuple[PlacedNode, ...]:
        return tuple(n for s in self.stages for n in s.nodes)


def _snap(value: float) -> int:
    return round(value / GRID) * GRID


def _stack(centre: float, count: int) -> list[int]:
    return [_snap(centre + (i - (count - 1) / 2) * PITCH) for i in range(count)]


def _bezier(p0: Point, c1: Point, c2: Point, p3: Point, t: float) -> Point:
    u = 1 - t
    x = u**3 * p0.x + 3 * u * u * t * c1.x + 3 * u * t * t * c2.x + t**3 * p3.x
    y = u**3 * p0.y + 3 * u * u * t * c1.y + 3 * u * t * t * c2.y + t**3 * p3.y
    return Point(x, y)


def _path(p0: Point, c1: Point, c2: Point, p3: Point) -> str:
    def f(p: Point) -> str:
        return f"{p.x:g} {p.y:g}"

    return f"M {f(p0)} C {f(c1)}, {f(c2)}, {f(p3)}"


def layout_graph(graph: SystemGraph) -> GraphLayout:
    pos: dict[str, Point] = {}

    pollers = graph.of(c.POLLER)
    workers = graph.of(c.WORKER)
    webs = graph.of(c.WEB)
    schedulers = graph.of(c.SCHEDULER)

    # Main row: tall enough above the worker stack for the fan to the externals.
    tallest = max(len(workers), len(pollers))
    main = _snap(TOP + HALF_H + 120 + HALF_H + (tallest - 1) / 2 * PITCH)
    for node, y in zip(pollers, _stack(main, len(pollers)), strict=True):
        pos[node.id] = Point(COL[1], y)
    for node, y in zip(workers, _stack(main, len(workers)), strict=True):
        pos[node.id] = Point(COL[3], y)
    pos[c.GRAPH] = Point(COL[0], main)
    pos[c.NATS] = Point(COL[2], main)
    pos[c.POSTGRES] = Point(COL[4], main)
    pos[c.OPENAI] = Point(COL[4], TOP)
    for i, key in enumerate(TOP_BAND, start=TOP_BAND_START):
        pos[key] = Point(COL[0] + i * 180, TOP)

    stack_bottom = main + (tallest - 1) / 2 * PITCH + HALF_H
    arc_low = stack_bottom + 50  # the Poller → Database arc runs under the stacks
    bottom = _snap(arc_low + 90)
    for i, node in enumerate(webs):
        pos[node.id] = Point(COL[4], bottom + i * PITCH)
    pos[c.KUBERNETES] = Point(COL[3], _snap(bottom + (len(webs) - 1) / 2 * PITCH))
    for i, node in enumerate(schedulers):
        pos[node.id] = Point(COL[4], bottom + (len(webs) + i) * PITCH)
    # Order history sits low, between the Workers (lookups) and the Scheduler (refresh).
    pos[c.SNOWFLAKE] = Point(COL[2], bottom)
    # Salesforce sits under the Scheduler, whose timer pass asks for its Cases, far
    # enough down that the edge's label fits between the two (taller) tiles.
    if c.SALESFORCE not in TOP_BAND:
        last = bottom + (len(webs) + max(len(schedulers), 1) - 1) * PITCH
        pos[c.SALESFORCE] = Point(COL[4], last + SALESFORCE_DROP)
    lowest = max(p.y for p in pos.values())
    height = _snap(lowest + HALF_H + 50)

    placed = {n.id: PlacedNode(n, int(pos[n.id].x), int(pos[n.id].y)) for n in graph.nodes}

    edges = tuple(
        replace(placed_edge, opens_up=placed_edge.label_y > height - POPOVER_ROOM)
        for placed_edge in _place_labels(
            [_place_edge(e, graph, pos, main, arc_low) for e in graph.edges], pos
        )
    )
    stages = tuple(
        Stage(title, tuple(placed[n.id] for n in graph.nodes if n.component in keys))
        for title, keys in STAGES
    )
    key = hashlib.sha256(
        repr(
            (
                height,
                [(n.node.id, n.x, n.y) for n in placed.values()],
                [(e.edge.id, e.d, e.edge.traffic, e.label_x, e.label_y) for e in edges],
            )
        ).encode()
    ).hexdigest()[:16]
    return GraphLayout(WIDTH, height, stages, edges, key)


def _clear(p: Point, taken: list[Point], tiles: list[Point]) -> bool:
    return all(abs(p.x - q.x) >= LABEL_W or abs(p.y - q.y) >= LABEL_H for q in taken) and all(
        abs(p.x - t.x) >= HALF_W or abs(p.y - t.y) >= HALF_H for t in tiles
    )


def _place_labels(
    placed: list[tuple[PlacedEdge, list[Point]]], pos: dict[str, Point]
) -> list[PlacedEdge]:
    tiles = list(pos.values())
    taken: list[Point] = []
    out = []
    for edge, candidates in placed:
        snapped = [Point(_snap(c.x), _snap(c.y)) for c in candidates]
        free = [c for c in snapped if _clear(c, taken, [])]
        best = next((c for c in free if _clear(c, [], tiles)), free[0] if free else snapped[0])
        taken.append(best)
        out.append(replace(edge, label_x=int(best.x), label_y=int(best.y)))
    return out


def _place_edge(
    edge: GraphEdge, graph: SystemGraph, pos: dict[str, Point], main: int, arc_low: float
) -> tuple[PlacedEdge, list[Point]]:
    a, b = pos[edge.source], pos[edge.target]
    src, dst = graph.node(edge.source), graph.node(edge.target)
    label_at = 0.5
    label_dy = 0.0

    if dst.component in TOP_BAND:
        # fan from the top of the first Worker up to the externals
        p0, p3 = Point(a.x, a.y - HALF_H), Point(b.x, b.y + HALF_H)
        c1, c2 = Point(a.x, a.y - HALF_H - 60), Point(b.x, b.y + HALF_H + 60)
        label_at = 0.5
    elif src.component == c.SCHEDULER and dst.component == c.SALESFORCE:
        # straight down from the Scheduler into the Salesforce tile under it
        p0, p3 = Point(a.x, a.y + HALF_H), Point(b.x, b.y - HALF_H)
        c1, c2 = Point(a.x, a.y + HALF_H + 20), Point(b.x, b.y - HALF_H - 20)
    elif src.component == c.POLLER and dst.component == c.POSTGRES:
        # arc under the queue and the worker stack, up into the database's bottom
        p0, p3 = Point(a.x, a.y + HALF_H), Point(b.x - 40, b.y + HALF_H)
        depth = (arc_low - p0.y) / 0.75
        c1, c2 = Point(p0.x, p0.y + depth), Point(p3.x, p3.y + depth)
    elif dst.component == c.POSTGRES and src.component in (c.WEB, c.SCHEDULER):
        # bracket on the right of the database
        p0, p3 = Point(a.x + HALF_W, a.y), Point(b.x + HALF_W, b.y + 12)
        c1, c2 = Point(BRACKET_X, p0.y), Point(BRACKET_X, p3.y)
    elif dst.component == c.SNOWFLAKE and src.component == c.WORKER:
        # down from the Worker's bottom into the right side of the order history
        p0, p3 = Point(a.x - 30, a.y + HALF_H), Point(b.x + HALF_W, b.y - 10)
        c1, c2 = Point(p0.x, p3.y - 10), Point(p0.x, p3.y - 10)
        label_at = 0.8
    elif dst.component == c.SNOWFLAKE:
        # from the Scheduler's left, under the Kubernetes tile, up into the order history
        p0, p3 = Point(a.x - HALF_W, a.y), Point(b.x, b.y + HALF_H)
        c1, c2 = Point(b.x + 60, a.y), Point(b.x, a.y)
        label_at = 0.3
    elif dst.component == c.KUBERNETES:
        p0, p3 = Point(a.x - HALF_W, a.y), Point(b.x + HALF_W, b.y)
        mid = (p0.x + p3.x) / 2
        c1, c2 = Point(mid, p0.y), Point(mid, p3.y)
    elif dst.component == c.OPENAI:
        p0, p3 = Point(a.x + HALF_W, a.y - 12), Point(b.x - HALF_W, b.y)
        mid = (p0.x + p3.x) / 2
        c1, c2 = Point(mid, p0.y), Point(mid, p3.y)
    else:
        # left to right, side to side
        dy = 12 if (src.component, dst.component) == (c.WORKER, c.POSTGRES) else 0
        p0, p3 = Point(a.x + HALF_W, a.y + dy), Point(b.x - HALF_W, b.y)
        mid = (p0.x + p3.x) / 2
        c1, c2 = Point(mid, p0.y), Point(mid, p3.y)
        if a.y == b.y:
            label_dy = -30  # straight edges carry their label just above the line

    # An edge repeated per replica has a label per copy, each at its own curve's middle;
    # a single copy keeps the tidier shared positions below.
    copies = sum(
        1
        for e in graph.edges
        if graph.node(e.source).component == src.component
        and graph.node(e.target).component == dst.component
    )
    shared = copies == 1
    if shared and src.component == c.WORKER and dst.component == c.POSTGRES:
        label = Point((p0.x + p3.x) / 2, main)
    elif shared and src.component == c.NATS:
        label = Point((p0.x + p3.x) / 2, main)
    elif shared and dst.component == c.KUBERNETES:
        label = Point((p0.x + p3.x) / 2, pos[c.KUBERNETES].y)
    elif dst.component == c.POSTGRES and src.component == c.WEB:
        label = Point(LABEL_RIGHT_X, (p3.y + p0.y) / 2)
    elif dst.component == c.POSTGRES and src.component == c.SCHEDULER:
        label = Point(LABEL_RIGHT_X, p0.y)
    else:
        label = _bezier(p0, c1, c2, p3, label_at)
        label = Point(label.x, label.y + (label_dy if shared else 0))

    dots: tuple[Dot, ...] = ()
    dur = ""
    if edge.traffic in DOTS and edge.kind in ("mail", "read"):
        count, seconds = DOTS[edge.traffic]
        dur = f"{seconds:g}s"
        dots = tuple(Dot(f"{-i * seconds / count:g}s") for i in range(count))

    candidates = [label] + [_bezier(p0, c1, c2, p3, t) for t in CURVE_STEPS]
    return (
        PlacedEdge(
            edge,
            _path(p0, c1, c2, p3),
            _snap(label.x),
            _snap(label.y),
            src.name,
            dst.name,
            dur,
            dots,
        ),
        candidates,
    )
