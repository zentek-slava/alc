"""A Benchmark run survives one case that cannot be replayed: that case is not scored
(with the error's class only), the others are; work stops with the run; nothing but a
fixed code or a class name is stored as a run's error. All data is invented."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from alc.benchmark import harness
from alc.benchmark.runner import execute_run, score_case, score_cases
from alc.domain.feedback import BenchmarkRun, Stage
from tests.fakes import FakeAgentModel, FakeEmbedder
from tests.test_feedback import CASE_INPUT, _hints


def _case(stage="details", case_input=None, expected=None):
    return SimpleNamespace(
        id=uuid.uuid4(),
        stage=stage,
        input=case_input if case_input is not None else CASE_INPUT,
        expected=expected or {"fields": {"quantity": 1}},
    )


async def test_any_replay_error_is_not_scored_with_its_class_only():
    model = FakeAgentModel()
    model.fail = RuntimeError("Herr Quandtmeier, Ahornweg 3")  # invented content
    result = await score_case(_case(), classifier=None, model=model, retriever=None)
    assert result.passed is None and result.detail == {"error": "RuntimeError"}


async def test_an_extraction_case_without_text_to_read_is_scored():
    case_input = {"mail": {"subject": "AW: x", "body": "", "received_at": "2026-12-01T08:00:00Z"}}
    replayed = await harness.replay(
        Stage.EXTRACTION, case_input, classifier=None, model=FakeAgentModel(), retriever=None
    )
    assert replayed.observed["fields"]["action"] is None and replayed.observed["asks"] is True


async def test_one_broken_case_does_not_fail_the_others():
    model = FakeAgentModel()
    model.default = _hints(action="tauschen", requested_date="2026-12-10", quantity=1)
    broken = _case(case_input={"mail": 5})  # not a mail at all
    results = await score_cases(
        [_case(), broken, _case()], classifier=None, model=model, retriever=None, pause=0
    )
    assert [r.passed for r in results] == [True, None, True]
    assert results[1].detail.keys() == {"error"}


async def test_siblings_stop_when_saving_a_result_fails():
    model = FakeAgentModel()
    model.default = _hints(action="tauschen", requested_date="2026-12-10", quantity=1)
    slow_extract = model.extract
    order = []

    async def extract(subject, body_text, received_at, knowledge=None):
        if order:  # the second case is slow
            await asyncio.sleep(0.2)
        order.append("extract")
        return await slow_extract(subject, body_text, received_at, knowledge)

    model.extract = extract
    saved = []

    async def on_result(result):
        if not saved:
            saved.append(result.case_id)
            raise RuntimeError("run lost")
        saved.append(result.case_id)

    with pytest.raises(RuntimeError, match="run lost"):
        await score_cases(
            [_case(), _case()], classifier=None, model=model, retriever=None,
            on_result=on_result, concurrency=2, pause=0,
        )  # fmt: skip
    await asyncio.sleep(0.4)
    assert len(saved) == 1  # the slow sibling was cancelled, it saved nothing


class _Store:
    def __init__(self, proposals=()):
        self.finished = None
        self.proposals = list(proposals)

    async def claim_run(self, run_id, stale_after):
        return BenchmarkRun(
            uuid.uuid4(),
            datetime.now(UTC),
            "admin",
            "ui",
            "in_cluster",
            "running",
            proposal_ids=self.proposals,
        )

    async def benchmark_cases(self):
        return [_case()]

    async def start_run(self, run_id, **kw):
        pass

    async def heartbeat_run(self, run_id, claim):
        return True

    async def save_result(self, run_id, case_id, passed, detail, claim=None):
        pass

    async def finish_run(self, run_id, totals, state="finished", error=None, claim=None):
        self.finished = (state, error)
        return True


class _Knowledge:
    async def list_entries(self, q, status):
        return []

    async def get_proposal(self, pid):
        return None


async def test_a_failed_run_stores_a_code_not_an_error_text():
    store = _Store(proposals=[str(uuid.uuid4())])
    await execute_run(
        None, feedback=store, knowledge_store=_Knowledge(), embedder=FakeEmbedder(),
        classifier=None, model=FakeAgentModel(), pause=0,
    )  # fmt: skip
    assert store.finished == ("failed", "proposal_not_open")

    class Broken(_Knowledge):
        async def list_entries(self, q, status):
            raise ValueError("Frau Quandtmeier")  # invented content

    store = _Store()
    await execute_run(
        None, feedback=store, knowledge_store=Broken(), embedder=FakeEmbedder(),
        classifier=None, model=FakeAgentModel(), pause=0,
    )  # fmt: skip
    assert store.finished == ("failed", "ValueError")
