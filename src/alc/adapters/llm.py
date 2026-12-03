"""LLM adapter (OpenAI API): assigns a Category to an Inbound Mail, and serves the Order
Draft loop (extraction, Customer Resolution tie-break, reply classification).

Only the subject and the plain-text body of a mail are sent (checklist A5); never the
Sender's address or name.

Knowledge Entries retrieved for a call are appended to its system prompt in a delimited
Knowledge section (prompts/knowledge.md declares them trusted guidance from Zentek
staff that informs interpretation only); the mail stays in the untrusted user message.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Sequence
from datetime import datetime
from functools import lru_cache
from importlib import resources
from typing import Literal

import openai
from openai import AsyncOpenAI
from pydantic import BaseModel, ValidationError, create_model

from alc.adapters import url_problem
from alc.domain import Category, Classification, sanitize_reason
from alc.domain.directory import Candidate, is_order_number
from alc.domain.knowledge import Kind, KnowledgeEntry, defang_marks, render_section
from alc.domain.orders import (
    BERLIN,
    Hints,
    parse_iso_date,
    plausible_requested_date,
    resolve_german_date,
)
from alc.llm_usage import MAX_COMPLETION_TOKENS, Purpose, completion_caps, usage_numbers

MAX_BODY_CHARS = 12_000
# Worst-case time of one classify call is LLM_TIMEOUT_SECONDS * (1 + LLM_MAX_RETRIES);
# alc.queue.ACK_WAIT_SECONDS must stay comfortably above it.
LLM_TIMEOUT_SECONDS = 45
LLM_MAX_RETRIES = 1
# How long a cancelled call may take to leave its usage row before it gives up.
RECORD_ON_CANCEL_SECONDS = 2.0
OPEN_MARK = "<<<MAIL"
CLOSE_MARK = "MAIL>>>"

CategoryName = Literal[
    "New Order Request",
    "Order Change/Cancellation",
    "Reklamation",
    "General Inquiry",
    "Not Relevant",
]


def openai_problem(settings) -> str | None:
    """Why no OpenAI call can be made with these settings, or None.

    "not configured" without an API key; with OPENAI_BASE_URL set, it must use https
    (or plain http to this host), like every other remote call (checklist B6): the API
    key and mail text never leave in clear text.
    """
    if not settings.openai_configured:
        return "not configured"
    if settings.openai_base_url:
        return url_problem(settings.openai_base_url)
    return None


class LLMError(Exception):
    """The LLM call failed or returned unusable output. No mail content in the message."""


class LLMUnavailable(LLMError):
    """The provider could not be used: transport, timeout, rate limit, auth or server error.

    Says something about the provider, so OpenAI is shown offline. `status`: the HTTP
    status the provider answered with, when it answered (None for transport errors).
    """

    def __init__(self, message: str = "", status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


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


def with_knowledge(system: str, knowledge: Sequence[KnowledgeEntry] = ()) -> str:
    """The system prompt plus, if any entries apply, the delimited Knowledge section."""
    if not knowledge:
        return system
    return system + render_section(load_named_prompt("knowledge"), list(knowledge))


def _defang(text: str) -> str:
    """Mail text loses every section marker: MAIL, KNOWLEDGE and REQUEST alike."""
    return defang_marks(text)


def render_mail(subject: str, body_text: str) -> str:
    body = body_text[:MAX_BODY_CHARS]
    return f"{OPEN_MARK}\nSubject: {_defang(subject)}\n\n{_defang(body)}\n{CLOSE_MARK}"


async def metered(meter, purpose: Purpose, model: str, call, record_error=None):
    """Run one provider call behind the budget guard and record its usage (issue #12).

    The guard raises BudgetExceeded before anything is sent. The usage row holds token
    counts only; a failed call is recorded as an error (with the tokens the provider
    reports for it, if any), unless `record_error(exc)` says it is not worth a row (a
    request the provider refused outright: no work done, nothing billed).

    A call cancelled or timed out from outside (asyncio.CancelledError) may already
    have been billed: it leaves an error row too (no usage is known for it), written
    within RECORD_ON_CANCEL_SECONDS, and the cancellation goes on."""
    if meter is None:
        return await call()
    await meter.guard(purpose)
    try:
        result = await call()
    except asyncio.CancelledError:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(RECORD_ON_CANCEL_SECONDS):
                await meter.record(purpose, model, outcome="error")
        raise
    except Exception as exc:
        if record_error is not None and not record_error(exc):
            raise
        tokens = usage_numbers(getattr(getattr(exc, "completion", None), "usage", None))
        await meter.record(
            purpose,
            model,
            input_tokens=tokens[0],
            cached_input_tokens=tokens[1],
            output_tokens=tokens[2],
            outcome="error",
        )
        raise
    tokens = usage_numbers(getattr(result, "usage", None))
    await meter.record(
        purpose,
        model,
        input_tokens=tokens[0],
        cached_input_tokens=tokens[1],
        output_tokens=tokens[2],
    )
    return result


class OpenAIClassifier:
    def __init__(
        self,
        *,
        client: AsyncOpenAI | None,
        model: str,
        meter=None,
        caps=None,
        recorded_as: Purpose | None = None,
        not_configured_reason: str | None = None,
    ) -> None:
        self._client = client
        self._model = model
        self._meter = meter  # alc.llm_usage.LlmMeter, or None (not recorded)
        # Output cap per purpose (alc.llm_usage.MAX_COMPLETION_TOKENS): bounds each call.
        self._caps = dict(caps or MAX_COMPLETION_TOKENS)
        # Guarded and recorded under this purpose instead of the call's own (a Benchmark
        # replay: Purpose.BENCHMARK); the output cap stays the call's own.
        self._recorded_as = recorded_as
        self._reason = None if client is not None else not_configured_reason or "not configured"

    @classmethod
    def from_settings(
        cls, settings, meter=None, recorded_as: Purpose | None = None
    ) -> OpenAIClassifier:
        caps = completion_caps(settings.llm_max_completion_tokens_json)
        problem = openai_problem(settings)
        if problem:
            return cls(
                client=None,
                model=settings.openai_model,
                meter=meter,
                caps=caps,
                recorded_as=recorded_as,
                not_configured_reason=problem,
            )
        client = AsyncOpenAI(
            api_key=settings.openai_api_key.get_secret_value(),
            organization=settings.openai_org or None,
            project=settings.openai_project or None,
            base_url=settings.openai_base_url or None,
            timeout=float(LLM_TIMEOUT_SECONDS),
            max_retries=LLM_MAX_RETRIES,
        )
        return cls(
            client=client,
            model=settings.openai_model,
            meter=meter,
            caps=caps,
            recorded_as=recorded_as,
        )

    @property
    def configured(self) -> bool:
        return self._client is not None

    @property
    def not_configured_reason(self) -> str | None:
        """Why no call can be made ("not configured", "URL must use https"), or None."""
        return self._reason

    async def classify(
        self, subject: str, body_text: str, knowledge: Sequence[KnowledgeEntry] = ()
    ) -> Classification:
        if self._client is None:
            raise LLMUnavailable(self._reason or "not configured")
        try:
            completion = await metered(
                self._meter,
                self._recorded_as or Purpose.CLASSIFICATION,
                self._model,
                lambda: self._client.chat.completions.parse(
                    model=self._model,
                    messages=[
                        {"role": "system", "content": with_knowledge(load_prompt(), knowledge)},
                        {"role": "user", "content": render_mail(subject, body_text)},
                    ],
                    response_format=_CategoryOutput,
                    max_completion_tokens=self._caps[Purpose.CLASSIFICATION],
                ),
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


# --- the Order Draft loop's calls ----------------------------------------------------

ActionName = Literal["stellen", "tauschen", "leeren", "holen", "Sack abholen"]
ReplyIntent = Literal["confirm", "decline", "change", "unclear"]
REQUEST_OPEN = "<<<REQUEST"
REQUEST_CLOSE = "REQUEST>>>"
MAX_FIELD = 200


class _ExtractionOutput(BaseModel):
    company: str | None
    street: str | None
    postcode: str | None
    city: str | None
    site_name: str | None
    order_numbers: list[str]
    action: ActionName | None
    container: str | None
    waste_type: str | None
    quantity: int | None
    requested_date_text: str | None
    requested_date: str | None
    notes: str | None


class _IntentOutput(BaseModel):
    intent: ReplyIntent


@lru_cache(maxsize=8)
def load_named_prompt(name: str) -> str:
    return resources.files("alc.prompts").joinpath(f"{name}.md").read_text(encoding="utf-8")


def _field(value: str | None) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())[:MAX_FIELD]
    return text or None


def _defang_request(text: str) -> str:
    return _defang(text)


class OpenAIAgentModel:
    """Extraction, the Customer Resolution tie-break and reply classification.

    What is sent: the mail's subject and body (as for classification), and for the
    tie-break the extracted company and Location hints plus the candidates' Customer
    names and Location addresses from the Location directory (checklist A5). Never the
    Sender's address or name.
    """

    def __init__(
        self,
        *,
        client: AsyncOpenAI | None,
        model: str,
        meter=None,
        caps=None,
        recorded_as: Purpose | None = None,
        not_configured_reason: str | None = None,
    ) -> None:
        self._client = client
        self._model = model
        self._meter = meter
        self._caps = dict(caps or MAX_COMPLETION_TOKENS)
        self._recorded_as = recorded_as  # as in OpenAIClassifier
        self._reason = None if client is not None else not_configured_reason or "not configured"

    @classmethod
    def from_settings(
        cls, settings, meter=None, recorded_as: Purpose | None = None
    ) -> OpenAIAgentModel:
        classifier = OpenAIClassifier.from_settings(settings)
        return cls(
            client=classifier._client,
            model=settings.openai_model,
            meter=meter,
            caps=classifier._caps,
            recorded_as=recorded_as,
            not_configured_reason=classifier.not_configured_reason,
        )

    @property
    def configured(self) -> bool:
        return self._client is not None

    @property
    def not_configured_reason(self) -> str | None:
        """Why no call can be made ("not configured", "URL must use https"), or None."""
        return self._reason

    async def _parse(self, purpose: Purpose, system: str, user: str, response_format):
        if self._client is None:
            raise LLMUnavailable(self._reason or "not configured")
        try:
            completion = await metered(
                self._meter,
                self._recorded_as or purpose,
                self._model,
                lambda: self._client.chat.completions.parse(
                    model=self._model,
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    response_format=response_format,
                    max_completion_tokens=self._caps[purpose],
                ),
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
        return message.parsed

    async def extract(
        self,
        subject: str,
        body_text: str,
        received_at: datetime,
        knowledge: Sequence[KnowledgeEntry] = (),
    ) -> Hints:
        local = received_at.astimezone(BERLIN)
        user = f"Received (Europe/Berlin): {local:%A, %Y-%m-%d %H:%M}\n\n" + render_mail(
            subject, body_text
        )
        out: _ExtractionOutput = await self._parse(
            Purpose.EXTRACTION,
            with_knowledge(load_named_prompt("extract"), knowledge),
            user,
            _ExtractionOutput,
        )
        requested = resolve_german_date(
            out.requested_date_text, received_at
        ) or plausible_requested_date(parse_iso_date(out.requested_date), received_at)
        quantity = (
            out.quantity if isinstance(out.quantity, int) and 0 < out.quantity < 100 else None
        )
        return Hints(
            company=_field(out.company),
            street=_field(out.street),
            postcode=_field(out.postcode),
            city=_field(out.city),
            site_name=_field(out.site_name),
            order_numbers=[
                n for n in (_field(x) or "" for x in out.order_numbers) if is_order_number(n)
            ][:5],
            action=out.action,
            container=_field(out.container),
            waste_type=_field(out.waste_type),
            quantity=quantity,
            requested_date=requested.isoformat() if requested else None,
            notes=sanitize_reason(out.notes) if out.notes else None,
        )

    async def choose_candidate(
        self,
        hints: Hints,
        candidates: Sequence[Candidate],
        knowledge: Sequence[KnowledgeEntry] = (),
    ) -> int | None:
        """Index of the chosen candidate, or None for "unclear". Only listed ids count."""
        if not candidates:
            return None
        ids = [f"C{i + 1}" for i in range(len(candidates))]
        request = "\n".join(
            f"{label}: {value}"
            for label, value in (
                ("Company", hints.company),
                ("Site name", hints.site_name),
                ("Street", hints.street),
                ("Postcode", hints.postcode),
                ("City", hints.city),
            )
            if value
        )
        listing = "\n".join(
            f"{cid}: {c.customer_name or ''}"
            + (f" / {c.customer_name_2}" if c.customer_name_2 else "")
            + f" | Location: {c.location_name or ''}, {c.address}"
            for cid, c in zip(ids, candidates, strict=True)
        )
        user = (
            f"{REQUEST_OPEN}\n{_defang_request(request)}\n{REQUEST_CLOSE}\n\nCandidates:\n{listing}"
        )
        choice_model = create_model("_Choice", choice=(Literal[tuple([*ids, "unclear"])], ...))
        out = await self._parse(
            Purpose.RESOLUTION_TIEBREAK,
            with_knowledge(load_named_prompt("resolve"), knowledge),
            user,
            choice_model,
        )
        return ids.index(out.choice) if out.choice in ids else None

    async def classify_reply(
        self, subject: str, body_text: str, knowledge: Sequence[KnowledgeEntry] = ()
    ) -> str:
        # Definitions (vocabulary) only: a rule or example must never be able to change
        # what counts as agreement to an order (the graph filters too).
        definitions = [e for e in knowledge if e.kind == Kind.DEFINITION]
        out: _IntentOutput = await self._parse(
            Purpose.REPLY_INTERPRETATION,
            with_knowledge(load_named_prompt("reply"), definitions),
            render_mail(subject, body_text),
            _IntentOutput,
        )
        return out.intent
