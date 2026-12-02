"""Where the system graph's nodes, edges and labels go on the Architecture page.

Coordinates are in graph units on a canvas WIDTH units wide (the SVG viewBox). The
stylesheet maps them to positions with `gx-N` / `gy-N` classes (N = units / 10) and
`--graph-unit: calc(100cqw / WIDTH)`, so no element needs a `style` attribute (the CSP
forbids inline styles). Pure: no I/O.

Tiles size to their text, so the layout estimates each tile's height from its text (on
the narrowest canvas, where text wraps most) and gives the tile exactly that height with
a `gh-N` class. Edges that end on a tile's top or bottom, and labels near a tile, then
know where its rim is, however many lines a status detail has.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, replace

from alc.status import components as c
from alc.status.derive import NOT_BUILT
from alc.status.graph import BUSY, FLOWING, RUSH, GraphEdge, GraphNode, SystemGraph

WIDTH = 1340
GRID = 10
NODE_W = 150
HALF_W = NODE_W // 2
HALF_H = 50  # the smallest tile is 100 units tall
PITCH = 140  # vertical distance between stacked replicas of the smallest tile

# Column centres. The gaps between the tiles are sized for what they carry: one label
# before the Poller and the Queue, a label per replica around the Workers.
COL = (120, 380, 620, 880, 1160)
# The External systems zone: five tiles above the Workers, reached by a fan from Worker 1.
# The Scheduler reaches three of them from its left side, on three stubs (directory
# refresh, reminder, Case) that rise along rails at the canvas's left rim: the refresh
# into the order history's left side, the reminder and the Case along lanes inside the
# zone's head, above its tiles, down into SendGrid's and Salesforce's tops. The paths
# nest (lower stub, outer rail, higher lane, further target), so they never cross.
BAND = (c.SNOWFLAKE, c.ZENTEK_CONNECT, c.MYNATURE, c.SENDGRID, c.SALESFORCE, *NOT_BUILT)
BAND_GAP = 120  # from the band's bottom to Worker 1's top: room for the fan's labels
LEFT_RAIL_X = 20
# (stub offset from the Scheduler's centre line, rail x, lane y, label x) per target
SCHEDULER_OUT = {
    c.SNOWFLAKE: (-30, LEFT_RAIL_X, None, 0),
    c.SENDGRID: (0, 14, 70, -110),
    c.SALESFORCE: (30, 8, 55, -220),
}
EXTERNAL_HEAD = 80  # the External systems zone's head: its caption, then the two lanes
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
LABEL_LEFT_X = COL[4] - HALF_W - 60  # the directory refresh label, left of the Scheduler
RAIL_RIGHT_X = WIDTH - 20
RAIL_R = 12  # corner radius where a stub turns into its rail
DB_ENTRY = 12  # the database rails enter the database this far below its centre line
ZONE_PAD = 15  # a zone's rim keeps this far from the tiles it groups
ZONE_HEAD = 50  # room for the zone's caption above its tiles
ZONE_TOP = 10
POPOVER_ROOM = 280  # labels closer than this to the bottom open their popover upwards
# The legend sits under the Poller → Database arc, left of the bottom zone, above the
# directory refresh rail. Reserved room on the narrowest canvas, in graph units.
LEGEND_X = 40
LEGEND_W = 380
LEGEND_H = 190

# Every edge has its own label. Labels are placed greedily on their own curve: the
# preferred point first, then points further along it, until one keeps clear of the
# labels already placed and of the tiles. Sizes in graph units (a label's 40 px target).
LABEL_W = 100
LABEL_H = 44
LABEL_CLEAR = 12  # half a one-line label: how far a label's centre keeps from a tile
CURVE_STEPS = (0.5, 0.4, 0.6, 0.3, 0.7, 0.35, 0.65, 0.25, 0.75, 0.2, 0.8)

# Tile text on the narrowest canvas (1036 px for WIDTH units: tile text 12 px, names
# 13 px), in characters per line and graph units per line. Deliberately generous: a
# tile is given this height, so an estimate that is too small would let text overflow.
NAME_CHARS = 10
TEXT_CHARS = 15
NAME_LINE = 21
TEXT_LINE = 22
STATUS_LINE = 25
TILE_PAD = 16 + 6 + 8  # padding, the gap under the name, a margin of safety
TILE_STEP = 20  # heights are multiples of this, so a tile's centre stays on the grid

# Dots per edge and seconds per trip: calm, mail waiting, a backlog (e.g. a burst).
DOTS = {FLOWING: (2, 3.0), BUSY: (3, 1.5), RUSH: (4, 0.8)}

# Rows of tiles that share one height.
ROWS = (
    (*BAND, c.OPENAI),
    (c.GRAPH, c.POLLER, c.NATS, c.WORKER, c.POSTGRES),
    (c.WEB, c.KUBERNETES, c.SCHEDULER),
)

STAGES = (
    ("Mailbox", (c.GRAPH,)),
    ("Poller", (c.POLLER,)),
    ("Queue", (c.NATS,)),
    ("Workers", (c.WORKER, c.OPENAI)),
    ("Database", (c.POSTGRES,)),
    ("UI", (c.WEB, c.KUBERNETES)),
    ("Background jobs", (c.SCHEDULER,)),
    ("External systems", BAND),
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
    height: int = 2 * HALF_H

    @property
    def position(self) -> str:
        return f"gx-{self.x // GRID} gy-{self.y // GRID} gh-{self.height // GRID}"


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
    legend_x: int = LEGEND_X
    legend_y: int = 0

    @property
    def nodes(self) -> tuple[PlacedNode, ...]:
        return tuple(n for s in self.stages for n in s.nodes)

    @property
    def legend_position(self) -> str:
        return f"gx-{self.legend_x // GRID} gy-{self.legend_y // GRID}"


def _snap(value: float) -> int:
    return round(value / GRID) * GRID


def _lines(text: str, width: int) -> int:
    """How many lines `text` takes when wrapped at word boundaries, `width` chars wide."""
    lines, used = 0, width
    for word in text.split():
        if used + 1 + len(word) <= width:
            used += 1 + len(word)
            continue
        lines += math.ceil(len(word) / width)  # a word wider than a line is broken
        used = len(word) % width or width
    return max(lines, 1)


def tile_height(node: GraphNode) -> int:
    """The height a tile is given: enough for its name, status, detail and notes."""
    text = sum(_lines(t, TEXT_CHARS) for t in (node.detail, *node.notes) if t)
    raw = TILE_PAD + NAME_LINE * _lines(node.name, NAME_CHARS) + STATUS_LINE + TEXT_LINE * text
    return max(2 * HALF_H, math.ceil(raw / TILE_STEP) * TILE_STEP)


def _pitch(heights: list[int]) -> int:
    """Distance between stacked replicas: 30 units between the tallest two."""
    return max(PITCH, math.ceil((max(heights, default=0) + 30) / TILE_STEP) * TILE_STEP)


def _stack(centre: float, count: int, pitch: int) -> list[int]:
    return [_snap(centre + (i - (count - 1) / 2) * pitch) for i in range(count)]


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
    # Tiles in one row share the height of the tallest, so the rows stay calm.
    tall: dict[str, int] = {}
    for row in ROWS:
        members = [n for n in graph.nodes if n.component in row]
        height = max((tile_height(n) for n in members), default=2 * HALF_H)
        tall.update({n.id: height for n in members})

    def half(node_id: str) -> float:
        return tall[node_id] / 2

    pollers = graph.of(c.POLLER)
    workers = graph.of(c.WORKER)
    webs = graph.of(c.WEB)
    schedulers = graph.of(c.SCHEDULER)
    band = [n for key in BAND for n in graph.of(key)]

    # Top band: the external systems and the language model share one bottom line, so
    # a tile with a long status grows upwards, away from the fan and its labels.
    band_top = ZONE_TOP + EXTERNAL_HEAD
    band_bottom = band_top + max(tall[n.id] for n in (*band, *graph.of(c.OPENAI)))
    for i, node in enumerate(band):
        x = _snap(COL[0] + i * (COL[3] - COL[0]) / max(len(band) - 1, 1))
        pos[node.id] = Point(x, band_bottom - half(node.id))
    pos[c.OPENAI] = Point(COL[4], band_bottom - half(c.OPENAI))

    # Main row: Worker 1 and Poller 1 start BAND_GAP below the band; every other tile on
    # the row keeps at least that far from it too.
    wp = _pitch([tall[n.id] for n in workers])
    pp = _pitch([tall[n.id] for n in pollers])
    floor = band_bottom + BAND_GAP
    main = max(
        floor + max(tall[n.id] for n in workers) / 2 + (len(workers) - 1) / 2 * wp,
        floor + max(tall[n.id] for n in pollers) / 2 + (len(pollers) - 1) / 2 * pp,
        *(floor + half(key) for key in (c.GRAPH, c.NATS, c.POSTGRES)),
    )
    main = _snap(main)
    for node, y in zip(pollers, _stack(main, len(pollers), pp), strict=True):
        pos[node.id] = Point(COL[1], y)
    for node, y in zip(workers, _stack(main, len(workers), wp), strict=True):
        pos[node.id] = Point(COL[3], y)
    pos[c.GRAPH] = Point(COL[0], main)
    pos[c.NATS] = Point(COL[2], main)
    pos[c.POSTGRES] = Point(COL[4], main)

    main_row = (*pollers, *workers, *graph.of(c.GRAPH), *graph.of(c.NATS), *graph.of(c.POSTGRES))
    stack_bottom = max(pos[n.id].y + half(n.id) for n in main_row)
    arc_low = stack_bottom + 50  # the Poller → Database arc runs under the stacks

    # Bottom zone: the Web replicas, the Kubernetes API beside them, the Scheduler below.
    lower = (*webs, *schedulers, *graph.of(c.KUBERNETES))
    bp = _pitch([tall[n.id] for n in lower])
    bottom = _snap(arc_low + 70 + max(half(n.id) for n in webs))
    for i, node in enumerate(webs):
        pos[node.id] = Point(COL[4], bottom + i * bp)
    pos[c.KUBERNETES] = Point(COL[3], _snap(bottom + (len(webs) - 1) / 2 * bp))
    # The legend needs its room above the first directory refresh rail.
    legend_y = _snap(arc_low + 30)
    first_scheduler = max(bottom + len(webs) * bp, legend_y + LEGEND_H + 30)
    for i, node in enumerate(schedulers):
        pos[node.id] = Point(COL[4], _snap(first_scheduler + i * bp))
    lowest = max(p.y + half(node_id) for node_id, p in pos.items())
    height = _snap(lowest + 50)

    placed = {
        n.id: PlacedNode(n, int(pos[n.id].x), int(pos[n.id].y), tall[n.id]) for n in graph.nodes
    }

    edges = tuple(
        replace(placed_edge, opens_up=placed_edge.label_y > height - POPOVER_ROOM)
        for placed_edge in _place_labels(
            [_place_edge(e, graph, pos, tall, arc_low) for e in graph.edges], pos, tall
        )
    )
    stages = tuple(
        Stage(title, tuple(placed[n.id] for n in graph.nodes if n.component in keys))
        for title, keys in STAGES
    )
    zones = _zones(graph, pos, tall)
    key = hashlib.sha256(
        repr(
            (
                height,
                legend_y,
                [(n.node.id, n.x, n.y, n.height) for n in placed.values()],
                [(e.edge.id, e.d, e.edge.traffic, e.label_x, e.label_y) for e in edges],
                zones,
            )
        ).encode()
    ).hexdigest()[:16]
    return GraphLayout(WIDTH, height, stages, edges, key, zones, LEGEND_X, legend_y)


def _zone(
    title: str,
    nodes: list[str],
    pos: dict[str, Point],
    tall: dict[str, int],
    right=None,
    head: int = ZONE_HEAD,
) -> Zone:
    x = min(pos[n].x for n in nodes) - HALF_W - ZONE_PAD
    y = min(pos[n].y - tall[n] / 2 for n in nodes) - head
    far = right if right is not None else max(pos[n].x for n in nodes) + HALF_W + ZONE_PAD
    low = max(pos[n].y + tall[n] / 2 for n in nodes) + ZONE_PAD
    return Zone(title, int(x), int(y), int(far - x), int(low - y))


def _zones(graph: SystemGraph, pos: dict[str, Point], tall: dict[str, int]) -> tuple[Zone, ...]:
    external = [n.id for n in graph.nodes if n.component in BAND]
    serving = [n.id for n in graph.nodes if n.component in (c.WEB, c.KUBERNETES, c.SCHEDULER)]
    return (
        _zone("External systems", external, pos, tall, head=EXTERNAL_HEAD),
        # reaches the right rim so the rails up to the database start inside it
        _zone("Interface and background jobs", serving, pos, tall, right=WIDTH - 5),
    )


def _clear(p: Point, taken: list[Point], tiles: list[tuple[Point, float]]) -> bool:
    return all(abs(p.x - q.x) >= LABEL_W or abs(p.y - q.y) >= LABEL_H for q in taken) and all(
        abs(p.x - t.x) >= HALF_W or abs(p.y - t.y) >= half for t, half in tiles
    )


def _place_labels(
    placed: list[tuple[PlacedEdge, list[Point]]], pos: dict[str, Point], tall: dict[str, int]
) -> list[PlacedEdge]:
    # A label's centre keeps half a label's height clear of a tile's rim.
    tiles = [(p, tall[node_id] / 2 + LABEL_CLEAR) for node_id, p in pos.items()]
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
    back = RAIL_R if rail_x > p0.x else -RAIL_R  # a rail left of its source runs leftwards
    return (
        f"M {p0.x:g} {p0.y:g} H {rail_x - back:g} "
        f"Q {rail_x:g} {p0.y:g}, {rail_x:g} {p0.y + turn:g} V {p3.y - turn:g} "
        f"Q {rail_x:g} {p3.y:g}, {rail_x + out:g} {p3.y:g} L {p3.x:g} {p3.y:g}"
    )


def _lane(p0: Point, rail_x: float, lane_y: float, p3: Point) -> str:
    """Left along a stub, up the rail at `rail_x`, right along the lane at `lane_y`, then
    down into the target's top at `p3`."""
    r = RAIL_R
    return (
        f"M {p0.x:g} {p0.y:g} H {rail_x + r:g} "
        f"Q {rail_x:g} {p0.y:g}, {rail_x:g} {p0.y - r:g} V {lane_y + r:g} "
        f"Q {rail_x:g} {lane_y:g}, {rail_x + r:g} {lane_y:g} H {p3.x - r:g} "
        f"Q {p3.x:g} {lane_y:g}, {p3.x:g} {lane_y + r:g} L {p3.x:g} {p3.y:g}"
    )


def _place_edge(
    edge: GraphEdge,
    graph: SystemGraph,
    pos: dict[str, Point],
    tall: dict[str, int],
    arc_low: float,
) -> tuple[PlacedEdge, list[Point]]:
    a, b = pos[edge.source], pos[edge.target]
    src, dst = graph.node(edge.source), graph.node(edge.target)
    a_half, b_half = tall[edge.source] / 2, tall[edge.target] / 2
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
    elif src.component == c.SCHEDULER and dst.component in SCHEDULER_OUT:
        # left from the Scheduler, under everything, up the left rim (see SCHEDULER_OUT)
        dy, rail_x, lane_y, label_dx = SCHEDULER_OUT[dst.component]
        p0 = Point(a.x - HALF_W, a.y + dy)
        if lane_y is None:  # into the order history's left side
            p3 = Point(b.x - HALF_W, b.y)
            rail = _rail(p0, rail_x, p3)
        else:  # along a lane in the External systems zone's head, into the tile's top
            p3 = Point(b.x, b.y - b_half - 4)
            rail = _lane(p0, rail_x, lane_y, p3)
        c1, c2 = Point(rail_x, p0.y), Point(rail_x, p3.y)
        fixed_label = Point(LABEL_LEFT_X + label_dx, p0.y)
    elif dst.component in BAND:
        # fan from the top of the first Worker up to the external systems
        p0, p3 = Point(a.x, a.y - a_half), Point(b.x, b.y + b_half + 4)
        c1, c2 = Point(a.x, p0.y - 60), Point(b.x, p3.y + 60)
        label_at = 0.72
    elif src.component == c.POLLER and dst.component == c.POSTGRES:
        # arc under the queue and the worker stack, up into the database's bottom
        p0, p3 = Point(a.x, a.y + a_half), Point(b.x - 40, b.y + b_half)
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
