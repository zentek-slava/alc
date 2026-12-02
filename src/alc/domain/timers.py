"""When an Order Draft that waits for the Sender gets a reminder, and when it is Stalled.
Pure: no I/O, no clock of its own (the caller passes `now`).

A draft waits while its graph is parked (`awaiting_since` set) in Resolving Customer,
Collecting Details or Awaiting Confirmation. Every new answer from the Sender parks the
graph again with a fresh `awaiting_since`, which starts a new waiting period.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from alc.domain.orders import DraftState, OrderDraft, missing_details

WAITING_STATES = (
    DraftState.RESOLVING_CUSTOMER,
    DraftState.COLLECTING_DETAILS,
    DraftState.AWAITING_CONFIRMATION,
)


class TimerAction(StrEnum):
    REMIND = "remind"
    STALL = "stall"


@dataclass(frozen=True, slots=True)
class TimerPolicy:
    reminder_after: timedelta = timedelta(days=3)
    stall_after: timedelta = timedelta(days=7)

    @classmethod
    def from_days(cls, reminder_after_days: float, stall_after_days: float) -> TimerPolicy:
        if not 0 < reminder_after_days < stall_after_days:
            raise ValueError("REMINDER_AFTER_DAYS must be positive and below STALL_AFTER_DAYS")
        return cls(timedelta(days=reminder_after_days), timedelta(days=stall_after_days))


def is_waiting(draft: OrderDraft) -> bool:
    return draft.state in WAITING_STATES and draft.awaiting_since is not None


def due_action(
    draft: OrderDraft, now: datetime, policy: TimerPolicy, reminded: bool
) -> TimerAction | None:
    """What the timer pass does with this draft now: Stall it once the Sender has not
    answered for `stall_after` (no reminder then: nobody is listening), otherwise send
    the one reminder of this waiting period once `reminder_after` has passed."""
    if not is_waiting(draft):
        return None
    waited = now - draft.awaiting_since
    if waited >= policy.stall_after:
        return TimerAction.STALL
    if waited >= policy.reminder_after and not reminded:
        return TimerAction.REMIND
    return None


def open_details(draft: OrderDraft) -> list[str]:
    """The details still missing from a draft in Collecting Details."""
    return missing_details(draft.service_point, draft.action, draft.requested_date)
