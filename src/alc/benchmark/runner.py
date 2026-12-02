"""Replays and scores Feedback Cases, and records a Benchmark run.

`score_cases` is shared by every way of running the Benchmark (the worker, the CLI in a
pod, a developer machine through the skill API). `execute_run` is the in-cluster run:
it claims a run (at most one runs at a time), snapshots the knowledge in effect, replays
every open and addressed case and saves each result as it comes. A replay that fails
(e.g. the provider is unavailable) is recorded as not scored, never as a pass or fail.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta

from alc.adapters.llm import LLMError
from alc.benchmark import harness, prompt_version
from alc.benchmark.knowledge import WhatIfStore, proposal_as_entry
from alc.domain.feedback import CaseResult, Stage, score, summarise
from alc.domain.knowledge import EntryStatus, ProposalStatus
from alc.knowledge import KnowledgeBase
from alc.logging import get_logger

log = get_logger(__name__)

CONCURRENCY = 2  # cases replayed at the same time within one run
HEARTBEAT_STALE = timedelta(minutes=3)


async def score_case(case, *, classifier, model, retriever) -> CaseResult:
    """Replay one case (any object with id, stage, input, expected) and score it."""
    stage = Stage(case.stage)
    try:
        replayed = await harness.replay(
            stage, case.input or {}, classifier=classifier, model=model, retriever=retriever
        )
    except LLMError as exc:
        return CaseResult(case.id, stage, None, {"error": type(exc).__name__})
    scored = score(stage, case.expected or {}, replayed.observed)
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
) -> list[CaseResult]:
    slots = asyncio.Semaphore(concurrency)

    async def one(case) -> CaseResult:
        async with slots:
            result = await score_case(case, classifier=classifier, model=model, retriever=retriever)
        if on_result is not None:
            await on_result(result)
        return result

    return list(await asyncio.gather(*(one(c) for c in cases)))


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
            raise ValueError(f"Knowledge Proposal {pid} is not open.")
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
) -> uuid.UUID | None:
    """Claim and execute one queued run (that run, or the oldest). None if none could be
    claimed (another run is in progress, or it is not queued any more)."""
    run = await feedback.claim_run(run_id, stale_after)
    if run is None:
        return None
    log.info("benchmark_run_started", run_id=str(run.id), trigger=run.trigger)
    try:
        retriever, snapshot = await knowledge_for_run(knowledge_store, embedder, run.proposal_ids)
        cases = await feedback.benchmark_cases()
        await feedback.start_run(
            run.id,
            total=len(cases),
            prompt_version=prompt_version(),
            knowledge_snapshot=snapshot,
        )

        async def save(result: CaseResult) -> None:
            await feedback.save_result(run.id, result.case_id, result.passed, result.detail)

        results = await score_cases(
            cases, classifier=classifier, model=model, retriever=retriever, on_result=save
        )
    except ValueError as exc:
        await feedback.finish_run(run.id, {}, state="failed", error=str(exc)[:120])
        return run.id
    except Exception as exc:
        await feedback.finish_run(run.id, {}, state="failed", error=type(exc).__name__)
        log.error("benchmark_run_failed", run_id=str(run.id), error=type(exc).__name__)
        return run.id
    totals = summarise(results)
    await feedback.finish_run(run.id, totals)
    log.info(
        "benchmark_run_finished",
        run_id=str(run.id),
        passed=totals["passed"],
        scored=totals["scored"],
        errors=totals["errors"],
    )
    return run.id
