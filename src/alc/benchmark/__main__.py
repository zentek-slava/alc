"""The Benchmark from the command line.

In a pod (database access, the deployment's model key):

    python -m alc.benchmark run [--with-proposals ID,ID]

On a developer machine, through the skill API (ALC_URL or --api, SKILL_API_TOKEN and
OPENAI_* in the environment; never on the command line):

    python -m alc.benchmark cases --api URL            # open cases: ids and stages
    python -m alc.benchmark queue --api URL [--with-proposals ID,ID]
        # an in-cluster run of what is in effect (or what-if), waited for
    python -m alc.benchmark run --api URL [--with-proposals ID,ID]
        # replays here, with the working copy's prompts and code and this machine's
        # model key, and records the result as a what-if run (trigger "skill")

Output is counts, percentages and case ids only; no case content is printed.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
import uuid
from types import SimpleNamespace

import httpx

from alc.adapters import url_problem
from alc.benchmark import prompt_version

TIMEOUT = 30.0
WAIT_SECONDS = 1800
POLL_SECONDS = 3


def _ids(raw: str | None) -> list[str]:
    out = []
    for part in (raw or "").split(","):
        if part.strip():
            out.append(str(uuid.UUID(part.strip())))
    return out


def _summary(run: dict) -> str:
    t = run.get("totals") or {}
    lines = [
        f"run {run['id']} ({run.get('mode')}, trigger {run.get('trigger')}"
        f"{', what-if' if run.get('what_if') else ''}): {run.get('state')}",
    ]
    if run.get("state") == "failed":
        lines.append(f"  failed: {run.get('error') or 'unknown'}")
        return "\n".join(lines)
    if run.get("state") == "stopped":
        lines.append(
            f"  stopped: the daily language-model budget was reached; "
            f"{t.get('not_replayed', 0)} case(s) not replayed"
        )
    score = t.get("score")
    lines.append(
        f"  passed {t.get('passed', 0)} of {t.get('scored', 0)}"
        + (f" ({round(score * 100)} %)" if score is not None else "")
        + (f", {t['errors']} not scored" if t.get("errors") else "")
    )
    for stage, s in sorted((t.get("per_stage") or {}).items()):
        lines.append(f"  {stage}: {s['passed']} of {s['scored']}")
    before = run.get("previous_totals")
    if before:
        lines.append(
            f"  baseline {run.get('previous_run_id')}: passed {before.get('passed', 0)} "
            f"of {before.get('scored', 0)}"
        )
    regressed = run.get("regressions") or []
    lines.append(f"  regressions: {', '.join(regressed) if regressed else 'none'}")
    failing = [r["case_id"] for r in run.get("results") or [] if r.get("passed") is False]
    passing = [r["case_id"] for r in run.get("results") or [] if r.get("passed") is True]
    lines.append(f"  passing: {', '.join(passing) or 'none'}")
    lines.append(f"  failing: {', '.join(failing) or 'none'}")
    return "\n".join(lines)


# --- in a pod -------------------------------------------------------------------------------


async def run_in_pod(proposal_ids: list[str]) -> int:
    from alc.benchmark.runner import execute_run
    from alc.config import get_settings
    from alc.db.feedback import SqlFeedbackStore
    from alc.db.knowledge import SqlKnowledgeStore
    from alc.db.session import make_engine, make_sessionmaker
    from alc.jobs import benchmark_adapters, job_meter

    settings = get_settings()
    engine = make_engine(settings.database_url)
    try:
        sessions = make_sessionmaker(engine)
        # Behind the daily budget and recorded as `benchmark`, as in the worker.
        bench = benchmark_adapters(settings, job_meter(sessions, settings))
        feedback = SqlFeedbackStore(sessions)
        run_id = await feedback.create_run(trigger="cli", actor="cli", proposal_ids=proposal_ids)
        done = await execute_run(
            run_id,
            feedback=feedback,
            knowledge_store=SqlKnowledgeStore(sessions),
            embedder=bench.embedder,
            classifier=bench.classifier,
            model=bench.model,
        )
        if done is None:
            print(f"run {run_id} queued: another run is in progress; a worker takes it over.")
            return 0
        run = await feedback.get_run(run_id)
        previous = await feedback.previous_run(run)
        regressed = await feedback.regressions(run) if previous else []
        results = await feedback.results(run_id)
        print(
            _summary(
                {
                    "id": str(run.id),
                    "mode": run.mode,
                    "trigger": run.trigger,
                    "what_if": run.what_if,
                    "state": run.state,
                    "error": run.error,
                    "totals": run.totals,
                    "previous_run_id": str(previous.id) if previous else None,
                    "previous_totals": previous.totals if previous else None,
                    "regressions": [str(c) for c in regressed],
                    "results": [{"case_id": str(c), "passed": p} for c, (p, _) in results.items()],
                }
            )
        )
        return 0 if run.state == "finished" else 1
    finally:
        await engine.dispose()


# --- through the skill API ------------------------------------------------------------------


def _client(api: str) -> httpx.AsyncClient:
    """The token goes only to https, or plain http on this host (checklist B6), and a
    redirect is never followed: a 3xx answer is an error."""
    token = os.environ.get("SKILL_API_TOKEN", "")
    if not token:
        raise SystemExit("SKILL_API_TOKEN is not set (see `make skill-env`).")
    problem = url_problem(api)
    if problem:
        raise SystemExit(f"--api / ALC_URL refused: {problem} (or http to localhost).")
    return httpx.AsyncClient(
        base_url=api.rstrip("/"),
        headers={"Authorization": f"Bearer {token}"},
        timeout=TIMEOUT,
        follow_redirects=False,
    )


async def _get(client: httpx.AsyncClient, path: str) -> dict:
    r = await client.get(path)
    if r.status_code >= 300:
        raise SystemExit(f"GET {path}: HTTP {r.status_code} {r.text[:200]}")
    return r.json()


async def list_cases(api: str) -> int:
    async with _client(api) as client:
        cases = (await _get(client, "/api/feedback/cases?status=open"))["cases"]
    for c in cases:
        latest = c.get("latest_result") or {}
        state = {True: "passes", False: "fails", None: "not run"}.get(latest.get("passed"))
        print(f"{c['id']}  {c['stage']:<22} {c['what_wrong']:<20} latest: {state}")
    print(f"{len(cases)} open case(s)")
    return 0


async def queue_run(api: str, proposal_ids: list[str]) -> int:
    async with _client(api) as client:
        r = await client.post("/api/benchmark/runs", json={"proposal_ids": proposal_ids})
        if r.status_code != 202:
            raise SystemExit(f"POST /api/benchmark/runs: HTTP {r.status_code} {r.text[:200]}")
        run_id = r.json()["id"]
        print(f"run {run_id} queued; waiting for a worker…", file=sys.stderr)
        deadline = time.monotonic() + WAIT_SECONDS
        while True:
            run = await _get(client, f"/api/benchmark/runs/{run_id}")
            if run["state"] in ("finished", "stopped", "failed"):
                break
            if time.monotonic() > deadline:
                raise SystemExit(f"run {run_id} did not finish in time; check the Feedback page.")
            await asyncio.sleep(POLL_SECONDS)
    print(_summary(run))
    return 0 if run["state"] == "finished" else 1


async def run_locally(api: str, proposal_ids: list[str]) -> int:
    from alc.adapters.embeddings import OpenAIEmbedder
    from alc.adapters.llm import OpenAIAgentModel, OpenAIClassifier
    from alc.benchmark.knowledge import (
        InMemoryKnowledgeStore,
        WhatIfStore,
        entry_from_dict,
        proposal_as_entry,
    )
    from alc.benchmark.runner import NullStatus, score_cases
    from alc.config import Settings
    from alc.domain.feedback import summarise
    from alc.knowledge import KnowledgeBase

    settings = Settings()
    model = OpenAIAgentModel.from_settings(settings)
    if model.not_configured_reason == "not configured":
        raise SystemExit("OPENAI_API_KEY is not set; the local run needs this machine's key.")
    if not model.configured:
        raise SystemExit(f"OPENAI_BASE_URL refused: {model.not_configured_reason}.")
    classifier = OpenAIClassifier.from_settings(settings)
    embedder = OpenAIEmbedder.from_settings(settings)

    async with _client(api) as client:
        cases = []
        for status in ("open", "addressed"):
            cases += (await _get(client, f"/api/feedback/cases?status={status}"))["cases"]
        cases = [c for c in cases if c["stage"] != "other" and c["input"] is not None]
        if not cases:
            raise SystemExit("No Feedback Case to replay.")
        entries = [
            entry_from_dict(e)
            for e in (await _get(client, "/api/knowledge/entries?status=active"))["entries"]
        ]
        open_proposals = {
            p["id"]: p for p in (await _get(client, "/api/knowledge/proposals"))["proposals"]
        }
        missing = [p for p in proposal_ids if p not in open_proposals]
        if missing:
            raise SystemExit(f"Not open Knowledge Proposals: {', '.join(missing)}")

        store = InMemoryKnowledgeStore(entries, embedder)
        if proposal_ids:
            store = WhatIfStore(
                store, [proposal_as_entry(open_proposals[p]) for p in proposal_ids], embedder
            )
        retriever = KnowledgeBase(store=store, embedder=embedder, status=NullStatus())
        replay = [
            SimpleNamespace(id=c["id"], stage=c["stage"], input=c["input"], expected=c["expected"])
            for c in cases
        ]
        print(f"replaying {len(replay)} case(s) locally…", file=sys.stderr)
        # This machine's key: not metered by the cluster's budget (nothing is recorded).
        results = await score_cases(replay, classifier=classifier, model=model, retriever=retriever)
        version = prompt_version()
        r = await client.post(
            "/api/benchmark/runs",
            json={
                "prompt_version": version,
                "proposal_ids": proposal_ids,
                "knowledge_snapshot": {
                    "entries": [{"id": str(e.id), "version": e.version} for e in entries],
                    "proposals": proposal_ids,
                    "working_copy": True,
                },
                "results": [
                    {"case_id": str(x.case_id), "passed": x.passed, "detail": x.detail}
                    for x in results
                ],
            },
        )
        if r.status_code != 201:
            raise SystemExit(f"POST /api/benchmark/runs: HTTP {r.status_code} {r.text[:200]}")
        run = r.json()
    totals = summarise(results)
    print(_summary(run))
    return 0 if totals["scored"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m alc.benchmark", description=__doc__.split("\n")[0]
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("run", "replay every open and addressed case and record the run"),
        ("queue", "queue an in-cluster run through the skill API and wait for it"),
        ("cases", "list the open Feedback Cases (ids and stages)"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--api", default=os.environ.get("ALC_URL") if name != "run" else None)
        if name != "cases":
            p.add_argument("--with-proposals", default="", metavar="ID,ID")
    args = parser.parse_args(argv)
    proposals = _ids(getattr(args, "with_proposals", ""))
    if args.command == "run":
        if args.api:
            return asyncio.run(run_locally(args.api, proposals))
        return asyncio.run(run_in_pod(proposals))
    if not args.api:
        parser.error("--api URL (or ALC_URL) is required")
    if args.command == "queue":
        return asyncio.run(queue_run(args.api, proposals))
    return asyncio.run(list_cases(args.api))


if __name__ == "__main__":
    sys.exit(main())
