"""The shell's navigation tree, its counts and the search palette's list.

The tree is built for every page from the request's path and query. Its counts come from
a `CachedCounts`: a page render never waits for them (it shows what the cache holds); the
tree asks `/nav/counts` once it has loaded and every `REFRESH_SECONDS` after that, which
refreshes the cache at most every `CACHE_SECONDS`. So counts cost a handful of small
queries per interval, not per page view.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

from alc.domain.orders import DraftState
from alc.logging import get_logger

log = get_logger(__name__)

CACHE_SECONDS = 5.0
REFRESH_SECONDS = 20  # how often the tree asks for fresh counts
SEARCH_CONVERSATIONS = 30


def state_slug(state: DraftState | str) -> str:
    """`Awaiting Confirmation` -> `awaiting-confirmation` (an Inbox view, a count key)."""
    return DraftState(state).value.lower().replace(" ", "-")


STATE_VIEWS: dict[str, DraftState] = {f"state-{state_slug(s)}": s for s in DraftState}
"""Inbox views that show the Inbound Mails of Order Drafts in one Draft State."""

_STATE_DOTS = {
    DraftState.RESOLVING_CUSTOMER: "blue",
    DraftState.COLLECTING_DETAILS: "blue",
    DraftState.AWAITING_CONFIRMATION: "amber",
    DraftState.CONFIRMED: "green",
    DraftState.DECLINED: "sand",
    DraftState.STALLED: "peach",
    DraftState.HANDED_TO_HUMAN: "red",
}


@dataclass(frozen=True)
class NavCounts:
    """What the tree counts. A missing key renders as an empty count."""

    values: Mapping[str, int] = field(default_factory=dict)

    def get(self, key: str | None) -> int | None:
        return self.values.get(key) if key else None


class CachedCounts:
    """Keeps the last counts for `ttl` seconds; one refresh at a time; a failed refresh
    keeps the previous counts (the tree then shows numbers that are a little old rather
    than none)."""

    def __init__(
        self,
        load: Callable[[], Awaitable[Mapping[str, int]]],
        ttl: float = CACHE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._load = load
        self._ttl = ttl
        self._clock = clock
        self._lock = asyncio.Lock()
        self._value: NavCounts | None = None
        self._at: float | None = None

    def peek(self) -> NavCounts | None:
        """The cached counts, however old; None before the first successful load."""
        return self._value

    def _fresh(self) -> bool:
        return self._at is not None and self._clock() - self._at < self._ttl

    async def get(self) -> NavCounts | None:
        if self._fresh():
            return self._value
        async with self._lock:
            if self._fresh():
                return self._value
            try:
                self._value = NavCounts(dict(await self._load()))
            except Exception as exc:
                # Keep what we had; try again after the ttl, not on every request.
                log.warning("nav_counts_unavailable", error=type(exc).__name__)
            self._at = self._clock()
            return self._value


@dataclass(frozen=True)
class NavItem:
    key: str
    label: str
    href: str
    count_key: str | None = None
    dot: str | None = None
    current: bool = False


@dataclass(frozen=True)
class NavGroup:
    key: str
    label: str
    href: str
    tone: str
    items: tuple[NavItem, ...]
    count_key: str | None = None
    current: bool = False  # the group's own row is the current page
    open: bool = False


@dataclass(frozen=True)
class Nav:
    groups: tuple[NavGroup, ...]
    counts: NavCounts
    count_keys: tuple[str, ...]


def _groups(dev_tools: bool) -> list[tuple[str, str, str, str, str | None, list[tuple]]]:
    """(key, label, href, tone, count key, [(key, label, href, count key, dot)])."""
    conversations = [
        (
            f"state-{state_slug(s)}",
            s.value,
            f"/inbox?view=state-{state_slug(s)}",
            f"conversations.{state_slug(s)}",
            _STATE_DOTS[s],
        )
        for s in DraftState
    ]
    architecture = [
        ("architecture-live", "Live", "/architecture", None, "green"),
        ("architecture-walkthrough", "Walkthrough", "/architecture/walkthrough", None, None),
        ("architecture-scaling", "Scaling demo", "/architecture/scaling", None, None),
    ]
    if dev_tools:
        architecture.append(("dev-scene", "Scene kit demo", "/dev/scene", None, None))
    return [
        (
            "inbox",
            "Inbox",
            "/inbox",
            "amber",
            "inbox.all",
            [
                ("inbox-all", "All", "/inbox", "inbox.all", None),
                (
                    "inbox-needs-person",
                    "Needs a person",
                    "/inbox?view=needs-person",
                    "inbox.needs-person",
                    "red",
                ),
                (
                    "inbox-waiting",
                    "Waiting for Sender",
                    "/inbox?view=waiting",
                    "inbox.waiting",
                    "amber",
                ),
                (
                    "inbox-confirmed",
                    "Confirmed",
                    "/inbox?view=confirmed",
                    "inbox.confirmed",
                    "green",
                ),
            ],
        ),
        (
            "conversations",
            "Conversations",
            "/inbox?view=conversations",
            "blue",
            "conversations.all",
            conversations,
        ),
        (
            "outbox",
            "Outbox",
            "/outbox",
            "peach",
            "outbox.all",
            [
                (
                    "outbox-requests",
                    "Outbound Requests",
                    "/outbox#outbound",
                    "outbox.requests",
                    None,
                ),
                (
                    "outbox-replies",
                    "Agent Replies",
                    "/outbox#agent-replies",
                    "outbox.replies",
                    None,
                ),
            ],
        ),
        (
            "knowledge",
            "Knowledge",
            "/knowledge",
            "lilac",
            "knowledge.all",
            [
                ("knowledge-entries", "Knowledge Entries", "/knowledge", "knowledge.entries", None),
                (
                    "knowledge-proposals",
                    "Knowledge Proposals",
                    "/knowledge?tab=proposals",
                    "knowledge.proposals",
                    "amber",
                ),
            ],
        ),
        (
            "feedback",
            "Feedback",
            "/feedback",
            "red",
            "feedback.open",
            [
                ("feedback-cases", "Feedback Cases", "/feedback", "feedback.open", None),
                ("feedback-benchmark", "Benchmark", "/feedback#benchmark", None, None),
            ],
        ),
        (
            "agent",
            "Agent",
            "/agent",
            "green",
            None,
            [
                ("agent-overview", "Order Draft loop", "/agent", "conversations.active", None),
            ],
        ),
        ("architecture", "Architecture", "/architecture", "sand", None, architecture),
    ]


def _current(path: str, query: Mapping[str, str]) -> tuple[str, str | None]:
    """(group key, item key or None) of the page being shown."""
    view = query.get("view", "")
    if path.startswith("/conversations"):
        return "conversations", None
    if path.startswith("/inbox"):
        if view in STATE_VIEWS:
            return "conversations", view
        if view == "conversations":
            return "conversations", None
        known = {
            "needs-person": "inbox-needs-person",
            "waiting": "inbox-waiting",
            "confirmed": "inbox-confirmed",
        }
        return "inbox", known.get(view, "inbox-all")
    if path.startswith("/inbound-mail"):
        return "inbox", None
    if path.startswith("/outbox"):
        return "outbox", None
    if path.startswith("/knowledge"):
        if path == "/knowledge":
            return "knowledge", "knowledge-proposals" if query.get(
                "tab"
            ) == "proposals" else "knowledge-entries"
        return "knowledge", None
    if path.startswith("/feedback"):
        return "feedback", "feedback-cases" if path == "/feedback" else None
    if path.startswith("/agent"):
        return "agent", None if query.get("conversation") else "agent-overview"
    if path.startswith("/architecture/walkthrough"):
        return "architecture", "architecture-walkthrough"
    if path.startswith("/architecture/scaling"):
        return "architecture", "architecture-scaling"
    if path.startswith("/architecture"):
        return "architecture", "architecture-live"
    if path.startswith("/dev/scene"):
        return "architecture", "dev-scene"
    return "", None


def build_nav(
    path: str, query: Mapping[str, str], counts: NavCounts | None, dev_tools: bool = False
) -> Nav:
    group_key, item_key = _current(path, query)
    groups, keys = [], []
    for key, label, href, tone, count_key, children in _groups(dev_tools):
        items = tuple(
            NavItem(k, lb, h, ck, dot, current=k == item_key) for k, lb, h, ck, dot in children
        )
        here = key == group_key
        groups.append(
            NavGroup(
                key,
                label,
                href,
                tone,
                items,
                count_key,
                current=here and item_key is None,
                open=here,
            )
        )
        keys += [k for k in (count_key, *(i.count_key for i in items)) if k]
    return Nav(tuple(groups), counts or NavCounts(), tuple(dict.fromkeys(keys)))


PAGES: tuple[tuple[str, str, str], ...] = (
    ("Inbox", "Every Inbound Mail, newest first", "/inbox"),
    (
        "Inbox: needs a person",
        "Handed to Human, Stalled, or waiting on an unconfirmed reply",
        "/inbox?view=needs-person",
    ),
    ("Inbox: waiting for Sender", "Order Drafts waiting for an answer", "/inbox?view=waiting"),
    ("Outbox", "Outbound Requests and Agent Replies", "/outbox"),
    ("Knowledge", "Knowledge Entries and Knowledge Proposals", "/knowledge"),
    (
        "Knowledge Proposals",
        "Proposals waiting for a person's approval",
        "/knowledge?tab=proposals",
    ),
    ("Feedback", "Feedback Cases", "/feedback"),
    ("Benchmark", "Benchmark runs over the Feedback Cases", "/feedback#benchmark"),
    ("Agent", "The Order Draft loop and where each Conversation is", "/agent"),
    ("Architecture: live", "Component status, replicas, queue depth", "/architecture"),
    (
        "Architecture: walkthrough",
        "How ALC is built, one component per step",
        "/architecture/walkthrough",
    ),
    ("Scaling demo", "How the Workers scale with the queue, in six steps", "/architecture/scaling"),
)


def search_entries(conversations: list, feedback: bool = True) -> list[dict[str, str]]:
    """The palette's list: the pages, then recent Conversations by thread token. A
    Conversation is listed with its Draft State only: nothing from a mail is searchable."""
    out = [
        {"title": title, "sub": sub, "href": href, "group": "Pages"}
        for title, sub, href in PAGES
        if feedback or not href.startswith("/feedback")
    ]
    for c in conversations:
        state = DraftState(c.state).value
        out.append(
            {
                "title": c.thread_token,
                "sub": f"Conversation · {state}",
                "href": f"/conversations/{c.id}",
                "group": "Conversations",
            }
        )
    return out
