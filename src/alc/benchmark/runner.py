"""Replays and scores Feedback Cases, and records a Benchmark run.

`score_cases` is shared by every way of running the Benchmark (the worker, the CLI in a
pod, a developer machine through the skill API). `execute_run` is the in-cluster run:
it claims a run (at most one runs at a time), snapshots the knowledge in effect, replays
every open and addressed case and saves each result as it comes. A replay that fails
(the provider is unavailable, or the case cannot be replayed by the current code) is
recorded as not scored with the error's class name, never as a pass or fail, and the run
goes on. A run's own error is a fixed code or a class name, never an exception's text.

Model calls go through the worker's budget guard and are recorded in `llm_usage` with
the purpose `benchmark` (alc.llm_usage.Purpose; alc.jobs). A run that reaches the daily budget stops
cleanly: the cases replayed so far keep their results, the rest are not replayed (no
result row, so nothing is half-scored), and the run ends as `stopped` with the reason
`daily_budget`; a stopped run is never a baseline. At most CONCURRENCY cases are
replayed at once and each one is followed by a short pause, so a run never starves the
worker's mail handling.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta

from alc.adapters.llm import LLMError, LLMUnavailable
from alc.benchmark import harness, prompt_version
from alc.benchmark.knowledge import WhatIfStore, proposal_as_entry
from alc.domain.feedback import CaseResult, RunLost, Stage, score, summarise
from alc.domain.knowledge import EntryStatus, ProposalStatus
from alc.knowledge import KnowledgeBase
from alc.llm_usage import BudgetExceeded
from alc.logging import get_logger
from alc.status import components as c

log = get_logger(__name__)

CONCURRENCY = 2  # cases replayed at the same time within one run
PAUSE_SECONDS = 0.5  # after each case, so the worker's mail loop gets its turn
BUDGET_STOP = "daily_budget"


class BudgetReached(Exception):
    """The daily language-model budget stopped the run; `results` were scored before."""

    def __init__(self, results: list[CaseResult], not_replayed: int) -> None:
        super().__init__(BUDGET_STOP)
        self.results = results
        self.not_replayed = not_replayed


HEARTBEAT_STALE = timedelta(minutes=3)
HEARTBEAT_EVERY_SECONDS = 30.0  # well inside HEARTBEAT_STALE


async def report_model_failure(status, what: str, exc: Exception) -> None:
    """A job's model call the provider refused shows on the OpenAI status (degraded), as
    the worker's own failed calls do. Best effort: the status row is informational."""
    if status is None:
        return
    try:
        await status.report(
            c.OPENAI, c.SINGLETON, "degraded", f"Last {what} call failed ({exc})", ok=False
        )
    except Exception as report_exc:
        log.warning("status_report_failed", error=type(report_exc).__name__)


async def score_case(case, *, classifier, model, retriever, status=None) -> CaseResult:
    """Replay one case (any object with id, stage, input, expected) and score it.

    Any failure of the replay (the provider, or a case the current code cannot replay)
    makes this case not scored, with the error's class name only; the daily budget
    (BudgetExceeded) and cancellation stop the run instead."""
    stage = Stage(case.stage)
    try:
        replayed = await harness.replay(
            stage, case.input or {}, classifier=classifier, model=model, retriever=retriever
        )
        scored = score(stage, case.expected or {}, replayed.observed)
    except BudgetExceeded:
        raise
    except Exception as exc:
        if isinstance(exc, LLMUnavailable):
            await report_model_failure(status, "Benchmark", exc)
        elif not isinstance(exc, LLMError):
            log.warning("benchmark_case_failed", case_id=str(case.id), error=type(exc).__name__)
        return CaseResult(case.id, stage, None, {"error": type(exc).__name__})
    detail = {
        "fields": scored.detail,
        "observed": replayed.observed,
        "knowledge": replayed.knowledge,
        "calls": replayed.calls,
    }
    return CaseResult(case.id, stage, scored.passed, detail)


async def score_cases(
    cases: Sequence,
    *,
    classifier,
    model,
    retriever,
    on_result: Callable[[CaseResult], Awaitable[None]] | None = None,
    concurrency: int = CONCURRENCY,
    pause: float = PAUSE_SECONDS,
    status=None,
) -> list[CaseResult]:
    """Replay and score `cases`. Raises BudgetReached (with the results so far) once the
    daily budget refuses a call; cases not started by then are not replayed."""
    slots = asyncio.Semaphore(concurrency)
    stopped = asyncio.Event()

    async def one(case) -> CaseResult | None:
        async with slots:
            if stopped.is_set():
                return None
            try:
                result = await score_case(
                    case, classifier=classifier, model=model, retriever=retriever, status=status
                )
            except BudgetExceeded:
                stopped.set()
                return None
            if on_result is not None:
                await on_result(result)
            await asyncio.sleep(pause)
        return result

    # If one task fails (saving a result, e.g. because the run was lost), the others are
    # cancelled before the error propagates: nothing of the run is written after it.
    tasks = [asyncio.ensure_future(one(c)) for c in cases]
    try:
        if tasks:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
    finally:
        pending = [t for t in tasks if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.wait(pending)
    for t in tasks:
        if not t.cancelled() and t.exception() is not None:
            raise t.exception()
    results = [r for r in (t.result() for t in tasks) if r is not None]
    if stopped.is_set():
        raise BudgetReached(results, len(cases) - len(results))
    return results


class ProposalNotOpen(Exception):
    """A what-if run names a Knowledge Proposal that is no longer open."""


class NullStatus:
    async def report(self, *args, **kwargs) -> None:
        return None


async def knowledge_for_run(knowledge_store, embedder, proposal_ids: Sequence[str]):
    """The retriever for a run and its knowledge snapshot (ids and versions only)."""
    entries = await knowledge_store.list_entries("", EntryStatus.ACTIVE)
    proposals = []
    for pid in proposal_ids:
        p = await knowledge_store.get_proposal(uuid.UUID(str(pid)))
        if p is None or p.status is not ProposalStatus.OPEN:
            raise ProposalNotOpen(str(pid))
        proposals.append(p)
    store = knowledge_store
    if proposals:
        store = WhatIfStore(knowledge_store, [proposal_as_entry(p) for p in proposals], embedder)
    retriever = KnowledgeBase(store=store, embedder=embedder, status=NullStatus())
    snapshot = {
        "entries": [{"id": str(e.id), "version": e.version} for e in entries],
        "proposals": [str(p.id) for p in proposals],
    }
    return retriever, snapshot


async def execute_run(
    run_id: uuid.UUID | None,
    *,
    feedback,  # alc.db.feedback.SqlFeedbackStore
    knowledge_store,  # alc.db.knowledge.SqlKnowledgeStore
    embedder,
    classifier,
    model,
    stale_after: timedelta = HEARTBEAT_STALE,
    pause: float = PAUSE_SECONDS,
    heartbeat_every: float = HEARTBEAT_EVERY_SECONDS,
    status=None,
) -> uuid.UUID | None:
    """Claim and execute one queued run (that run, or the oldest). None if none could be
    claimed (another run is in progress, or it is not queued any more).

    While it runs, a heartbeat keeps the claim fresh independently of how long one case
    takes. Every write carries the claim: once another worker took the run over, this
    one stops without writing anything more (RunLost). Cancelled (the worker is shutting
    down), the run goes back to `queued` with its attempt given back, so the message
    handed back on the queue starts it again at once."""
    run = await feedback.claim_run(run_id, stale_after)
    if run is None:
        return None
    log.info("benchmark_run_started", run_id=str(run.id), trigger=run.trigger)
    work = asyncio.ensure_future(
        _replay_run(
            run,
            feedback=feedback,
            knowledge_store=knowledge_store,
            embedder=embedder,
            classifier=classifier,
            model=model,
            pause=pause,
            status=status,
        )
    )
    beat = asyncio.ensure_future(_keep_claim(feedback, run, heartbeat_every))
    try:
        done, _ = await asyncio.wait({work, beat}, return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        for task in (work, beat):
            task.cancel()
        await asyncio.wait({work, beat})
        try:
            await asyncio.shield(feedback.requeue_run(run.id, run.claim))
            log.info("benchmark_run_handed_back", run_id=str(run.id))
        except Exception as exc:  # the sweep takes it over once its heartbeat is stale
            log.warning("benchmark_run_hand_back_failed", error=type(exc).__name__)
        raise
    beat.cancel()
    await asyncio.wait({beat})
    if work not in done:  # the claim is no longer current: stop, write nothing more
        work.cancel()
        await asyncio.wait({work})
        log.warning("benchmark_run_lost", run_id=str(run.id))
        return run.id
    try:
        work.result()
    except RunLost:
        log.warning("benchmark_run_lost", run_id=str(run.id))
    return run.id


async def _keep_claim(feedback, run, every: float) -> None:
    """Returns once the run's claim is no longer current."""
    while True:
        await asyncio.sleep(every)
        try:
            if not await feedback.heartbeat_run(run.id, run.claim):
                return
        except Exception as exc:  # a database blip: try again at the next beat
            log.warning("benchmark_heartbeat_failed", error=type(exc).__name__)


async def _replay_run(
    run, *, feedback, knowledge_store, embedder, classifier, model, pause, status=None
):
    claim = run.claim
    try:
        retriever, snapshot = await knowledge_for_run(knowledge_store, embedder, run.proposal_ids)
        cases = await feedback.benchmark_cases()
        await feedback.start_run(
            run.id,
            total=len(cases),
            prompt_version=prompt_version(),
            knowledge_snapshot=snapshot,
            claim=claim,
        )

        async def save(result: CaseResult) -> None:
            await feedback.save_result(
                run.id, result.case_id, result.passed, result.detail, claim=claim
            )

        results = await score_cases(
            cases,
            classifier=classifier,
            model=model,
            retriever=retriever,
            on_result=save,
            pause=pause,
            status=status,
        )
    except RunLost:
        raise
    except BudgetReached as stop:
        totals = {**summarise(stop.results), "not_replayed": stop.not_replayed}
        await feedback.finish_run(run.id, totals, state="stopped", error=BUDGET_STOP, claim=claim)
        log.info(
            "benchmark_run_stopped",
            run_id=str(run.id),
            reason=BUDGET_STOP,
            scored=totals["scored"],
            not_replayed=stop.not_replayed,
        )
        return
    except ProposalNotOpen:
        await feedback.finish_run(
            run.id, {}, state="failed", error="proposal_not_open", claim=claim
        )
        return
    except Exception as exc:
        await feedback.finish_run(run.id, {}, state="failed", error=type(exc).__name__, claim=claim)
        log.error("benchmark_run_failed", run_id=str(run.id), error=type(exc).__name__)
        return
    totals = summarise(results)
    await feedback.finish_run(run.id, totals, claim=claim)
    log.info(
        "benchmark_run_finished",
        run_id=str(run.id),
        passed=totals["passed"],
        scored=totals["scored"],
        errors=totals["errors"],
    )
