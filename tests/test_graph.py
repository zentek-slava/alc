"""The Architecture page's system graph view model and its layout."""

import itertools
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from alc.db.repositories import StatusRow
from alc.queue import QueueDepth
from alc.status.derive import Replicas, StatusInputs, derive
from alc.status.graph import BUSY, FLOWING, MAIL, OFF, READ, STUBBED, WRITE, build_graph
from alc.web.graph_layout import (
    LABEL_CLEAR,
    LABEL_H,
    LABEL_W,
    NODE_W,
    PITCH,
    WIDTH,
    layout_graph,
    tile_height,
)

EXTERNAL_KEYS = ("snowflake", "sendgrid", "mynature", "zentek_connect", "salesforce")
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
CSS = Path(__file__).parents[1] / "src/alc/web/static/css/components.css"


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


def test_layout_places_every_node_inside_the_canvas_without_overlap():
    for workers in (0, 1, 2, 6):
        for webs in (1, 2, 5):
            laid = layout_graph(build_graph(views(workers=workers, webs=webs)))
            nodes = laid.nodes
            assert len(nodes) == len(build_graph(views(workers=workers, webs=webs)).nodes)
            for n in nodes:
                assert NODE_W / 2 <= n.x <= WIDTH - NODE_W / 2
                assert 0 < n.y < laid.height
                assert n.x % 10 == 0 and n.y % 10 == 0
            for a in nodes:
                for b in nodes:
                    if a is not b:
                        apart = abs(a.x - b.x) >= NODE_W + 20 or abs(a.y - b.y) >= 110
                        assert apart, (a.node.id, b.node.id)


def test_layout_key_is_stable_and_changes_with_topology_or_traffic():
    a = layout_graph(build_graph(views()))
    b = layout_graph(build_graph(views()))
    assert a.key == b.key
    assert layout_graph(build_graph(views(workers=3))).key != a.key
    assert layout_graph(build_graph(views(queue=QueueDepth(2, 0)))).key != a.key


def test_dots_only_on_flowing_mail_and_read_edges():
    laid = {e.edge.id: e for e in layout_graph(build_graph(views())).edges}
    assert len(laid["poller--nats"].dots) == 2
    assert laid["poller--nats"].dur == "3s"
    assert laid["scheduler--salesforce"].dots == ()
    assert laid["worker-1--mynature"].dots == ()
    assert laid["scheduler--postgres"].dots == ()


def test_stylesheet_matches_layout_width_and_has_position_classes():
    css = CSS.read_text()
    assert f"calc(100cqw / {WIDTH})" in css
    laid = layout_graph(build_graph(views(workers=6, webs=5)))
    for cls in {c for n in laid.nodes for c in n.position.split()} | {
        c for e in laid.edges for c in e.position.split()
    }:
        assert re.search(rf"\.{cls}\{{", css), cls


def test_every_edge_label_has_its_own_place_on_its_own_curve():
    for workers in range(0, 7):
        for webs in range(1, 6):
            laid = layout_graph(build_graph(views(workers=workers, webs=webs)))
            labels = [(e.edge.id, e.label_x, e.label_y) for e in laid.edges]
            for i, (a, ax, ay) in enumerate(labels):
                for b, bx, by in labels[i + 1 :]:
                    apart = abs(ax - bx) >= LABEL_W or abs(ay - by) >= LABEL_H
                    assert apart, (workers, webs, a, b)
                for n in laid.nodes:
                    inside = abs(ax - n.x) < NODE_W / 2 and abs(ay - n.y) < n.height / 2
                    assert not inside, (workers, webs, a, n.node.id)


def test_status_notes_reach_the_graph_node():
    failed = call("openai", state="offline", detail="Last call failed (RateLimitError)")
    node = build_graph(views(extra=[failed])).node("openai")
    assert node.detail == "Last call failed"
    assert node.notes == ("Rate limit reached",)


def test_tiles_are_capped_at_the_desired_replicas():
    extra = [hb("worker", "alc-worker-6f-replaced", age_s=25)]
    graph = build_graph(views(workers=2, extra=extra))
    assert [n.name for n in graph.of("worker")] == ["Worker 1", "Worker 2"]


def test_each_replica_carries_its_own_labels_beside_it():
    """Queue → Worker, Worker → OpenAI and Worker → PostgreSQL labels sit in the gap next
    to their own Worker, at that Worker's height, however many replicas there are."""
    for workers in (1, 2, 3, 6):
        laid = layout_graph(build_graph(views(workers=workers)))
        placed = {n.node.id: n for n in laid.nodes}
        labels = {e.edge.id: e for e in laid.edges}
        for node in (n for n in laid.nodes if n.node.component == "worker"):
            wid = node.node.id
            into = labels[f"nats--{wid}"]
            model = labels[f"{wid}--openai"]
            store = labels[f"{wid}--postgres"]
            assert into.label_y == node.y
            assert placed["nats"].x + NODE_W / 2 < into.label_x < node.x - NODE_W / 2
            for out in (model, store):
                assert abs(out.label_y - node.y) < PITCH / 2
                assert node.x + NODE_W / 2 < out.label_x < placed["postgres"].x - NODE_W / 2
            assert model.label_y < node.y < store.label_y


def test_edges_end_at_the_rim_of_their_target_tile():
    laid = layout_graph(build_graph(views(workers=3, webs=2)))
    placed = {n.node.id: n for n in laid.nodes}
    for e in laid.edges:
        target = placed[e.edge.target]
        end_x, end_y = (float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", e.d)[-2:])
        half = target.height / 2
        on_side = abs(abs(end_x - target.x) - NODE_W / 2) < 1 and abs(end_y - target.y) <= half
        on_top_or_bottom = (
            abs(end_x - target.x) <= NODE_W / 2 and half <= abs(end_y - target.y) < half + 10
        )
        assert on_side or on_top_or_bottom, (e.edge.id, e.d)


def test_zones_stay_on_the_canvas_and_hold_their_tiles():
    for workers in (0, 2, 6):
        for webs in (1, 3):
            laid = layout_graph(build_graph(views(workers=workers, webs=webs)))
            external, serving = laid.zones
            assert external.title == "External systems"
            for zone in laid.zones:
                assert 0 <= zone.x and zone.x + zone.width <= WIDTH
                assert 0 <= zone.y and zone.y + zone.height <= laid.height
            for n in laid.nodes:
                zone = None
                if n.node.component in EXTERNAL_KEYS:
                    zone = external
                if n.node.component in ("web", "kubernetes", "scheduler"):
                    zone = serving
                if zone:
                    half = n.height / 2
                    assert zone.x < n.x - NODE_W / 2 and n.x + NODE_W / 2 < zone.x + zone.width
                    assert zone.y < n.y - half and n.y + half < zone.y + zone.height


def test_a_tile_with_a_long_status_grows_and_labels_keep_clear_of_its_rim():
    """Zentek Connect degraded: its notes make the tile taller. The tile is given that
    height, the fan edge still ends at its rim, and no label lands on its last line."""
    degraded = call("zentek_connect", state="degraded", detail="Last call failed (HTTP 503)")
    for workers in (2, 4, 6):
        graph = build_graph(views(workers=workers, extra=[degraded], outbound={}))
        node = graph.node("zentek_connect")
        assert len(node.notes) == 2
        laid = layout_graph(graph)
        placed = {n.node.id: n for n in laid.nodes}
        tile = placed["zentek_connect"]
        assert tile.height == tile_height(node) > 100
        assert f"gh-{tile.height // 10}" in tile.position
        # the band shares one bottom line, so the taller tile grew upwards
        assert tile.y + tile.height / 2 == placed["mynature"].y + placed["mynature"].height / 2
        for e in laid.edges:
            for n in laid.nodes:
                near_x = abs(e.label_x - n.x) < NODE_W / 2
                assert not (near_x and abs(e.label_y - n.y) < n.height / 2 + LABEL_CLEAR), (
                    workers,
                    e.edge.id,
                    n.node.id,
                )


def test_tile_height_counts_wrapped_lines():
    small = build_graph(views()).node("poller")
    assert tile_height(small) == 100
    long = build_graph(
        views(extra=[call("sendgrid", "offline", "Last call failed (HTTP 401)")])
    ).node("sendgrid")
    assert tile_height(long) > tile_height(small)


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


def test_the_scheduler_reaches_the_external_systems_around_every_tile():
    """Directory refresh, reminder and Case leave the Scheduler's left side on three
    stubs, rise along the left rim and (reminder, Case) run along lanes inside the
    External systems zone, above its tiles, into SendGrid's and Salesforce's tops."""
    degraded = [switch(False), call("sendgrid", "degraded", "Last call failed (HTTP 503)")]
    for workers in (0, 1, 2, 6):
        for webs in (1, 3):
            for cases in (None, {"failed": 1, "unconfirmed": 2, "retrying": 1}):
                graph = build_graph(views(workers=workers, webs=webs, extra=degraded, cases=cases))
                laid = layout_graph(graph)
                placed = {n.node.id: n for n in laid.nodes}
                external = laid.zones[0]
                for e in laid.edges:
                    if e.edge.source != "scheduler" or e.edge.target == "postgres":
                        continue
                    points = _points(e.d)
                    for n in laid.nodes:
                        if n.node.id in (e.edge.source, e.edge.target):
                            continue
                        for px, py in points:
                            inside = abs(px - n.x) < NODE_W / 2 + 2 and abs(py - n.y) < (
                                n.height / 2 + 2
                            )
                            assert not inside, (workers, webs, e.edge.id, n.node.id, px, py)
                    if e.edge.target in ("sendgrid", "salesforce"):
                        top = min(py for _, py in points)
                        assert (
                            external.y + 30
                            < top
                            < min(placed[k].y - placed[k].height / 2 for k in EXTERNAL_KEYS)
                        )
                stubs = sorted(
                    (e.label_y, e.label_x, e.edge.target)
                    for e in laid.edges
                    if e.edge.source == "scheduler" and e.edge.target != "postgres"
                )
                assert [t for _, _, t in stubs] == ["snowflake", "sendgrid", "salesforce"]


def test_a_degraded_salesforce_tile_keeps_labels_off_its_rim():
    cases = {"failed": 3, "unconfirmed": 2, "retrying": 1, "stubbed": 4}
    for workers in (0, 2, 6):
        graph = build_graph(views(workers=workers, extra=[switch(True)], cases=cases))
        node = graph.node("salesforce")
        assert node.state == "degraded" and node.notes
        laid = layout_graph(graph)
        tile = next(n for n in laid.nodes if n.node.id == "salesforce")
        assert tile.height == tile_height(node) > 100
        for e in laid.edges:
            for n in laid.nodes:
                near_x = abs(e.label_x - n.x) < NODE_W / 2
                assert not (near_x and abs(e.label_y - n.y) < n.height / 2 + LABEL_CLEAR), (
                    workers,
                    e.edge.id,
                    n.node.id,
                )


def test_every_edge_kind_has_an_arrowhead_and_a_legend_line():
    edges = (Path(__file__).parents[1] / "src/alc/web/templates/_graph_edges.html").read_text()
    loop = re.search(r"for kind in \(([^)]*)\)", edges).group(1)
    for kind in (MAIL, READ, "status", "later", STUBBED, WRITE):
        assert f'"{kind}"' in loop, kind
    assert "legend-line--write" in edges and "Real write" in edges
    css = CSS.read_text()
    assert ".gedge--write" in css and ".garrow--write" in css
