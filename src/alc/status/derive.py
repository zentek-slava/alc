"""Derive the Architecture page's component states. Pure: no I/O."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from alc.queue import QueueDepth
from alc.runtime import STOPPED, STOPPING, WAITING_FOR_QUEUE
from alc.status import components as c

HEARTBEAT_FRESH = timedelta(seconds=30)
# A replica Kubernetes counts but that has not reported yet, while the service is
# scaling up (some replicas run, or mail waits for a Worker scaled from zero).
STARTING = "Starting"


@dataclass(frozen=True)
class Replicas:
    ready: int
    desired: int


@dataclass(frozen=True)
class StatusRowLike:
    component: str
    instance: str
    state: str
    detail: str
    last_ok_at: datetime | None
    updated_at: datetime


@dataclass(frozen=True)
class StatusInputs:
    now: datetime | None
    rows: Sequence[StatusRowLike]
    db_ok: bool
    queue: QueueDepth | None
    replicas: dict[str, Replicas] | None
    poll_interval_seconds: int = 60
    # Unclassified mails that used up their classify attempts (None: unknown).
    unclassifiable: int | None = None
    # Location directory size and last completed refresh (None: unknown).
    directory_entries: int | None = None
    directory_refreshed_at: datetime | None = None
    # Recorded (Stubbed) Outbound Requests per target key (None: unknown).
    outbound_counts: dict[str, int] | None = None
    # Today's language-model spend against the daily budget (alc.llm_usage.BudgetState).
    llm_budget: Any = None
    # Salesforce Cases by mode, "stubbed" and "real" (None: unknown).
    salesforce_cases: dict[str, int] | None = None


@dataclass(frozen=True)
class InstanceView:
    """One replica of a service: a pod with a fresh heartbeat, or one that is not ready."""

    name: str  # pod name; empty for a replica that has not reported yet
    state: str
    label: str


@dataclass(frozen=True)
class ComponentView:
    key: str
    name: str
    state: str
    label: str
    description: str
    replicas: Replicas | None = None
    queue_depth: int | None = None
    last_ok_at: datetime | None = None
    instances: tuple[InstanceView, ...] = ()
    notes: tuple[str, ...] = ()  # further short lines under the label
    # Salesforce only: whether the Case switch is on (None: not known yet).
    switch_on: bool | None = None


NAMES = {
    c.WEB: "Web",
    c.POLLER: "Poller",
    c.WORKER: "Worker",
    c.SCHEDULER: "Scheduler",
    c.POSTGRES: "PostgreSQL",
    c.NATS: "NATS JetStream",
    c.GRAPH: "Microsoft Graph",
    c.OPENAI: "OpenAI",
    c.SNOWFLAKE: "Snowflake",
    c.SENDGRID: "SendGrid",
    c.SALESFORCE: "Salesforce",
    c.MYNATURE: "MyNature",
    c.ZENTEK_CONNECT: "Zentek Connect",
    c.KUBERNETES: "Kubernetes API",
}

DESCRIPTIONS = {
    c.WEB: "Serves this interface: the Inbox, Inbound Mail details and this page.",
    c.POLLER: "Reads new Inbound Mails from the shared mailbox every minute, without "
    "changing the mailbox, stores them and puts them in the queue.",
    c.WORKER: "Takes Inbound Mails from the queue, assigns each one its Category and runs "
    "the Order Draft loop for New Order Requests and the Sender's replies. Runs at least "
    "two replicas and adds more while mail is waiting.",
    c.SCHEDULER: (
        "Runs timed background jobs: re-queues Inbound Mails and Order Draft work nobody is "
        "doing, refreshes the Location directory from order history, reminds a Sender who "
        "has not answered for 3 days, marks the Order Draft Stalled after 7 days and asks "
        "for a Salesforce Case, and deletes mail content after the retention period."
    ),
    c.POSTGRES: "Stores Inbound Mails, Conversations with their Order Drafts, Agent "
    "Replies and Outbound Requests, the Location directory, user accounts, the audit log "
    "and component status.",
    c.NATS: "The queue between the Poller and the Workers. Holds only Inbound Mail ids; "
    "the number shows how many are waiting.",
    c.GRAPH: "Microsoft's API for the shared mailbox. ALC only reads from it.",
    c.OPENAI: "The language model that suggests an Inbound Mail's Category, extracts order "
    "details and reads the Sender's answer to a summary.",
    c.SNOWFLAKE: "Order history, read-only: fills the Location directory for Customer "
    "Resolution and looks up orders a Sender cites.",
    c.SENDGRID: "Sends Agent Replies (the Worker's, and the Scheduler's reminders). Every reply "
    "is redirected to the first allowlisted "
    "address; nothing reaches a Sender.",
    c.SALESFORCE: "Receives a Case in the test org (sandbox) when an Order Draft is "
    "Stalled, so a person follows up. Only while the switch is on; otherwise the Case is "
    "recorded as Stubbed, never sent.",
    c.MYNATURE: "Receives the order-creating Outbound Request of a Confirmed Order Draft. "
    "Stubbed: recorded only, never sent.",
    c.ZENTEK_CONNECT: "Read-only order lookups; its order-creating Outbound Request is "
    "Stubbed: recorded only, never sent.",
    c.KUBERNETES: "Tells the Web how many replicas of each service are running. Read-only.",
}

ORDER = (
    c.WEB,
    c.POLLER,
    c.WORKER,
    c.SCHEDULER,
    c.POSTGRES,
    c.NATS,
    c.GRAPH,
    c.OPENAI,
    c.SNOWFLAKE,
    c.SENDGRID,
    c.SALESFORCE,
    c.MYNATURE,
    c.ZENTEK_CONNECT,
    c.KUBERNETES,
)

NOT_BUILT: tuple[str, ...] = ()
EXTERNAL = (c.SNOWFLAKE, c.SENDGRID, c.MYNATURE, c.ZENTEK_CONNECT)


# Error class names and HTTP codes in status details, as short phrases for people.
_PHRASES = {
    "RateLimitError": "Rate limit reached",
    "APIConnectionError": "Could not connect",
    "APITimeoutError": "Timed out",
    "AuthenticationError": "API key rejected",
    "PermissionDeniedError": "Access denied",
    "NotFoundError": "Model not found",
    "BadRequestError": "Request rejected",
    "UnprocessableEntityError": "Request rejected",
    "ConflictError": "Request rejected",
    "InternalServerError": "Provider error",
    "APIStatusError": "Provider error",
    "ConnectError": "Could not connect",
    "ConnectTimeout": "Timed out",
    "ReadTimeout": "Timed out",
    "WriteTimeout": "Timed out",
    "PoolTimeout": "Timed out",
    "ReadError": "Connection dropped",
    "RemoteProtocolError": "Connection dropped",
    "not configured": "Not configured",
    "URL must use https": "Not configured (URL must use https)",
}
_HTTP = {401: "Not authorised", 403: "Access denied", 404: "Not found", 429: "Throttled"}
_DETAIL = re.compile(r"^(?P<main>.+?) \((?P<why>[^()]+)\)$")
_CODE = re.compile(r"^HTTP (?P<code>\d{3})$")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _phrase(why: str) -> str:
    if why in _PHRASES:
        return _PHRASES[why]
    code = _CODE.match(why)
    if code:
        n = int(code["code"])
        words = _HTTP.get(n, "Service error" if n >= 500 else "Request failed")
        return f"{words} ({why})"
    if re.fullmatch(r"[A-Z][A-Za-z0-9]+", why):
        words = _CAMEL.sub(" ", why).split()
        return " ".join([words[0], *(w.lower() for w in words[1:])])
    return why


def split_detail(detail: str) -> tuple[str, str]:
    """'Last call failed (RateLimitError)' -> ('Last call failed', 'Rate limit reached')."""
    match = _DETAIL.match(detail)
    if not match:
        return detail, ""
    return match["main"], _phrase(match["why"])


def _ago(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    if seconds < 120:
        return f"{seconds} s"
    if seconds < 7200:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h"


def _view(key: str, state: str, label: str, **extra) -> ComponentView:
    return ComponentView(key, NAMES[key], state, label, DESCRIPTIONS[key], **extra)


def _current(fresh: Sequence[StatusRowLike], replicas: Replicas | None) -> list[StatusRowLike]:
    """The fresh heartbeats that stand for the current replicas.

    A replaced pod's last heartbeat stays fresh for up to HEARTBEAT_FRESH, so with a
    known desired count only that many are kept: online ones first, then the newest.
    """
    if replicas is None or replicas.desired <= 0 or len(fresh) <= replicas.desired:
        return list(fresh)
    ranked = sorted(fresh, key=lambda r: (r.state != "online", -r.updated_at.timestamp()))
    return ranked[: replicas.desired]


def _online(r: StatusRowLike) -> bool:
    return r.state == "online" or r.state not in c.STATES


def _instance(inp: StatusInputs, r: StatusRowLike, queue_reached: bool = False) -> InstanceView:
    assert inp.now is not None
    if _online(r):
        return InstanceView(r.instance, "online", f"Heartbeat {_ago(inp.now - r.updated_at)} ago")
    if r.detail == WAITING_FOR_QUEUE and queue_reached:
        # A new pod's first heartbeat, before it connected, while another replica shows
        # the queue is reachable: a scale-up, not a fault.
        return InstanceView(r.instance, "unknown", STARTING)
    return InstanceView(r.instance, r.state, r.detail)


def _instances(
    inp: StatusInputs,
    current: Sequence[StatusRowLike],
    replicas: Replicas | None,
    starting: bool = False,
) -> tuple[InstanceView, ...]:
    """One entry per replica: each pod with a fresh heartbeat, then any not-ready ones."""
    reached = any(_online(r) for r in current)
    running = tuple(_instance(inp, r, reached) for r in sorted(current, key=lambda r: r.instance))
    missing = max(0, replicas.desired - len(running)) if replicas else 0
    if starting:
        return running + tuple(InstanceView("", "unknown", STARTING) for _ in range(missing))
    state = "degraded" if running else "offline"
    return running + tuple(InstanceView("", state, "Not ready") for _ in range(missing))


def _service(key: str, inp: StatusInputs) -> ComponentView:
    replicas = (inp.replicas or {}).get(key)
    if not inp.db_ok or inp.now is None:
        return _view(key, "unknown", "Database unreachable", replicas=replicas)
    # A replica that exited cleanly (a scale-down) is gone at once; one still handing
    # back its work keeps its tile as "Stopping" without counting as a running replica.
    rows = [r for r in inp.rows if r.component == key and r.detail != STOPPED]
    recent = [r for r in rows if inp.now - r.updated_at < HEARTBEAT_FRESH]
    stopping = tuple(
        InstanceView(r.instance, "unknown", STOPPING)
        for r in sorted(recent, key=lambda r: r.instance)
        if r.detail == STOPPING
    )
    fresh = _current([r for r in recent if r.detail != STOPPING], replicas)
    last_ok = max((r.last_ok_at for r in rows if r.last_ok_at), default=None)
    waking = key == c.WORKER and inp.queue is not None and inp.queue.total > 0
    instances = _instances(inp, fresh, replicas, starting=bool(fresh) or waking) + stopping

    if fresh:
        waiting = [
            i
            for i in instances
            if i.name and i.state != "online" and i not in stopping and i.label != STARTING
        ]
        if waiting:
            return _view(
                key,
                "degraded",
                waiting[0].label,
                replicas=replicas,
                last_ok_at=last_ok,
                instances=instances,
            )
        if replicas and replicas.ready < replicas.desired:
            return _view(
                key,
                "degraded",
                f"{replicas.ready} of {replicas.desired} replicas ready",
                replicas=replicas,
                last_ok_at=last_ok,
                instances=instances,
            )
        n = len(fresh)
        label = "Running" if n == 1 else f"{n} instances running"
        return _view(
            key, "online", label, replicas=replicas, last_ok_at=last_ok, instances=instances
        )

    if replicas is not None and replicas.desired == 0:
        if key == c.WORKER:
            if inp.queue is None:
                return _view(key, "unknown", "Scaled to zero", replicas=replicas)
            if inp.queue.total == 0:
                return _view(key, "online", "Scaled to zero", replicas=replicas)
            return _view(
                key,
                "degraded",
                f"Scaled to zero with {inp.queue.total} waiting",
                replicas=replicas,
            )
        return _view(key, "offline", "Scaled to zero", replicas=replicas)

    if waking and replicas is not None and replicas.desired > 0:
        return _view(
            key,
            "degraded",
            f"Starting for {inp.queue.total} waiting",
            replicas=replicas,
            last_ok_at=last_ok,
            instances=instances,
        )

    if rows:
        newest = max(r.updated_at for r in rows)
        return _view(
            key,
            "offline",
            f"No heartbeat for {_ago(inp.now - newest)}",
            replicas=replicas,
            last_ok_at=last_ok,
            instances=instances,
        )
    return _view(key, "offline", "No heartbeat received", replicas=replicas, instances=instances)


def _last_call(
    key: str, inp: StatusInputs, stale_after: timedelta | None, notes: tuple[str, ...] = ()
) -> ComponentView:
    if not inp.db_ok or inp.now is None:
        return _view(key, "unknown", "Database unreachable")
    rows = [r for r in inp.rows if r.component == key]
    if not rows:
        return _view(key, "unknown", "No call yet", notes=notes)
    latest = max(rows, key=lambda r: r.updated_at)
    if stale_after is not None and inp.now - latest.updated_at > stale_after:
        return _view(
            key,
            "unknown",
            f"No call for {_ago(inp.now - latest.updated_at)}",
            last_ok_at=latest.last_ok_at,
            notes=notes,
        )
    label, why = split_detail(latest.detail)
    if why and why.lower() == label.lower():
        why = ""
    return _view(
        key,
        latest.state,
        label,
        last_ok_at=latest.last_ok_at,
        notes=((why,) if why else ()) + notes,
    )


# Status rows of OpenAI that are not a model call of their own: knowledge retrieval and
# embedding (alc.knowledge). They add a note; only a degraded one also changes the state.
EMBEDDINGS_INSTANCE = "embeddings"
EMBEDDINGS_FRESH = timedelta(minutes=15)


BUDGET_REACHED = "Daily budget reached — paused until tomorrow or until the limit is raised"


def _openai(inp: StatusInputs) -> ComponentView:
    return _with_budget(_openai_calls(inp), inp.llm_budget)


def _with_budget(view: ComponentView, budget) -> ComponentView:
    """'Today ≈ $x of $y'; a warning from 80 %; degraded once the budget is reached."""
    if budget is None:
        return view
    today = f"Today ≈ ${budget.today.cost_usd:,.2f} of ${budget.budget.limit_usd:,.2f}"
    if budget.token_share > budget.money_share:
        today += f" · {budget.today.tokens:,} of {budget.budget.token_cap:,} tokens"
    notes = (*view.notes, today)
    if budget.reached:
        if view.state in ("online", "unknown", "degraded"):
            return replace(view, state="degraded", label=BUDGET_REACHED, notes=notes)
        return replace(view, notes=(*notes, BUDGET_REACHED))
    if budget.warning:
        share = int(budget.share * 100)
        notes = (*notes, f"{share} % of today's language-model budget used")
    return replace(view, notes=notes)


def _openai_calls(inp: StatusInputs) -> ComponentView:
    calls = [
        r for r in inp.rows if not (r.component == c.OPENAI and r.instance == EMBEDDINGS_INSTANCE)
    ]
    view = _last_call(
        c.OPENAI,
        replace(inp, rows=calls),
        None,
        _unclassifiable(inp.unclassifiable),
    )
    if inp.now is None:
        return view
    knowledge = [
        r
        for r in inp.rows
        if r.component == c.OPENAI
        and r.instance == EMBEDDINGS_INSTANCE
        and inp.now - r.updated_at <= EMBEDDINGS_FRESH
    ]
    if not knowledge:
        return view
    latest = max(knowledge, key=lambda r: r.updated_at)
    notes = (*view.notes, latest.detail)
    state = view.state
    if latest.state == "degraded" and state in ("online", "unknown"):
        state = "degraded"
    return replace(view, state=state, notes=notes)


def _unclassifiable(n: int | None) -> tuple[str, ...]:
    if not n:
        return ()
    return (
        f"{n} mail could not be categorised" if n == 1 else f"{n} mails could not be categorised",
    )


def _requests(n: int) -> str:
    return f"{n} request recorded, none sent" if n == 1 else f"{n} requests recorded, none sent"


def _snowflake(inp: StatusInputs) -> ComponentView:
    """The Location directory's size and age; the state of the latest call."""
    if not inp.db_ok or inp.now is None:
        return _view(c.SNOWFLAKE, "unknown", "Database unreachable")
    entries = inp.directory_entries
    if entries is None:
        label = "Location directory unavailable"
    elif inp.directory_refreshed_at is None:
        label = f"Location directory: {entries} entries, not refreshed yet"
    else:
        age = _ago(inp.now - inp.directory_refreshed_at)
        label = f"Location directory: {entries} entries, refreshed {age} ago"
    rows = [r for r in inp.rows if r.component == c.SNOWFLAKE]
    if not rows:
        return _view(c.SNOWFLAKE, "unknown", label)
    latest = max(rows, key=lambda r: r.updated_at)
    main, why = split_detail(latest.detail)
    notes = () if latest.state == "online" else tuple(p for p in (main, why) if p)
    return _view(c.SNOWFLAKE, latest.state, label, last_ok_at=latest.last_ok_at, notes=notes)


def _stubbed(key: str, inp: StatusInputs) -> ComponentView:
    """A Stubbed target: how many requests were recorded; for Zentek Connect also
    whether its read-only order lookup works."""
    if not inp.db_ok or inp.now is None or inp.outbound_counts is None:
        return _view(key, "unknown", "Database unreachable" if not inp.db_ok else "Unknown")
    label = _requests(inp.outbound_counts.get(key, 0))
    rows = [r for r in inp.rows if r.component == key]
    if not rows:
        return _view(key, "online", label)
    latest = max(rows, key=lambda r: r.updated_at)
    main, why = split_detail(latest.detail)
    notes = () if latest.state == "online" else tuple(p for p in (main, why) if p)
    return _view(key, latest.state, label, last_ok_at=latest.last_ok_at, notes=notes)


def _cases(n: int) -> str:
    return f"{n} Case" if n == 1 else f"{n} Cases"


# The fixed reason on the Salesforce tile while a Case needs someone to look (it failed
# on every attempt, or was cut off mid-call and may or may not exist).
CASES_NEED_A_PERSON = "Cases to check by hand"


def _salesforce(inp: StatusInputs) -> ComponentView:
    """The Case switch (reported by the scheduler), the Cases recorded or created, the
    state of the latest call while the switch is on, and Cases that need a person
    (degraded, whatever the switch says now)."""
    if not inp.db_ok or inp.now is None:
        return _view(c.SALESFORCE, "unknown", "Database unreachable")
    rows = [r for r in inp.rows if r.component == c.SALESFORCE]
    switch = max(
        (r for r in rows if r.instance == "switch"), key=lambda r: r.updated_at, default=None
    )
    counts = inp.salesforce_cases or {}
    stubbed, real = counts.get("stubbed", 0), counts.get("real", 0)
    failed, unconfirmed = counts.get("failed", 0), counts.get("unconfirmed", 0)
    retrying = counts.get("retrying", 0)
    attention: tuple[str, ...] = ()
    if failed or unconfirmed:
        parts = [
            f"{failed} failed" if failed else "",
            f"{unconfirmed} unconfirmed" if unconfirmed else "",
        ]
        attention = (f"{CASES_NEED_A_PERSON}: {', '.join(p for p in parts if p)}",)
    if retrying:
        attention += (f"{_cases(retrying)} to be tried again",)
    if switch is None:
        return _view(c.SALESFORCE, "unknown", "Switch state not reported yet")
    if switch.detail != "Switch on":
        label = f"Switch off — {_cases(stubbed)} recorded, none sent"
        if inp.salesforce_cases is None:
            label = "Switch off — none sent"
        notes = (f"{_cases(real)} created earlier",) if real else ()
        state = "degraded" if failed or unconfirmed else "online"
        return _view(c.SALESFORCE, state, label, notes=attention + notes, switch_on=False)
    label = f"{_cases(real)} created" if inp.salesforce_cases is not None else "Switch on"
    extra = (f"{_cases(stubbed)} recorded while the switch was off",) if stubbed else ()
    calls = [r for r in rows if r.instance != "switch"]
    state, last_ok, notes = "online", None, ()
    if calls:
        latest = max(calls, key=lambda r: r.updated_at)
        main, why = split_detail(latest.detail)
        notes = () if latest.state == "online" else tuple(p for p in (main, why) if p)
        state, last_ok = latest.state, latest.last_ok_at
    if (failed or unconfirmed) and state == "online":
        state = "degraded"
    return _view(
        c.SALESFORCE,
        state,
        label,
        last_ok_at=last_ok,
        notes=notes + attention + extra,
        switch_on=True,
    )


def derive(inp: StatusInputs) -> list[ComponentView]:
    views: dict[str, ComponentView] = {}
    for key in c.INTERNAL_SERVICES:
        views[key] = _service(key, inp)
    views[c.POSTGRES] = (
        _view(c.POSTGRES, "online", "Reachable")
        if inp.db_ok
        else _view(c.POSTGRES, "offline", "Unreachable")
    )
    if inp.queue is None:
        views[c.NATS] = _view(c.NATS, "offline", "Unreachable")
    else:
        total = inp.queue.total
        views[c.NATS] = _view(c.NATS, "online", f"{total} waiting", queue_depth=total)
    graph_stale = timedelta(seconds=max(3 * inp.poll_interval_seconds, 300))
    views[c.GRAPH] = _last_call(c.GRAPH, inp, graph_stale)
    # A mail that used up its attempts is counted here, without changing OpenAI's state:
    # one refused mail says nothing about the provider.
    views[c.OPENAI] = _openai(inp)
    views[c.SNOWFLAKE] = _snowflake(inp)
    views[c.SENDGRID] = _last_call(c.SENDGRID, inp, None)
    views[c.MYNATURE] = _stubbed(c.MYNATURE, inp)
    views[c.ZENTEK_CONNECT] = _stubbed(c.ZENTEK_CONNECT, inp)
    views[c.SALESFORCE] = _salesforce(inp)
    for key in NOT_BUILT:
        views[key] = _view(key, "unknown", "Not connected yet")
    views[c.KUBERNETES] = (
        _view(c.KUBERNETES, "unknown", "Replica counts unavailable")
        if inp.replicas is None
        else _view(c.KUBERNETES, "online", "Replica counts read")
    )
    return [views[k] for k in ORDER]
