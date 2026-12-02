"""The scheduler's timer pass: reminders on day 3, Stalled drafts and their Salesforce
Case on day 7 (alc.domain.timers decides; this module acts).

For every candidate Conversation the pass takes the per-Conversation advisory lock the
worker takes too, re-reads the Order Draft and then acts at most once:

- A reminder Agent Reply answers the Inbound Mail the waiting period belongs to (the
  one the agent last answered). The unique (Inbound Mail, kind) index makes it one
  reminder per waiting period; a new Sender answer starts a new period. Like every
  Agent Reply it is checked first, sent through the mail adapter (whose allowlist guard
  applies) and then recorded.
- Stalling is a conditional update (still waiting, for long enough) with its audit row,
  so two schedulers or a retry stall a draft once. No Agent Reply is sent.
- The Case goes through the CaseCreator port, whose switch decides whether it is sent;
  it is recorded once per Order Draft as an Outbound Request (stubbed with the payload
  that would have been sent, or real with the Case id). A Stalled draft without a
  recorded Case is retried on the next pass; a recorded one is never sent again.

A Conversation with an unhandled Sender mail is skipped: the worker resumes it.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from alc.adapters.sendgrid import OutgoingReply
from alc.domain.cases import stalled_case
from alc.domain.orders import (
    DraftState,
    OrderDraft,
    OutboundMode,
    OutboundTarget,
    ReplyKind,
    ReplyState,
)
from alc.domain.replies import order_summary, reminder_reply
from alc.domain.timers import TimerAction, TimerPolicy, due_action, open_details
from alc.logging import get_logger

log = get_logger(__name__)

ACTOR = "scheduler"
BATCH = 200
WAITING_FOR = {
    DraftState.RESOLVING_CUSTOMER: "clarification",
    DraftState.COLLECTING_DETAILS: "details",
    DraftState.AWAITING_CONFIRMATION: "confirmation",
}


@dataclass
class TimerReport:
    reminded: int = 0
    stalled: int = 0
    cases: dict[str, int] = field(default_factory=dict)  # CaseResult.state -> count
    skipped_busy: int = 0


@dataclass(frozen=True)
class CaseSettings:
    record_type_id: str = ""
    owner_id: str = ""


class Timers:
    def __init__(
        self,
        *,
        store,  # alc.db.conversations.SqlConversationStore
        sender,  # MailSender (alc.adapters.sendgrid.SendGridMailSender)
        cases,  # CaseCreator (alc.adapters.salesforce.SalesforceCaseCreator)
        policy: TimerPolicy,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        case_settings: CaseSettings | None = None,
    ) -> None:
        self._store = store
        self._sender = sender
        self._cases = cases
        self._policy = policy
        self._clock = clock
        self._case_settings = case_settings or CaseSettings()
        self._seen_skip: int | None = None

    async def nudged(self) -> bool:
        """Whether someone used "Skip time" since the last check (run a pass now)."""
        latest = await self._store.latest_time_skip()
        first = self._seen_skip is None
        changed = latest != self._seen_skip
        self._seen_skip = latest
        return changed and not (first and latest == 0)

    async def run_once(self) -> TimerReport:
        report = TimerReport()
        try:
            await self._cases.report_switch()
        except Exception as exc:  # the status row is informational only
            log.warning("salesforce_switch_report_failed", error=type(exc).__name__)
        now = self._clock()
        candidates = await self._store.timer_candidates(now - self._policy.reminder_after, BATCH)
        for conversation_id in candidates:
            try:
                await self.handle(conversation_id, report)
            except Exception as exc:  # one Conversation never blocks the others
                log.error(
                    "timer_failed", conversation_id=str(conversation_id), error=type(exc).__name__
                )
        if candidates:
            log.info(
                "timer_pass_completed",
                candidates=len(candidates),
                reminded=report.reminded,
                stalled=report.stalled,
                cases=report.cases,
                busy=report.skipped_busy,
            )
        return report

    async def handle(self, conversation_id: uuid.UUID, report: TimerReport | None = None) -> None:
        report = report if report is not None else TimerReport()
        async with self._store.lock(conversation_id) as locked:
            if not locked:
                report.skipped_busy += 1  # the worker or another scheduler has it
                return
            draft = await self._store.draft(conversation_id)
            if draft.state == DraftState.STALLED:
                await self._case(conversation_id, draft, None, report)
                return
            if await self._store.has_unhandled_mail(conversation_id):
                return
            now = self._clock()
            waited_on = await self._store.waited_on_mail(conversation_id)
            reminded = waited_on is not None and await self._store.reply_exists(
                waited_on, ReplyKind.REMINDER
            )
            action = due_action(draft, now, self._policy, reminded)
            if action == TimerAction.STALL:
                previous = await self._store.stall(
                    draft.id, now - self._policy.stall_after, actor=ACTOR
                )
                if previous is None:
                    return
                report.stalled += 1
                log.info("draft_stalled", conversation_id=str(conversation_id))
                stalled = await self._store.draft(conversation_id)
                await self._case(conversation_id, stalled, previous, report)
            elif action == TimerAction.REMIND and waited_on is not None:
                if await self._remind(conversation_id, draft, waited_on):
                    report.reminded += 1

    async def _remind(
        self, conversation_id: uuid.UUID, draft: OrderDraft, waited_on: uuid.UUID
    ) -> bool:
        conversation = await self._store.get(conversation_id)
        waiting_for = WAITING_FOR[draft.state]
        summary = None
        if waiting_for == "confirmation":
            summary = order_summary(
                location=", ".join(p for p in (draft.location_name, draft.location_address) if p),
                container=draft.container,
                waste_type=draft.waste_type,
                action=draft.action,
                quantity=draft.quantity,
                requested_date=draft.requested_date,
            )
        reply = reminder_reply(
            conversation.thread_token, waiting_for, missing=open_details(draft), summary=summary
        )
        intended = await self._store.sender_address(conversation_id)
        result = await self._sender.send(OutgoingReply(intended, reply.subject, reply.body))
        recorded = await self._store.record_reply(
            conversation_id,
            waited_on,
            ReplyKind.REMINDER,
            state=ReplyState(result.state),
            intended_recipient=result.intended_recipient,
            actual_recipient=result.actual_recipient,
            subject=result.subject,
            body_text=result.body_text,
            provider_message_id=result.provider_message_id,
        )
        log.info("reminder", conversation_id=str(conversation_id), state=result.state)
        return recorded is not None

    async def _case(
        self,
        conversation_id: uuid.UUID,
        draft: OrderDraft,
        stalled_in: DraftState | None,
        report: TimerReport,
    ) -> None:
        if await self._store.outbound_exists(draft.id, OutboundTarget.SALESFORCE):
            return  # recorded once; a recorded Case is never sent again
        if stalled_in is None:
            stalled_in = await self._store.stalled_from(draft.id) or DraftState.STALLED
        conversation = await self._store.get(conversation_id)
        payload = stalled_case(
            conversation_id=conversation_id,
            thread_token=conversation.thread_token,
            draft=draft,
            stalled_in=stalled_in,
            missing=open_details(draft) if stalled_in == DraftState.COLLECTING_DETAILS else [],
            sender_address=await self._store.sender_address(conversation_id),
            stall_days=round(self._policy.stall_after.total_seconds() / 86400),
            record_type_id=self._case_settings.record_type_id,
            owner_id=self._case_settings.owner_id,
        )
        result = await self._cases.create_case(payload)
        report.cases[result.state] = report.cases.get(result.state, 0) + 1
        if not result.recorded:
            log.warning(
                "salesforce_case_not_recorded",
                conversation_id=str(conversation_id),
                state=result.state,
            )
            return  # retried on the next pass
        mode = OutboundMode.REAL if result.state == "created" else OutboundMode.STUBBED
        await self._store.record_outbound(
            draft.id,
            OutboundTarget.SALESFORCE,
            mode,
            payload,
            external_id=result.case_id,
            actor=ACTOR,
        )
        log.info("salesforce_case_recorded", conversation_id=str(conversation_id), mode=mode.value)
