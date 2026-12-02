"""LLM adapter: assigns a Category to an Inbound Mail via the OpenAI API.

Only the subject and the plain-text body are sent (checklist A5); never the Sender's
address or name.
"""

from __future__ import annotations

from functools import lru_cache
from importlib import resources
from typing import Literal

import openai
from openai import AsyncOpenAI
from pydantic import BaseModel, ValidationError

from alc.domain import Category, Classification, sanitize_reason

MAX_BODY_CHARS = 12_000
# Worst-case time of one classify call is LLM_TIMEOUT_SECONDS * (1 + LLM_MAX_RETRIES);
# alc.queue.ACK_WAIT_SECONDS must stay comfortably above it.
LLM_TIMEOUT_SECONDS = 45
LLM_MAX_RETRIES = 1
OPEN_MARK = "<<<MAIL"
CLOSE_MARK = "MAIL>>>"

CategoryName = Literal[
    "New Order Request",
    "Order Change/Cancellation",
    "Reklamation",
    "General Inquiry",
    "Not Relevant",
]


class LLMError(Exception):
    """The LLM call failed or returned unusable output. No mail content in the message."""


class LLMUnavailable(LLMError):
    """The provider could not be used: transport, timeout, rate limit, auth or server error.

    Says something about the provider, so OpenAI is shown offline.
    """


class LLMUnusableAnswer(LLMError):
    """The provider answered, but not usably for this mail (refusal, invalid output).

    Says something about this one mail only; OpenAI stays online.
    """


class _CategoryOutput(BaseModel):
    category: CategoryName
    confidence: float
    reason: str


# Errors caused by this mail's content or the model's answer to it, not by the provider.
_PER_MAIL_ERRORS = (
    ValidationError,
    openai.LengthFinishReasonError,
    openai.ContentFilterFinishReasonError,
)


@lru_cache(maxsize=1)
def load_prompt() -> str:
    return resources.files("alc.prompts").joinpath("classify.md").read_text(encoding="utf-8")


def _defang(text: str) -> str:
    return text.replace(OPEN_MARK, "<<< MAIL").replace(CLOSE_MARK, "MAIL >>>")


def render_mail(subject: str, body_text: str) -> str:
    body = body_text[:MAX_BODY_CHARS]
    return f"{OPEN_MARK}\nSubject: {_defang(subject)}\n\n{_defang(body)}\n{CLOSE_MARK}"


class OpenAIClassifier:
    def __init__(self, *, client: AsyncOpenAI | None, model: str) -> None:
        self._client = client
        self._model = model

    @classmethod
    def from_settings(cls, settings) -> OpenAIClassifier:
        if not settings.openai_configured:
            return cls(client=None, model=settings.openai_model)
        client = AsyncOpenAI(
            api_key=settings.openai_api_key.get_secret_value(),
            organization=settings.openai_org or None,
            project=settings.openai_project or None,
            base_url=settings.openai_base_url or None,
            timeout=float(LLM_TIMEOUT_SECONDS),
            max_retries=LLM_MAX_RETRIES,
        )
        return cls(client=client, model=settings.openai_model)

    @property
    def configured(self) -> bool:
        return self._client is not None

    async def classify(self, subject: str, body_text: str) -> Classification:
        if self._client is None:
            raise LLMUnavailable("not configured")
        try:
            completion = await self._client.chat.completions.parse(
                model=self._model,
                messages=[
                    {"role": "system", "content": load_prompt()},
                    {"role": "user", "content": render_mail(subject, body_text)},
                ],
                response_format=_CategoryOutput,
            )
        except _PER_MAIL_ERRORS as exc:
            raise LLMUnusableAnswer(type(exc).__name__) from None
        except openai.OpenAIError as exc:
            raise LLMUnavailable(type(exc).__name__) from None
        message = completion.choices[0].message
        if message.refusal:
            raise LLMUnusableAnswer("refusal")
        if message.parsed is None:
            raise LLMUnusableAnswer("no structured output")
        out = message.parsed
        return Classification(
            category=Category(out.category),
            confidence=min(1.0, max(0.0, float(out.confidence))),
            reason=sanitize_reason(out.reason),
        )
