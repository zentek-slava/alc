"""What the web app needs from the rest of the system, as one replaceable bundle."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from alc.db.repositories import StoredUser
from alc.domain import InboundMail
from alc.ports import AuditLog, Publisher
from alc.status.derive import ComponentView
from alc.web.throttle import LoginThrottle


class MailReader(Protocol):
    async def get(self, mail_id: uuid.UUID) -> InboundMail | None: ...

    async def list_recent(self, limit: int = 100) -> list[InboundMail]: ...


class UserReader(Protocol):
    async def get(self, username: str) -> StoredUser | None: ...

    async def set_password_hash(self, username: str, password_hash: str) -> None: ...


class ConversationReader(Protocol):
    """alc.db.conversations.SqlConversationStore: the Conversation pages and the dev tool."""

    async def inbox(self, view: str = "all", limit: int = 200) -> list: ...

    async def view(self, conversation_id: uuid.UUID): ...

    async def get(self, conversation_id: uuid.UUID): ...

    async def outbound_requests(self, target=None, limit: int = 200) -> list: ...

    async def agent_replies(self, limit: int = 200) -> list: ...

    async def add_simulated_reply(
        self, conversation_id: uuid.UUID, body_text: str, actor: str
    ) -> uuid.UUID | None: ...

    async def skip_time(self, conversation_id: uuid.UUID, days: int, actor: str) -> str:
        """The "Skip time" dev tool: "skipped", "not_waiting" or "not_found"."""
        ...


async def _no_publisher() -> Publisher | None:
    return None


@dataclass
class WebServices:
    mails: MailReader
    users: UserReader
    audit: AuditLog
    throttle: LoginThrottle
    components: Callable[[], Awaitable[list[ComponentView]]]
    readiness: Callable[[], Awaitable[dict[str, bool]]]
    conversations: ConversationReader | None = None
    # The queue, for the "Simulate Sender reply" dev tool (None while unreachable).
    publisher: Callable[[], Awaitable[Publisher | None]] = _no_publisher
    # The Agent page's reader (alc.agent.inspect.AgentInspector); None: not available.
    agent: Any = None
    # Knowledge Entries and Knowledge Proposals (alc.db.knowledge.SqlKnowledgeStore).
    knowledge: Any = None
    # The embedding model's shared back-off and "Check again now" requests
    # (alc.db.knowledge.SqlEmbeddingHealth); None: the section is hidden.
    embeddings: Any = None
    # Language-model cost and the daily limit (alc.llm_usage.CostService); None: hidden.
    costs: Any = None
    # Burst mail for the scaling proof (alc.db.scaling.SqlBurstMail); None: not available.
    burst: Any = None
    # The scaling history for the Architecture page: (window) -> [ScalingSample].
    scaling_history: Callable[[Any], Awaitable[list]] | None = None
    # Feedback Cases and Benchmark runs (alc.db.feedback.SqlFeedbackStore).
    feedback: Any = None
    # The Location Directory, for the candidates on "Mark as incorrect".
    directory: Any = None
    # Counts for the navigation tree (alc.db.nav.SqlNavCounts.counts); None: no counts.
    nav_counts: Callable[[], Awaitable[dict[str, int]]] | None = None
