"""The Architecture page's system graph view model (its scene: tests/test_scene_layout.py)."""

import itertools
import re
from datetime import UTC, datetime, timedelta

from alc.db.repositories import StatusRow
from alc.queue import QueueDepth
from alc.status.derive import Replicas, StatusInputs, derive
from alc.status.graph import BUSY, FLOWING, MAIL, OFF, READ, STUBBED, WRITE, build_graph

EXTERNAL_KEYS = ("snowflake", "sendgrid", "mynature", "zentek_connect", "salesforce")
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def hb(component, instance, age_s=2):
    at = NOW - timedelta(seconds=age_s)
    return StatusRow(component, instance, "online", "Heartbeat", at, at)


def call(component, state="online", detail="Last call succeeded"):
    return StatusRow(component, "-", state, detail, NOW, NOW)


EMPTY = QueueDepth(0, 0)


def views(workers=2, webs=2, worker_desired=None, queue=EMPTY, extra=(), outbound=None, cases=None):
    rows = [hb("worker", f"alc-worker-6f-w{i}") for i in range(workers)]
    rows += [hb("web", f"alc-web-5c-u{i}") for i in range(webs)]
    rows += [hb("poller", "alc-poller-7b-p0"), hb("scheduler", "alc-scheduler-8c-s0")]
    rows += [call("graph"), *extra]
    if not any(r.component == "openai" for r in extra):
        rows.append(call("openai"))
    desired = workers if worker_desired is None else worker_desired
    replicas = {
        "worker": Replicas(workers, desired),
        "web": Replicas(webs, webs),
        "poller": Replicas(1, 1),
        "scheduler": Replicas(1, 1),
    }
    return derive(
        StatusInputs(
            now=NOW,
            rows=rows,
            db_ok=True,
            queue=queue,
            replicas=replicas,
            outbound_counts=outbound,
            salesforce_cases=cases,
        )
    )


def edge_map(graph):
    return {e.id: e for e in graph.edges}


def test_one_node_per_running_worker_replica():
    graph = build_graph(views(workers=2))
    workers = graph.of("worker")
    assert [n.name for n in workers] == ["Worker 1", "Worker 2"]
    assert [n.id for n in workers] == ["worker-1", "worker-2"]
    assert [n.detail for n in workers] == ["Pod w0", "Pod w1"]
    assert all(n.state == "online" for n in workers)


def test_queue_fans_out_to_each_worker_and_each_worker_writes_back():
    edges = edge_map(build_graph(views(workers=3)))
    for i in (1, 2, 3):
        assert edges[f"nats--worker-{i}"].shape.startswith("deliver { mail_id: uuid }")
        assert edges[f"worker-{i}--openai"].kind == "mail"
        assert edges[f"worker-{i}--postgres"].label == "Category + audit"
    # every copy of a repeated edge is its own edge (and gets its own label)
    assert len({edges[f"nats--worker-{i}"].id for i in (1, 2, 3)}) == 3


def test_edge_shapes_name_fields_not_values():
    edges = edge_map(build_graph(views()))
    mailbox = edges["graph--poller"].shape
    for field in (
        "id",
        "internetMessageId",
        "conversationId",
        "receivedDateTime",
        "from",
        "subject",
        "body",
    ):
        assert re.search(rf"\b{field}: ", mailbox)
    assert "read-only" in mailbox
    assert edges["poller--nats"].shape == "publish { mail_id: uuid }"
    assert "confidence: number" in edges["worker-1--openai"].shape
    assert "subject: string, body: string" in edges["worker-1--openai"].shape
    assert edges["web-1--postgres"].kind == "read"
    assert "readyReplicas" in edges["web-1--kubernetes"].shape


def switch(on: bool):
    detail = "Switch on" if on else "Switch off"
    return StatusRow("salesforce", "switch", "online", detail, NOW, NOW)


def test_salesforce_is_a_live_node_fed_by_the_scheduler_recorded_only_while_switched_off():
    graph = build_graph(views(extra=[switch(False)]))
    e = edge_map(graph)["scheduler--salesforce"]
    assert e.kind == STUBBED and e.label == "Case on Stalled" and e.traffic == OFF
    assert "sobjects/Case" in e.shape and "recorded only" in e.shape
    node = graph.node("salesforce")
    assert not node.placeholder and node.state == "online"
    assert node.detail == "Switch off — none sent"
    assert not [x for x in graph.edges if x.target == "salesforce" and x.source != "scheduler"]


def test_salesforce_edge_is_solid_while_the_switch_is_on():
    e = edge_map(build_graph(views(extra=[switch(True)])))["scheduler--salesforce"]
    assert e.kind == WRITE and e.traffic == FLOWING


def test_salesforce_edge_stays_recorded_only_while_the_switch_state_is_unknown():
    graph = build_graph(views())
    assert edge_map(graph)["scheduler--salesforce"].kind == STUBBED
    assert graph.node("salesforce").state == "unknown"


def test_connected_externals_have_their_own_edges():
    graph = build_graph(views())
    edges = edge_map(graph)
    assert edges["scheduler--snowflake"].label == "directory refresh"
    assert edges["scheduler--snowflake"].kind == READ
    assert edges["worker-1--snowflake"].label == "order lookup"
    assert edges["worker-1--sendgrid"].kind == MAIL
    assert "first allowlisted address" in edges["worker-1--sendgrid"].shape
    assert edges["worker-1--zentek_connect"].kind == READ
    assert "GET /public-api/order-by-mynature-number/" in edges["worker-1--zentek_connect"].shape
    stub = edges["worker-1--mynature"]
    assert stub.kind == STUBBED and stub.label == "recorded only" and stub.traffic == OFF
    for key in ("snowflake", "sendgrid", "mynature", "zentek_connect"):
        assert not graph.node(key).placeholder


def test_traffic_runs_between_online_ends_and_speeds_up_with_waiting_mail():
    calm = edge_map(build_graph(views()))
    assert calm["poller--nats"].traffic == FLOWING
    busy = edge_map(build_graph(views(queue=QueueDepth(4, 0))))
    assert busy["poller--nats"].traffic == BUSY
    assert busy["nats--worker-1"].traffic == BUSY
    assert busy["web-1--postgres"].traffic == FLOWING  # reads do not speed up


def test_offline_end_makes_the_edge_dashed_and_still():
    offline_openai = call("openai", state="offline", detail="Last call failed (timeout)")
    graph = build_graph(views(extra=[offline_openai]))
    assert graph.node("openai").state == "offline"
    assert edge_map(graph)["worker-1--openai"].traffic == OFF


def test_scaled_to_zero_is_one_dashed_worker_node():
    graph = build_graph(views(workers=0, worker_desired=0))
    (node,) = graph.of("worker")
    assert node.placeholder
    assert node.detail == "Scaled to zero"
    assert edge_map(graph)["nats--worker"].traffic == OFF


def test_two_desired_workers_without_heartbeat_are_two_offline_nodes():
    graph = build_graph(views(workers=0, worker_desired=2))
    nodes = graph.of("worker")
    assert [n.name for n in nodes] == ["Worker 1", "Worker 2"]
    assert all(n.state == "offline" and not n.placeholder for n in nodes)


def test_status_notes_reach_the_graph_node():
    failed = call("openai", state="offline", detail="Last call failed (RateLimitError)")
    node = build_graph(views(extra=[failed])).node("openai")
    assert node.detail == "Last call failed"
    assert node.notes == ("Rate limit reached",)


def test_tiles_are_capped_at_the_desired_replicas():
    extra = [hb("worker", "alc-worker-6f-replaced", age_s=25)]
    graph = build_graph(views(workers=2, extra=extra))
    assert [n.name for n in graph.of("worker")] == ["Worker 1", "Worker 2"]


def test_the_scheduler_sends_the_reminder_through_sendgrid():
    e = edge_map(build_graph(views()))["scheduler--sendgrid"]
    assert e.kind == MAIL and e.label == "reminder"
    assert "subject: string" in e.shape and "allowlisted" in e.shape
    assert "recorded before it is sent" in e.shape


def _curve(points: list[tuple[float, float]], t: float) -> tuple[float, float]:
    while len(points) > 1:  # de Casteljau
        points = [
            (p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t)
            for p, q in itertools.pairwise(points)
        ]
    return points[0]


def _points(d: str) -> list[tuple[float, float]]:
    """Points along an SVG path of M/H/V/L/Q/C commands (lines and curves sampled)."""
    tokens = re.findall(r"[MHVLQC]|-?\d+(?:\.\d+)?", d)
    out: list[tuple[float, float]] = []
    here = (0.0, 0.0)
    i = 0
    while i < len(tokens):
        cmd, i = tokens[i], i + 1
        args = {"M": 2, "L": 2, "H": 1, "V": 1, "Q": 4, "C": 6}[cmd]
        nums = [float(v) for v in tokens[i : i + args]]
        i += args
        if cmd == "M":
            ends = [here, (nums[0], nums[1])]
        elif cmd == "H":
            ends = [here, (nums[0], here[1])]
        elif cmd == "V":
            ends = [here, (here[0], nums[0])]
        else:
            ends = [here, *zip(nums[::2], nums[1::2], strict=True)]
        if cmd == "M":
            out.append(ends[1])
        else:
            out += [_curve(ends, k / 20) for k in range(1, 21)]
        here = ends[-1]
    return out
