"""Embeddings through the OpenAI API, for Knowledge Entry retrieval.

What is sent: a Knowledge Entry's title and body, and, as a retrieval query, an
Inbound Mail's subject and the first 1500 characters of its body (checklist A5). Never
the Sender's address or name. The width is pinned (EMBEDDING_DIMS), whatever the model.
"""

from __future__ import annotations

from collections.abc import Sequence

import openai
from openai import AsyncOpenAI

from alc.adapters.llm import (
    LLM_MAX_RETRIES,
    LLMUnavailable,
    LLMUnusableAnswer,
    metered,
    openai_problem,
)
from alc.domain.knowledge import EMBEDDING_DIMS
from alc.llm_usage import Purpose

EMBED_TIMEOUT_SECONDS = 10
MAX_INPUT_CHARS = 8000
# The provider refused the request outright (the API project may not use the model):
# no work was done, so no usage row (it would only inflate a step's "calls").
REFUSED_STATUSES = (403, 404)


def _status(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    return status if isinstance(status, int) else None


def refused(exc: BaseException) -> bool:
    return _status(exc) in REFUSED_STATUSES


class OpenAIEmbedder:
    def __init__(
        self,
        *,
        client: AsyncOpenAI | None,
        model: str,
        meter=None,
        recorded_as: Purpose | None = None,
        not_configured_reason: str | None = None,
    ) -> None:
        self._client = client
        self._model = model
        self._meter = meter  # alc.llm_usage.LlmMeter, or None (not recorded)
        # Recorded under this purpose instead of `embedding` (a Benchmark replay).
        self._recorded_as = recorded_as
        self._reason = None if client is not None else not_configured_reason or "not configured"

    @classmethod
    def from_settings(
        cls, settings, meter=None, recorded_as: Purpose | None = None
    ) -> OpenAIEmbedder:
        problem = openai_problem(settings)  # OPENAI_BASE_URL must be https (B6)
        if problem:
            return cls(
                client=None,
                model=settings.openai_embedding_model,
                meter=meter,
                recorded_as=recorded_as,
                not_configured_reason=problem,
            )
        client = AsyncOpenAI(
            api_key=settings.openai_api_key.get_secret_value(),
            organization=settings.openai_org or None,
            project=settings.openai_project or None,
            base_url=settings.openai_base_url or None,
            timeout=float(EMBED_TIMEOUT_SECONDS),
            max_retries=LLM_MAX_RETRIES,
        )
        return cls(
            client=client,
            model=settings.openai_embedding_model,
            meter=meter,
            recorded_as=recorded_as,
        )

    @property
    def configured(self) -> bool:
        return self._client is not None

    @property
    def not_configured_reason(self) -> str | None:
        """Why no call can be made ("not configured", "URL must use https"), or None."""
        return self._reason

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self._client is None:
            raise LLMUnavailable(self._reason or "not configured")
        if not texts:
            return []
        try:
            response = await metered(
                self._meter,
                self._recorded_as or Purpose.EMBEDDING,
                self._model,
                lambda: self._client.embeddings.create(
                    model=self._model,
                    input=[t[:MAX_INPUT_CHARS] or " " for t in texts],
                    dimensions=EMBEDDING_DIMS,
                    encoding_format="float",
                ),
                record_error=lambda exc: not refused(exc),
            )
        except openai.OpenAIError as exc:
            raise LLMUnavailable(type(exc).__name__, status=_status(exc)) from None
        vectors = [d.embedding for d in sorted(response.data, key=lambda d: d.index)]
        if len(vectors) != len(texts) or any(len(v) != EMBEDDING_DIMS for v in vectors):
            raise LLMUnusableAnswer("unexpected embedding shape")
        return [list(map(float, v)) for v in vectors]
