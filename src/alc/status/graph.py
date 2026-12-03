"""The Architecture page's system graph: one node per running replica, edges between them.

Pure: built from the derived component views, no I/O. Edge shapes name fields and types
only, never values.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from alc.runtime import STOPPING
from alc.status import components as c
from alc.status.derive import EXTERNAL, NOT_BUILT, STARTING, ComponentView

# Edge kinds: what travels along an edge, which decides the colour of its traffic dots.
MAIL = "mail"  # mail moving forward (green dots)
READ = "read"  # reads (blue dots)
STATUS = "status"  # heartbeats only (no dots)
LATER = "later"  # not connected yet (dashed, still)
STUBBED = "stubbed"  # recorded only, never sent (dashed, still)
WRITE = "write"  # a Real write to a remote system (solid, no dots)

# Edge traffic: whether dots run along it.
FLOWING = "flowing"  # both ends online
BUSY = "busy"  # both ends online and mail is waiting in the queue
RUSH = "rush"  # both ends online and at least RUSH_DEPTH mails are waiting (a burst)
RUSH_DEPTH = 20
STILL = "still"  # an end is degraded or unknown
OFF = "off"  # an end is offline, scaled to zero or not connected yet (dashed)

MAILBOX_SHAPE = """GET inbox messages (read-only)
→ [{
    id: string,
    internetMessageId: string,
    conversationId: string,
    receivedDateTime: datetime,
    from: { name: string, address: string },
    subject: string,
    body: { contentType: string, content: string }
  }]"""

INBOUND_MAIL_SHAPE = """insert Inbound Mail row
{
  id: uuid,
  graph_id: string,
  internet_message_id: string,
  graph_conversation_id: string,
  sender_name: string,
  sender_address: string,
  subject: string,
  body_text: string,
  received_at: datetime
}"""

MAIL_ID_SHAPE = """publish { mail_id: uuid }"""

QUEUE_WORKER_SHAPE = """deliver { mail_id: uuid }
one at a time, acknowledged when done"""

OPENAI_SHAPE = """request  { subject: string, body: string,
           knowledge: [{ title: string, body: string }] }
response { category: Category,
           confidence: number,
           reason: string }
embeddings request  { input: [string] (subject + first 1500
                      characters of the body, or a Knowledge
                      Entry's title + text) }
embeddings response { data: [{ embedding: [number] (1536) }] }"""

CATEGORY_SHAPE = """update Inbound Mail row
{ category: Category,
  category_confidence: number,
  category_reason: string,
  classified_at: datetime }
+ audit entry
{ actor: "agent", action: "classify",
  subject_id: uuid,
  detail: { category, confidence } }
read Knowledge Entries (cosine similarity, title match)
+ knowledge use { inbound_mail_id: uuid, step: string,
                  entry_id: uuid, entry_version: integer }
+ store embedding { entry_id: uuid, version: integer,
                    embedding: vector(1536) }"""

WEB_READS_SHAPE = """read (select only)
Inbound Mail rows, component status rows,
user accounts at sign-in
write Knowledge Entries, versions and Knowledge
Proposal decisions (+ audit entry, ids only)"""

REPLICAS_SHAPE = """GET deployments (read-only)
→ { spec: { replicas: integer },
    status: { readyReplicas: integer } }"""

HEARTBEAT_SHAPE = """upsert component status row
{ component: string, instance: string,
  state: string, detail: string }"""

LATER_SHAPES: dict[str, str] = {}

SALESFORCE_CASE_SHAPE = """POST /services/data/v64.0/sobjects/Case
(after an OAuth2 client-credentials token; sandbox only)
{ Subject: "[ALC TEST] ALC: no answer from Sender …",
  Description: Draft State, what was asked,
               Order Draft fields, Conversation id, token,
  Origin: "Email", Status: "New",
  SuppliedEmail: Sender address }
switch off: recorded only, never sent (Stubbed)"""

DIRECTORY_REFRESH_SHAPE = """POST order history (read-only)
request  { en_number: string (order number prefix + "%") }
response { result: [order position] } (at most 400)
→ upsert Location directory entry per service point
  (no contact fields are kept)"""

ORDER_LOOKUP_SHAPE = """POST order history (read-only)
request  { en_number: string (a cited order number) }
response { result: [order position] }"""

AGENT_REPLY_SHAPE = """POST /v3/mail/send
{ to: [first allowlisted address],
  from: string, reply_to: mailbox,
  subject: "[ALC-token] …",
  content: [{ type: "text/plain",
              value: banner + German reply }],
  tracking: off }"""

REMINDER_SHAPE = """POST /v3/mail/send (day 3, once per waiting period)
{ to: [first allowlisted address],
  from: string, reply_to: mailbox,
  subject: string ("[ALC-token] Erinnerung: …"),
  content: [{ type: "text/plain",
              value: banner + German reminder }],
  tracking: off }
recorded before it is sent"""

ZENTEK_CONNECT_READ_SHAPE = """GET /public-api/order-by-mynature-number/{order number}
(read-only, Basic auth)
→ 200 with an order: also record a Zentek Connect request"""

MYNATURE_SHAPE = """recorded only, never sent (Stubbed)
{ Type: "CreateOrder", Reference: token,
  CustomerNumber, LocationId, TaskDateFrom,
  DisposerNumber,
  Positions: [{ LocationContainerId, ActionType,
                ContType, SortDesc, EakNumber, Quantity }] }"""

# Services drawn as one numbered node per replica.
REPLICATED = (c.WORKER, c.WEB)


@dataclass(frozen=True)
class GraphNode:
    id: str  # unique on the page, e.g. "worker-2"
    component: str  # component key
    name: str  # "Worker 2"
    state: str
    detail: str
    placeholder: bool = False  # dashed: scaled to zero or not connected yet
    notes: tuple[str, ...] = ()  # further short lines (e.g. why the last call failed)


@dataclass(frozen=True)
class GraphEdge:
    id: str
    source: str  # node id
    target: str  # node id
    kind: str
    label: str
    shape: str
    traffic: str


@dataclass(frozen=True)
class SystemGraph:
    nodes: tuple[GraphNode, ...]
    edges: tuple[GraphEdge, ...]

    def node(self, node_id: str) -> GraphNode:
        return next(n for n in self.nodes if n.id == node_id)

    def of(self, component: str) -> tuple[GraphNode, ...]:
        return tuple(n for n in self.nodes if n.component == component)


def _pod_suffix(pod: str) -> str:
    return pod.rsplit("-", 1)[-1] if pod else ""


def _service_nodes(view: ComponentView) -> list[GraphNode]:
    if not view.instances:
        scaled_to_zero = view.replicas is not None and view.replicas.desired == 0
        return [
            GraphNode(
                view.key,
                view.key,
                view.name,
                view.state,
                view.label,
                placeholder=scaled_to_zero,
                notes=view.notes,
            )
        ]
    numbered = view.key in REPLICATED or len(view.instances) > 1
    nodes = []
    for i, inst in enumerate(view.instances, start=1):
        moving = inst.label in (STARTING, STOPPING)
        detail = f"Pod {_pod_suffix(inst.name)}" if inst.name and not moving else inst.label
        node_id = f"{view.key}-{i}" if numbered else view.key
        name = f"{view.name} {i}" if numbered else view.name
        nodes.append(GraphNode(node_id, view.key, name, inst.state, detail))
    return nodes


def _traffic(a: GraphNode, b: GraphNode, waiting: int) -> str:
    states = {a.state, b.state}
    if a.placeholder or b.placeholder or "offline" in states:
        return OFF
    if states == {"online"}:
        if waiting >= RUSH_DEPTH:
            return RUSH
        return BUSY if waiting else FLOWING
    return STILL


def build_graph(components: Sequence[ComponentView]) -> SystemGraph:
    views = {v.key: v for v in components}
    nodes: list[GraphNode] = []

    def add_single(key: str) -> GraphNode:
        v = views[key]
        node = GraphNode(
            key, key, v.name, v.state, v.label, placeholder=key in NOT_BUILT, notes=v.notes
        )
        nodes.append(node)
        return node

    mailbox = add_single(c.GRAPH)
    pollers = _service_nodes(views[c.POLLER])
    nodes.extend(pollers)
    queue = add_single(c.NATS)
    workers = _service_nodes(views[c.WORKER])
    nodes.extend(workers)
    openai = add_single(c.OPENAI)
    database = add_single(c.POSTGRES)
    webs = _service_nodes(views[c.WEB])
    nodes.extend(webs)
    kubernetes = add_single(c.KUBERNETES)
    schedulers = _service_nodes(views[c.SCHEDULER])
    nodes.extend(schedulers)
    snowflake, sendgrid, mynature, zentek = (add_single(key) for key in EXTERNAL)
    later = [add_single(key) for key in NOT_BUILT]
    salesforce = add_single(c.SALESFORCE)
    case_kind = WRITE if views[c.SALESFORCE].switch_on else STUBBED

    waiting = views[c.NATS].queue_depth or 0
    edges: list[GraphEdge] = []

    def edge(a: GraphNode, b: GraphNode, kind: str, label: str, shape: str):
        traffic = (
            OFF if kind in (LATER, STUBBED) else _traffic(a, b, waiting if kind == MAIL else 0)
        )
        if kind == STATUS and traffic in (FLOWING, BUSY, RUSH):
            traffic = STILL
        edges.append(GraphEdge(f"{a.id}--{b.id}", a.id, b.id, kind, label, shape, traffic))

    # Every copy of an edge repeated per replica is its own edge with its own label.
    for p in pollers:
        edge(mailbox, p, MAIL, "GET inbox messages", MAILBOX_SHAPE)
        edge(p, queue, MAIL, "mail_id", MAIL_ID_SHAPE)
        edge(p, database, MAIL, "Inbound Mail", INBOUND_MAIL_SHAPE)
    for w in workers:
        edge(queue, w, MAIL, "one at a time", QUEUE_WORKER_SHAPE)
        edge(w, openai, MAIL, "subject, body", OPENAI_SHAPE)
        edge(w, database, MAIL, "Category + audit", CATEGORY_SHAPE)
    # The Order Draft loop's external calls, drawn once from the first Worker.
    first = workers[0]
    edge(first, snowflake, READ, "order lookup", ORDER_LOOKUP_SHAPE)
    edge(first, sendgrid, MAIL, "Agent Reply", AGENT_REPLY_SHAPE)
    edge(first, zentek, READ, "order lookup", ZENTEK_CONNECT_READ_SHAPE)
    edge(first, mynature, STUBBED, "recorded only", MYNATURE_SHAPE)
    for key, target in zip(NOT_BUILT, later, strict=True):
        edge(workers[0], target, LATER, "later", LATER_SHAPES[key])
    for w in webs:
        edge(w, database, READ, "reads", WEB_READS_SHAPE)
        edge(w, kubernetes, READ, "replica counts", REPLICAS_SHAPE)
    for s in schedulers:
        edge(s, database, STATUS, "heartbeat", HEARTBEAT_SHAPE)
        edge(s, snowflake, READ, "directory refresh", DIRECTORY_REFRESH_SHAPE)
        edge(s, sendgrid, MAIL, "reminder", REMINDER_SHAPE)
        edge(s, salesforce, case_kind, "Case on Stalled", SALESFORCE_CASE_SHAPE)

    return SystemGraph(tuple(nodes), tuple(edges))
