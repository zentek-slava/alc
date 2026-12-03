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

from alc.domain.directory import DirectoryEntry, is_order_number
from alc.domain.replies import BANNER_PREFIX

BERLIN = ZoneInfo("Europe/Berlin")


class DraftState(StrEnum):
    """Where an Order Draft stands (see GLOSSARY.md)."""

    RESOLVING_CUSTOMER = "Resolving Customer"
    COLLECTING_DETAILS = "Collecting Details"
    AWAITING_CONFIRMATION = "Awaiting Confirmation"
    CONFIRMED = "Confirmed"
    DECLINED = "Declined"
    STALLED = "Stalled"  # no answer from the Sender for too long (alc.timers)
    HANDED_TO_HUMAN = "Handed to Human"


FINAL_STATES = (
    DraftState.CONFIRMED,
    DraftState.DECLINED,
    DraftState.HANDED_TO_HUMAN,
    DraftState.STALLED,
)
NEEDS_A_PERSON = (DraftState.HANDED_TO_HUMAN, DraftState.STALLED)


class DraftIsFinal(Exception):
    """An Order Draft in a final Draft State was asked to change its state: refused.
    No final state is ever left (the database enforces the same with a trigger)."""


_DRAFT_TONES = {
    DraftState.RESOLVING_CUSTOMER: "blue",
    DraftState.COLLECTING_DETAILS: "blue",
    DraftState.AWAITING_CONFIRMATION: "amber",
    DraftState.CONFIRMED: "green",
    DraftState.DECLINED: "neutral",  # sand
    DraftState.STALLED: "peach",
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
    REPLY_NOT_SENT = "reply_not_sent"  # an Agent Reply kept failing to leave
    DATE_PASSED = "date_passed"  # the confirmed date passed before the order was recorded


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
        HandOverReason.REPLY_NOT_SENT: "Could not send the reply",
        HandOverReason.DATE_PASSED: "The requested date passed before the order was recorded",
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
    REMINDER = "reminder"  # sent by the scheduler's timer pass (alc.timers)
    # The timer pass's day-3 mail when the summary is not known to have left (failed,
    # unconfirmed, or no longer the draft's): the summary itself, not a reminder of it.
    SUMMARY_RESENT = "summary_resent"


# The timer pass's mails: at most one of them per waiting period (alc.timers).
TIMER_REPLY_KINDS = (ReplyKind.REMINDER, ReplyKind.SUMMARY_RESENT)
# Replies that show the Order Draft's summary and ask to confirm it: a confirmation
# counts for any of them that left (`sent`) with the draft's current fingerprint.
SUMMARY_REPLY_KINDS = (
    ReplyKind.CONFIRMATION_REQUEST,
    ReplyKind.REMINDER,
    ReplyKind.SUMMARY_RESENT,
)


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
    SALESFORCE = "salesforce"  # a Case for a Stalled Order Draft (ADR-0004)


class OutboundMode(StrEnum):
    STUBBED = "stubbed"
    REAL = "real"


class OutboundState(StrEnum):
    """Where an Outbound Request stands. Stubbed ones are only ever `recorded`. A Real
    one (the Salesforce Case) is recorded as `sending` before the call and gets its
    outcome afterwards, like an Agent Reply."""

    RECORDED = "recorded"  # Stubbed: recorded, never sent
    SENDING = "sending"  # the call is being made
    SENT = "sent"  # created; external_id holds the remote record's id
    FAILED = "failed"  # did not go through; retried with backoff until attempts run out
    # Found still `sending` on a retry: the call may or may not have created the Case.
    # Never sent again; a person checks in Salesforce.
    UNCONFIRMED = "unconfirmed"


_OUTBOUND_TONES = {
    OutboundState.RECORDED: "neutral",
    OutboundState.SENDING: "blue",
    OutboundState.SENT: "green",
    OutboundState.FAILED: "red",
    OutboundState.UNCONFIRMED: "amber",
}


def outbound_state_tone(state: OutboundState | str) -> str:
    return _OUTBOUND_TONES.get(OutboundState(state), "neutral")


TARGET_NAMES = {
    OutboundTarget.MYNATURE: "MyNature",
    OutboundTarget.ZENTEK_CONNECT: "Zentek Connect",
    OutboundTarget.SALESFORCE: "Salesforce",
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
    # The remote record a Real request created (the Salesforce Case id), else None.
    external_id: str | None = None
    state: OutboundState = OutboundState.RECORDED
    attempts: int = 0
    next_attempt_at: datetime | None = None  # a failed request that is retried then
    last_error: str | None = None  # a short phrase ("HTTP 503"), never a response body

    @property
    def needs_a_person(self) -> bool:
        """Unconfirmed, or failed with no attempt left: someone checks by hand."""
        return self.state == OutboundState.UNCONFIRMED or (
            self.state == OutboundState.FAILED and self.next_attempt_at is None
        )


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

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> Hints:
        # Unknown keys are dropped: checkpoints written before `notes` was removed (a
        # free-text sentence nothing read) still carry it.
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (data or {}).items() if k in known})

    @property
    def cited_orders(self) -> list[str]:
        return [n.upper() for n in self.order_numbers if is_order_number(n)][:3]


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
_WEEKDAY_NAME = "(" + "|".join(_WEEKDAYS) + ")"
# A weekday, also joined to a time of day ("Montagmorgen"); not "montags" (recurring).
_WEEKDAY = re.compile(
    r"\b" + _WEEKDAY_NAME + r"(?:s?(?:morgen|vormittag|mittag|nachmittag|abend))?\b"
)
_NUMERIC = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})?(?!\d)")
_NUMERIC_TOKEN = re.compile(r"\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2})?")
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_CALENDAR_WEEK = re.compile(r"\b(?:kw|kalenderwoche)\s*(\d{1,2})\b")
_WEEK_OFFSETS = {"diese": 0, "kommende": 1, "nächste": 1, "übernächste": 2}
_WEEK_PHRASE = re.compile(r"\b(" + "|".join(_WEEK_OFFSETS) + r")[nmrs]?\s+woche\b")
_NUMBER_WORDS = {
    "ein": 1,
    "eine": 1,
    "einem": 1,
    "einer": 1,
    "zwei": 2,
    "drei": 3,
    "vier": 4,
    "fünf": 5,
    "sechs": 6,
    "sieben": 7,
    "acht": 8,
    "neun": 9,
    "zehn": 10,
    "elf": 11,
    "zwölf": 12,
    "vierzehn": 14,
}
_SPAN = re.compile(
    r"\bin\s+(\d{1,3}|" + "|".join(_NUMBER_WORDS) + r")\s+(tag|tagen|woche|wochen)\b"
)
_TODAY = re.compile(r"\bheute\b")
_DAY_AFTER_TOMORROW = re.compile(r"\bübermorgen\b")
_MORGEN = re.compile(r"\bmorgen\b")
# Right after these words (only spaces between) "morgen" is the morning, not tomorrow:
# "heute morgen", "am Morgen", "Guten Morgen"; also right after a weekday or a date.
_MORNING_AFTER = {"heute", "am", "den", "guten", "gute", "einen", "jeden", "vom"}
# Clock times, which are not dates: anything after "um"/"gegen" ("um 7.12." is a time),
# anything with "Uhr", and "hh:mm".
_TIME = re.compile(
    r"\b(?:um|gegen)\s+\d{1,2}(?:[.:]\d{2})?\.?(?:\s*uhr\b)?"
    r"|\b(?:(?:ab|bis|von|vor|nach|ca\.)\s*)?\d{1,2}(?:[.:]\d{2})?\s*uhr\b"
    r"|\b(?:(?:ab|bis|von|vor|nach)\s+)?\d{1,2}:\d{2}\b"
)
# Alternatives, ranges, deadlines, recurrences and phrases this resolver does not parse.
_UNPARSED = re.compile(
    r"\b(?:oder|bis|zwischen|spätestens|frühestens|ab|vor|nach|jede[nmrs]?|statt|anstatt"
    r"|außer|ausser|übernächst\w*\b(?!\s+woche))\b"
)
_DASH = r"\s*[-\u2013/]\s*"  # hyphen, en dash or slash
_RANGE = re.compile(
    r"(?<![\d-])\d{1,2}\.?" + _DASH + r"\d"
    r"|\b" + _WEEKDAY_NAME + r"\w*" + _DASH + _WEEKDAY_NAME
)
_NEGATION = re.compile(r"\b(?:nicht|kein\w*)\b")
_INSTEAD = re.compile(r"(?P<before>.*?)\bnicht\b.*?\bsondern\b(?P<instead>.*)", re.DOTALL)

# A requested date must lie between the mail's day and this many days after it;
# anything else is more likely a misreading than a real request, so the agent asks.
MAX_DAYS_AHEAD = 183


def berlin_date(at: datetime) -> date:
    return at.astimezone(BERLIN).date()


def plausible_requested_date(value: date | None, received_at: datetime) -> date | None:
    """`value` if it lies from the mail's day (Europe/Berlin) to MAX_DAYS_AHEAD days
    after it, otherwise None."""
    if value is None:
        return None
    today = berlin_date(received_at)
    return value if today <= value <= today + timedelta(days=MAX_DAYS_AHEAD) else None


def _numeric(match: re.Match, today: date) -> date | None:
    day, month, year = int(match[1]), int(match[2]), match[3]
    try:
        if year:
            return date(int(year) + (2000 if len(year) == 2 else 0), month, day)
        candidate = date(today.year, month, day)
        return candidate if candidate >= today else date(today.year + 1, month, day)
    except ValueError:
        return None


def _iso(match: re.Match) -> date | None:
    try:
        return date(int(match[1]), int(match[2]), int(match[3]))
    except ValueError:
        return None


def _calendar_week(week: int, today: date) -> date | None:
    """The Monday of ISO week `week` in this ISO year or, if that week is over, the
    next; None if there is no such week."""
    iso_year = today.isocalendar().year
    for year in (iso_year, iso_year + 1):
        try:
            monday = date.fromisocalendar(year, week, 1)
        except ValueError:
            continue
        if monday + timedelta(days=6) >= today:
            return monday
    return None


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _relative_days(text: str, today: date) -> set[date]:
    """The days 'heute', 'morgen' (tomorrow, not the morning) and 'übermorgen' name."""
    days = set()
    if _TODAY.search(text):
        days.add(today)
    if _DAY_AFTER_TOMORROW.search(text):
        days.add(today + timedelta(days=2))
    for match in _MORGEN.finditer(text):
        before = re.search(r"(\S+)\s+$", text[: match.start()])
        word = before[1] if before else ""
        if word in _MORNING_AFTER or _WEEKDAY.fullmatch(word) or _NUMERIC_TOKEN.fullmatch(word):
            continue
        days.add(today + timedelta(days=1))
    return days


def _mentions_a_day(text: str, today: date) -> bool:
    patterns = (_WEEKDAY, _NUMERIC, _ISO, _CALENDAR_WEEK, _WEEK_PHRASE, _SPAN)
    return any(p.search(text) for p in patterns) or bool(_relative_days(text, today))


def _single_date(text: str, today: date) -> date | None:
    """The one day `text` names; None if it names none or several, or contradicts itself."""
    candidates = {d for d in (_iso(m) for m in _ISO.finditer(text)) if d}
    candidates |= {d for d in (_numeric(m, today) for m in _NUMERIC.finditer(text)) if d}
    weekdays = {_WEEKDAYS[m[1]] for m in _WEEKDAY.finditer(text)}
    days = _relative_days(text, today)
    weeks = {
        (monday, True)
        for m in _CALENDAR_WEEK.finditer(text)
        if (monday := _calendar_week(int(m[1]), today))
    }
    weeks |= {
        (_monday(today) + timedelta(weeks=_WEEK_OFFSETS[m[1]]), False)
        for m in _WEEK_PHRASE.finditer(text)
    }
    spans = list(_SPAN.finditer(text))
    if len(weekdays) > 1 or len(days) > 1 or len(weeks) > 1 or len(spans) > 1:
        return None
    weekday = next(iter(weekdays), None)
    day = next(iter(days), None)

    if weeks:
        ((monday, calendar_week),) = weeks
        if spans:
            return None
        if weekday is not None:
            candidates.add(monday + timedelta(days=weekday))
        elif calendar_week:
            candidates.add(max(monday, today))
        else:
            return None  # "nächste Woche": a week, not a day
    elif spans:
        number, unit = spans[0][1], spans[0][2]
        count = int(number) if number.isdigit() else _NUMBER_WORDS[number]
        in_weeks = unit.startswith("woche")
        anchor = day or today
        if in_weeks and weekday is not None:
            if anchor != today:
                return None
            target = _monday(today + timedelta(weeks=count))
            candidates.add(target + timedelta(days=weekday))
        else:
            candidates.add(anchor + timedelta(days=count * (7 if in_weeks else 1)))
        day = None
    if day is not None:
        candidates.add(day)

    if len(candidates) > 1:
        return None
    if not candidates:
        if weekday is None:
            return None
        return today + timedelta(days=(weekday - today.weekday()) % 7 or 7)
    (result,) = candidates
    return result if weekday is None or result.weekday() == weekday else None


def _resolve(lower: str, today: date) -> date | None:
    text = _TIME.sub(" ; ", lower)
    if _UNPARSED.search(text) or _RANGE.search(text):
        return None
    if _NEGATION.search(text):
        instead = _INSTEAD.fullmatch(text)
        if (
            len(_NEGATION.findall(text)) != 1
            or not instead
            or _mentions_a_day(instead["before"], today)
        ):
            return None
        text = instead["instead"]
    return _single_date(text, today)


def resolve_german_date(text: str | None, received_at: datetime) -> date | None:
    """Resolve a requested date as a German Sender writes it, against the day the mail
    was received in Europe/Berlin ("today"). Conservative: it answers only when the text
    names exactly one day unambiguously and returns None otherwise, so the caller falls
    back to the model's own (equally bounded) date, or the agent asks.

    Clock times are removed first: anything after "um"/"gegen" ("um 7.12." is a time),
    anything with "Uhr", and "hh:mm". A number that is no valid date ("31.02.") is
    ignored; the rest of the text still counts.

    Expressions:
    - an ISO or numeric date ("2026-12-15", "15.12.26", "15.12."; without a year this
      year from today on, otherwise next year);
    - "heute"; "übermorgen"; "morgen" is tomorrow except as the morning, right after
      "heute", "am", "guten", a weekday or a date ("heute morgen", "Montag morgen",
      "Guten Morgen");
    - a weekday alone ("Freitag", "nächsten Freitag", "Montagmorgen"): the next such
      day after today;
    - a week with a weekday: "diese/nächste/übernächste Woche <weekday>" (also
      "<weekday> nächster Woche") is that weekday in the current / next / week-after-next
      ISO week; "KW n am <weekday>" that weekday in ISO week n (this ISO year, or the
      next if week n is over); "KW n" alone is its Monday, or today once week n has
      begun; "nächste Woche" without a weekday is no day;
    - a span: "in N Tagen" / "in N Wochen" from today, or from "morgen"/"übermorgen"
      when given ("morgen in einer Woche"); with a weekday, "<weekday> in N Wochen" /
      "in N Wochen am <weekday>" is that weekday in the ISO week of today + 7N days;
    - "nicht X, sondern Y": Y alone.

    Several expressions must agree on one day ("Dienstag, den 8.12.", "heute, Montag",
    "morgen, Donnerstag"), otherwise None ("Dienstag, 9.12." when 9.12. is a
    Wednesday). None too for alternatives ("oder"), ranges and deadlines ("bis",
    "zwischen", "ab", "vor", "nach", "spätestens", "frühestens", "10.-12.12.",
    "KW 50/51"), recurrences ("jeden Montag", "montags"), any other negation ("nicht
    vor dem 10.12.", "statt"), text with no day, and a day before today or more than
    MAX_DAYS_AHEAD days after it."""
    if not text:
        return None
    today = berlin_date(received_at)
    return plausible_requested_date(_resolve(text.lower(), today), received_at)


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
