"""The Agent page's picture of the Order Draft loop, derived from the compiled LangGraph.

Nodes and transitions come from `compiled.get_graph()`, so the picture cannot drift from
the code: a transition to the graph's end becomes one edge per end state it can lead to
(alc.agent.graph.END_STATES). Labels and descriptions come from alc.agent.graph.STEPS.
Positions and routes are drawn by hand below (the graph is small and its shape matters
for reading it); a node or transition without one still appears, in a spare row, and
tests/test_agent_page.py fails until it gets a proper place.

Coordinates are graph units on a canvas WIDTH units wide, mapped to CSS with the same
gx-N / gy-N / gh-N classes as the Architecture page. Pure: no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass

from langgraph.graph import END, START

from alc.agent.graph import END_STATES, STEPS, TIMER_TRANSITIONS, TRANSITIONS, StepInfo
from alc.domain.orders import DraftState

WIDTH = 1400
HEIGHT = 880
GRID = 10
HALF_W = 75
HALF_H = 60  # every tile on this page is 120 units tall
LABEL_W = 100
LABEL_H = 44
WIDE_LABEL_W = 160  # labels on long runs may use more width (fewer lines)

# Row and column centres.
ROW_A, ROW_B, ROW_C = 180, 460, 730
COL = (90, 330, 570, 810, 1050, 1270)

STALLED = DraftState.STALLED.value
HANDED = DraftState.HANDED_TO_HUMAN.value
CONFIRMED = DraftState.CONFIRMED.value
DECLINED = DraftState.DECLINED.value
END_KEYS = (CONFIRMED, DECLINED, HANDED, STALLED)

POSITIONS: dict[str, tuple[int, int]] = {
    START: (COL[0], ROW_A),
    "extract": (COL[1], ROW_A),
    "resolve": (COL[2], ROW_A),
    "collect": (COL[3], ROW_A),
    "confirm": (COL[4], ROW_A),
    HANDED: (COL[5], ROW_A),
    STALLED: (COL[2], ROW_B),
    "wait": (COL[3], ROW_B),
    "interpret": (COL[4], ROW_B),
    DECLINED: (COL[5], ROW_B),
    "finalise": (COL[4], ROW_C),
    CONFIRMED: (COL[5], ROW_C),
}

# Transitions that are not in the graph yet (dashed). None at the moment: Stalled is
# reached by the scheduler's timer pass (TIMER_TRANSITIONS).
PLANNED: dict[tuple[str, str], str] = {}


def _h(x0, y0, x1, y1) -> str:
    """A straight line."""
    return f"M {x0} {y0} L {x1} {y1}"


def _curve(x0, y0, x1, y1, vertical: bool = True) -> str:
    """A soft S-curve that leaves and arrives vertically (or horizontally)."""
    if vertical:
        my = (y0 + y1) / 2
        return f"M {x0} {y0} C {x0} {my:g}, {x1} {my:g}, {x1} {y1}"
    mx = (x0 + x1) / 2
    return f"M {x0} {y0} C {mx:g} {y0}, {mx:g} {y1}, {x1} {y1}"


def _ortho(points: list[tuple[int, int]], r: int = 12) -> str:
    """Straight segments through `points` with rounded corners."""
    out = [f"M {points[0][0]} {points[0][1]}"]
    for (ax, ay), (bx, by), (cx, cy) in zip(points, points[1:], points[2:], strict=False):
        dx1, dy1 = (bx > ax) - (bx < ax), (by > ay) - (by < ay)
        dx2, dy2 = (cx > bx) - (cx < bx), (cy > by) - (cy < by)
        out.append(f"L {bx - dx1 * r} {by - dy1 * r}")
        out.append(f"Q {bx} {by}, {bx + dx2 * r} {by + dy2 * r}")
    out.append(f"L {points[-1][0]} {points[-1][1]}")
    return " ".join(out)


T, B = -HALF_H, HALF_H  # top and bottom rim offsets
L, R = -HALF_W, HALF_W  # left and right rim offsets
xa = {k: v[0] for k, v in POSITIONS.items()}
ya = {k: v[1] for k, v in POSITIONS.items()}

# Routes and label points per transition (None: no label, the target tile says it).
# (path, label point or None, wide label?) — the third item is optional.
ROUTES: dict[tuple[str, str], tuple] = {
    (START, "extract"): (_h(xa[START] + R, ROW_A, xa["extract"] + L, ROW_A), None),
    ("extract", "resolve"): (_h(xa["extract"] + R, ROW_A, xa["resolve"] + L, ROW_A), (450, ROW_A)),
    ("resolve", "collect"): (_h(xa["resolve"] + R, ROW_A, xa["collect"] + L, ROW_A), (690, ROW_A)),
    ("collect", "confirm"): (_h(xa["collect"] + R, ROW_A, xa["confirm"] + L, ROW_A), (930, ROW_A)),
    ("extract", "collect"): (
        _ortho([(310, ROW_A + T), (310, 90), (790, 90), (790, ROW_A + T)]),
        (450, 90),
        True,
    ),
    ("resolve", HANDED): (
        _ortho([(590, ROW_A + T), (590, 35), (1300, 35), (1300, ROW_A + T)]),
        (950, 35),
        True,
    ),
    ("collect", HANDED): (
        _ortho([(830, ROW_A + T), (830, 65), (1240, 65), (1240, ROW_A + T)]),
        (1130, 65),
        True,
    ),
    ("resolve", "wait"): (_curve(590, ROW_A + B, 770, ROW_B + T), (680, 320)),
    ("collect", "wait"): (_h(810, ROW_A + B, 810, ROW_B + T), (810, 320)),
    ("confirm", "wait"): (_curve(1030, ROW_A + B, 850, ROW_B + T), (940, 320)),
    ("interpret", "confirm"): (_h(1070, ROW_B + T, 1070, ROW_A + B), (1070, 320)),
    ("interpret", HANDED): (_curve(1110, ROW_B + T, 1250, ROW_A + B), (1180, 320)),
    ("wait", "interpret"): (_h(xa["wait"] + R, ROW_B, xa["interpret"] + L, ROW_B), (930, ROW_B)),
    ("wait", STALLED): (_h(xa["wait"] + L, ROW_B, xa[STALLED] + R, ROW_B), (690, ROW_B)),
    ("interpret", DECLINED): (_h(xa["interpret"] + R, ROW_B, xa[DECLINED] + L, ROW_B), None),
    ("wait", "extract"): (
        _ortho([(790, ROW_B + B), (790, 580), (350, 580), (350, ROW_A + B)]),
        (680, 580),
        True,
    ),
    ("interpret", "extract"): (
        _ortho([(1000, ROW_B + B), (1000, 625), (310, 625), (310, ROW_A + B)]),
        (450, 625),
        True,
    ),
    ("interpret", "finalise"): (_h(1090, ROW_B + B, 1090, ROW_C + T), (1090, 595)),
    ("finalise", CONFIRMED): (_h(xa["finalise"] + R, ROW_C, xa[CONFIRMED] + L, ROW_C), None),
    ("finalise", HANDED): (
        _ortho([(1050, ROW_C + B), (1050, 835), (1380, 835), (1380, ROW_A), (1345, ROW_A)]),
        (1190, 835),
        True,
    ),
}


@dataclass(frozen=True)
class AgentNode:
    key: str  # a node name of the compiled graph, START, or an end state's name
    label: str
    kind: str  # start | step | wait | end
    x: int
    y: int
    info: StepInfo | None = None
    planned: bool = False  # not reached by the graph yet (dashed)
    reminder_days: float | None = None  # the timer pass's reminder (waiting step)

    @property
    def position(self) -> str:
        return f"gx-{self.x // GRID} gy-{self.y // GRID} gh-{2 * HALF_H // GRID}"

    @property
    def slug(self) -> str:
        return _slug(self.key)

    @property
    def marks(self) -> tuple[tuple[str, str], ...]:
        """(icon, words) for what this step does besides its main job."""
        info = self.info
        if info is None:
            return ()
        out = []
        if info.uses_model:
            out.append(("model", "Uses the language model"))
        for system in info.reads:
            out.append(("search", f"Reads {system}"))
        if info.sends_reply:
            out.append(("outbox", "May send an Agent Reply"))
        if info.may_hand_over:
            out.append(("user", "May hand over to a person"))
        if info.waits:
            out.append(("clock", "Waits for the Sender"))
        if info.reminds and self.reminder_days:
            out.append(("mail", f"Reminds the Sender after {_days(self.reminder_days)}"))
        return tuple(out)

    @property
    def tone(self) -> str:
        if self.kind == "wait":
            return "amber"
        if self.key == HANDED or self.key == STALLED:
            return "red"
        if self.key == CONFIRMED:
            return "green"
        if self.key == DECLINED:
            return "neutral"
        return "blue"

    @property
    def icon(self) -> str:
        if self.kind == "start":
            return "mail"
        if self.kind == "wait":
            return "clock"
        if self.key == HANDED:
            return "user"
        if self.key == STALLED:
            return "alert"
        if self.key == CONFIRMED:
            return "check"
        if self.key == DECLINED:
            return "back"
        info = self.info
        if info and info.uses_model:
            return "model"
        if info and info.reads:
            return "search"
        return "outbox" if info and info.sends_reply else "dot"


@dataclass(frozen=True)
class AgentEdge:
    source: str
    target: str
    d: str
    label: str
    label_x: int | None
    label_y: int | None
    kind: str  # flow | wait | handover | end | planned
    compiled: tuple[str, str]  # the transition in the compiled graph (END for end states)
    wide: bool = False  # on a long run: the label may be WIDE_LABEL_W wide
    timer: bool = False  # made by the scheduler's timer pass, outside the compiled graph

    @property
    def label_w(self) -> int:
        return WIDE_LABEL_W if self.wide else LABEL_W

    @property
    def key(self) -> str:
        return f"{_slug(self.source)}--{_slug(self.target)}"

    @property
    def position(self) -> str:
        return f"gx-{self.label_x // GRID} gy-{self.label_y // GRID}"


@dataclass(frozen=True)
class AgentPicture:
    width: int
    height: int
    nodes: tuple[AgentNode, ...]
    edges: tuple[AgentEdge, ...]

    def node(self, key: str) -> AgentNode:
        return next(n for n in self.nodes if n.key == key)

    def edge(self, source: str, target: str) -> AgentEdge | None:
        return next((e for e in self.edges if (e.source, e.target) == (source, target)), None)


def _days(n: float) -> str:
    n = int(n) if float(n).is_integer() else n
    return f"{n} day" if n == 1 else f"{n} days"


def _slug(key: str) -> str:
    return key.strip("_").lower().replace(" ", "-")


def _kind(target: str) -> str:
    if target == "wait":
        return "wait"
    if target in (HANDED, STALLED):
        return "handover"
    if target in END_KEYS:
        return "end"
    return "flow"


def agent_picture(compiled, reminder_days: float = 3, stall_days: float = 7) -> AgentPicture:
    """Nodes and edges of the compiled graph, placed and labelled for people, plus the
    timer pass's transitions (alc.agent.graph.TIMER_TRANSITIONS) with the configured
    days."""
    g = compiled.get_graph()
    names = [n for n in g.nodes if n != END]
    transitions: list[tuple[str, str, tuple[str, str]]] = []
    for e in g.edges:
        if e.target == END:
            for state in END_STATES.get(e.source, (DraftState.HANDED_TO_HUMAN,)):
                transitions.append((e.source, state.value, (e.source, END)))
        else:
            transitions.append((e.source, e.target, (e.source, e.target)))
    ends = sorted({t for _, t, _ in transitions if t in END_KEYS} | {STALLED}, key=END_KEYS.index)

    spare = iter(range(COL[0], WIDTH, 2 * HALF_W + 40))
    nodes = []
    for key in [*names, *ends]:
        x, y = POSITIONS.get(key) or (next(spare), HEIGHT - HALF_H - 10)
        if key == START:
            nodes.append(AgentNode(key, "New Order Request", "start", x, y))
        elif key in END_KEYS:
            nodes.append(AgentNode(key, key, "end", x, y))
        else:
            info = STEPS.get(key)
            kind = "wait" if info and info.waits else "step"
            label = info.label if info else key
            nodes.append(AgentNode(key, label, kind, x, y, info, reminder_days=reminder_days))

    edges = []
    placed = {n.key: n for n in nodes}
    for source, target, compiled_edge in transitions:
        d, label_at, *wide = ROUTES.get((source, target)) or (
            _fallback(placed, source, target),
            None,
        )
        label = TRANSITIONS.get((source, target), "")
        lx, ly = label_at if label_at and label else (None, None)
        kind = _kind(target)
        edges.append(AgentEdge(source, target, d, label, lx, ly, kind, compiled_edge, any(wide)))
    for (source, target), label in TIMER_TRANSITIONS.items():
        d, (lx, ly), *wide = ROUTES[(source, target)]
        text = label.format(
            stall_days=int(stall_days) if float(stall_days).is_integer() else stall_days
        )
        edges.append(
            AgentEdge(
                source, target, d, text, lx, ly, _kind(target), (source, target), any(wide), True
            )
        )
    for (source, target), label in PLANNED.items():
        d, (lx, ly), *wide = ROUTES[(source, target)]
        edges.append(
            AgentEdge(source, target, d, label, lx, ly, "planned", (source, target), any(wide))
        )
    return AgentPicture(WIDTH, HEIGHT, tuple(nodes), tuple(edges))


def _fallback(placed: dict[str, AgentNode], source: str, target: str) -> str:
    a, b = placed[source], placed[target]
    return _curve(a.x, a.y + HALF_H, b.x, b.y - HALF_H)
