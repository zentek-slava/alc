"""PostgreSQL Feedback Cases, Benchmark runs and results, and the Customers and
Locations the agent saw per Conversation.

Audit rows carry ids, stages and states only, never case content (checklist A7, B3).
Feedback Cases are exempt from the retention purge; their soft references to the source
mail and Conversation are nulled by the database when the purge deletes those.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

from sqlalchemy import delete, func, null, or_, select, update
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from alc.db.models import (
    AuditLogRow,
    BenchmarkResultRow,
    BenchmarkRunRow,
    ConversationCandidateRow,
    FeedbackCaseRow,
    LlmUsageRow,
)
from alc.domain.feedback import (
    DISMISS_REASONS,
    STATUS_NAMES,
    BenchmarkRun,
    CaseStatus,
    FeedbackCase,
    Pseudonymisation,
    RunLost,
    Stage,
    WhatWrong,
    regressions,
)

LIST_LIMIT = 500
RUN_LIST_LIMIT = 50
# Claims of one run that may end without a word (the worker killed) before the run is
# given up as failed; a hand-back on shutdown (requeue_run) does not count.
MAX_RUN_ATTEMPTS = 3


class NotFound(Exception):
    pass


class NotAllowed(Exception):
    """The change is not allowed in the current state; the message says why."""


def _case(row: FeedbackCaseRow) -> FeedbackCase:
    return FeedbackCase(
        id=row.id,
        created_by=row.created_by,
        created_at=row.created_at,
        stage=Stage(row.stage),
        what_wrong=WhatWrong(row.what_wrong),
        status=CaseStatus(row.status),
        pseudonymisation=Pseudonymisation(row.pseudonymisation),
        inbound_mail_id=row.inbound_mail_id,
        conversation_id=row.conversation_id,
        status_reason=row.status_reason,
        status_changed_by=row.status_changed_by,
        status_changed_at=row.status_changed_at,
        blocked_reason=row.blocked_reason,
        replaced_count=row.replaced_count,
        input=row.pseudonymised_input,
        actual=row.actual_output,
        expected=row.expected_output,
        note=row.note,
        knowledge_used=list(row.knowledge_used or []),
        prompt_version=row.prompt_version,
        addressed_by_run=row.addressed_by_run,
    )


def _run(row: BenchmarkRunRow) -> BenchmarkRun:
    return BenchmarkRun(
        id=row.id,
        created_at=row.created_at,
        requested_by=row.requested_by,
        trigger=row.trigger,
        mode=row.mode,
        state=row.state,
        started_at=row.started_at,
        finished_at=row.finished_at,
        prompt_version=row.prompt_version,
        proposal_ids=list(row.proposal_ids or []),
        knowledge_snapshot=dict(row.knowledge_snapshot or {}),
        totals=dict(row.totals or {}),
        progress_done=row.progress_done,
        progress_total=row.progress_total,
        cost_usd=row.cost_usd,
        error=row.error,
        claim=row.claim_token,
    )


def _audit(s: AsyncSession, actor: str, action: str, subject_type: str, subject_id, **detail):
    s.add(
        AuditLogRow(
            actor=actor,
            action=action,
            subject_type=subject_type,
            subject_id=str(subject_id),
            detail={k: v for k, v in detail.items() if v is not None},
        )
    )


# A finished in-cluster run of what was in effect (no open proposals): a baseline.
_IN_EFFECT = (
    BenchmarkRunRow.state == "finished",
    BenchmarkRunRow.mode == "in_cluster",
    func.jsonb_array_length(BenchmarkRunRow.proposal_ids) == 0,
)

_STATUS_ACTIONS = {
    CaseStatus.OPEN: "feedback_case_reopened",
    CaseStatus.ADDRESSED: "feedback_case_addressed",
    CaseStatus.DISMISSED: "feedback_case_dismissed",
}


class SqlFeedbackStore:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    # --- cases: the web's side -------------------------------------------------------

    async def create_case(
        self,
        *,
        stage: Stage,
        what_wrong: WhatWrong,
        inbound_mail_id: uuid.UUID | None,
        conversation_id: uuid.UUID | None,
        expected: dict,
        note: str,
        actor: str,
    ) -> uuid.UUID:
        """A pending case: the worker pseudonymises it (and clears the raw input)."""
        async with self._sessions.begin() as s:
            row = FeedbackCaseRow(
                id=uuid.uuid4(),
                created_by=actor,
                stage=stage.value,
                what_wrong=what_wrong.value,
                inbound_mail_id=inbound_mail_id,
                conversation_id=conversation_id,
                pending_expected=expected,
                pending_note=note or None,
            )
            s.add(row)
            await s.flush()
            _audit(
                s,
                actor,
                "feedback_case_created",
                "feedback_case",
                row.id,
                stage=stage.value,
                inbound_mail_id=str(inbound_mail_id) if inbound_mail_id else None,
                conversation_id=str(conversation_id) if conversation_id else None,
            )
            return row.id

    async def get_case(self, case_id: uuid.UUID) -> FeedbackCase | None:
        async with self._sessions() as s:
            row = await s.get(FeedbackCaseRow, case_id)
            return _case(row) if row else None

    async def list_cases(
        self,
        status: CaseStatus | None = None,
        stage: Stage | None = None,
        limit: int = LIST_LIMIT,
        done_only: bool = False,
    ) -> list[FeedbackCase]:
        stmt = select(FeedbackCaseRow).order_by(FeedbackCaseRow.created_at.desc()).limit(limit)
        if status is not None:
            stmt = stmt.where(FeedbackCaseRow.status == status.value)
        if stage is not None:
            stmt = stmt.where(FeedbackCaseRow.stage == stage.value)
        if done_only:
            stmt = stmt.where(FeedbackCaseRow.pseudonymisation == Pseudonymisation.DONE.value)
        async with self._sessions() as s:
            return [_case(r) for r in await s.scalars(stmt)]

    async def cases_for_conversation(self, conversation_id: uuid.UUID) -> list[FeedbackCase]:
        """The Feedback Cases reported about one Conversation (the Agent page's run)."""
        async with self._sessions() as s:
            rows = await s.scalars(
                select(FeedbackCaseRow)
                .where(FeedbackCaseRow.conversation_id == conversation_id)
                .order_by(FeedbackCaseRow.created_at)
            )
            return [_case(r) for r in rows]

    async def counts(self) -> dict[str, int]:
        async with self._sessions() as s:
            rows = await s.execute(
                select(FeedbackCaseRow.status, func.count()).group_by(FeedbackCaseRow.status)
            )
            return {status: n for status, n in rows}

    async def benchmark_cases(self) -> list[FeedbackCase]:
        """Every case a Benchmark run replays: open and addressed, pseudonymised,
        with a stage that can be scored."""
        async with self._sessions() as s:
            rows = await s.scalars(
                select(FeedbackCaseRow)
                .where(
                    FeedbackCaseRow.status.in_(("open", "addressed")),
                    FeedbackCaseRow.pseudonymisation == "done",
                    FeedbackCaseRow.stage != "other",
                )
                .order_by(FeedbackCaseRow.created_at)
            )
            return [_case(r) for r in rows]

    async def set_status(
        self,
        case_id: uuid.UUID,
        status: CaseStatus,
        actor: str,
        reason: str | None = None,
        expected: CaseStatus | None = None,
    ) -> None:
        """Change a case's status under its row lock. `reason` is a DISMISS_REASONS code,
        required to dismiss and refused otherwise (ValueError); with `expected`, the case
        must still be in that status (NotAllowed otherwise)."""
        if (status is CaseStatus.DISMISSED) != (reason in DISMISS_REASONS):
            raise ValueError("A dismissed case needs one of the fixed reasons, nothing else.")
        async with self._sessions.begin() as s:
            row = await self._locked_case(s, case_id, expected)
            self._apply_status(s, row, status, actor, reason=reason)

    @staticmethod
    async def _locked_case(s: AsyncSession, case_id: uuid.UUID, expected: CaseStatus | None):
        row = await s.scalar(
            select(FeedbackCaseRow).where(FeedbackCaseRow.id == case_id).with_for_update()
        )
        if row is None:
            raise NotFound()
        if expected is not None and row.status != expected.value:
            raise NotAllowed(
                f"Only an {STATUS_NAMES[expected].lower()} Feedback Case can be changed this "
                f"way; it is {STATUS_NAMES[CaseStatus(row.status)].lower()}. Reopen it first."
            )
        return row

    @staticmethod
    def _apply_status(
        s: AsyncSession,
        row: FeedbackCaseRow,
        status: CaseStatus,
        actor: str,
        reason: str | None = None,
        run_id: uuid.UUID | None = None,
    ) -> None:
        if status is CaseStatus.ADDRESSED and row.pseudonymisation != "done":
            raise NotAllowed("This Feedback Case has no pseudonymised content yet.")
        row.status = status.value
        row.status_reason = reason
        row.status_changed_by = actor
        row.status_changed_at = func.now()
        row.addressed_by_run = run_id if status is CaseStatus.ADDRESSED else None
        _audit(
            s,
            actor,
            _STATUS_ACTIONS[status],
            "feedback_case",
            row.id,
            run_id=str(run_id) if run_id else None,
            reason=reason,
        )

    # --- cases: the worker's side (pseudonymisation) ---------------------------------

    async def pending_case_ids(self, older_than: timedelta, limit: int = 20) -> list[uuid.UUID]:
        async with self._sessions() as s:
            rows = await s.scalars(
                select(FeedbackCaseRow.id)
                .where(
                    FeedbackCaseRow.pseudonymisation == "pending",
                    FeedbackCaseRow.created_at < func.now() - older_than,
                )
                .order_by(FeedbackCaseRow.created_at)
                .limit(limit)
            )
            return list(rows)

    async def claim_pending(self, case_id: uuid.UUID, stale_after: timedelta) -> dict | None:
        """Claim a pending case for one pseudonymisation attempt; its raw input, or None."""
        stmt = (
            update(FeedbackCaseRow)
            .where(
                FeedbackCaseRow.id == case_id,
                FeedbackCaseRow.pseudonymisation == "pending",
                or_(
                    FeedbackCaseRow.claimed_at.is_(None),
                    FeedbackCaseRow.claimed_at < func.now() - stale_after,
                ),
            )
            .values(
                claimed_at=func.now(),
                pseudonymisation_attempts=FeedbackCaseRow.pseudonymisation_attempts + 1,
            )
            .returning(FeedbackCaseRow)
        )
        async with self._sessions.begin() as s:
            row = (await s.execute(stmt)).scalar_one_or_none()
            if row is None:
                return None
            return {
                "id": row.id,
                "stage": Stage(row.stage),
                "what_wrong": WhatWrong(row.what_wrong),
                "inbound_mail_id": row.inbound_mail_id,
                "conversation_id": row.conversation_id,
                "expected": row.pending_expected or {},
                "note": row.pending_note or "",
                "attempts": row.pseudonymisation_attempts,
                "created_at": row.created_at,
            }

    async def release_pending(self, case_id: uuid.UUID, refund: bool = False) -> None:
        """Free the claim; `refund` also gives the attempt back (the daily budget, not the
        case, stopped it)."""
        values: dict = {"claimed_at": None}
        if refund:
            values["pseudonymisation_attempts"] = func.greatest(
                FeedbackCaseRow.pseudonymisation_attempts - 1, 0
            )
        async with self._sessions.begin() as s:
            await s.execute(
                update(FeedbackCaseRow)
                .where(FeedbackCaseRow.id == case_id, FeedbackCaseRow.pseudonymisation == "pending")
                .values(**values)
            )

    async def complete_case(
        self,
        case_id: uuid.UUID,
        *,
        pseudonymised_input: dict,
        actual: dict,
        expected: dict,
        note: str | None,
        knowledge_used: list,
        prompt_version: str,
        replaced_count: int,
    ) -> None:
        async with self._sessions.begin() as s:
            await s.execute(
                update(FeedbackCaseRow)
                .where(FeedbackCaseRow.id == case_id, FeedbackCaseRow.pseudonymisation == "pending")
                .values(
                    pseudonymisation="done",
                    pseudonymised_input=pseudonymised_input,
                    actual_output=actual,
                    expected_output=expected,
                    note=note or None,
                    knowledge_used=knowledge_used,
                    prompt_version=prompt_version,
                    replaced_count=replaced_count,
                    pending_expected=null(),  # SQL NULL, not a JSON null
                    pending_note=None,
                    claimed_at=None,
                )
            )
            _audit(
                s,
                "worker",
                "feedback_case_pseudonymised",
                "feedback_case",
                case_id,
                replaced=replaced_count,
            )

    async def block_case(self, case_id: uuid.UUID, reason: str) -> None:
        """No text is kept: the raw input is cleared and nothing else is stored."""
        async with self._sessions.begin() as s:
            await s.execute(
                update(FeedbackCaseRow)
                .where(FeedbackCaseRow.id == case_id, FeedbackCaseRow.pseudonymisation == "pending")
                .values(
                    pseudonymisation="blocked",
                    blocked_reason=reason[:64],
                    pending_expected=null(),  # SQL NULL, not a JSON null
                    pending_note=None,
                    claimed_at=None,
                )
            )
            _audit(
                s, "worker", "feedback_case_blocked", "feedback_case", case_id, reason=reason[:64]
            )

    # --- the candidates the agent saw ------------------------------------------------

    async def record_candidates(
        self,
        conversation_id: uuid.UUID,
        seen: Iterable[tuple[str | None, str | None, float | None]],
    ) -> None:
        values = [
            {
                "conversation_id": conversation_id,
                "customer_number": (cn or "")[:64],
                "location_id": (lid or "")[:64],
                "score": score,
            }
            for cn, lid, score in seen
            if cn or lid
        ]
        if not values:
            return
        stmt = insert(ConversationCandidateRow).values(values)
        stmt = stmt.on_conflict_do_update(
            index_elements=["conversation_id", "customer_number", "location_id"],
            set_={
                "score": func.greatest(
                    func.coalesce(ConversationCandidateRow.score, stmt.excluded.score),
                    stmt.excluded.score,
                )
            },
        )
        async with self._sessions.begin() as s:
            await s.execute(stmt)

    async def candidates_seen(
        self, conversation_id: uuid.UUID
    ) -> list[tuple[str, str, float | None]]:
        async with self._sessions() as s:
            rows = await s.execute(
                select(
                    ConversationCandidateRow.customer_number,
                    ConversationCandidateRow.location_id,
                    ConversationCandidateRow.score,
                )
                .where(ConversationCandidateRow.conversation_id == conversation_id)
                .order_by(
                    ConversationCandidateRow.score.desc().nulls_last(), ConversationCandidateRow.id
                )
            )
            return [(cn, lid, score) for cn, lid, score in rows]

    # --- Benchmark runs ----------------------------------------------------------------

    async def create_run(
        self,
        *,
        trigger: str,
        actor: str,
        proposal_ids: Sequence[uuid.UUID] = (),
        mode: str = "in_cluster",
    ) -> uuid.UUID:
        async with self._sessions.begin() as s:
            row = BenchmarkRunRow(
                id=uuid.uuid4(),
                requested_by=actor,
                trigger=trigger,
                mode=mode,
                proposal_ids=[str(p) for p in proposal_ids],
            )
            s.add(row)
            await s.flush()
            _audit(
                s,
                actor,
                "benchmark_run_requested",
                "benchmark_run",
                row.id,
                trigger=trigger,
                mode=mode,
                proposals=len(proposal_ids) or None,
            )
            return row.id

    async def claim_run(
        self, run_id: uuid.UUID | None, stale_after: timedelta
    ) -> BenchmarkRun | None:
        """Start a queued run (or take over one whose worker stopped sending heartbeats).

        At most one run is running at a time: a claim fails while another run has a
        fresh heartbeat. A taken-over run starts again from scratch under a new claim
        token, so the previous worker's writes are refused (RunLost). A run claimed
        MAX_RUN_ATTEMPTS times without ending cleanly is failed instead."""
        async with self._sessions.begin() as s:
            # One claimer at a time decides; the lock is released with the transaction.
            await s.execute(select(func.pg_advisory_xact_lock(7_311_202_601)))
            busy = await s.scalar(
                select(func.count())
                .select_from(BenchmarkRunRow)
                .where(
                    BenchmarkRunRow.state == "running",
                    BenchmarkRunRow.heartbeat_at >= func.now() - stale_after,
                    BenchmarkRunRow.mode == "in_cluster",
                )
            )
            if busy:
                return None
            claimable = or_(
                BenchmarkRunRow.state == "queued",
                (BenchmarkRunRow.state == "running")
                & (BenchmarkRunRow.heartbeat_at < func.now() - stale_after),
            )
            stmt = select(BenchmarkRunRow).where(claimable, BenchmarkRunRow.mode == "in_cluster")
            if run_id is not None:
                stmt = stmt.where(BenchmarkRunRow.id == run_id)
            stmt = stmt.order_by(BenchmarkRunRow.created_at).limit(1)
            row = await s.scalar(stmt)
            while row is not None and row.attempts >= MAX_RUN_ATTEMPTS:
                row.state = "failed"
                row.error = "too_many_attempts"
                row.finished_at = func.now()
                row.claim_token = None
                _audit(s, "worker", "benchmark_run_failed", "benchmark_run", row.id)
                await s.flush()
                row = await s.scalar(stmt)
            if row is None:
                return None
            await s.execute(delete(BenchmarkResultRow).where(BenchmarkResultRow.run_id == row.id))
            row.state = "running"
            row.started_at = func.now()
            row.heartbeat_at = func.now()
            row.progress_done = 0
            row.claim_token = uuid.uuid4()
            row.attempts = row.attempts + 1
            await s.flush()
            await s.refresh(row)
            return _run(row)

    @staticmethod
    def _claimed(run_id: uuid.UUID, claim: uuid.UUID | None):
        """The run, and (given a claim) only while that claim is current and running."""
        where = [BenchmarkRunRow.id == run_id]
        if claim is not None:
            where += [BenchmarkRunRow.claim_token == claim, BenchmarkRunRow.state == "running"]
        return where

    async def start_run(
        self,
        run_id: uuid.UUID,
        *,
        total: int,
        prompt_version: str,
        knowledge_snapshot: dict,
        claim: uuid.UUID | None = None,
    ) -> None:
        async with self._sessions.begin() as s:
            changed = await s.execute(
                update(BenchmarkRunRow)
                .where(*self._claimed(run_id, claim))
                .values(
                    progress_total=total,
                    progress_done=0,
                    prompt_version=prompt_version,
                    knowledge_snapshot=knowledge_snapshot,
                    heartbeat_at=func.now(),
                )
            )
            if claim is not None and not changed.rowcount:
                raise RunLost()

    async def heartbeat_run(self, run_id: uuid.UUID, claim: uuid.UUID) -> bool:
        """Keep a running run fresh; False when this claim is no longer current."""
        async with self._sessions.begin() as s:
            changed = await s.execute(
                update(BenchmarkRunRow)
                .where(*self._claimed(run_id, claim))
                .values(heartbeat_at=func.now())
            )
            return bool(changed.rowcount)

    async def save_result(
        self,
        run_id: uuid.UUID,
        case_id: uuid.UUID,
        passed: bool | None,
        detail: dict,
        claim: uuid.UUID | None = None,
    ) -> None:
        """Save one case's result; with `claim`, RunLost (nothing written) when that claim
        is no longer current."""
        async with self._sessions.begin() as s:
            changed = await s.execute(
                update(BenchmarkRunRow)
                .where(*self._claimed(run_id, claim))
                .values(progress_done=BenchmarkRunRow.progress_done + 1, heartbeat_at=func.now())
            )
            if claim is not None and not changed.rowcount:
                raise RunLost()
            stmt = insert(BenchmarkResultRow).values(
                run_id=run_id, case_id=case_id, passed=passed, detail=detail
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["run_id", "case_id"],
                set_={"passed": stmt.excluded.passed, "detail": stmt.excluded.detail},
            )
            await s.execute(stmt)

    async def requeue_run(self, run_id: uuid.UUID, claim: uuid.UUID) -> bool:
        """Hand a running run back (its worker is shutting down): queued again, its
        results dropped, the attempt given back, so the next worker starts it at once."""
        async with self._sessions.begin() as s:
            changed = await s.execute(
                update(BenchmarkRunRow)
                .where(*self._claimed(run_id, claim))
                .values(
                    state="queued",
                    claim_token=None,
                    started_at=None,
                    heartbeat_at=None,
                    progress_done=0,
                    attempts=func.greatest(BenchmarkRunRow.attempts - 1, 0),
                )
            )
            if not changed.rowcount:
                return False
            await s.execute(delete(BenchmarkResultRow).where(BenchmarkResultRow.run_id == run_id))
            _audit(s, "worker", "benchmark_run_handed_back", "benchmark_run", run_id)
            return True

    async def finish_run(
        self,
        run_id: uuid.UUID,
        totals: dict,
        state: str = "finished",
        error: str | None = None,
        claim: uuid.UUID | None = None,
    ) -> bool:
        """End a run; its cost is the language-model usage recorded with the purpose
        `benchmark` while it ran (one in-cluster run runs at a time). With `claim`,
        nothing is written (False) when that claim is no longer current."""
        async with self._sessions.begin() as s:
            started = await s.scalar(
                select(BenchmarkRunRow.started_at).where(BenchmarkRunRow.id == run_id)
            )
            cost = None
            if started is not None:
                cost = await s.scalar(
                    select(func.coalesce(func.sum(LlmUsageRow.estimated_cost_usd), 0)).where(
                        LlmUsageRow.purpose == "benchmark",
                        LlmUsageRow.at >= started,
                        LlmUsageRow.at <= func.clock_timestamp(),
                    )
                )
            changed = await s.execute(
                update(BenchmarkRunRow)
                .where(*self._claimed(run_id, claim))
                .values(
                    state=state,
                    totals=totals,
                    finished_at=func.now(),
                    error=error,
                    cost_usd=cost,
                    claim_token=None,
                )
            )
            if not changed.rowcount:
                return False
            _audit(
                s,
                "worker",
                f"benchmark_run_{state}",
                "benchmark_run",
                run_id,
                passed=totals.get("passed"),
                scored=totals.get("scored"),
            )
            return True

    async def record_external_run(
        self,
        *,
        actor: str,
        prompt_version: str,
        knowledge_snapshot: dict,
        proposal_ids: Sequence[str],
        results: Sequence[tuple[uuid.UUID, bool | None, dict]],
        totals: dict,
    ) -> uuid.UUID:
        """A run replayed outside the cluster (e.g. with working-copy prompts)."""
        async with self._sessions.begin() as s:
            row = BenchmarkRunRow(
                id=uuid.uuid4(),
                requested_by=actor,
                trigger="skill",
                mode="external",
                state="finished",
                started_at=func.now(),
                finished_at=func.now(),
                prompt_version=prompt_version[:64],
                proposal_ids=list(proposal_ids),
                knowledge_snapshot=knowledge_snapshot,
                totals=totals,
                progress_done=len(results),
                progress_total=len(results),
            )
            s.add(row)
            await s.flush()
            s.add_all(
                BenchmarkResultRow(run_id=row.id, case_id=cid, passed=passed, detail=detail)
                for cid, passed, detail in results
            )
            _audit(
                s,
                actor,
                "benchmark_run_recorded",
                "benchmark_run",
                row.id,
                mode="external",
                passed=totals.get("passed"),
                scored=totals.get("scored"),
            )
            return row.id

    async def get_run(self, run_id: uuid.UUID) -> BenchmarkRun | None:
        async with self._sessions() as s:
            row = await s.get(BenchmarkRunRow, run_id)
            return _run(row) if row else None

    async def list_runs(self, limit: int = RUN_LIST_LIMIT) -> list[BenchmarkRun]:
        async with self._sessions() as s:
            rows = await s.scalars(
                select(BenchmarkRunRow).order_by(BenchmarkRunRow.created_at.desc()).limit(limit)
            )
            return [_run(r) for r in rows]

    async def runs_created_since(self, since: datetime, trigger: str | None = None) -> int:
        stmt = (
            select(func.count())
            .select_from(BenchmarkRunRow)
            .where(BenchmarkRunRow.created_at >= since)
        )
        if trigger is not None:
            stmt = stmt.where(BenchmarkRunRow.trigger == trigger)
        async with self._sessions() as s:
            return await s.scalar(stmt) or 0

    async def active_run(self) -> BenchmarkRun | None:
        async with self._sessions() as s:
            row = await s.scalar(
                select(BenchmarkRunRow)
                .where(BenchmarkRunRow.state.in_(("queued", "running")))
                .order_by(BenchmarkRunRow.created_at)
                .limit(1)
            )
            return _run(row) if row else None

    async def stale_runs(self, older_than: timedelta) -> list[uuid.UUID]:
        """Queued runs nobody picked up, and running ones whose worker went quiet."""
        async with self._sessions() as s:
            rows = await s.scalars(
                select(BenchmarkRunRow.id).where(
                    BenchmarkRunRow.mode == "in_cluster",
                    or_(
                        (BenchmarkRunRow.state == "queued")
                        & (BenchmarkRunRow.created_at < func.now() - older_than),
                        (BenchmarkRunRow.state == "running")
                        & (BenchmarkRunRow.heartbeat_at < func.now() - older_than),
                    ),
                )
            )
            return list(rows)

    async def results(self, run_id: uuid.UUID) -> dict[uuid.UUID, tuple[bool | None, dict]]:
        async with self._sessions() as s:
            rows = await s.execute(
                select(
                    BenchmarkResultRow.case_id, BenchmarkResultRow.passed, BenchmarkResultRow.detail
                ).where(BenchmarkResultRow.run_id == run_id)
            )
            return {cid: (passed, detail) for cid, passed, detail in rows}

    async def previous_run(self, run: BenchmarkRun) -> BenchmarkRun | None:
        """The baseline this run's delta and regressions compare to: the newest finished
        run before it of what was in effect (in the cluster, no open proposals). What-if
        runs are hypothetical, so they are never a baseline."""
        async with self._sessions() as s:
            row = await s.scalar(
                select(BenchmarkRunRow)
                .where(
                    BenchmarkRunRow.state == "finished",
                    BenchmarkRunRow.mode == "in_cluster",
                    func.jsonb_array_length(BenchmarkRunRow.proposal_ids) == 0,
                    BenchmarkRunRow.created_at < run.created_at,
                    BenchmarkRunRow.id != run.id,
                )
                .order_by(BenchmarkRunRow.created_at.desc())
                .limit(1)
            )
            return _run(row) if row else None

    async def regressions(self, run: BenchmarkRun) -> list[uuid.UUID]:
        previous = await self.previous_run(run)
        if previous is None:
            return []
        before = {cid: passed for cid, (passed, _) in (await self.results(previous.id)).items()}
        now = {cid: passed for cid, (passed, _) in (await self.results(run.id)).items()}
        return regressions(before, now)

    async def latest_results(
        self, case_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, tuple[uuid.UUID, bool | None, dict]]:
        """Per case: the result of the newest finished run that replayed it."""
        if not case_ids:
            return {}
        async with self._sessions() as s:
            rows = await s.execute(
                select(
                    BenchmarkResultRow.case_id,
                    BenchmarkResultRow.run_id,
                    BenchmarkResultRow.passed,
                    BenchmarkResultRow.detail,
                )
                .join(BenchmarkRunRow, BenchmarkRunRow.id == BenchmarkResultRow.run_id)
                .where(
                    BenchmarkResultRow.case_id.in_(list(case_ids)),
                    BenchmarkRunRow.state == "finished",
                )
                .order_by(BenchmarkResultRow.case_id, BenchmarkRunRow.created_at.desc())
                .ext(distinct_on(BenchmarkResultRow.case_id))
            )
            return {cid: (run_id, passed, detail) for cid, run_id, passed, detail in rows}

    async def mark_addressed_by_run(
        self, case_id: uuid.UUID, run_id: uuid.UUID, actor: str
    ) -> None:
        """Only an open case, and only with the newest finished in-cluster run of what is
        in effect (no what-if), in which this case passed and no case fails that passed
        in any earlier such run (a regression is not cleared by running again). Checked
        and changed in one transaction under the case's row lock."""
        async with self._sessions.begin() as s:
            row = await self._locked_case(s, case_id, CaseStatus.OPEN)
            run_row = await s.get(BenchmarkRunRow, run_id)
            if run_row is None:
                raise NotAllowed("No such Benchmark run.")
            run = _run(run_row)
            if run.state != "finished":
                raise NotAllowed("The Benchmark run has not finished.")
            if run.what_if:
                raise NotAllowed(
                    "A what-if run (open proposals or working-copy prompts) cannot mark a case "
                    "addressed; run the Benchmark again once the change is approved or merged."
                )
            newest = await s.scalar(
                select(BenchmarkRunRow.id)
                .where(*_IN_EFFECT)
                .order_by(BenchmarkRunRow.created_at.desc())
                .limit(1)
            )
            if newest != run_id:
                raise NotAllowed(
                    "That is not the newest Benchmark run of what is in effect; use the newest run."
                )
            rows = await s.execute(
                select(BenchmarkResultRow.case_id, BenchmarkResultRow.passed).where(
                    BenchmarkResultRow.run_id == run_id
                )
            )
            results = {cid: passed for cid, passed in rows}
            if case_id not in results:
                raise NotAllowed("The Benchmark run did not replay this case.")
            if results[case_id] is not True:
                raise NotAllowed("The case did not pass in that Benchmark run.")
            failing = [cid for cid, passed in results.items() if passed is False]
            if failing:
                passed_before = await s.scalar(
                    select(func.count())
                    .select_from(BenchmarkResultRow)
                    .join(BenchmarkRunRow, BenchmarkRunRow.id == BenchmarkResultRow.run_id)
                    .where(
                        *_IN_EFFECT,
                        BenchmarkRunRow.created_at < run.created_at,
                        BenchmarkResultRow.case_id.in_(failing),
                        BenchmarkResultRow.passed.is_(True),
                    )
                )
                if passed_before:
                    raise NotAllowed(
                        "That Benchmark run has regressions: a case that passed in an "
                        "earlier run fails in it."
                    )
            self._apply_status(s, row, CaseStatus.ADDRESSED, actor, run_id=run_id)
