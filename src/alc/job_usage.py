"""Language-model usage of the worker's background jobs (alc.jobs).

A Benchmark replay and the model pass of Feedback Case pseudonymisation go through the
same adapters, budget guard and usage recording as mail handling (alc.llm_usage), but
are recorded under their own purpose, so the Agent page's cost by purpose shows them
apart and a Benchmark run's cost can be read back from `llm_usage`. `PurposeMeter` wraps
the worker's LlmMeter and puts the job's purpose on every guard and record, whatever
step the adapter thinks it is serving.
"""

from __future__ import annotations

from enum import StrEnum


class JobPurpose(StrEnum):
    BENCHMARK = "benchmark"
    PSEUDONYMISATION = "pseudonymisation"


# Plain words for the Agent page's "cost by purpose" (keys are the stored values).
JOB_PURPOSE_NAMES = {
    JobPurpose.BENCHMARK.value: "Benchmark runs",
    JobPurpose.PSEUDONYMISATION.value: "Pseudonymising Feedback Cases",
}


class PurposeMeter:
    """An alc.llm_usage.LlmMeter that guards and records under one fixed purpose."""

    def __init__(self, inner, purpose: JobPurpose) -> None:
        self.inner = inner
        self.purpose = purpose

    async def guard(self, purpose) -> None:
        await self.inner.guard(self.purpose)

    async def record(self, purpose, model: str, **values) -> None:
        await self.inner.record(self.purpose, model, **values)

    def __getattr__(self, name: str):
        return getattr(self.inner, name)
