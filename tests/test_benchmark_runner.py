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


class _Recording(_Store):
    def __init__(self, beats=True):
        super().__init__()
        self.claim = uuid.uuid4()
        self.beats = beats
        self.calls = []

    async def claim_run(self, run_id, stale_after):
        run = await super().claim_run(run_id, stale_after)
        from dataclasses import replace

        return replace(run, claim=self.claim)

    async def heartbeat_run(self, run_id, claim):
        self.calls.append(("heartbeat", claim))
        return self.beats

    async def save_result(self, run_id, case_id, passed, detail, claim=None):
        self.calls.append(("save", claim))

    async def requeue_run(self, run_id, claim):
        self.calls.append(("requeue", claim))
        return True

    async def finish_run(self, run_id, totals, state="finished", error=None, claim=None):
        self.calls.append(("finish", claim))
        return True


def _slow_model(seconds):
    model = FakeAgentModel()
    model.default = _hints(action="tauschen", requested_date="2026-12-10", quantity=1)
    inner = model.extract

    async def extract(*args, **kwargs):
        await asyncio.sleep(seconds)
        return await inner(*args, **kwargs)

    model.extract = extract
    return model


async def test_a_long_case_keeps_the_run_fresh_and_every_write_carries_the_claim():
    store = _Recording()
    await execute_run(
        None, feedback=store, knowledge_store=_Knowledge(), embedder=FakeEmbedder(),
        classifier=None, model=_slow_model(0.25), pause=0, heartbeat_every=0.05,
    )  # fmt: skip
    kinds = [k for k, _ in store.calls]
    assert kinds.count("heartbeat") >= 2 and kinds[-2:] == ["save", "finish"]
    assert {c for _, c in store.calls} == {store.claim}


async def test_a_run_whose_claim_was_taken_over_stops_without_writing():
    store = _Recording(beats=False)
    await execute_run(
        None, feedback=store, knowledge_store=_Knowledge(), embedder=FakeEmbedder(),
        classifier=None, model=_slow_model(0.5), pause=0, heartbeat_every=0.05,
    )  # fmt: skip
    await asyncio.sleep(0.6)
    assert [k for k, _ in store.calls] == ["heartbeat"]


async def test_a_run_cancelled_at_shutdown_goes_back_to_queued():
    store = _Recording()
    running = execute_run(
        None, feedback=store, knowledge_store=_Knowledge(), embedder=FakeEmbedder(),
        classifier=None, model=_slow_model(10), pause=0,
    )  # fmt: skip
    task = asyncio.create_task(running)
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert store.calls == [("requeue", store.claim)]


async def test_a_deferred_run_keeps_its_message_and_a_finished_one_is_acked():
    from alc.jobs import BENCHMARK_SUBJECT, Jobs

    events = []

    class Msg:
        subject = BENCHMARK_SUBJECT
        data = str(uuid.uuid4()).encode()

        async def in_progress(self):
            pass

        async def ack(self):
            events.append("ack")

        async def nak(self, delay=None):
            events.append(("nak", delay))

    class Runs:
        state = "queued"

        async def get_run(self, run_id):
            return SimpleNamespace(state=self.state)

    async def busy(run_id):
        return None

    runs = Runs()
    jobs = Jobs(builder=None, feedback=runs, execute_run=busy)
    await jobs.settle(Msg(), defer_seconds=7)
    runs.state = "finished"  # nothing left to do for this message
    await jobs.settle(Msg(), defer_seconds=7)
    assert events == [("nak", 7), "ack"]


# --- job failures show on the OpenAI status ---------------------------------------------------


async def test_a_benchmark_call_the_provider_refuses_shows_openai_degraded():
    from alc.adapters.llm import LLMUnavailable
    from alc.status import components as c
    from tests.fakes import FakeStatusStore

    status = FakeStatusStore()
    model = FakeAgentModel()
    model.fail = LLMUnavailable("RateLimitError", status=429)
    results = await score_cases(
        [_case()], classifier=None, model=model, retriever=None, pause=0, status=status
    )
    assert results[0].passed is None
    row = status.last(c.OPENAI)
    assert row["state"] == "degraded" and not row["ok"] and "Benchmark" in row["detail"]
    assert "RateLimitError" in row["detail"]


async def test_a_pseudonymisation_call_the_provider_refuses_shows_openai_degraded():
    from alc.adapters.llm import LLMUnavailable
    from alc.feedback import CaseBuilder
    from alc.status import components as c
    from tests.fakes import FakeStatusStore

    class Feedback:
        released = False

        async def claim_pending(self, case_id, ttl):
            return {"id": case_id, "attempts": 1, "inbound_mail_id": None}

        async def release_pending(self, case_id, refund=False):
            self.released = True

    class Builder(CaseBuilder):
        async def _process(self, claim):
            raise LLMUnavailable("APITimeoutError")

    status = FakeStatusStore()
    builder = Builder(
        feedback=Feedback(), mails=None, conversations=None, directory=None, knowledge=None,
        spans=None, prompt_version="p", status=status,
    )  # fmt: skip
    assert await builder.process(uuid.uuid4()) == "retry"
    row = status.last(c.OPENAI)
    assert row["state"] == "degraded" and "pseudonymis" in row["detail"]


async def test_the_dry_run_store_keeps_a_final_draft_like_the_live_store():
    """A replay must not write fields the live store (and trigger 0016) refuses."""
    import dataclasses

    import pytest as _pytest

    from alc.benchmark.harness import DryRunStore
    from alc.db.conversations import DraftIsFinal
    from alc.domain.orders import DraftState, OrderDraft

    names = {f.name for f in dataclasses.fields(OrderDraft)}
    base = {
        f.name: None
        for f in dataclasses.fields(OrderDraft)
        if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
    }
    draft = OrderDraft(**{**base, "id": 1, "conversation_id": 1, "state": DraftState.CONFIRMED})
    store = DryRunStore(draft)
    with _pytest.raises(DraftIsFinal):
        await store.update_draft(draft.id, quantity=5)
    await store.update_draft(draft.id, awaiting_since=None)  # allowed, as live
    assert "quantity" in names
