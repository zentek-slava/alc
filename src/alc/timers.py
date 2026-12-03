"""The scheduler's timer pass: reminders on day 3, Stalled drafts and their Salesforce
Case on day 7 (alc.domain.timers decides; this module acts).

For every candidate Conversation the pass takes the per-Conversation advisory lock the
worker takes too, re-reads the Order Draft and then acts at most once:

- The day-3 mail answers the Inbound Mail the waiting period belongs to (the one the
  agent last answered); one per waiting period (unique Inbound Mail + kind), and a new
  Sender answer starts a new period. It is sent like every Agent Reply: recorded as
  `sending`, handed to the mail adapter (whose allowlist guard applies), then given its
  outcome (alc.reply_sending). One found still `sending` (the scheduler stopped in
  between), or cut off after the request may have left (a read timeout, a dropped
  connection), becomes `unconfirmed` and is never sent again; a failed one is not
  retried.
  In Awaiting Confirmation it shows the summary and counts as one for the Sender's
  confirmation. If the summary itself is not known to have left (failed, unconfirmed,
  or no longer the draft's), the summary is sent again instead of a reminder.
- Stalling is a conditional update (still waiting, for long enough, no Sender mail
  pending) with its audit row, so two schedulers or a retry stall a draft once. No Agent
  Reply is sent. Stalled is final: later mail with its thread token is classified like
  any new mail and linked as "follows" (alc.worker).
- The Case goes through the CaseCreator port, whose switch decides whether it is sent.
  While it is off the payload is recorded as Stubbed. While it is on the request is
  recorded as `sending` before the call and gets the Case id (`sent`) afterwards; one
  found still `sending`, or whose Case request was cut off after it may have left,
  becomes `unconfirmed` (no second Case: a person checks); one that failed (refused,
  an error answer, or no connection at all) is tried again with backoff,
  CASE_MAX_ATTEMPTS times in all (about a day), then left `failed` for a person.
- Each reminder and each stall is written to the step log (agent_step, trigger
  "timer"), so the Agent page shows them on the waiting step and as the transition
  Wait for the Sender → Stalled.

A Conversation whose Sender mail is pending (attached but not handled yet, paused by the
daily budget, or not yet attached by its thread token) is skipped: the wait is not the
Sender's, and the worker resumes it.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import zip_longest

from alc.agent.graph import draft_snapshot
from alc.domain.cases import stalled_case
from alc.domain.orders import (
    TIMER_REPLY_KINDS,
    DraftState,
    OrderDraft,
    OutboundMode,
    OutboundRequest,
    OutboundState,
    OutboundTarget,
    ReplyKind,
    ReplyState,
    summary_fingerprint,
)
from alc.domain.replies import ReplyDraft, order_summary, reminder_reply, summary_reply
from alc.domain.timers import TimerAction, TimerPolicy, due_action, open_details
from alc.logging import get_logger
from alc.reply_sending import send_reply_once

log = get_logger(__name__)

ACTOR = "scheduler"
TRIGGER = "timer"  # agent_step.trigger of the timer pass's rows
BATCH = 200
# The scheduler's main loop touches the liveness file once per turn (probe: 300 s), so
# one pass must end well inside that (S7): each Conversation gets at most HANDLE_TIMEOUT
# (a Case is two Salesforce calls of at most 20 s each, a reminder one SendGrid call,
# plus database round trips), and no new Conversation is started after PASS_BUDGET.
# What is cut off mid-send is left `sending` and becomes `unconfirmed` (never resent);
# what is left over is taken by the next pass.
HANDLE_TIMEOUT = 60.0  # seconds
PASS_BUDGET = 120.0  # seconds
WAITING_FOR = {
    DraftState.RESOLVING_CUSTOMER: "clarification",
    DraftState.COLLECTING_DETAILS: "details",
    DraftState.AWAITING_CONFIRMATION: "confirmation",
}
# A Case that failed is tried again after these pauses: six attempts over about 22 hours,
# then it stays `failed` for a person (Outbox, "Needs a person", Architecture page).
CASE_BACKOFF = (
    timedelta(minutes=10),
    timedelta(hours=1),
    timedelta(hours=3),
    timedelta(hours=6),
    timedelta(hours=12),
)
CASE_MAX_ATTEMPTS = len(CASE_BACKOFF) + 1
# CaseResult.reason is already a short fixed phrase ("HTTP 503", "not a sandbox",
# "ConnectError"), never a response body; stored at most this long.
_REASON_MAX = 80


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
        pass_budget: float = PASS_BUDGET,
        handle_timeout: float = HANDLE_TIMEOUT,
    ) -> None:
        self._store = store
        self._pass_budget = pass_budget
        self._handle_timeout = handle_timeout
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
        # A SendGrid configuration refusal, again on every pass so it does not expire from
        # the Architecture page (alc.status.refusals).
        readiness = getattr(self._sender, "report_readiness", None)
        if readiness is not None:
            try:
                await readiness()
            except Exception as exc:  # the status row is informational only
                log.warning("readiness_report_failed", error=type(exc).__name__)
        now = self._clock()
        # Waiting drafts and Stalled drafts without their Case are separate batches, so
        # neither can crowd out the other (S5).
        waiting = await self._store.timer_candidates(
            now - self._policy.reminder_after, now - self._policy.stall_after, BATCH
        )
        stalled = await self._store.case_candidates(now, BATCH)
        # Taken in turns, so a pass cut short by its budget serves both.
        candidates = [c for pair in zip_longest(stalled, waiting) for c in pair if c is not None]
        deadline = time.monotonic() + self._pass_budget
        for done, conversation_id in enumerate(candidates):
            if time.monotonic() >= deadline:
                log.warning("timer_pass_budget_reached", left=len(candidates) - done)
                break
            try:
                async with asyncio.timeout(self._handle_timeout):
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
            if await self._store.sender_mail_pending(conversation_id):
                return
            now = self._clock()
            waited_on = await self._store.waited_on_mail(conversation_id)
            earlier = await self._timer_reply(waited_on)
            if earlier is not None and earlier.state == ReplyState.SENDING:
                # The scheduler stopped while handing it over: it may have left.
                await self._store.mark_reply_unconfirmed(earlier.id, actor=ACTOR)
                log.warning("timer_reply_unconfirmed", conversation_id=str(conversation_id))
            action = due_action(draft, now, self._policy, earlier is not None)
            if action == TimerAction.STALL:
                previous = await self._store.stall(
                    draft.id, now - self._policy.stall_after, actor=ACTOR
                )
                if previous is None:
                    return
                report.stalled += 1
                log.info("draft_stalled", conversation_id=str(conversation_id))
                stalled = await self._store.draft(conversation_id)
                await self._step(conversation_id, stalled, "done", DraftState.STALLED.value)
                await self._case(conversation_id, stalled, previous, report)
            elif action == TimerAction.REMIND and waited_on is not None:
                if await self._remind(conversation_id, draft, waited_on):
                    report.reminded += 1

    async def _timer_reply(self, waited_on: uuid.UUID | None):
        if waited_on is None:
            return None
        for kind in TIMER_REPLY_KINDS:
            found = await self._store.reply_for(waited_on, kind)
            if found is not None:
                return found
        return None

    async def _day_three_mail(
        self, conversation_id: uuid.UUID, draft: OrderDraft, token: str
    ) -> tuple[ReplyDraft, str | None]:
        """The reminder, or in Awaiting Confirmation the summary again when the summary
        is not known to have reached the Sender as the draft is now."""
        waiting_for = WAITING_FOR[draft.state]
        if waiting_for != "confirmation":
            return reminder_reply(token, waiting_for, missing=open_details(draft)), None
        summary = order_summary(
            location=", ".join(p for p in (draft.location_name, draft.location_address) if p),
            container=draft.container,
            waste_type=draft.waste_type,
            action=draft.action,
            quantity=draft.quantity,
            requested_date=draft.requested_date,
        )
        fingerprint = summary_fingerprint(draft)
        if await self._store.summary_confirmable(conversation_id, fingerprint, self._clock()):
            return reminder_reply(token, "confirmation", summary=summary), fingerprint
        return summary_reply(token, summary, kind=ReplyKind.SUMMARY_RESENT.value), fingerprint

    async def _remind(
        self, conversation_id: uuid.UUID, draft: OrderDraft, waited_on: uuid.UUID
    ) -> bool:
        """Send the day-3 mail. True only when it left (the report's `reminded`)."""
        conversation = await self._store.get(conversation_id)
        reply, fingerprint = await self._day_three_mail(
            conversation_id, draft, conversation.thread_token
        )
        outcome = "reminded" if reply.kind == ReplyKind.REMINDER.value else "summary_resent"
        state = ReplyState.SENDING  # until the provider answers
        try:
            state = await send_reply_once(
                self._store,
                self._sender,
                conversation_id,
                waited_on,
                reply,
                summary_hash=fingerprint,
                retry_failed=False,
                actor=ACTOR,
            )
        finally:  # also when the send was cut off: the reply row exists either way
            await self._step(conversation_id, draft, outcome, None, reply_state=state)
        log.info("reminder", conversation_id=str(conversation_id), kind=reply.kind, state=state)
        return state == ReplyState.SENT  # a failed or refused one did not reach the Sender

    async def _step(
        self,
        conversation_id: uuid.UUID,
        draft: OrderDraft,
        outcome: str,
        nxt: str | None,
        reply_state: ReplyState | None = None,
    ) -> None:
        """A step log row for the Agent page (node "wait", trigger "timer"). Best effort,
        like the graph's own rows. A reminder's row carries the reply's state."""
        at = self._clock()
        snapshot = draft_snapshot(draft)
        if reply_state is not None:
            snapshot["timer_reply"] = reply_state.value
        try:
            await self._store.record_step(
                conversation_id,
                run_id=uuid.uuid4(),
                node="wait",
                outcome=outcome,
                next=nxt,
                trigger=TRIGGER,
                started_at=at,
                finished_at=at,
                draft=snapshot,
                step_key=None,
            )
        except Exception as exc:
            log.warning("timer_step_not_recorded", error=type(exc).__name__)

    async def _case(
        self,
        conversation_id: uuid.UUID,
        draft: OrderDraft,
        stalled_in: DraftState | None,
        report: TimerReport,
    ) -> None:
        request: OutboundRequest | None = await self._store.outbound_for(
            draft.id, OutboundTarget.SALESFORCE
        )
        now = self._clock()
        if request is not None:
            if request.state == OutboundState.SENDING:
                # Found mid-call (the scheduler stopped): the Case may exist. No second one.
                await self._store.settle_outbound(
                    request.id, state=OutboundState.UNCONFIRMED, actor=ACTOR
                )
                report.cases["unconfirmed"] = report.cases.get("unconfirmed", 0) + 1
                log.warning("salesforce_case_unconfirmed", conversation_id=str(conversation_id))
                return
            due = (
                request.state == OutboundState.FAILED
                and request.next_attempt_at is not None
                and request.next_attempt_at <= now
            )
            if not due:
                return  # recorded, sent, unconfirmed, or not yet time to try again
        payload = await self._case_payload(conversation_id, draft, stalled_in)
        if request is None and not self._cases.enabled:
            result = await self._cases.create_case(payload)  # stubbed: nothing is sent
            report.cases[result.state] = report.cases.get(result.state, 0) + 1
            await self._store.record_outbound(
                draft.id, OutboundTarget.SALESFORCE, OutboundMode.STUBBED, payload, actor=ACTOR
            )
            log.info(
                "salesforce_case_recorded", conversation_id=str(conversation_id), mode="stubbed"
            )
            return
        if request is None:
            request = await self._store.begin_outbound(
                draft.id, OutboundTarget.SALESFORCE, payload, actor=ACTOR
            )
        else:
            request = await self._store.retry_outbound(request.id, payload, actor=ACTOR)
        if request is None:
            return  # recorded meanwhile by another pass
        result = await self._cases.create_case(payload)  # an exception leaves it `sending`
        report.cases[result.state] = report.cases.get(result.state, 0) + 1
        if result.state == "created":
            await self._store.settle_outbound(
                request.id,
                state=OutboundState.SENT,
                external_id=result.case_id,
                last_error=None,
                actor=ACTOR,
            )
        elif result.state == "unconfirmed":
            # Cut off after the request left: the Case may exist, so no second one; a
            # person checks (review O8).
            await self._store.settle_outbound(
                request.id,
                state=OutboundState.UNCONFIRMED,
                last_error=(result.reason or result.state)[:_REASON_MAX],
                actor=ACTOR,
            )
            log.warning("salesforce_case_unconfirmed", conversation_id=str(conversation_id))
            return
        elif result.state == "stubbed":  # the switch went off between two attempts
            await self._store.settle_outbound(
                request.id,
                state=OutboundState.RECORDED,
                mode=OutboundMode.STUBBED,
                last_error=None,
                actor=ACTOR,
            )
        else:
            attempts = request.attempts
            retry = CASE_BACKOFF[attempts - 1] if attempts < CASE_MAX_ATTEMPTS else None
            await self._store.settle_outbound(
                request.id,
                state=OutboundState.FAILED,
                last_error=(result.reason or result.state)[:_REASON_MAX],
                next_attempt_at=now + retry if retry is not None else None,
                actor=ACTOR,
            )
            log.warning(
                "salesforce_case_not_created",
                conversation_id=str(conversation_id),
                state=result.state,
                attempts=attempts,
                given_up=retry is None,
            )
            return
        log.info(
            "salesforce_case_recorded",
            conversation_id=str(conversation_id),
            mode=OutboundMode.REAL.value if result.state == "created" else "stubbed",
        )

    async def _case_payload(
        self, conversation_id: uuid.UUID, draft: OrderDraft, stalled_in: DraftState | None
    ) -> dict:
        if stalled_in is None:
            stalled_in = await self._store.stalled_from(draft.id) or DraftState.STALLED
        conversation = await self._store.get(conversation_id)
        return stalled_case(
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
