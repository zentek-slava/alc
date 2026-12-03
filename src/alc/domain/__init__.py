"""Pure domain types for ALC. No I/O in this package."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum


class Category(StrEnum):
    """The kind of request an Inbound Mail carries (see GLOSSARY.md)."""

    NEW_ORDER_REQUEST = "New Order Request"
    ORDER_CHANGE_CANCELLATION = "Order Change/Cancellation"
    REKLAMATION = "Reklamation"
    GENERAL_INQUIRY = "General Inquiry"
    NOT_RELEVANT = "Not Relevant"


_CATEGORY_TONES: dict[Category, str] = {
    Category.NEW_ORDER_REQUEST: "green",
    Category.ORDER_CHANGE_CANCELLATION: "lilac",
    Category.REKLAMATION: "peach",
    Category.GENERAL_INQUIRY: "blue",
    Category.NOT_RELEVANT: "neutral",  # sand
}


def category_tone(category: Category | str | None) -> str:
    """Chip tone for a Category, fixed by docs/ui-guidelines.md."""
    if category is None:
        return "neutral"
    return _CATEGORY_TONES.get(Category(category), "neutral")


# The longest mail body stored (characters). Generous for real order mail, and it bounds
# what any later step has to read: the agent's model calls see at most the first 12,000
# (alc.adapters.llm.MAX_BODY_CHARS); a Feedback Case's model pass sees all of it in at
# most a handful of chunks (alc.feedback). The rest of a longer body is not stored.
MAX_STORED_BODY_CHARS = 64_000


@dataclass(frozen=True, slots=True)
class FetchedMail:
    """An Inbound Mail as read from the mailbox, before it is stored."""

    graph_id: str
    internet_message_id: str
    graph_conversation_id: str | None
    sender_address: str | None
    sender_name: str | None
    subject: str
    body_text: str
    received_at: datetime

    def capped(self) -> FetchedMail:
        """This mail with its body cut at MAX_STORED_BODY_CHARS."""
        if len(self.body_text) <= MAX_STORED_BODY_CHARS:
            return self
        return replace(self, body_text=self.body_text[:MAX_STORED_BODY_CHARS])


@dataclass(frozen=True, slots=True)
class Classification:
    category: Category
    confidence: float
    reason: str


@dataclass(frozen=True, slots=True)
class InboundMail:
    id: uuid.UUID
    graph_id: str
    internet_message_id: str
    graph_conversation_id: str | None
    sender_address: str | None
    sender_name: str | None
    subject: str
    body_text: str
    received_at: datetime
    category: Category | None
    category_confidence: float | None
    category_reason: str | None
    classified_at: datetime | None
    created_at: datetime
    classify_attempts: int = 0  # LLM calls spent on this mail (bounded, see alc.worker)
    conversation_id: uuid.UUID | None = None  # set once the mail belongs to a Conversation
    agent_attempts: int = 0  # Order Draft loop attempts (bounded, see alc.agent)
    agent_handled_at: datetime | None = None
    simulated: bool = False  # created by the "Simulate Sender reply" dev tool
    # A mail carrying the thread token of a finished Conversation: classified as a new
    # mail and only linked to that earlier Conversation, never resuming it.
    follows_conversation_id: uuid.UUID | None = None
    load_test: bool = False  # burst mail from the "Send a burst of test mail" dev tool


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_PHONE = re.compile(r"\+?\d[\d\s/()-]{5,}\d")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s")
MAX_REASON_LENGTH = 200


def sanitize_reason(reason: str) -> str:
    """Keep one short sentence and remove anything that looks like contact data.

    The prompt already asks for no personal data; this is a second line of defence
    because the reason is stored and shown next to the Inbound Mail.
    """
    text = " ".join(reason.split())
    text = _SENTENCE_END.split(text, maxsplit=1)[0]
    text = _EMAIL.sub("[address]", text)
    text = _PHONE.sub("[number]", text)
    if len(text) > MAX_REASON_LENGTH:
        text = text[: MAX_REASON_LENGTH - 1].rstrip() + "…"
    return text
