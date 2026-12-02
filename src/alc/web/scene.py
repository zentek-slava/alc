"""The data contract of a step-through scene (docs/ui-guidelines.md "Illustration system").

A page describes its isometric scene and its steps as one `SceneDocument`. The server
renders it into the page as a JSON data block (`<script type="application/json">`, which
the Content-Security-Policy does not treat as script) and `static/js/stepthrough.js`
draws it with the scene kit (`static/js/scene.js`). Nothing in a document is markup: the
script writes every string with `textContent`.

Positions are grid units: x runs down-right, y down-left. An edge runs along the grid
axes; `via` lists its corners. A step's `state` is complete (everything shown at that
step), so the script only has to play the difference between two states.

Free text from a mail never belongs in a document: callers pass structured values and
glossary terms only.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from itertools import pairwise
from typing import Any

from markupsafe import Markup

VERSION = 1
KINDS = ("box", "external", "pad", "tile", "cyl", "queue", "person", "screen")
PALETTES = ("green", "blue", "amber", "peach", "lilac", "red", "sand", "paper")
TONES = ("green", "blue", "amber", "peach", "lilac", "red", "sand")
ICONS = (
    "mail",
    "find",
    "list",
    "send",
    "wait",
    "answer",
    "record",
    "check",
    "cross",
    "person",
    "clock",
    "spark",
    "history",
    "leaf",
    "link",
    "case",
    "gear",
    "poll",
    "queue",
    "burst",
)
EDGE_MODES = ("active", "past", "ghost", "hidden")
EDGE_KINDS = ("", "stub")
PACKET_KINDS = ("mail", "reply", "read", "model", "stubbed", "failed")
MARK_KINDS = ("model", "reply", "hand", "wait", "read")
# The four health states of a component, plus the presentation-only "stubbed": what a
# Stubbed target shows where a health state would be ("recorded, not sent").
STATUSES = ("online", "degraded", "offline", "unknown", "stubbed")
TILE_FORMATS = ("int", "usd", "text")
CHANGE_MARKS = ("+", "-", "=")
CALLOUT_MAX = 28  # a callout is a short phrase, never a sentence


@dataclass(frozen=True)
class Mark:
    kind: str
    title: str


@dataclass(frozen=True)
class SceneObject:
    id: str
    kind: str
    x: float
    y: float
    pal: str = "sand"
    label: str = ""
    icon: str = ""
    a: float | None = None  # half extent along x; None: the kind's default
    b: float | None = None
    h: float | None = None  # height in px
    lift: float = 0
    dashed: bool = False  # a dashed outline: Stubbed
    slots: int = 0  # places of a queue
    status: bool = False  # the tag carries a status shape (Live)
    marks: tuple[Mark, ...] = ()


@dataclass(frozen=True)
class SceneEdge:
    id: str
    source: str
    target: str
    via: tuple[tuple[float, float], ...] = ()
    kind: str = ""
    label: str = ""


@dataclass(frozen=True)
class Tile:
    key: str
    label: str
    tone: str = ""
    format: str = "int"


@dataclass(frozen=True)
class LegendItem:
    label: str
    swatch: str  # a palette name
    shape: str = "rect"  # rect | dot
    dashed: bool = False


@dataclass(frozen=True)
class Callout:
    on: str
    text: str
    pal: str = "sand"
    below: bool = False
    key: str = ""


@dataclass(frozen=True)
class Packet:
    edge: str
    kind: str = "mail"
    shape: str = "envelope"  # envelope | dot
    reverse: bool = False


@dataclass(frozen=True)
class SceneState:
    """Everything the scene shows at one step."""

    show: tuple[str, ...] = ()
    ghost: tuple[str, ...] = ()
    focus: tuple[str, ...] = ()
    near: tuple[str, ...] = ()  # also framed when the camera follows the step
    edges: dict[str, str] = field(default_factory=dict)  # edge id -> mode
    slots: dict[str, int] = field(default_factory=dict)
    status: dict[str, str] = field(default_factory=dict)
    callouts: tuple[Callout, ...] = ()
    packets: tuple[Packet, ...] = ()


@dataclass(frozen=True)
class Change:
    field: str
    new: str = ""
    old: str = ""
    mark: str = "+"


@dataclass(frozen=True)
class Note:
    label: str
    text: str
    tone: str = "sand"


@dataclass(frozen=True)
class Step:
    title: str
    short: str = ""
    kind: str = ""  # the chip next to "Step n / m": Component, External, Stubbed, …
    kind_tone: str = "sand"
    tone: str = ""  # the rail item: "" | amber | red
    text: tuple[str, ...] = ()
    facts: tuple[tuple[str, str], ...] = ()
    changes: tuple[Change, ...] = ()
    note: Note | None = None
    state: SceneState = field(default_factory=SceneState)
    tiles: dict[str, float | int | str | None] = field(default_factory=dict)


@dataclass(frozen=True)
class SceneDocument:
    description: str  # one sentence: the scene's text alternative
    objects: tuple[SceneObject, ...]
    edges: tuple[SceneEdge, ...] = ()
    steps: tuple[Step, ...] = ()
    tiles: tuple[Tile, ...] = ()
    legend: tuple[LegendItem, ...] = ()
    max_zoom: float = 1.25
    hash_key: str = "step"

    def problems(self) -> list[str]:
        """Why this document would not draw correctly; empty when it is sound."""
        out: list[str] = []
        ids = [o.id for o in self.objects]
        if len(set(ids)) != len(ids):
            out.append("object ids are not unique")
        objects = {o.id: o for o in self.objects}
        for o in self.objects:
            if o.kind not in KINDS:
                out.append(f"object {o.id}: unknown kind {o.kind!r}")
            if o.pal not in PALETTES:
                out.append(f"object {o.id}: unknown palette {o.pal!r}")
            if o.icon and o.icon not in ICONS:
                out.append(f"object {o.id}: unknown icon {o.icon!r}")
            for m in o.marks:
                if m.kind not in MARK_KINDS:
                    out.append(f"object {o.id}: unknown mark {m.kind!r}")
        edge_ids = [e.id for e in self.edges]
        if len(set(edge_ids)) != len(edge_ids):
            out.append("edge ids are not unique")
        for e in self.edges:
            if e.source not in objects or e.target not in objects:
                out.append(f"edge {e.id}: unknown end")
                continue
            if e.kind not in EDGE_KINDS:
                out.append(f"edge {e.id}: unknown kind {e.kind!r}")
            a, b = objects[e.source], objects[e.target]
            route = [(a.x, a.y), *e.via, (b.x, b.y)]
            for p, q in pairwise(route):
                if abs(p[0] - q[0]) > 1e-6 and abs(p[1] - q[1]) > 1e-6:
                    out.append(f"edge {e.id}: a segment leaves the grid axes at {p} -> {q}")
        tile_keys = {t.key for t in self.tiles}
        for t in self.tiles:
            if t.format not in TILE_FORMATS:
                out.append(f"tile {t.key}: unknown format {t.format!r}")
            if t.tone and t.tone not in TONES:
                out.append(f"tile {t.key}: unknown tone {t.tone!r}")
        for item in self.legend:
            if item.swatch not in PALETTES:
                out.append(f"legend {item.label!r}: unknown swatch {item.swatch!r}")
        for n, step in enumerate(self.steps, start=1):
            where = f"step {n}"
            s = step.state
            for name, group in (
                ("show", s.show),
                ("ghost", s.ghost),
                ("focus", s.focus),
                ("near", s.near),
            ):
                out += [
                    f"{where}: {name} names unknown object {i!r}" for i in group if i not in objects
                ]
            out += [
                f"{where}: ghost or focus object {i!r} is not shown"
                for i in (*s.ghost, *s.focus)
                if i in objects and i not in s.show
            ]
            for edge_id, mode in s.edges.items():
                if edge_id not in edge_ids:
                    out.append(f"{where}: unknown edge {edge_id!r}")
                if mode not in EDGE_MODES:
                    out.append(f"{where}: unknown edge mode {mode!r}")
            out += [f"{where}: slots for unknown object {i!r}" for i in s.slots if i not in objects]
            for object_id, status in s.status.items():
                if object_id not in objects:
                    out.append(f"{where}: status for unknown object {object_id!r}")
                if status not in STATUSES:
                    out.append(f"{where}: unknown status {status!r}")
            for c in s.callouts:
                if c.on not in objects:
                    out.append(f"{where}: callout on unknown object {c.on!r}")
                if len(c.text) > CALLOUT_MAX:
                    out.append(f"{where}: callout longer than {CALLOUT_MAX} characters")
                if c.pal not in PALETTES:
                    out.append(f"{where}: unknown callout palette {c.pal!r}")
            for p in s.packets:
                if p.edge not in edge_ids:
                    out.append(f"{where}: packet on unknown edge {p.edge!r}")
                if p.kind not in PACKET_KINDS:
                    out.append(f"{where}: unknown packet kind {p.kind!r}")
            out += [
                f"{where}: tile value for unknown tile {k!r}"
                for k in step.tiles
                if k not in tile_keys
            ]
            out += [
                f"{where}: unknown change mark {c.mark!r}"
                for c in step.changes
                if c.mark not in CHANGE_MARKS
            ]
            if step.tone and step.tone not in ("amber", "red"):
                out.append(f"{where}: unknown rail tone {step.tone!r}")
            if step.kind_tone not in TONES or (step.note and step.note.tone not in TONES):
                out.append(f"{where}: unknown tone")
        return out

    def to_dict(self) -> dict[str, Any]:
        """The JSON document `static/js/stepthrough.js` reads. Raises ValueError when the
        document is not sound, so a broken scene fails in a test, not in the browser."""
        problems = self.problems()
        if problems:
            raise ValueError("scene document: " + "; ".join(problems))

        def lean(value: Any) -> Any:  # drop defaults that say nothing
            if isinstance(value, dict):
                return {
                    k: lean(v)
                    for k, v in value.items()
                    if v not in (None, "", False, (), [], {}) or k in ("x", "y")
                }
            if isinstance(value, list | tuple):
                return [lean(v) for v in value]
            return value

        objects = [lean(asdict(o)) for o in self.objects]
        edges = [
            lean(
                {
                    "id": e.id,
                    "from": e.source,
                    "to": e.target,
                    "via": [list(p) for p in e.via],
                    "kind": e.kind,
                    "label": e.label,
                }
            )
            for e in self.edges
        ]
        steps = []
        for step in self.steps:
            d = asdict(step)
            d["facts"] = [list(f) for f in step.facts]
            d["tiles"] = dict(step.tiles)  # a tile may legitimately be 0
            state = d.pop("state")
            item = lean(d)
            item["tiles"] = d["tiles"]
            item["state"] = {
                "show": list(state["show"]),
                "ghost": list(state["ghost"]),
                "focus": list(state["focus"]),
                "near": list(state["near"]),
                "edges": dict(state["edges"]),
                "slots": dict(state["slots"]),
                "status": dict(state["status"]),
                "callouts": [lean(c) for c in state["callouts"]],
                "packets": [lean(p) for p in state["packets"]],
            }
            steps.append(item)
        return {
            "version": VERSION,
            "description": self.description,
            "options": {"maxZoom": self.max_zoom, "hashKey": self.hash_key},
            "objects": objects,
            "edges": edges,
            "tiles": [lean(asdict(t)) for t in self.tiles],
            "legend": [lean(asdict(i)) for i in self.legend],
            "steps": steps,
        }


def json_island(value: Any) -> Markup:
    """JSON that is safe inside `<script type="application/json">`: `<`, `>`, `&` and the
    line separators are written as \\u escapes, so no value can end the element."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    for raw, escaped in (
        ("<", "\\u003c"),
        (">", "\\u003e"),
        ("&", "\\u0026"),
        (chr(0x2028), "\\u2028"),
        (chr(0x2029), "\\u2029"),
    ):
        text = text.replace(raw, escaped)
    # Safe to mark: every character that could end the element or start markup is escaped.
    return Markup(text)  # noqa: S704


def cumulative(additions: list[tuple[Step, tuple[str, ...], tuple[str, ...]]]) -> tuple[Step, ...]:
    """Steps of a walkthrough from what each one adds: (step, objects it adds, edges it
    draws). Each resulting state shows everything added so far; the step's own edges are
    `active`, earlier ones `past`. Focus, callouts, packets and slots come from the step."""
    from dataclasses import replace

    shown: list[str] = []
    drawn: list[str] = []
    out = []
    for step, objects, edges in additions:
        shown += [o for o in objects if o not in shown]
        modes = {e: "past" for e in drawn}
        modes.update({e: "active" for e in edges})
        drawn += [e for e in edges if e not in drawn]
        out.append(replace(step, state=replace(step.state, show=tuple(shown), edges=modes)))
    return tuple(out)


def demo_document() -> SceneDocument:
    """A small synthetic scene for the developer page `/dev/scene`: it proves the kit runs
    inside the app shell under the real Content-Security-Policy. Invented figures."""
    objects = (
        SceneObject("mailbox", "external", 0, 0, "amber", "Shared mailbox", "mail"),
        SceneObject("poller", "box", 3.6, 0, "green", "Poller", "poll"),
        SceneObject("queue", "queue", 3.6, -3.6, "paper", "Queue", slots=5),
        SceneObject("worker", "pad", 7.4, -3.6, "paper", "Worker", a=1.2, b=1.2, h=6),
        SceneObject("w1", "tile", 6.85, -4.15, "green", lift=6, a=0.4, b=0.4, h=24),
        SceneObject("w2", "tile", 7.95, -4.15, "green", lift=6, a=0.4, b=0.4, h=24),
        SceneObject("w3", "tile", 6.85, -3.05, "green", lift=6, a=0.4, b=0.4, h=24),
        SceneObject("database", "cyl", 7.4, -7.4, "blue", "Database"),
        SceneObject(
            "model",
            "external",
            10.4,
            0.2,
            "lilac",
            "Language model",
            "spark",
            marks=(Mark("model", "Calls the language model"),),
        ),
        SceneObject("target", "external", 11.8, -6.2, "sand", "Order system", "leaf", dashed=True),
        SceneObject("web", "screen", 7.4, -11, "paper", "Web"),
        SceneObject("staff", "person", 11, -11, "green", "Zentek staff"),
    )
    edges = (
        SceneEdge("mailbox>poller", "mailbox", "poller"),
        SceneEdge("poller>queue", "poller", "queue"),
        SceneEdge("queue>worker", "queue", "worker"),
        SceneEdge("worker>database", "worker", "database"),
        SceneEdge("worker>model", "worker", "model", via=((10.4, -3.6),)),
        SceneEdge("worker>target", "worker", "target", via=((11.8, -3.6),), kind="stub"),
        SceneEdge("web>database", "web", "database"),
        SceneEdge("staff>web", "staff", "web"),
    )
    tiles = (
        Tile("objects", "Objects", "green"),
        Tile("waiting", "Waiting", "amber"),
        Tile("replicas", "Replicas", "blue"),
        Tile("cost", "Est. cost", "lilac", "usd"),
    )
    legend = (
        LegendItem("Inbound Mail", "amber"),
        LegendItem("read or write", "blue", "dot"),
        LegendItem("language model", "lilac", "dot"),
        LegendItem("Stubbed: recorded, not sent", "sand", dashed=True),
    )

    def step(
        title,
        short,
        kind,
        kind_tone,
        text,
        facts,
        focus,
        callout=None,
        packets=(),
        slots=0,
        tone="",
        note=None,
        changes=(),
        tiles=None,
    ):
        callouts = (
            (Callout(focus[0], callout[0], callout[1], below=len(callout) > 2),) if callout else ()
        )
        state = SceneState(
            focus=focus, near=focus, slots={"queue": slots}, callouts=callouts, packets=packets
        )
        return Step(
            title, short, kind, kind_tone, tone, text, facts, changes, note, state, tiles or {}
        )

    additions = [
        (
            step(
                "A mail arrives",
                "Mailbox",
                "External",
                "amber",
                (
                    "A synthetic scene: every figure on this page is invented.",
                    "The shared mailbox is only ever read.",
                ),
                (("Direction", "read-only"),),
                ("mailbox",),
                ("read-only", "amber"),
                tiles={"objects": 1, "waiting": 0, "replicas": 0, "cost": 0},
            ),
            ("mailbox",),
            (),
        ),
        (
            step(
                "The Poller reads it",
                "Poller",
                "Component",
                "green",
                ("Objects drop in, then the line draws, then a packet travels along it.",),
                (("Runs", "every minute"),),
                ("poller",),
                ("every minute", "green"),
                packets=(Packet("mailbox>poller"),),
                tiles={"objects": 2, "waiting": 0, "replicas": 0, "cost": 0},
            ),
            ("poller",),
            ("mailbox>poller",),
        ),
        (
            step(
                "The queue fills",
                "Queue",
                "Component",
                "sand",
                ("A queue shows its depth as small mail tiles on its places.",),
                (("Holds", "Inbound Mail ids"), ("Depth", "4 waiting")),
                ("queue",),
                ("4 waiting", "amber"),
                packets=(Packet("poller>queue"),),
                slots=4,
                tone="amber",
                tiles={"objects": 3, "waiting": 4, "replicas": 0, "cost": 0},
            ),
            ("queue",),
            ("poller>queue",),
        ),
        (
            step(
                "Workers take the work",
                "Workers",
                "Component",
                "green",
                ("Each replica is one small block on the Worker's base plate.",),
                (("Replicas", "3"), ("Scales on", "queue depth")),
                ("worker",),
                ("3 replicas", "green"),
                packets=(Packet("queue>worker"),),
                slots=1,
                changes=(
                    Change("Category", "New Order Request"),
                    Change("Draft State", "Collecting Details", "Resolving Customer", "="),
                ),
                tiles={"objects": 4, "waiting": 1, "replicas": 3, "cost": 0},
            ),
            ("worker", "w1", "w2", "w3"),
            ("queue>worker",),
        ),
        (
            step(
                "The language model answers",
                "Model",
                "External",
                "lilac",
                ("A lookup is a dot that travels there and back.",),
                (("Tokens", "1,842"), ("Est. cost", "$0.0041")),
                ("model",),
                ("1,842 tokens", "lilac", True),
                packets=(
                    Packet("worker>model", "model", "dot"),
                    Packet("worker>model", "model", "dot", True),
                ),
                note=Note("Estimate", "Amounts are estimates from token counts.", "lilac"),
                tiles={"objects": 5, "waiting": 0, "replicas": 3, "cost": 0.0041},
            ),
            ("model",),
            ("worker>model",),
        ),
        (
            step(
                "Recorded, not sent",
                "Stubbed",
                "Stubbed",
                "sand",
                (
                    "A Stubbed target has a dashed outline and a dashed line.",
                    "The Outbound Request is recorded, never sent.",
                ),
                (("Mode", "Stubbed"),),
                ("target",),
                ("recorded, not sent", "sand"),
                packets=(
                    Packet("worker>target", "stubbed"),
                    Packet("worker>database", "read", "dot"),
                ),
                tiles={"objects": 7, "waiting": 0, "replicas": 3, "cost": 0.0041},
            ),
            ("target", "database"),
            ("worker>target", "worker>database"),
        ),
        (
            step(
                "A person looks",
                "Web",
                "Component",
                "blue",
                ("The last step shows a hand-over tone on the rail and a note in the panel.",),
                (("Reads", "the database"),),
                ("web",),
                None,
                packets=(Packet("web>database", "read", "dot", True),),
                tone="red",
                note=Note(
                    "Why a person",
                    "This is where a Hand-over reason is shown, in plain words.",
                    "red",
                ),
                tiles={"objects": 9, "waiting": 0, "replicas": 3, "cost": 0.0041},
            ),
            ("web", "staff"),
            ("web>database", "staff>web"),
        ),
    ]
    return SceneDocument(
        description=(
            "A synthetic isometric map: a mailbox, the Poller, a queue, three Worker "
            "replicas, the database, the language model, a Stubbed order system and the "
            "Web interface, with mail travelling between them."
        ),
        objects=objects,
        edges=edges,
        steps=cumulative(additions),
        tiles=tiles,
        legend=legend,
    )
