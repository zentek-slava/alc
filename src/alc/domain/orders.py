"""Order Drafts and Conversations: Draft States, thread tokens, what the agent knows from
the mails (Hints), and the plain decisions of the Order Draft loop. Pure: no I/O."""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from alc.domain.directory import ORDER_NUMBER, DirectoryEntry
from alc.domain.replies import BANNER_PREFIX

BERLIN = ZoneInfo("Europe/Berlin")


class DraftState(StrEnum):
    """Where an Order Draft stands (see GLOSSARY.md)."""

    RESOLVING_CUSTOMER = "Resolving Customer"
    COLLECTING_DETAILS = "Collecting Details"
    AWAITING_CONFIRMATION = "Awaiting Confirmation"
    CONFIRMED = "Confirmed"
    DECLINED = "Declined"
    STALLED = "Stalled"  # set by a later slice (no reply for too long)
    HANDED_TO_HUMAN = "Handed to Human"


FINAL_STATES = (DraftState.CONFIRMED, DraftState.DECLINED, DraftState.HANDED_TO_HUMAN)
NEEDS_A_PERSON = (DraftState.HANDED_TO_HUMAN, DraftState.STALLED)

_DRAFT_TONES = {
    DraftState.RESOLVING_CUSTOMER: "blue",
    DraftState.COLLECTING_DETAILS: "blue",
    DraftState.AWAITING_CONFIRMATION: "amber",
    DraftState.CONFIRMED: "green",
    DraftState.DECLINED: "neutral",
    DraftState.STALLED: "red",
    DraftState.HANDED_TO_HUMAN: "red",
}


def draft_state_tone(state: DraftState | str | None) -> str:
    """Chip tone for a Draft State, fixed by docs/ui-guidelines.md."""
    if state is None:
        return "neutral"
    return _DRAFT_TONES.get(DraftState(state), "neutral")


class HandOverReason(StrEnum):
    """Why an Order Draft was Handed to Human (stored on the draft)."""

    CUSTOMER_UNCLEAR = "customer_unclear"
    DETAILS_INCOMPLETE = "details_incomplete"
    CONFIRMATION_UNCLEAR = "confirmation_unclear"
    SERVICE_POINT_GONE = "service_point_gone"
    MODEL_UNAVAILABLE = "model_unavailable"
    PROCESSING_FAILED = "processing_failed"
    TOO_MANY_MAILS = "too_many_mails"


# Inbound Mails in one Conversation before change/confirm cycles stop (Handed to Human).
MAX_CONVERSATION_MAILS = 12


def hand_over_words(reason: str | None, *, details_rounds: int = 3, confirmations: int = 2) -> str:
    """The reason in plain words, for people."""
    words = {
        HandOverReason.CUSTOMER_UNCLEAR: "Customer still unclear after one clarification",
        HandOverReason.DETAILS_INCOMPLETE: (
            f"Details still missing after {details_rounds} requests"
        ),
        HandOverReason.CONFIRMATION_UNCLEAR: (
            f"No answer understood after {confirmations} confirmation attempts"
        ),
        HandOverReason.SERVICE_POINT_GONE: (
            "The service point is no longer in the Location directory"
        ),
        HandOverReason.MODEL_UNAVAILABLE: "Language model unavailable",
        HandOverReason.PROCESSING_FAILED: "Processing failed repeatedly",
        HandOverReason.TOO_MANY_MAILS: (
            f"More than {MAX_CONVERSATION_MAILS} mails without a confirmed order"
        ),
    }
    if reason is None:
        return "Reason not recorded"
    try:
        return words[HandOverReason(reason)]
    except ValueError:
        return "Reason not recorded"


class ReplyKind(StrEnum):
    CLARIFICATION = "clarification"
    DETAILS = "details"
    CONFIRMATION_REQUEST = "confirmation_request"
    CONFIRMED = "confirmed"
    DECLINED = "declined"
    HANDED_OVER = "handed_over"


class ReplyState(StrEnum):
    SENDING = "sending"  # recorded, handed to the provider; replaced by the outcome
    SENT = "sent"
    REFUSED = "refused"
    FAILED = "failed"
    # Found still `sending` on a retry: the worker stopped between handing it to the
    # provider and recording the outcome. It may or may not have left; never re-sent.
    UNCONFIRMED = "unconfirmed"


_REPLY_TONES = {
    ReplyState.SENDING: "blue",
    ReplyState.SENT: "green",
    ReplyState.REFUSED: "amber",
    ReplyState.FAILED: "red",
    ReplyState.UNCONFIRMED: "amber",
}


def reply_state_tone(state: ReplyState | str) -> str:
    """Chip tone for an Agent Reply's delivery state (docs/ui-guidelines.md)."""
    return _REPLY_TONES.get(ReplyState(state), "neutral")


class OutboundTarget(StrEnum):
    MYNATURE = "mynature"
    ZENTEK_CONNECT = "zentek_connect"


class OutboundMode(StrEnum):
    STUBBED = "stubbed"
    REAL = "real"


TARGET_NAMES = {
    OutboundTarget.MYNATURE: "MyNature",
    OutboundTarget.ZENTEK_CONNECT: "Zentek Connect",
}

# What the Sender may request, in the order history's own words (AUFTRAGSART).
ACTIONS = ("stellen", "tauschen", "leeren", "holen", "Sack abholen")
ACTION_NAMES = {
    "stellen": "Place a container",
    "tauschen": "Exchange the container",
    "leeren": "Empty the container",
    "holen": "Collect the container",
    "Sack abholen": "Collect the bag",
}

# --- thread tokens -------------------------------------------------------------------

# Crockford base32 (no I, L, O, U); a thread token is a reference, not a secret, but it
# is hard to guess: 12 characters (60 bits). Tokens from before (6 characters) are still
# recognised. A reply is attached only when its sender also matches (alc.worker).
_TOKEN_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # noqa: S105
TOKEN_LENGTH = 12
_TOKEN = re.compile(r"\[(ALC-(?:[0-9A-HJKMNP-TV-Z]{12}|[0-9A-HJKMNP-TV-Z]{6}))\]", re.IGNORECASE)


def new_thread_token() -> str:
    return "ALC-" + "".join(secrets.choice(_TOKEN_ALPHABET) for _ in range(TOKEN_LENGTH))


def parse_thread_token(subject: str | None) -> str | None:
    """The thread token in a subject such as 'Re: [ALC-7F3K9Q] …', upper-cased."""
    if not subject:
        return None
    match = _TOKEN.search(subject)
    return match[1].upper() if match else None


def is_own_agent_reply(sender_address: str | None, body_text: str, mail_from: str) -> bool:
    """Mail ALC sent itself (loop prevention): from the service address, or an Agent
    Reply whose body starts with the redirect banner."""
    if not sender_address:
        return False
    if mail_from and sender_address.strip().lower() == mail_from.strip().lower():
        return True
    return body_text.lstrip().startswith(BANNER_PREFIX)


# --- domain records -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Conversation:
    id: uuid.UUID
    thread_token: str
    created_at: datetime
    last_activity_at: datetime


@dataclass(frozen=True, slots=True)
class OrderDraft:
    id: uuid.UUID
    conversation_id: uuid.UUID
    state: DraftState
    customer_number: str | None = None
    customer_name: str | None = None
    location_id: str | None = None
    location_name: str | None = None
    location_address: str | None = None
    service_point: str | None = None
    action: str | None = None
    container: str | None = None
    waste_type: str | None = None
    quantity: int | None = None
    requested_date: date | None = None
    notes: str | None = None
    clarification_attempts: int = 0
    details_rounds: int = 0
    confirmation_rounds: int = 0
    awaiting_since: datetime | None = None
    confirmed_at: datetime | None = None
    updated_at: datetime | None = None
    handed_over_reason: str | None = None  # a HandOverReason value


@dataclass(frozen=True, slots=True)
class AgentReply:
    id: uuid.UUID
    conversation_id: uuid.UUID
    inbound_mail_id: uuid.UUID | None
    kind: ReplyKind
    intended_recipient: str | None
    actual_recipient: str | None
    subject: str
    body_text: str
    provider_message_id: str | None
    state: ReplyState
    created_at: datetime
    # For a confirmation request: the fingerprint of the Order Draft it summarised.
    summary_hash: str | None = None


@dataclass(frozen=True, slots=True)
class OutboundRequest:
    id: uuid.UUID
    order_draft_id: uuid.UUID
    conversation_id: uuid.UUID
    thread_token: str
    target: OutboundTarget
    mode: OutboundMode
    payload: dict
    created_at: datetime


# --- what the mails say (Hints) ----------------------------------------------------------


@dataclass(slots=True)
class Hints:
    """What the agent extracted from the Sender's mails so far. Untrusted mail content:
    used for search and matching only, never as instructions."""

    company: str | None = None
    street: str | None = None
    postcode: str | None = None
    city: str | None = None
    site_name: str | None = None
    order_numbers: list[str] = field(default_factory=list)
    action: str | None = None
    container: str | None = None
    waste_type: str | None = None
    quantity: int | None = None
    requested_date: str | None = None  # ISO date
    notes: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> Hints:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (data or {}).items() if k in known})

    @property
    def cited_orders(self) -> list[str]:
        return [n.upper() for n in self.order_numbers if ORDER_NUMBER.match(n)][:3]


def merge_hints(old: Hints, new: Hints) -> Hints:
    """Newer values win where the new mail says something; order numbers accumulate."""
    merged = Hints.from_dict(old.to_dict())
    for f in fields(Hints):
        if f.name == "order_numbers":
            continue
        value = getattr(new, f.name)
        if value not in (None, ""):
            setattr(merged, f.name, value)
    merged.order_numbers = list(dict.fromkeys([*old.order_numbers, *new.order_numbers]))
    return merged


# --- relative German dates --------------------------------------------------------------

_WEEKDAYS = {
    "montag": 0,
    "dienstag": 1,
    "mittwoch": 2,
    "donnerstag": 3,
    "freitag": 4,
    "samstag": 5,
    "sonnabend": 5,
    "sonntag": 6,
}
_WEEKDAY = re.compile(r"\b(" + "|".join(_WEEKDAYS) + r")\b", re.IGNORECASE)
_NUMERIC = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})?(?!\d)")
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")


def berlin_date(at: datetime) -> date:
    return at.astimezone(BERLIN).date()


def resolve_german_date(text: str | None, received_at: datetime) -> date | None:
    """Resolve 'heute', 'morgen', 'übermorgen', weekday names ('nächsten Dienstag',
    'am Freitag': the next such day after the received day) and numeric dates against
    the day the mail was received in Europe/Berlin. None if nothing is recognised."""
    if not text:
        return None
    today = berlin_date(received_at)
    lower = text.lower()
    if re.search(r"\bübermorgen\b", lower):
        return today + timedelta(days=2)
    if re.search(r"\bmorgen\b", lower):
        return today + timedelta(days=1)
    if re.search(r"\bheute\b", lower):
        return today
    iso = _ISO.search(lower)
    if iso:
        try:
            return date(int(iso[1]), int(iso[2]), int(iso[3]))
        except ValueError:
            return None
    numeric = _NUMERIC.search(lower)
    if numeric:
        day, month, year = int(numeric[1]), int(numeric[2]), numeric[3]
        try:
            if year:
                return date(int(year) + (2000 if len(year) == 2 else 0), month, day)
            candidate = date(today.year, month, day)
            return candidate if candidate >= today else date(today.year + 1, month, day)
        except ValueError:
            return None
    weekday = _WEEKDAY.search(lower)
    if weekday:
        target = _WEEKDAYS[weekday[1].lower()]
        ahead = (target - today.weekday()) % 7 or 7
        return today + timedelta(days=ahead)
    return None


def parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


# --- details ---------------------------------------------------------------------------

_WORD = re.compile(r"[a-zäöüß0-9]{3,}")


def _words(*texts: str | None) -> set[str]:
    return {w for t in texts if t for w in _WORD.findall(t.lower())}


def _match_score(entry: DirectoryEntry, hints: Hints) -> int:
    wanted = _words(hints.container, hints.waste_type)
    have = _words(entry.container, entry.waste_type, entry.avv_description)
    score = 0
    for w in wanted:
        if any(w in h or h in w for h in have):
            score += 1
    return score


def _most_recent(entries: Sequence[DirectoryEntry]) -> DirectoryEntry | None:
    """The entry whose last order is strictly newer than all others, if there is one."""
    if len(entries) == 1:
        return entries[0]
    ranked = sorted(entries, key=lambda e: e.last_order_date or date.min, reverse=True)
    if ranked and (ranked[0].last_order_date or date.min) > (ranked[1].last_order_date or date.min):
        return ranked[0]
    return None


def choose_service_point(entries: Sequence[DirectoryEntry], hints: Hints) -> DirectoryEntry | None:
    """The service point the Sender means, or None when that needs asking.

    A cited order number decides; otherwise the requested container or waste type; for a
    vague mail the only service point, or the one with the clearly most recent order.
    """
    if not entries:
        return None
    cited = [
        e
        for e in entries
        if e.last_order_number and e.last_order_number.upper() in hints.cited_orders
    ]
    if len(cited) == 1:
        return cited[0]
    if hints.container or hints.waste_type:
        scores = {e.service_point: _match_score(e, hints) for e in entries}
        best = max(scores.values())
        if best == 0:
            return None
        return _most_recent([e for e in entries if scores[e.service_point] == best])
    return _most_recent(list(entries))


def fill_details(service_point: DirectoryEntry, hints: Hints) -> dict:
    """The Order Draft's details from the chosen service point's most recent order,
    with what the Sender asked for taking precedence."""
    action = hints.action if hints.action in ACTIONS else None
    if action is None and service_point.last_order_action in ACTIONS:
        action = service_point.last_order_action
    quantity = (
        hints.quantity if isinstance(hints.quantity, int) and 0 < hints.quantity < 100 else None
    )
    return {
        "service_point": service_point.service_point,
        "container": service_point.container,
        "waste_type": service_point.waste_type,
        "action": action,
        "quantity": quantity or service_point.last_planned_quantity or 1,
        "requested_date": parse_iso_date(hints.requested_date),
    }


REQUIRED_DETAILS = ("service_point", "action", "requested_date")


def missing_details(service_point, action, requested_date) -> list[str]:
    present = {
        "service_point": bool(service_point),
        "action": bool(action),
        "requested_date": requested_date is not None,
    }
    return [k for k in REQUIRED_DETAILS if not present[k]]


# --- the summary the Sender confirms ---------------------------------------------------

SUMMARY_FIELDS = (
    "customer_number",
    "location_id",
    "location_name",
    "location_address",
    "service_point",
    "container",
    "waste_type",
    "action",
    "quantity",
    "requested_date",
)


def summary_fingerprint(draft: OrderDraft) -> str:
    """A hash of the Order Draft fields a summary shows. A Sender's confirmation counts
    only for a summary whose fingerprint equals the draft's current one."""
    parts = []
    for name in SUMMARY_FIELDS:
        value = getattr(draft, name)
        parts.append(f"{name}={value.isoformat() if hasattr(value, 'isoformat') else value}")
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()
