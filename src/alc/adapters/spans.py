"""The model pass of Feedback Case pseudonymisation (alc.domain.pseudonymise).

The model is shown text that is already pseudonymised by the known values and patterns
and returns only a list of remaining sensitive spans, never a rewritten text; the spans
are replaced locally and checked by the fail-closed verifier. Errors are the LLM
adapter's (alc.adapters.llm.LLMError).

One call takes at most `max_chars` characters: the caller cuts longer text into
overlapping chunks (alc.domain.pseudonymise.chunks), and text beyond the cap is refused,
never cut silently, so no part of a case escapes the model pass. An answer with more
than MAX_SPANS spans is not cut either: it raises TooManySpans.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from alc.adapters.llm import MAX_BODY_CHARS, load_named_prompt, render_mail
from alc.llm_usage import Purpose

MAX_SPANS = 100


class TooManySpans(Exception):
    """The model listed more than MAX_SPANS spans for one text: none is dropped; the
    caller shows the text again in smaller parts, or blocks the case."""


SpanKind = Literal["person", "company", "street", "city", "number", "contact"]


class _Span(BaseModel):
    text: str
    kind: SpanKind


class _Spans(BaseModel):
    spans: list[_Span]


class OpenAISpanFinder:
    """Uses the agent model's client and error handling (alc.adapters.llm). The worker
    gives it a model behind its meter; each call is guarded, capped and recorded under
    the purpose `pseudonymisation` (alc.llm_usage)."""

    def __init__(self, model) -> None:
        self._model = model  # alc.adapters.llm.OpenAIAgentModel
        self.max_chars = MAX_BODY_CHARS  # what render_mail passes on uncut

    @property
    def configured(self) -> bool:
        return self._model.configured

    async def find(self, text: str) -> list[tuple[str, str]]:
        if len(text) > self.max_chars:
            raise ValueError("text longer than one model pass")
        out: _Spans = await self._model._parse(
            Purpose.PSEUDONYMISATION,
            load_named_prompt("pseudonymise"),
            render_mail("", text),
            _Spans,
        )
        if len(out.spans) > MAX_SPANS:
            raise TooManySpans(len(out.spans))
        return [(s.text, s.kind) for s in out.spans]
