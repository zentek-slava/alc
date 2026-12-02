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

WIDTH = 1310
GRID = 10
NODE_W = 150
HALF_W = NODE_W // 2
HALF_H = 50  # tiles are at least this tall (min-height in the stylesheet); edges end at their rim
PITCH = 130  # vertical distance between stacked replicas

# Column centres. The gaps between the tiles are sized for what they carry: one label
# before the Poller and the Queue, a label per replica around the Workers.
COL = (90, 350, 590, 850, 1130)
TOP = 110  # centre line of the top band (externals, OpenAI)
# Edges that repeat per replica run along rails: a short stub beside the replica carries
# that copy's label, then the line joins a vertical rail shared with the other copies. So
# every replica's labels sit beside that replica, however many replicas there are.
# A Worker has two stubs on its right (to the language model and to the database) and one
# on its left (from the queue); the Web and Scheduler tiles have one on their right.
STUB = 30  # a Worker's outgoing stubs leave this far above and below its centre line
IN_LABEL_X = COL[3] - HALF_W - 45
RAIL_IN_X = COL[2] + HALF_W + 15
OUT_LABEL_X = COL[3] + HALF_W + 45
RAIL_DB_X = COL[4] - HALF_W - 30
RAIL_MODEL_X = COL[4] - HALF_W - 18
LABEL_RIGHT_X = COL[4] + HALF_W + 45
RAIL_RIGHT_X = WIDTH - 20
RAIL_R = 12  # corner radius where a stub turns into its rail
DB_ENTRY = 12  # the database rail enters the database this far below its centre line
ZONE_PAD = 15  # a zone's rim keeps this far from the tiles it groups
ZONE_HEAD = 50  # room for the zone's caption above its tiles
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
    ("Later", NOT_BUILT),
)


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
class Zone:
    """A quiet captioned region behind a group of tiles (drawn in the edge layer)."""

    title: str
    x: int
    y: int
    width: int
    height: int

    @property
    def caption_position(self) -> str:
        """Where the caption starts: just inside the top-left corner."""
        return f"gx-{(self.x + ZONE_PAD) // GRID} gy-{(self.y + ZONE_PAD + 5) // GRID}"


@dataclass(frozen=True)
class GraphLayout:
    width: int
    height: int
    stages: tuple[Stage, ...]
    edges: tuple[PlacedEdge, ...]
    key: str  # changes whenever the edge layer would render differently
    zones: tuple[Zone, ...] = ()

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
    for i, key in enumerate(NOT_BUILT):
        pos[key] = Point(_snap(COL[0] + i * (COL[3] - COL[0]) / (len(NOT_BUILT) - 1)), TOP)

    stack_bottom = main + (tallest - 1) / 2 * PITCH + HALF_H
    arc_low = stack_bottom + 50  # the Poller → Database arc runs under the stacks
    bottom = _snap(arc_low + 120)
    for i, node in enumerate(webs):
        pos[node.id] = Point(COL[4], bottom + i * PITCH)
    pos[c.KUBERNETES] = Point(COL[3], _snap(bottom + (len(webs) - 1) / 2 * PITCH))
    for i, node in enumerate(schedulers):
        pos[node.id] = Point(COL[4], bottom + (len(webs) + i) * PITCH)
    lowest = max(p.y for p in pos.values())
    height = _snap(lowest + HALF_H + 50)

    placed = {n.id: PlacedNode(n, int(pos[n.id].x), int(pos[n.id].y)) for n in graph.nodes}

    edges = tuple(
        replace(placed_edge, opens_up=placed_edge.label_y > height - POPOVER_ROOM)
        for placed_edge in _place_labels(
            [_place_edge(e, graph, pos, arc_low) for e in graph.edges], pos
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
    return GraphLayout(WIDTH, height, stages, edges, key, _zones(graph, pos))


def _zone(title: str, points: list[Point], right: float | None = None) -> Zone:
    x = min(p.x for p in points) - HALF_W - ZONE_PAD
    y = min(p.y for p in points) - HALF_H - ZONE_HEAD
    far = right if right is not None else max(p.x for p in points) + HALF_W + ZONE_PAD
    low = max(p.y for p in points) + HALF_H + ZONE_PAD
    return Zone(title, int(x), int(y), int(far - x), int(low - y))


def _zones(graph: SystemGraph, pos: dict[str, Point]) -> tuple[Zone, ...]:
    later = [pos[key] for key in NOT_BUILT]
    serving = [pos[n.id] for n in graph.nodes if n.component in (c.WEB, c.KUBERNETES, c.SCHEDULER)]
    return (
        _zone("Connected in a later step", later),
        # reaches the right rim so the brackets up to the database start inside it
        _zone("Interface and background jobs", serving, right=WIDTH - 5),
    )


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


def _rail(p0: Point, rail_x: float, p3: Point) -> str | None:
    """Out along a stub, along the rail at `rail_x`, then into the target at `p3`.

    None when the stub is so close to the target's height that a plain curve is tidier.
    """
    if abs(p3.y - p0.y) < 2 * RAIL_R:
        return None
    turn = RAIL_R if p3.y > p0.y else -RAIL_R
    out = RAIL_R if p3.x > rail_x else -RAIL_R  # a rail right of its target turns back
    return (
        f"M {p0.x:g} {p0.y:g} H {rail_x - RAIL_R:g} "
        f"Q {rail_x:g} {p0.y:g}, {rail_x:g} {p0.y + turn:g} V {p3.y - turn:g} "
        f"Q {rail_x:g} {p3.y:g}, {rail_x + out:g} {p3.y:g} L {p3.x:g} {p3.y:g}"
    )


def _place_edge(
    edge: GraphEdge, graph: SystemGraph, pos: dict[str, Point], arc_low: float
) -> tuple[PlacedEdge, list[Point]]:
    a, b = pos[edge.source], pos[edge.target]
    src, dst = graph.node(edge.source), graph.node(edge.target)
    label_at = 0.5
    label_dy = 0.0
    rail: str | None = None
    fixed_label: Point | None = None

    if src.component == c.WORKER and dst.component in (c.OPENAI, c.POSTGRES):
        to_model = dst.component == c.OPENAI
        p0 = Point(a.x + HALF_W, a.y + (-STUB if to_model else STUB))
        p3 = Point(b.x - HALF_W, b.y if to_model else b.y + DB_ENTRY)
        mid = (p0.x + p3.x) / 2
        c1, c2 = Point(mid, p0.y), Point(mid, p3.y)
        rail = _rail(p0, RAIL_MODEL_X if to_model else RAIL_DB_X, p3)
        fixed_label = Point(OUT_LABEL_X, p0.y)
    elif src.component == c.NATS and dst.component == c.WORKER:
        p0, p3 = Point(a.x + HALF_W, a.y), Point(b.x - HALF_W, b.y)
        mid = (p0.x + p3.x) / 2
        c1, c2 = Point(mid, p0.y), Point(mid, p3.y)
        rail = _rail(p0, RAIL_IN_X, p3)
        fixed_label = Point(IN_LABEL_X, p3.y)
    elif dst.component in NOT_BUILT:
        # fan from the top of the first Worker up to the externals
        p0, p3 = Point(a.x, a.y - HALF_H), Point(b.x, b.y + HALF_H + 4)
        c1, c2 = Point(a.x, a.y - HALF_H - 60), Point(b.x, b.y + HALF_H + 64)
        label_at = 0.72
    elif src.component == c.POLLER and dst.component == c.POSTGRES:
        # arc under the queue and the worker stack, up into the database's bottom
        p0, p3 = Point(a.x, a.y + HALF_H), Point(b.x - 40, b.y + HALF_H)
        depth = (arc_low - p0.y) / 0.75
        c1, c2 = Point(p0.x, p0.y + depth), Point(p3.x, p3.y + depth)
    elif dst.component == c.POSTGRES and src.component in (c.WEB, c.SCHEDULER):
        # a rail on the right, up into the database's right side
        p0, p3 = Point(a.x + HALF_W, a.y), Point(b.x + HALF_W, b.y + DB_ENTRY)
        c1, c2 = Point(RAIL_RIGHT_X, p0.y), Point(RAIL_RIGHT_X, p3.y)
        rail = _rail(p0, RAIL_RIGHT_X, p3)
        fixed_label = Point(LABEL_RIGHT_X, p0.y)
    elif dst.component == c.KUBERNETES:
        p0, p3 = Point(a.x - HALF_W, a.y), Point(b.x + HALF_W, b.y)
        mid = (p0.x + p3.x) / 2
        c1, c2 = Point(mid, p0.y), Point(mid, p3.y)
    else:
        # left to right, side to side
        p0, p3 = Point(a.x + HALF_W, a.y), Point(b.x - HALF_W, b.y)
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
    if fixed_label is not None:
        label = fixed_label
    elif shared and dst.component == c.KUBERNETES:
        label = Point((p0.x + p3.x) / 2, pos[c.KUBERNETES].y)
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
            rail or _path(p0, c1, c2, p3),
            _snap(label.x),
            _snap(label.y),
            src.name,
            dst.name,
            dur,
            dots,
        ),
        candidates,
    )
