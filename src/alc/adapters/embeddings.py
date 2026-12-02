"""Embeddings through the OpenAI API, for Knowledge Entry retrieval.

What is sent: a Knowledge Entry's title and body, and, as a retrieval query, an
Inbound Mail's subject and the first 1500 characters of its body (checklist A5). Never
the Sender's address or name. The width is pinned (EMBEDDING_DIMS), whatever the model.
"""

from __future__ import annotations

from collections.abc import Sequence

import openai
from openai import AsyncOpenAI

from alc.adapters.llm import LLM_MAX_RETRIES, LLMUnavailable, LLMUnusableAnswer, metered
from alc.domain.knowledge import EMBEDDING_DIMS
from alc.llm_usage import Purpose

EMBED_TIMEOUT_SECONDS = 10
MAX_INPUT_CHARS = 8000


class OpenAIEmbedder:
    def __init__(self, *, client: AsyncOpenAI | None, model: str, meter=None) -> None:
        self._client = client
        self._model = model
        self._meter = meter  # alc.llm_usage.LlmMeter, or None (not recorded)

    @classmethod
    def from_settings(cls, settings, meter=None) -> OpenAIEmbedder:
        if not settings.openai_configured:
            return cls(client=None, model=settings.openai_embedding_model, meter=meter)
        client = AsyncOpenAI(
            api_key=settings.openai_api_key.get_secret_value(),
            organization=settings.openai_org or None,
            project=settings.openai_project or None,
            base_url=settings.openai_base_url or None,
            timeout=float(EMBED_TIMEOUT_SECONDS),
            max_retries=LLM_MAX_RETRIES,
        )
        return cls(client=client, model=settings.openai_embedding_model, meter=meter)

    @property
    def configured(self) -> bool:
        return self._client is not None

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self._client is None:
            raise LLMUnavailable("not configured")
        if not texts:
            return []
        try:
            response = await metered(
                self._meter,
                Purpose.EMBEDDING,
                self._model,
                lambda: self._client.embeddings.create(
                    model=self._model,
                    input=[t[:MAX_INPUT_CHARS] or " " for t in texts],
                    dimensions=EMBEDDING_DIMS,
                    encoding_format="float",
                ),
            )
        except openai.OpenAIError as exc:
            raise LLMUnavailable(type(exc).__name__) from None
        vectors = [d.embedding for d in sorted(response.data, key=lambda d: d.index)]
        if len(vectors) != len(texts) or any(len(v) != EMBEDDING_DIMS for v in vectors):
            raise LLMUnusableAnswer("unexpected embedding shape")
        return [list(map(float, v)) for v in vectors]
