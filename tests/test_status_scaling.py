"""Worker tiles while KEDA scales: Starting, Stopping, and a clean exit that disappears."""

from alc.queue import QueueDepth
from alc.runtime import STOPPED, STOPPING, WAITING_FOR_QUEUE
from alc.status.derive import Replicas, derive
from alc.status.graph import build_graph
from tests.test_status import EMPTY_QUEUE as EMPTY
from tests.test_status import by_key, inputs, row


def worker(rows, replicas, queue=EMPTY):
    return by_key(derive(inputs(rows, queue=queue, replicas={"worker": replicas})))["worker"]


def test_added_replicas_show_as_starting_beside_the_running_ones():
    v = worker([row("worker", instance="alc-worker-7d-aaaaa")], Replicas(1, 3))
    assert [(i.state, i.label) for i in v.instances] == [
        ("online", v.instances[0].label),
        ("unknown", "Starting"),
        ("unknown", "Starting"),
    ]
    assert v.label == "1 of 3 replicas ready"


def test_scale_from_zero_shows_starting_while_mail_waits():
    v = worker([], Replicas(0, 1), queue=QueueDepth(20, 0))
    assert v.state == "degraded"
    assert v.label == "Starting for 20 waiting"
    assert [(i.state, i.label) for i in v.instances] == [("unknown", "Starting")]


def test_a_new_worker_still_connecting_to_the_queue_shows_as_starting_not_degraded():
    """A pod's first heartbeat comes before it has connected to the queue ("Waiting for
    the queue"); during a scale-up that is starting, not a fault."""
    rows = [
        row("worker", instance="alc-worker-7d-aaaaa"),
        row("worker", instance="alc-worker-7d-bbbbb", state="degraded", detail=WAITING_FOR_QUEUE),
    ]
    v = worker(rows, Replicas(2, 2))
    assert [(i.state, i.label) for i in v.instances][1] == ("unknown", "Starting")
    assert v.state == "online" and v.label == "2 instances running"


def test_a_stopping_worker_keeps_its_tile_without_alarming_the_component():
    rows = [
        row("worker", instance="alc-worker-7d-aaaaa"),
        row("worker", instance="alc-worker-7d-bbbbb"),
        row("worker", instance="alc-worker-7d-ccccc", state="unknown", detail=STOPPING),
    ]
    v = worker(rows, Replicas(2, 2))
    assert v.state == "online"
    assert v.label == "2 instances running"
    assert [(i.name, i.label) for i in v.instances][-1] == ("alc-worker-7d-ccccc", "Stopping")
    assert v.instances[-1].state == "unknown"


def test_a_cleanly_stopped_worker_disappears_at_once():
    rows = [
        row("worker", instance="alc-worker-7d-aaaaa"),
        row("worker", instance="alc-worker-7d-ccccc", state="offline", detail=STOPPED),
    ]
    v = worker(rows, Replicas(1, 1))
    assert v.state == "online"
    assert [i.name for i in v.instances] == ["alc-worker-7d-aaaaa"]


def test_scaled_to_zero_after_every_worker_stopped_cleanly():
    rows = [row("worker", instance="alc-worker-7d-ccccc", state="offline", detail=STOPPED)]
    v = worker(rows, Replicas(0, 0))
    assert (v.state, v.label) == ("online", "Scaled to zero")


def test_graph_tiles_name_starting_and_stopping():
    rows = [
        row("worker", instance="alc-worker-7d-aaaaa"),
        row("worker", instance="alc-worker-7d-ccccc", state="unknown", detail=STOPPING),
    ]
    views = derive(inputs(rows, replicas={"worker": Replicas(1, 2)}))
    nodes = build_graph(views).of("worker")
    assert [n.detail for n in nodes] == ["Pod aaaaa", "Starting", "Stopping"]
    assert [n.id for n in nodes] == ["worker-1", "worker-2", "worker-3"]


def test_queue_to_worker_packets_run_faster_under_a_real_backlog():
    from alc.status.graph import BUSY, RUSH, RUSH_DEPTH
    from alc.web.system_scene import live_document
    from tests.test_graph import views

    def drawn(depth):
        components = views(queue=QueueDepth(depth, 0))
        graph = {e.id: e for e in build_graph(components).edges}
        state = live_document(components, 6).state
        return graph, {p.edge: p.gap for p in state.packets}

    (some, some_gaps), (backlog, backlog_gaps) = drawn(3), drawn(RUSH_DEPTH)
    assert some["nats--worker-1"].traffic == BUSY
    assert backlog["nats--worker-1"].traffic == RUSH
    assert backlog["poller--nats"].traffic == RUSH
    assert backlog_gaps["nats>worker"] < some_gaps["nats>worker"]
    assert backlog["scheduler--postgres"].traffic != RUSH  # heartbeats never run
    assert "scheduler>postgres" not in backlog_gaps


def test_the_scene_has_no_overlap_for_every_worker_count_while_scaling():
    """0 to 6 Workers, with replicas still starting and others stopping."""
    from datetime import timedelta

    from alc.db.repositories import StatusRow
    from alc.status.derive import StatusInputs
    from alc.web.scene import layout_problems
    from alc.web.system_scene import live_document
    from tests.test_graph import NOW, call, hb

    for running in range(7):
        for starting in (0, 1, 2):
            for stopping in (0, 2):
                desired = min(running + starting, 6)
                rows = [hb("worker", f"alc-worker-6f-w{i}") for i in range(running)]
                rows += [
                    StatusRow(
                        "worker",
                        f"alc-worker-6f-s{i}",
                        "unknown",
                        STOPPING,
                        NOW,
                        NOW - timedelta(seconds=1),
                    )
                    for i in range(stopping)
                ]
                rows += [hb("web", "alc-web-5c-u0"), hb("poller", "p"), hb("scheduler", "s")]
                rows += [call("graph"), call("openai")]
                views = derive(
                    StatusInputs(
                        now=NOW,
                        rows=rows,
                        db_ok=True,
                        queue=QueueDepth(30, 0),
                        replicas={"worker": Replicas(running, desired)},
                    )
                )
                document = live_document(views, 6)
                assert layout_problems(document) == [], (running, starting, stopping)
                state = document.to_dict()["state"]
                worker = next(v for v in views if v.key == "worker")
                blocks = [i for i in state["show"] if i[0] == "w" and i[1:].isdigit()]
                assert len(blocks) == min(len(worker.instances), 9), (running, starting, stopping)
                moving = [i for i in worker.instances if i.label in ("Starting", STOPPING)]
                tones = [p for p in state["pal"].values() if p in ("amber", "sand")]
                assert len(tones) == len(moving)
