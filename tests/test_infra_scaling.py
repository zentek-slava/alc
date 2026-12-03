"""The worker's scaling configuration in the Helm chart, with the default and demo values."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from alc import queue

ROOT = Path(__file__).parents[1]
CHART = ROOT / "infra/helm/alc"

needs_helm = pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed")


def _render(*extra: str) -> list[dict]:
    out = subprocess.run(  # noqa: S603 - fixed arguments
        ["helm", "template", "alc", str(CHART), "--namespace", "alc", *extra],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


@pytest.fixture(scope="module")
def default() -> list[dict]:
    if shutil.which("helm") is None:
        pytest.skip("helm not installed")
    return _render()


@pytest.fixture(scope="module")
def demo() -> list[dict]:
    if shutil.which("helm") is None:
        pytest.skip("helm not installed")
    return _render("-f", str(CHART / "values.demo.yaml"))


def _one(docs, kind, name):
    (doc,) = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    return doc


def _env(docs, component) -> dict:
    deployment = _one(docs, "Deployment", f"alc-{component}")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e.get("value") for e in container["env"]}


@needs_helm
def test_default_floor_is_two_and_ceiling_six(default):
    spec = _one(default, "ScaledObject", "alc-worker")["spec"]
    assert (spec["minReplicaCount"], spec["maxReplicaCount"]) == (2, 6)
    assert spec["cooldownPeriod"] == 120 and spec["pollingInterval"] == 10
    trigger, _jobs = spec["triggers"]
    assert trigger["metadata"]["lagThreshold"] == "5"


@needs_helm
def test_demo_values_scale_to_zero_and_back_quickly(demo):
    spec = _one(demo, "ScaledObject", "alc-worker")["spec"]
    assert (spec["minReplicaCount"], spec["maxReplicaCount"]) == (0, 6)
    assert spec["cooldownPeriod"] == 60
    behavior = spec["advanced"]["horizontalPodAutoscalerConfig"]["behavior"]
    assert behavior["scaleDown"]["stabilizationWindowSeconds"] <= 60


@needs_helm
def test_scale_down_stabilization_is_a_value(default):
    spec = _one(default, "ScaledObject", "alc-worker")["spec"]
    behavior = spec["advanced"]["horizontalPodAutoscalerConfig"]["behavior"]
    assert behavior["scaleDown"]["stabilizationWindowSeconds"] == 300  # the HPA default


@needs_helm
def test_the_web_shows_the_floor_and_ceiling_the_scaler_uses(default, demo):
    assert (
        _env(default, "web")["WORKER_MIN_REPLICAS"],
        _env(default, "web")["WORKER_MAX_REPLICAS"],
    ) == ("2", "6")
    assert _env(demo, "web")["WORKER_MIN_REPLICAS"] == "0"


@needs_helm
def test_the_stand_in_pause_is_configured_for_the_worker(default):
    env = _env(default, "worker")
    assert (env["BURST_STAND_IN_MIN_SECONDS"], env["BURST_STAND_IN_MAX_SECONDS"]) == ("2", "4")


@needs_helm
def test_worker_gets_time_to_hand_back_its_message_on_scale_down(default):
    pod = _one(default, "Deployment", "alc-worker")["spec"]["template"]["spec"]
    grace = pod["terminationGracePeriodSeconds"]
    assert grace >= queue.WORKER_TERMINATION_GRACE_SECONDS
    assert grace >= queue.SHUTDOWN_GRACE_SECONDS + queue.DRAIN_TIMEOUT_SECONDS + 10


@needs_helm
@pytest.mark.parametrize("values", ["default", "demo"])
def test_no_disruption_budget_holds_the_workers(values, request):
    docs = request.getfixturevalue(values)
    for pdb in [d for d in docs if d["kind"] == "PodDisruptionBudget"]:
        labels = pdb["spec"]["selector"].get("matchLabels", {})
        assert labels.get("app.kubernetes.io/component") != "worker"
        assert labels.get("app.kubernetes.io/component"), "a PDB must select one component"
    worker = _one(docs, "Deployment", "alc-worker")["spec"]
    assert "replicas" not in worker  # KEDA owns the count


def test_demo_values_are_documented_for_the_demo():
    text = (CHART / "values.demo.yaml").read_text()
    assert "docs/demo-script.md" in text
    assert "minReplicas: 0" in text


def test_the_worker_also_scales_for_waiting_and_running_jobs(default, demo):
    """Feedback Case pseudonymisation and Benchmark runs (consumer `jobs`) wake a worker
    from a floor of 0 and keep one while a job runs (KEDA's lag counts unacked ones)."""
    from alc import jobs

    for docs in (default, demo):
        scaled = _one(docs, "ScaledObject", "alc-worker")
        consumers = [t["metadata"]["consumer"] for t in scaled["spec"]["triggers"]]
        assert consumers == [queue.CONSUMER, jobs.CONSUMER]
        job_trigger = scaled["spec"]["triggers"][1]["metadata"]
        assert job_trigger["stream"] == queue.STREAM
        assert job_trigger["activationLagThreshold"] == "0"
        assert job_trigger.get("lagStrategy", "all") == "all"  # unacked running jobs count
