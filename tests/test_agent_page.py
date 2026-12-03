"""The Agent pages' map: derived from the compiled LangGraph, every step and transition on
it, each with a hand-drawn place and route (the readability checks are in
tests/test_scene_layout.py)."""

from __future__ import annotations

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START

from alc.agent.graph import END_STATES, STEPS, TIMER_TRANSITIONS, OrderDraftSteps, build_graph
from alc.agent.inspect import Activity
from alc.web.agent_scene import (
    POSITIONS,
    ROUTES,
    agent_map,
    move_packets,
    overview_document,
)


def compiled():
    return build_graph(OrderDraftSteps(None), InMemorySaver())


def test_every_node_and_transition_of_the_compiled_graph_is_on_the_page():
    graph = compiled().get_graph()
    amap = agent_map(compiled())
    for name in graph.nodes:
        if name != END:
            assert name in amap.ids, f"node {name} is not on the Agent page"
    for e in graph.edges:
        if e.target != END:
            assert amap.edge(e.source, e.target), f"transition {e.source} → {e.target} missing"
            continue
        # a transition to the end is drawn once per end state it can lead to
        assert e.source in END_STATES, f"{e.source} ends without a known end state"
        for state in END_STATES[e.source]:
            assert amap.edge(e.source, state.value) is not None
    for source, target in TIMER_TRANSITIONS:
        assert amap.edge(source, target), "the timer pass's transition is not on the page"
    # the page model is what the browser gets: the document names every one of them too
    document = overview_document(amap, Activity()).to_dict()
    assert {o["id"] for o in document["objects"]} == set(amap.ids)
    assert {(e["from"], e["to"]) for e in document["edges"]} == {*amap.transitions, *amap.timer}


def test_every_step_has_a_label_a_description_and_a_hand_drawn_place():
    graph = compiled().get_graph()
    amap = agent_map(compiled())
    for name in graph.nodes:
        if name in (START, END):
            continue
        info = STEPS[name]
        assert info.label and info.description and len(info.description) < 160
        assert name in POSITIONS, f"{name} has no place on the Agent page"
    assert amap.unplaced == ()
    for source, target in (*amap.transitions, *amap.timer):
        assert (source, target) in ROUTES, f"{source} → {target} has no route"
    assert amap.unrouted == ()


def test_marks_waiting_and_hand_over_points():
    amap = agent_map(compiled(), reminder_days=3)
    objects = {o.id: o for o in amap.objects}
    marks = {key: {m.kind: m.title for m in o.marks} for key, o in objects.items()}
    assert objects["wait"].dashed and objects["wait"].kind == "pad"
    assert marks["wait"]["wait"] == "Waits for the Sender; a reminder after 3 days"
    assert "model" in marks["extract"] and "hand" not in marks["extract"]
    for key in ("resolve", "collect", "interpret", "finalise"):
        assert marks[key]["hand"] == "May hand over to a person"
    assert marks["resolve"]["read"] == "Reads Order history"
    assert marks["confirm"] == {"reply": "May send an Agent Reply"}
    for end in ("Confirmed", "Declined", "Handed to Human", "Stalled"):
        assert objects[end].kind == "pad" and not objects[end].marks


def test_the_reasons_follow_the_configured_days():
    amap = agent_map(compiled(), reminder_days=2, stall_days=5)
    assert amap.reasons[("wait", "Stalled")] == "no answer for 5 days"
    assert amap.reasons[("collect", "wait")] == "asked for details"


def test_the_overview_counts_conversations_per_step_and_moves_become_packets():
    amap = agent_map(compiled())
    activity = Activity({"wait": 3, "collect": 1, "Confirmed": 2})
    document = overview_document(amap, activity).to_dict()
    callouts = {c["on"]: c for c in document["state"]["callouts"]}
    assert callouts["wait"]["text"] == "3 waiting" and callouts["wait"]["pal"] == "amber"
    assert callouts["collect"]["text"] == "1 here"
    assert callouts["Confirmed"]["text"] == "2"
    assert document["tileValues"]["waiting"] == 3 and document["tileValues"]["active"] == 4
    assert document["steps"] == []
    packets = move_packets(amap, [("extract", "resolve"), ("nowhere", "else")])
    assert packets == [{"edge": "extract>resolve", "kind": "read", "shape": "dot"}]
