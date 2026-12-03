"""scripts/scaling-proof.sh against a stub kubectl: its logic, without a cluster.

The stub answers from a scripted scenario (one entry per sample) and logs every call,
so the tests also show that the script changes nothing in the cluster by itself.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/scaling-proof.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")

STUB = r'''#!PYTHON
"""A stub kubectl for tests/test_scaling_proof.py."""
import json, os, sys

state_dir = os.environ["STUB_STATE"]
args = sys.argv[1:]
with open(os.path.join(state_dir, "calls.log"), "a") as log:
    log.write(" ".join(args) + "\n")
scenario = json.load(open(os.path.join(state_dir, "scenario.json")))
counter = os.path.join(state_dir, "sample")
n = int(open(counter).read()) if os.path.exists(counter) else 0
rest = [a for a in args if a not in ("--context", "-n") and not a.startswith("k3d") and a != "alc"]
joined = " ".join(rest)
samples = scenario["samples"]
current = samples[min(max(n - 1, 0), len(samples) - 1)]

if scenario.get("missing") and "deploy alc-worker -o name" in joined:
    sys.exit(1)
if "-o name" in joined:
    print("found"); sys.exit(0)
if "DEV_TOOLS_ENABLED" in joined:
    print("true"); sys.exit(0)
if "minReplicaCount" in joined:
    # "floor" from the start, or "demo_floor" once the stub make applied the demo values
    demo = os.path.exists(os.path.join(state_dir, "demo-applied"))
    print(scenario["demo_floor"] if demo and "demo_floor" in scenario else scenario["floor"])
    sys.exit(0)
if "maxReplicaCount" in joined:
    print(6); sys.exit(0)
if "get hpa -l" in joined:
    print("keda-hpa-alc-worker"); sys.exit(0)
if joined.startswith("get deploy alc-worker -o jsonpath={.spec.replicas} {.status"):
    n += 1
    open(counter, "w").write(str(n))
    current = samples[min(n - 1, len(samples) - 1)]
    print(f'{current["wanted"]} {current["ready"]}'); sys.exit(0)
if joined.startswith("get deploy alc-worker -o jsonpath={.spec.replicas}"):
    print(scenario["initial"]); sys.exit(0)
if "get hpa keda-hpa-alc-worker" in joined:
    print(current["wanted"]); sys.exit(0)
if "Active" in joined:
    print("True" if current["queue"] else "False"); sys.exit(0)
if "alc.devtools burst" in joined:
    print('{"event": "a log line on stdout"}')
    print(json.dumps({"sent": scenario["count"], "queued": scenario["count"]})); sys.exit(0)
if "alc.devtools status" in joined:
    done = current["done"]
    total = scenario["count"] if n else 0
    print(json.dumps({
        "pending": current["queue"], "ack_pending": 0,
        "redelivered": 3 + (current.get("redelivered", 0) if n else 0),
        "burst_total": total, "burst_classified": done if n else 0,
        "burst_unclassified": (total - done) if n else 0,
        "burst_over_max_deliver": 0, "burst_in_conversation": 0, "max_deliver": 5,
    })); sys.exit(0)
print("unexpected call: " + joined, file=sys.stderr)
sys.exit(3)
'''


MAKE_STUB = r'''#!PYTHON
"""A stub make: logs its targets; demo-scaling marks the demo values as applied."""
import json, os, sys

state_dir = os.environ["STUB_STATE"]
target = sys.argv[-1]
with open(os.path.join(state_dir, "make.log"), "a") as log:
    log.write(target + "\n")
scenario = json.load(open(os.path.join(state_dir, "scenario.json")))
if target in scenario.get("make_fails", []):
    sys.exit(2)
if target == "demo-scaling":
    open(os.path.join(state_dir, "demo-applied"), "w").write("1")
elif target == "default-scaling":
    os.remove(os.path.join(state_dir, "demo-applied"))
'''


def sample(wanted, ready, queue, done, **extra):
    return {"wanted": wanted, "ready": ready, "queue": queue, "done": done, **extra}


SCALE_UP_AND_BACK = {
    "count": 50,
    "floor": 2,
    "initial": 2,
    "samples": [
        sample(2, 2, 50, 0),
        sample(6, 2, 44, 6),
        sample(6, 6, 20, 30),
        sample(6, 6, 0, 50, redelivered=1),
        sample(2, 6, 0, 50, redelivered=1),
        sample(2, 2, 0, 50, redelivered=1),
    ],
}


def run(tmp_path, scenario, *args, tick="5"):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / "kubectl"
    stub.write_text(STUB.replace("PYTHON", sys.executable, 1))
    stub.chmod(0o755)
    make = bin_dir / "make"
    make.write_text(MAKE_STUB.replace("PYTHON", sys.executable, 1))
    make.chmod(0o755)
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    (state / "scenario.json").write_text(json.dumps(scenario))
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "STUB_STATE": str(state),
        "SCALING_PROOF_TICK": tick,
    }
    result = subprocess.run(  # noqa: S603 - the repository's own script
        ["bash", str(SCRIPT), "--out-dir", str(tmp_path / "out"), *args],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    calls = (state / "calls.log").read_text().splitlines() if (state / "calls.log").exists() else []
    reports = sorted((tmp_path / "out").glob("scaling-proof-*.md"))
    return result, calls, reports


def make_targets(tmp_path) -> list[str]:
    log = tmp_path / "state" / "make.log"
    return log.read_text().splitlines() if log.exists() else []


def test_a_full_run_prints_the_timeline_and_writes_the_report(tmp_path):
    result, _, reports = run(tmp_path, SCALE_UP_AND_BACK, "--count", "50")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Result: PASS (completed)" in result.stdout
    (report,) = reports
    text = report.read_text()
    assert "**Result: PASS** (completed)" in text
    assert "| Peak ready replicas | 6 |" in text
    assert "| Time to first scale-up | 5 s |" in text
    assert "| Drain time (queue empty, every burst mail categorised) | 15 s |" in text
    assert "| Time back to the floor | 25 s |" in text
    assert "| Burst mails lost (not categorised at the end) | 0 |" in text
    assert "| Burst mails claimed more than max_deliver (5) times | 0 |" in text
    assert "| Messages redelivered during the run | 1 |" in text
    assert text.count("\n| ") >= 6 + 12  # six timeline rows plus the summary table
    assert "| 25 | 2 | 2 |" in text


def test_it_changes_nothing_in_the_cluster_by_itself(tmp_path):
    _, calls, _ = run(tmp_path, SCALE_UP_AND_BACK)
    verbs = {c.split()[4] for c in calls}  # after --context X -n Y
    assert verbs <= {"get", "exec"}
    execs = [c for c in calls if " exec " in f" {c} "]
    assert all("deploy/alc-scheduler -- python -m alc.devtools" in c for c in execs)
    assert sum("alc.devtools burst --count 50" in c for c in execs) == 1


def test_a_missing_deployment_stops_before_anything_is_sent(tmp_path):
    result, calls, reports = run(tmp_path, {**SCALE_UP_AND_BACK, "missing": True})
    assert result.returncode == 2
    assert "Deployment alc-worker not found" in result.stderr
    assert not any("alc.devtools" in c for c in calls)
    assert reports == []


def test_a_run_that_never_drains_times_out_and_fails(tmp_path):
    stuck = {**SCALE_UP_AND_BACK, "samples": [sample(6, 6, 30, 20)]}
    result, _, reports = run(tmp_path, stuck, "--timeout", "20")
    assert result.returncode == 1
    (report,) = reports
    text = report.read_text()
    assert "**Result: FAIL** (timed out)" in text
    assert "| Time back to the floor | not reached |" in text
    assert "| Burst mails lost (not categorised at the end) | 30 |" in text


def test_scale_from_zero_with_the_demo_floor(tmp_path):
    zero = {
        "count": 20,
        "floor": 0,
        "initial": 0,
        "samples": [
            sample(1, 0, 20, 0),
            sample(4, 4, 0, 20),
            sample(0, 0, 0, 20),
        ],
    }
    result, _, reports = run(tmp_path, zero, "--count", "20")
    assert result.returncode == 0, result.stdout + result.stderr
    text = reports[0].read_text()
    assert "| Time to first scale-up | 0 s |" in text
    assert "| Time back to the floor | 10 s |" in text


@pytest.mark.parametrize("args", [["--count", "0"], ["--count", "x"], ["--bogus"]])
def test_bad_options_are_refused(tmp_path, args):
    result, calls, _ = run(tmp_path, SCALE_UP_AND_BACK, *args)
    assert result.returncode == 2
    assert calls == []


def test_the_report_directory_is_git_ignored():
    assert "scaling-proof/" in (ROOT / ".gitignore").read_text().splitlines()


# --- --apply-demo-values puts the previous values back ---------------------------------

DEMO = {
    **SCALE_UP_AND_BACK,
    "floor": 2,
    "demo_floor": 0,
    "initial": 0,
    "samples": [sample(1, 0, 50, 0), sample(4, 4, 0, 50), sample(0, 0, 0, 50)],
}


def test_the_demo_values_are_restored_after_the_run(tmp_path):
    result, _, _ = run(tmp_path, DEMO, "--apply-demo-values")
    assert result.returncode == 0, result.stdout + result.stderr
    assert make_targets(tmp_path) == ["demo-scaling", "default-scaling"]
    assert "Restoring the previous values" in result.stdout


def test_the_demo_values_are_restored_after_a_failed_run_too(tmp_path):
    stuck = {**DEMO, "samples": [sample(4, 4, 30, 20)]}
    result, _, _ = run(tmp_path, stuck, "--apply-demo-values", "--timeout", "10")
    assert result.returncode == 1
    assert make_targets(tmp_path) == ["demo-scaling", "default-scaling"]


def test_demo_values_already_in_place_are_left_as_they_were(tmp_path):
    already = {**DEMO, "floor": 0}
    result, _, _ = run(tmp_path, already, "--apply-demo-values")
    assert result.returncode == 0, result.stdout + result.stderr
    assert make_targets(tmp_path) == ["demo-scaling"]


def test_a_failed_restore_is_loud_and_fails_the_run(tmp_path):
    result, _, _ = run(tmp_path, {**DEMO, "make_fails": ["default-scaling"]}, "--apply-demo-values")
    assert result.returncode != 0
    assert "make default-scaling" in result.stderr
    assert "STILL" in result.stderr


def test_without_the_option_make_is_never_run(tmp_path):
    run(tmp_path, SCALE_UP_AND_BACK)
    assert make_targets(tmp_path) == []
