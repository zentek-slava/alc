"""Payloads of the order-creating Outbound Requests. Pure: no I/O.

Both are Stubbed (ADR-0004): recorded and shown as "would have been sent". They carry
order data from the Location directory and the confirmed Order Draft plus a reference to
the Conversation; never free text from a mail.
"""

from __future__ import annotations

import uuid
from datetime import date

from alc.domain.directory import DirectoryEntry


def _location_desc(e: DirectoryEntry) -> str:
    town = " ".join(p for p in (e.location_postcode, e.location_city) if p)
    return ", ".join(p for p in (e.location_name, e.location_street, town) if p)


def mynature_payload(
    *,
    conversation_id: uuid.UUID,
    thread_token: str,
    service_point: DirectoryEntry,
    action: str,
    quantity: int | None,
    requested_date: date,
) -> dict:
    """A create-order request in the shape of MyNature's incoming order JSON."""
    e = service_point
    return {
        "Type": "CreateOrder",
        "Reference": thread_token,
        "ConversationId": str(conversation_id),
        "CustomerNumber": e.customer_number,
        "LocationId": e.location_id,
        "LocationNumber": e.location_number,
        "LocationDesc": _location_desc(e),
        "TaskDateFrom": requested_date.isoformat(),
        "TaskDateTo": requested_date.isoformat(),
        # The performing Disposer of the last order, else the commissioned one.
        "DisposerNumber": e.performing_disposer_number or e.commissioned_disposer_number,
        "DisposerName": e.performing_disposer_name or e.commissioned_disposer_name,
        "Positions": [
            {
                "LocationContainerId": e.service_point,
                "ActionType": action,
                "ContType": e.container,
                "ContTypeNumber": e.container_number,
                "SortDesc": e.waste_type,
                "SortNumber": e.waste_type_number,
                "EakNumber": e.avv_code,
                "Quantity": quantity or 1,
            }
        ],
    }


def zentek_connect_payload(
    *,
    conversation_id: uuid.UUID,
    thread_token: str,
    service_point: DirectoryEntry,
    action: str,
    quantity: int | None,
    requested_date: date,
) -> dict:
    """The same order in the shape of a Zentek Connect order."""
    e = service_point
    return {
        "externalReference": thread_token,
        "conversationId": str(conversation_id),
        "customerNumber": e.customer_number,
        "locationNumber": e.location_number,
        "serviceLocationNumber": e.service_point,
        "service": action,
        "container": e.container,
        "wasteType": e.waste_type,
        "avv": e.avv_code,
        "quantity": quantity or 1,
        "requestedDate": requested_date.isoformat(),
        "previousOrderNumber": e.last_order_number,
    }
