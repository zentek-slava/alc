"""Knowledge retrieval for the agent's LLM calls, and embedding of new entry versions.

Runs in the worker, which already holds the OpenAI key and HTTPS egress: the web saves
an entry with no embedding ("not yet searchable") and the worker embeds it, so the web
needs neither (smallest privileges). Until then, and whenever embedding the query fails,
the trigram title match finds entries whose title appears in the mail.

Retrieval never blocks the agent: any failure means "no knowledge" for that call, a
warning in the log and OpenAI shown degraded. It is also cheap: at most
RETRIEVE_TIMEOUT_SECONDS per LLM call, of which the query embedding gets
EMBED_QUERY_SECONDS before the title match takes over.

An API project without access to the embedding model (403, or 404 model_not_found)
is a lasting condition, not an outage: embeddings are then "unavailable" for
UNAVAILABLE_BACKOFF_SECONDS, nothing calls the embedding model meanwhile, retrieval
uses title matches only, and OpenAI carries a calm note instead of turning degraded.
Other embedding failures back off for FAILURE_BACKOFF_SECONDS.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Sequence

from alc.adapters.llm import LLMError
from alc.domain import InboundMail
from alc.domain.knowledge import AppliesTo, KnowledgeEntry, embedding_text, query_text
from alc.llm_usage import BudgetExceeded
from alc.logging import get_logger
from alc.status import components as c

log = get_logger(__name__)

RETRIEVE_TIMEOUT_SECONDS = 2.0  # per LLM call, everything included
EMBED_QUERY_SECONDS = 1.2  # of that, for embedding the query
UNAVAILABLE_BACKOFF_SECONDS = 3600.0
FAILURE_BACKOFF_SECONDS = 60.0
TITLE_ONLY_NOTE = (
    "Knowledge search by title only — embedding model not available for this API project"
)
# The provider's answer when the API project may not use the model.
_NO_ACCESS = ("PermissionDeniedError", "NotFoundError")
EMBED_EVERY_SECONDS = 15
EMBED_BATCH = 20
STATUS_INSTANCE = "embeddings"


def _reason(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return "Timeout"
    if isinstance(exc, LLMError) and str(exc):
        return str(exc)  # the provider's error class, e.g. "PermissionDeniedError"
    return type(exc).__name__


class KnowledgeBase:
    def __init__(
        self,
        *,
        store,
        embedder,
        status,
        min_similarity: float = 0.3,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._status = status
        self._min_similarity = min_similarity
        self._clock = clock
        self._embed_paused_until = 0.0

    @property
    def embeddings_usable(self) -> bool:
        return self._embedder.configured and self._clock() >= self._embed_paused_until

    async def _embedding_failed(self, what: str, exc: BaseException) -> None:
        """Back off from the embedding model; a missing model access is a calm note."""
        if _reason(exc) in _NO_ACCESS:
            self._embed_paused_until = self._clock() + UNAVAILABLE_BACKOFF_SECONDS
            log.warning("knowledge_embeddings_unavailable", error=_reason(exc))
            try:
                await self._status.report(c.OPENAI, STATUS_INSTANCE, "online", TITLE_ONLY_NOTE)
            except Exception as report_exc:  # the status row is informational only
                log.warning("status_report_failed", error=type(report_exc).__name__)
            return
        self._embed_paused_until = self._clock() + FAILURE_BACKOFF_SECONDS
        await self._degraded(what, exc)

    async def _degraded(self, what: str, exc: BaseException) -> None:
        try:
            await self._status.report(
                c.OPENAI, STATUS_INSTANCE, "degraded", f"{what} ({_reason(exc)})", ok=False
            )
        except Exception as report_exc:  # the status row is informational only
            log.warning("status_report_failed", error=type(report_exc).__name__)

    async def retrieve(self, query: str, applies_to: AppliesTo, k: int = 4) -> list[KnowledgeEntry]:
        """Active entries for this step: nearest by embedding, plus title matches among
        entries not embedded yet; only title matches when the query cannot be embedded."""
        try:
            async with asyncio.timeout(RETRIEVE_TIMEOUT_SECONDS):
                return await self._retrieve(query, applies_to, k)
        except Exception as exc:
            log.warning("knowledge_retrieval_failed", step=applies_to.value, error=_reason(exc))
            await self._degraded("Knowledge search failed", exc)
            return []

    async def _retrieve(self, query: str, applies_to: AppliesTo, k: int) -> list[KnowledgeEntry]:
        vector = None
        if self.embeddings_usable:
            try:
                async with asyncio.timeout(EMBED_QUERY_SECONDS):
                    (vector,) = await self._embedder.embed([query])
            except BudgetExceeded:
                pass  # the daily budget is used up: title matches only, no back-off
            except Exception as exc:
                log.warning("knowledge_query_embedding_failed", error=_reason(exc))
                await self._embedding_failed("Knowledge search by title only", exc)
        found: list[KnowledgeEntry] = []
        if vector is not None:
            found = await self._store.nearest(vector, applies_to, k, self._min_similarity)
        if len(found) < k:
            titles = await self._store.title_matches(
                query, applies_to, k, only_unembedded=vector is not None
            )
            known = {e.id for e in found}
            found += [e for e in titles if e.id not in known]
        return found[:k]

    async def for_mail(
        self, mail: InboundMail, applies_to: AppliesTo, k: int = 4
    ) -> list[KnowledgeEntry]:
        """retrieve() for one LLM call about this mail, recording which entry versions
        it uses (ids only, in knowledge_use)."""
        entries = await self.retrieve(query_text(mail.subject, mail.body_text), applies_to, k)
        if entries:
            try:
                await self._store.record_use(mail.id, applies_to, entries)
            except Exception as exc:
                log.warning("knowledge_use_not_recorded", error=type(exc).__name__)
            log.info(
                "knowledge_used",
                inbound_mail_id=str(mail.id),
                step=applies_to.value,
                entries=[f"{e.id}@{e.version}" for e in entries],
            )
        return entries

    # --- embedding new entry versions ----------------------------------------------------

    async def embed_pending(self, limit: int = EMBED_BATCH) -> int:
        """Embed entries whose current version has no embedding. Returns how many."""
        if not self.embeddings_usable:
            return 0
        pending: Sequence[KnowledgeEntry] = await self._store.pending_embedding(limit)
        if not pending:
            return 0
        try:
            vectors = await self._embedder.embed([embedding_text(e.title, e.body) for e in pending])
        except BudgetExceeded:
            return 0  # tried again once the budget allows
        except Exception as exc:
            log.warning("knowledge_embedding_failed", entries=len(pending), error=_reason(exc))
            await self._embedding_failed("Embedding Knowledge Entries failed", exc)
            return 0
        done = 0
        for entry, vector in zip(pending, vectors, strict=True):
            if await self._store.set_embedding(entry.id, entry.version, vector):
                done += 1
        log.info("knowledge_embedded", entries=done)
        return done

    async def run_embedding(self, stop: asyncio.Event, every: float = EMBED_EVERY_SECONDS) -> None:
        """The worker's background loop: embed new entry versions until stopped."""
        while not stop.is_set():
            try:
                await self.embed_pending()
            except Exception as exc:
                log.warning("knowledge_embedding_loop_failed", error=type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=every)
            except TimeoutError:
                pass
