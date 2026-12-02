"""The Agent page's picture: derived from the compiled LangGraph, placed without overlaps."""

from __future__ import annotations

import re

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START

from alc.agent.graph import END_STATES, STEPS, OrderDraftSteps, build_graph
from alc.web.agent_layout import (
    HALF_H,
    HALF_W,
    HEIGHT,
    LABEL_H,
    POSITIONS,
    ROUTES,
    WIDTH,
    agent_picture,
)


def compiled():
    return build_graph(OrderDraftSteps(None), InMemorySaver())


def test_every_node_and_transition_of_the_compiled_graph_is_on_the_page():
    graph = compiled().get_graph()
    picture = agent_picture(compiled())
    keys = {n.key for n in picture.nodes}
    for name in graph.nodes:
        if name != END:
            assert name in keys, f"node {name} is not on the Agent page"
    drawn = {e.compiled for e in picture.edges}
    for e in graph.edges:
        assert (e.source, e.target) in drawn, f"transition {e.source} → {e.target} missing"
    # a transition to the end is drawn once per end state it can lead to
    for e in graph.edges:
        if e.target == END:
            assert e.source in END_STATES, f"{e.source} ends without a known end state"
            for state in END_STATES[e.source]:
                assert picture.edge(e.source, state.value) is not None


def test_every_step_has_a_label_a_description_and_a_hand_drawn_place():
    graph = compiled().get_graph()
    picture = agent_picture(compiled())
    for name in graph.nodes:
        if name in (START, END):
            continue
        info = STEPS[name]
        assert info.label and info.description and len(info.description) < 160
        assert name in POSITIONS, f"{name} has no place on the Agent page"
    for e in picture.edges:
        assert (e.source, e.target) in ROUTES, f"{e.source} → {e.target} has no route"


def test_marks_waiting_and_hand_over_points():
    picture = agent_picture(compiled())
    wait = picture.node("wait")
    assert wait.kind == "wait" and wait.tone == "amber" and wait.icon == "clock"
    handed = picture.node("Handed to Human")
    assert handed.kind == "end" and handed.tone == "red" and handed.icon == "user"
    assert {n.key for n in picture.nodes if n.kind == "end"} == {
        "Confirmed",
        "Declined",
        "Handed to Human",
        "Stalled",
    }
    stalled = picture.node("Stalled")
    assert stalled.kind == "end" and not stalled.planned and stalled.tone == "red"
    timer = picture.edge("wait", "Stalled")
    assert timer.kind == "handover" and timer.timer and timer.label == "no answer for 7 days"
    assert ("mail", "Reminds the Sender after 3 days") in wait.marks
    assert not [e for e in picture.edges if e.kind == "planned"]
    assert STEPS["extract"].uses_model and STEPS["interpret"].uses_model
    assert STEPS["resolve"].reads == ("Order history",)
    assert STEPS["finalise"].reads == ("Zentek Connect",)
    assert all(STEPS[n].sends_reply for n in ("resolve", "collect", "confirm", "finalise"))
    assert {e.kind for e in picture.edges if e.target == "Handed to Human"} == {"handover"}


def test_tiles_and_labels_keep_apart_and_stay_on_the_canvas():
    picture = agent_picture(compiled())
    for n in picture.nodes:
        assert HALF_W <= n.x <= WIDTH - HALF_W and HALF_H <= n.y <= HEIGHT - HALF_H
        for m in picture.nodes:
            if m is not n:
                assert abs(n.x - m.x) >= 2 * HALF_W + 20 or abs(n.y - m.y) >= 2 * HALF_H + 40
    labels = [e for e in picture.edges if e.label_x is not None]
    for i, a in enumerate(labels):
        assert 0 <= a.label_y - LABEL_H / 2 and a.label_y + LABEL_H / 2 <= HEIGHT
        assert a.label_w / 2 <= a.label_x <= WIDTH - a.label_w / 2
        for b in labels[i + 1 :]:
            wide = (a.label_w + b.label_w) / 2
            apart = abs(a.label_x - b.label_x) >= wide or abs(a.label_y - b.label_y) >= LABEL_H
            assert apart, (a.key, b.key)
        for n in picture.nodes:
            inside_x = abs(a.label_x - n.x) < HALF_W + a.label_w / 2 - 6
            inside_y = abs(a.label_y - n.y) < HALF_H + LABEL_H / 2 - 12
            assert not (inside_x and inside_y), (a.key, n.key)


def test_edges_start_and_end_on_a_tile_rim():
    picture = agent_picture(compiled())
    placed = {n.key: n for n in picture.nodes}

    def on_rim(x, y, n):
        side = abs(abs(x - n.x) - HALF_W) < 1 and abs(y - n.y) <= HALF_H
        top_bottom = abs(abs(y - n.y) - HALF_H) < 1 and abs(x - n.x) <= HALF_W
        return side or top_bottom

    for e in picture.edges:
        numbers = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", e.d)]
        assert on_rim(numbers[0], numbers[1], placed[e.source]), (e.key, "start")
        assert on_rim(numbers[-2], numbers[-1], placed[e.target]), (e.key, "end")


def test_the_timer_labels_follow_the_configured_days():
    picture = agent_picture(compiled(), reminder_days=2, stall_days=5)
    assert picture.edge("wait", "Stalled").label == "no answer for 5 days"
    assert ("mail", "Reminds the Sender after 2 days") in picture.node("wait").marks
