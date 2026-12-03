"""Readability of every page's scene (what the old zero-overlap graph tests asserted):
no two objects touch, no line runs through an object or along another line, every line
runs along the grid axes, and the map names every part of the model behind it."""

from __future__ import annotations

import itertools
import re
from pathlib import Path

import pytest
import yaml
from langgraph.checkpoint.memory import InMemorySaver

from alc.agent.graph import OrderDraftSteps
from alc.agent.graph import build_graph as build_agent_graph
from alc.agent.inspect import Activity
from alc.queue import QueueDepth
from alc.status import components as c
from alc.status.graph import STUBBED, WRITE, build_graph
from alc.web import system_scene
from alc.web.agent_scene import agent_map, overview_document
from alc.web.scene import EXTENTS, SceneDocument, demo_document, layout_problems
from alc.web.system_scene import (
    ROUTES,
    STAFF,
    component_pairs,
    edge_id,
    live_document,
    scaling_document,
    scaling_phase,
    walkthrough_document,
)
from tests.test_graph import call, views

ROOT = Path(__file__).parents[1]


def agent_document() -> SceneDocument:
    amap = agent_map(build_agent_graph(OrderDraftSteps(None), InMemorySaver()))
    return overview_document(amap, Activity())


def test_the_agent_map_is_readable():
    document = agent_document()
    assert layout_problems(document) == []
    assert document.problems() == []


@pytest.mark.parametrize("workers", [0, 1, 2, 4, 6, 9, 14])
def test_the_architecture_map_is_readable_for_any_number_of_replicas(workers):
    document = live_document(views(workers=workers, webs=3), ceiling=max(workers, 6))
    assert layout_problems(document) == []
    assert document.problems() == []
    document.to_dict()


def test_the_other_scenes_are_readable():
    for document in (
        walkthrough_document(views()),
        walkthrough_document(None),
        scaling_document(2, 6),
        scaling_document(0, 12),
        live_document(None, None),
        demo_document(),
    ):
        assert layout_problems(document) == []
        document.to_dict()


def test_every_connection_of_the_system_graph_is_a_line_with_a_hand_drawn_route():
    graph = build_graph(views(workers=3, webs=2))
    document = live_document(views(workers=3, webs=2), 6)
    drawn = {(e.source, e.target) for e in document.edges}
    for pair in component_pairs(graph):
        assert pair in drawn, f"{pair[0]} → {pair[1]} is not on the Architecture page"
        assert pair in ROUTES, f"{pair[0]} → {pair[1]} has no hand-drawn route"
    assert (STAFF, c.WEB) in drawn
    ids = {o.id for o in document.objects}
    for node in graph.nodes:
        assert node.component in ids, f"{node.component} is not on the Architecture page"
    # the Kubernetes API and the Scheduler's connections are drawn
    assert {(c.WEB, c.KUBERNETES), (c.SCHEDULER, c.SALESFORCE), (c.SCHEDULER, c.SENDGRID)} <= drawn


def test_one_block_per_replica_with_starting_and_the_queue_depth():
    document = live_document(
        views(workers=2, worker_desired=4, queue=QueueDepth(7, 0)), ceiling=6
    ).to_dict()
    state = document["state"]
    assert [i for i in state["show"] if i.startswith("w") and i[1:].isdigit()] == [
        "w1",
        "w2",
        "w3",
        "w4",
    ]
    assert state["pal"] == {"w1": "green", "w2": "green", "w3": "amber", "w4": "amber"}
    callouts = {x["on"]: x["text"] for x in state["callouts"]}
    assert callouts[c.NATS] == "7 waiting" and callouts[c.WORKER] == "2 of 4 replicas"
    assert state["slots"][c.NATS] == 3
    assert document["tileValues"]["waiting"] == 7


def test_status_reaches_the_scene_and_stubbed_is_presentation_only():
    document = live_document(
        views(extra=(call("openai", "degraded", "Last call failed (RateLimitError)"),)), 6
    ).to_dict()
    status = document["state"]["status"]
    assert status[c.OPENAI] == "degraded" and status[c.POLLER] == "online"
    assert status[c.MYNATURE] in ("stubbed", "online")
    assert set(status.values()) <= {"online", "degraded", "offline", "unknown", "stubbed"}
    # traffic: packets only on lines whose both ends are online
    edges = document["state"]["edges"]
    packets = {p["edge"] for p in document["state"]["packets"]}
    assert edges[edge_id(c.GRAPH, c.POLLER)] == "active"
    assert edge_id(c.GRAPH, c.POLLER) in packets
    assert edge_id(c.WORKER, c.OPENAI) not in packets
    assert edge_id(c.WORKER, c.MYNATURE) not in packets


def test_the_salesforce_line_is_dashed_only_while_the_case_is_recorded_only():
    for components in (views(), views(extra=(call("salesforce", "online", "Switch on"),))):
        graph = build_graph(components)
        kinds = {e.kind for e in component_pairs(graph)[(c.SCHEDULER, c.SALESFORCE)]}
        line = next(e for e in live_document(components, 6).edges if e.target == c.SALESFORCE)
        assert (line.kind == "stub") == (kinds == {STUBBED})
        assert kinds <= {STUBBED, WRITE}


def test_the_walkthrough_shows_a_degraded_component_as_such():
    components = views(extra=(call("openai", "degraded", "Last call failed (RateLimitError)"),))
    document = walkthrough_document(components, reminder_days=3, stall_days=7, floor=2).to_dict()
    steps = {s["short"]: s for s in document["steps"]}
    assert len(document["steps"]) == 13
    model = steps["Model"]
    assert model["state"]["status"][c.OPENAI] == "degraded"
    assert model["tone"] == "amber"
    assert any(f[0] == "Status now" and f[1].startswith("Degraded") for f in model["facts"])
    assert model["notes"][0]["label"] == "Right now"
    assert "tone" not in steps["Poller"]
    assert ["Reminder", "after 3 days"] in steps["Timers"]["facts"]
    # every step is one component more: nothing shown is taken away again
    shown = [set(s["state"]["show"]) for s in document["steps"]]
    assert all(a <= b for a, b in itertools.pairwise(shown))
    assert "OpenAI" in steps["Recap"]["note"]["text"]


def test_the_scaling_demo_is_recorded_unless_a_burst_was_observed():
    recorded = scaling_document(2, 6, can_send=True).to_dict()
    assert [s["short"] for s in recorded["steps"]] == [
        "Idle at the floor",
        "Send a burst",
        "Queue fills",
        "Workers scale up",
        "Queue drains",
        "Scale back down",
    ]
    assert all(s["tiles"]["mode"] == "recorded" for s in recorded["steps"])
    assert recorded["steps"][0]["notes"][0]["label"] == "Recorded sequence"
    assert recorded["steps"][3]["tiles"]["replicas"] == "6"

    from alc.status.scaling import scaling_view

    live = scaling_view(
        views(workers=3, worker_desired=5, queue=QueueDepth(18, 0)), [], 2, 6, _now()
    )
    observed = scaling_document(2, 6, live=live, sent=50).to_dict()
    for step in observed["steps"]:
        assert step["tiles"] == {
            "depth": 18,
            "replicas": "3 of 5",
            "processed": "32 of 50",
            "mode": "observed now",
        }
        assert step["state"]["pal"] == {"w3": "blue", "w4": "amber", "w5": "amber"}
        assert step["notes"][0]["label"] == "Observed now"


def _now():
    from datetime import UTC, datetime

    return datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def test_the_demo_moves_on_with_what_is_observed():
    assert scaling_phase(30, 2, 2, 2) == 2  # mail waits, nothing asked for yet
    assert scaling_phase(30, 2, 6, 2) == 3  # more replicas wanted than ready
    assert scaling_phase(12, 6, 6, 2) == 4  # all ready, the queue drains
    assert scaling_phase(0, 6, 6, 2) == 5  # empty: waiting for the scale-down
    assert scaling_phase(0, 2, 2, 2) == 5
    # From a floor of 0 KEDA first asks for one Worker; with 50 waiting the rule will ask
    # for the ceiling, so one ready of one asked for is still the scale-up, not the drain.
    assert scaling_phase(50, 1, 1, 0) == 4  # without the ceiling the old reading stands
    assert scaling_phase(50, 1, 1, 0, 6) == 3
    assert scaling_phase(43, 5, 6, 0, 6) == 3
    assert scaling_phase(27, 6, 6, 0, 6) == 4
    assert scaling_phase(9, 6, 6, 0, 6) == 4  # fewer wanted than ready: draining
    assert scaling_phase(50, 0, 0, 0, 6) == 2  # nothing asked for yet


def test_extents_equal_the_scene_kit_defaults():
    source = (ROOT / "src/alc/web/static/js/scene-core.js").read_text()
    found = dict(
        (kind, (float(a), float(b)))
        for kind, a, b in re.findall(r"(\w+): \{ a: ([\d.]+), b: ([\d.]+), h: \d+ \}", source)
    )
    assert found == EXTENTS


def test_the_scaling_rule_in_the_demo_is_the_deployed_one():
    values = yaml.safe_load((ROOT / "infra/helm/alc/values.yaml").read_text())
    scaling = values["worker"]["scaling"]
    assert scaling["lagThreshold"] == system_scene.LAG_THRESHOLD
    assert scaling["pollingInterval"] == system_scene.POLLING_SECONDS
    assert scaling["scaleDownStabilizationSeconds"] == system_scene.SCALE_DOWN_SECONDS


def test_the_observed_charts_begin_with_the_latest_burst():
    from types import SimpleNamespace as S

    from alc.web.system_scene import burst_window

    def series(*pairs):
        return [S(queue_depth=d, workers=w, n=i) for i, (d, w) in enumerate(pairs)]

    quiet, earlier, burst = [(0, 2)] * 4, [(20, 2), (5, 4), (0, 3)], [(50, 2), (30, 6), (0, 6)]
    samples = series(*quiet, *earlier, *quiet, *burst, (0, 2), (0, 2))
    window = burst_window(samples, floor=2)
    # one quiet sample before the burst, the burst, and the quiet tail after it
    assert [(s.queue_depth, s.workers) for s in window] == [(0, 2), *burst, (0, 2), (0, 2)]
    assert window[0].n == len(quiet) + len(earlier) + len(quiet) - 1
    # nothing but quiet, or nothing at all: the window as it is, never an error
    assert len(burst_window(series(*quiet), 2)) == len(quiet) and burst_window([], 2) == []
    # a burst still running at the newest sample
    assert len(burst_window(series(*quiet, (50, 2), (40, 4)), 2)) == 3
