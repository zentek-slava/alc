"""alc.web.scene: the data contract of a step-through scene, checked on the server so a
broken scene fails here and not in the browser."""

import json
from dataclasses import replace

import pytest

from alc.web.scene import (
    CALLOUT_MAX,
    Callout,
    Packet,
    SceneDocument,
    SceneEdge,
    SceneObject,
    SceneState,
    Step,
    Tile,
    cumulative,
    demo_document,
    json_island,
)

A = SceneObject("a", "box", 0, 0, "green", "Poller", "poll")
B = SceneObject("b", "cyl", 3.6, 0, "blue", "Database")
C = SceneObject("c", "external", 3.6, -3.6, "sand", "Order system", dashed=True)
AB = SceneEdge("a>b", "a", "b")


def doc(**changes) -> SceneDocument:
    base = SceneDocument("Two objects.", (A, B, C), (AB,), tiles=(Tile("n", "Objects"),))
    return replace(base, **changes)


def step(**state) -> Step:
    return Step("A step", state=SceneState(**state))


def test_the_demo_scene_is_sound_and_synthetic():
    document = demo_document()
    assert document.problems() == []
    data = document.to_dict()
    assert data["version"] == 1 and len(data["steps"]) == 7
    assert [o["id"] for o in data["objects"]][:2] == ["mailbox", "poller"]
    assert data["objects"][0]["x"] == 0 and data["objects"][0]["y"] == 0  # zero is kept
    assert data["edges"][4] == {
        "id": "worker>model",
        "from": "worker",
        "to": "model",
        "via": [[10.4, -3.6]],
    }
    assert data["steps"][0]["tiles"] == {"objects": 1, "waiting": 0, "replicas": 0, "cost": 0}
    # every Stubbed thing is drawn dashed
    assert any(o.get("dashed") for o in data["objects"]) and any(
        e.get("kind") == "stub" for e in data["edges"]
    )
    json.dumps(data)  # plain data all the way down


def test_states_of_a_walkthrough_accumulate():
    steps = cumulative(
        [
            (step(focus=("a",)), ("a",), ()),
            (step(focus=("b",)), ("b",), ("a>b",)),
            (step(focus=("c",)), ("c",), ()),
        ]
    )
    assert [s.state.show for s in steps] == [("a",), ("a", "b"), ("a", "b", "c")]
    assert [s.state.edges for s in steps] == [{}, {"a>b": "active"}, {"a>b": "past"}]
    assert doc(steps=steps).problems() == []


@pytest.mark.parametrize(
    "broken, words",
    [
        (lambda: doc(objects=(A, A)), "object ids are not unique"),
        (lambda: doc(objects=(replace(A, kind="hexagon"), B, C)), "unknown kind 'hexagon'"),
        (lambda: doc(objects=(replace(A, pal="pink"), B, C)), "unknown palette 'pink'"),
        (lambda: doc(objects=(replace(A, icon="rocket"), B, C)), "unknown icon 'rocket'"),
        (lambda: doc(edges=(SceneEdge("a>x", "a", "x"),)), "edge a>x: unknown end"),
        (lambda: doc(edges=(SceneEdge("a>c", "a", "c"),)), "leaves the grid axes"),
        (lambda: doc(steps=(step(show=("nope",)),)), "show names unknown object 'nope'"),
        (lambda: doc(steps=(step(show=("a",), focus=("b",)),)), "'b' is not shown"),
        (lambda: doc(steps=(step(edges={"a>b": "glowing"}),)), "unknown edge mode 'glowing'"),
        (lambda: doc(steps=(step(edges={"x>y": "active"}),)), "unknown edge 'x>y'"),
        (
            lambda: doc(steps=(step(show=("a",), status={"a": "broken"}),)),
            "unknown status 'broken'",
        ),
        (
            lambda: doc(steps=(step(show=("a",), packets=(Packet("a>b", "parcel"),)),)),
            "unknown packet kind",
        ),
        (
            lambda: doc(
                steps=(step(show=("a",), callouts=(Callout("a", "x" * (CALLOUT_MAX + 1)),)),)
            ),
            "callout longer",
        ),
        (lambda: doc(steps=(replace(step(), tiles={"missing": 1}),)), "unknown tile 'missing'"),
        (lambda: doc(steps=(replace(step(), tone="pink"),)), "unknown rail tone"),
    ],
)
def test_an_unsound_document_says_why_and_is_not_rendered(broken, words):
    document = broken()
    assert any(words in p for p in document.problems()), document.problems()
    with pytest.raises(ValueError, match="scene document"):
        document.to_dict()


def test_a_route_with_corners_stays_on_the_grid():
    assert doc(edges=(SceneEdge("a>c", "a", "c", via=((3.6, 0),)),)).problems() == []


def test_stubbed_is_a_presentation_status_of_the_scene_not_a_health_state():
    from alc.status import components
    from alc.web.scene import STATUSES

    live = doc(steps=(step(show=("a", "c"), status={"a": "online", "c": "stubbed"}),))
    assert live.problems() == []
    # the domain's health vocabulary is unchanged: four states; the scene adds one word
    assert components.STATES == ("online", "degraded", "offline", "unknown")
    assert STATUSES == (*components.STATES, "stubbed")


def test_the_data_block_cannot_be_ended_by_a_value():
    hostile = {"title": "</script><script>alert(1)</script>", "note": "a & b " + chr(0x2028) + " c"}
    island = str(json_island(hostile))
    assert (
        "<" not in island and ">" not in island and "&" not in island and chr(0x2028) not in island
    )
    assert json.loads(island) == hostile
    assert json.loads(str(json_island({"label": "Müllgroßbehälter"}))) == {
        "label": "Müllgroßbehälter"
    }
