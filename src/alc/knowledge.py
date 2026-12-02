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

The back-off is shared by every worker pod ("unavailable until" in app_setting, through
`health`: alc.db.knowledge.SqlEmbeddingHealth), so a second pod does not call a model
the first was just refused. Each pod reads it at most every HEALTH_SYNC_SECONDS; if the
shared state cannot be read, the pod's own back-off still applies.

"Check again now" on the Knowledge page asks the workers (through the same shared
state, so the web needs neither the OpenAI key nor egress) to clear the back-off and
test the model with a fixed text, CHECK_TEXT. The first worker to see the request
answers it: available, refused or failed, with the HTTP status class.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from alc.adapters.llm import LLMError
from alc.domain import InboundMail
from alc.domain.knowledge import AppliesTo, Kind, KnowledgeEntry, embedding_text, query_text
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
HEALTH_SYNC_SECONDS = 10.0
CHECK_TEXT = "ALC embedding check"  # no mail or entry text in a check
CHECK_TIMEOUT_SECONDS = 15.0
AVAILABLE_NOTE = "Embedding model available (checked on request)"


def _http_class(exc: BaseException | None) -> str:
    """'2xx' for a success, '4xx' / '5xx' from the provider's answer, else 'timeout' or
    'no answer' (no HTTP status: transport error, not configured)."""
    if exc is None:
        return "2xx"
    if isinstance(exc, TimeoutError):
        return "timeout"
    status = getattr(exc, "status", None)
    return f"{status // 100}xx" if isinstance(status, int) else "no answer"


def _refused(exc: BaseException) -> bool:
    return _reason(exc) in _NO_ACCESS or getattr(exc, "status", None) in (403, 404)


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
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        health=None,  # alc.db.knowledge.SqlEmbeddingHealth; None: this process only
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._status = status
        self._min_similarity = min_similarity
        self._clock = clock
        self._health = health
        self._paused_until: datetime | None = None
        self._synced_at: datetime | None = None

    async def embeddings_usable(self) -> bool:
        if not self._embedder.configured:
            return False
        await self._sync()
        return self._paused_until is None or self._clock() >= self._paused_until

    async def _sync(self, force: bool = False) -> None:
        """Take the shared back-off (at most every HEALTH_SYNC_SECONDS)."""
        now = self._clock()
        if self._health is None or (
            not force
            and self._synced_at is not None
            and now - self._synced_at < timedelta(seconds=HEALTH_SYNC_SECONDS)
        ):
            return
        self._synced_at = now
        try:
            state = await self._health.get()
        except Exception as exc:  # the local back-off still applies
            log.warning("knowledge_embedding_health_unavailable", error=type(exc).__name__)
            return
        until = state.get("paused_until")
        self._paused_until = datetime.fromisoformat(until) if until else None

    async def _share(self, patch: dict[str, Any]) -> None:
        if self._health is None:
            return
        try:
            await self._health.update(patch)
        except Exception as exc:  # the local back-off still applies
            log.warning("knowledge_embedding_health_unavailable", error=type(exc).__name__)

    async def _pause(self, seconds: float, reason: str) -> None:
        self._paused_until = self._clock() + timedelta(seconds=seconds)
        await self._share({"paused_until": self._paused_until.isoformat(), "reason": reason})

    async def _embedding_failed(self, what: str, exc: BaseException) -> None:
        """Back off from the embedding model; a missing model access is a calm note."""
        if _refused(exc):
            await self._pause(
                UNAVAILABLE_BACKOFF_SECONDS, f"Refused (HTTP {getattr(exc, 'status', None) or 403})"
            )
            log.warning("knowledge_embeddings_unavailable", error=_reason(exc))
            await self._note("online", TITLE_ONLY_NOTE)
            return
        await self._pause(FAILURE_BACKOFF_SECONDS, f"Failed ({_http_class(exc)})")
        await self._degraded(what, exc)

    async def _note(self, state: str, detail: str) -> None:
        try:
            await self._status.report(c.OPENAI, STATUS_INSTANCE, state, detail)
        except Exception as report_exc:  # the status row is informational only
            log.warning("status_report_failed", error=type(report_exc).__name__)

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
        if await self.embeddings_usable():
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
        self,
        mail: InboundMail,
        applies_to: AppliesTo,
        k: int = 4,
        kinds: Sequence[Kind] | None = None,
    ) -> list[KnowledgeEntry]:
        """retrieve() for one LLM call about this mail, recording which entry versions
        it uses (ids only, in knowledge_use). With `kinds`, only entries of those kinds
        are used (and recorded)."""
        entries = await self.retrieve(query_text(mail.subject, mail.body_text), applies_to, k)
        if kinds is not None:
            entries = [e for e in entries if e.kind in kinds]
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
        if not await self.embeddings_usable():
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

    # --- "Check again now" ------------------------------------------------------------------

    async def check_if_requested(self) -> dict[str, Any] | None:
        """Answer a "Check again now" request not answered yet: clear the back-off, call
        the model once with CHECK_TEXT and share the result. None when nothing is asked."""
        if self._health is None or not self._embedder.configured:
            return None
        state = await self._health.get()
        requested = state.get("check_requested_at")
        answered = (state.get("last_check") or {}).get("requested_at")
        if not requested or requested == answered:
            return None
        failure: BaseException | None = None
        try:
            async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
                await self._embedder.embed([CHECK_TEXT])
        except BudgetExceeded as exc:
            failure = exc
        except Exception as exc:
            failure = exc
        if failure is None:
            outcome = "available"
        elif isinstance(failure, BudgetExceeded):
            outcome = "budget"
        else:
            outcome = "refused" if _refused(failure) else "failed"
        result = {
            "requested_at": requested,
            "requested_by": state.get("check_requested_by"),
            "at": self._clock().isoformat(),
            "outcome": outcome,
            "http": "no call" if outcome == "budget" else _http_class(failure),
        }
        log.info("knowledge_embedding_checked", outcome=outcome, http=result["http"])
        if failure is None:
            self._paused_until = None
            await self._share({"paused_until": None, "reason": None, "last_check": result})
            await self._note("online", AVAILABLE_NOTE)
        elif outcome == "budget":
            await self._share({"last_check": result})
        else:
            await self._share({"last_check": result})
            await self._embedding_failed("Embedding check failed", failure)
        self._synced_at = None  # read the shared state again on the next use
        return result

    async def run_embedding(self, stop: asyncio.Event, every: float = EMBED_EVERY_SECONDS) -> None:
        """The worker's background loop: answer "Check again now", embed new entry
        versions, until stopped."""
        while not stop.is_set():
            try:
                await self.check_if_requested()
            except Exception as exc:
                log.warning("knowledge_embedding_check_failed", error=type(exc).__name__)
            try:
                await self.embed_pending()
            except Exception as exc:
                log.warning("knowledge_embedding_loop_failed", error=type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=every)
            except TimeoutError:
                pass
