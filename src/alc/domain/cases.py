"""The Salesforce Case for a Stalled Order Draft (ADR-0004). Pure: no I/O.

The Case asks a person to follow up. It carries what ALC knows about the Order Draft
(values from the Location directory and the draft's own fields), the Conversation's id
and thread token, and the Sender's address in the standard `SuppliedEmail` field so the
person can reach them. No mail text is copied into it.
"""

from __future__ import annotations

import re
import uuid

from alc.domain.orders import DraftState, OrderDraft
from alc.domain.replies import ACTION_LABELS

# Writes go to the test org only (ADR-0004); every Case says so in its subject.
SUBJECT_PREFIX = "[ALC TEST] "
ORIGIN = "Email"
MAX_SUBJECT = 255
MAX_DESCRIPTION = 32000
_ADDRESS = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")

# What the agent had asked the Sender, by the Draft State it waited in.
WHAT_WAS_ASKED = {
    DraftState.RESOLVING_CUSTOMER: (
        "Which Customer and Location the request is for (a previous order, the "
        "Location's address or other identifying details)."
    ),
    DraftState.COLLECTING_DETAILS: "The missing order details: {missing}.",
    DraftState.AWAITING_CONFIRMATION: "To confirm the order summary or name a change.",
}
_DETAIL_NAMES = {
    "service_point": "container and waste type",
    "action": "service",
    "requested_date": "date",
}

# The only fields a Case may carry; the adapter checks the final payload against it.
CASE_FIELDS = frozenset(
    {"Subject", "Description", "Origin", "Status", "SuppliedEmail", "RecordTypeId", "OwnerId"}
)


def _line(value: object, limit: int = 200) -> str:
    return " ".join(_CONTROL.sub(" ", str(value)).split())[:limit]


def case_subject(draft: OrderDraft, stall_days: int) -> str:
    who = _line(draft.customer_name) if draft.customer_name else "Customer unresolved"
    days = f"{stall_days} day" if stall_days == 1 else f"{stall_days} days"
    return f"{SUBJECT_PREFIX}ALC: no answer from Sender for {days} — {who}"[:MAX_SUBJECT]


def _draft_lines(draft: OrderDraft) -> list[str]:
    def value(v) -> str:
        return _line(v) if v not in (None, "") else "unknown"

    customer = value(draft.customer_name)
    if draft.customer_number:
        customer += f" ({_line(draft.customer_number)})"
    location = ", ".join(_line(p) for p in (draft.location_name, draft.location_address) if p)
    action = ACTION_LABELS.get(draft.action, draft.action) if draft.action else None
    date = draft.requested_date.strftime("%d.%m.%Y") if draft.requested_date else None
    return [
        f"- Customer: {customer}",
        f"- Location: {location or 'unknown'}",
        f"- Service point: {value(draft.service_point)}",
        f"- Container: {value(draft.container)}",
        f"- Waste type: {value(draft.waste_type)}",
        f"- Service: {value(action)}",
        f"- Quantity: {value(draft.quantity)}",
        f"- Requested date: {value(date)}",
    ]


def what_was_asked(stalled_in: DraftState, missing: list[str]) -> str:
    text = WHAT_WAS_ASKED.get(stalled_in, "An answer from the Sender.")
    names = ", ".join(_DETAIL_NAMES.get(m, m) for m in missing) or "details"
    return text.format(missing=names)


def stalled_case(
    *,
    conversation_id: uuid.UUID,
    thread_token: str,
    draft: OrderDraft,
    stalled_in: DraftState,
    missing: list[str],
    sender_address: str | None,
    stall_days: int,
    record_type_id: str = "",
    owner_id: str = "",
) -> dict:
    """The Case payload, exactly as it is sent (or recorded while the switch is off)."""
    description = "\n".join(
        [
            f"ALC stopped waiting: the Sender has not answered for {stall_days} days, "
            "so the Order Draft is Stalled. Please follow up with the Sender.",
            "",
            f"Draft State when it stalled: {stalled_in.value}",
            f"What was asked: {what_was_asked(stalled_in, missing)}",
            "",
            "Order Draft so far:",
            *_draft_lines(draft),
            "",
            f"Conversation: {conversation_id}",
            f"Thread token: {thread_token}",
        ]
    )[:MAX_DESCRIPTION]
    payload = {
        "Subject": case_subject(draft, stall_days),
        "Description": description,
        "Origin": ORIGIN,
        "Status": "New",
    }
    sender = _line(sender_address or "", 254)
    if _ADDRESS.match(sender):
        payload["SuppliedEmail"] = sender
    if record_type_id.strip():
        payload["RecordTypeId"] = _line(record_type_id, 18)
    if owner_id.strip():
        payload["OwnerId"] = _line(owner_id, 18)
    return payload
