"""The Helm chart, the dev compose file and the test images keep the security contract.

Renders the chart with `helm template` (skipped when helm is not installed).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from alc.status import components as c

ROOT = Path(__file__).parents[1]
CHART = ROOT / "infra/helm/alc"
KUBE_API = "172.30.0.2/32"

needs_helm = pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed")


def _values() -> dict:
    return yaml.safe_load((CHART / "values.yaml").read_text())


@pytest.fixture(scope="module")
def manifests() -> list[dict]:
    if shutil.which("helm") is None:
        pytest.skip("helm not installed")
    out = subprocess.run(  # noqa: S603 - fixed arguments
        [  # noqa: S607
            "helm",
            "template",
            "alc",
            str(CHART),
            "--namespace",
            "alc",
            "--set-json",
            f'networkPolicy.kubeApi.cidrs=["{KUBE_API}"]',
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def _workload(manifests, component: str) -> dict:
    kinds = ("Deployment", "Job")
    (doc,) = [
        d
        for d in manifests
        if d["kind"] in kinds
        and d["metadata"]["labels"].get("app.kubernetes.io/component") == component
    ]
    return doc["spec"]["template"]["spec"]


def _container(manifests, component: str) -> dict:
    return _workload(manifests, component)["containers"][0]


def _secret_refs(container: dict) -> dict[str, bool]:
    return {
        e["name"]: bool(e["valueFrom"]["secretKeyRef"].get("optional", False))
        for e in container.get("env", [])
        if "secretKeyRef" in e.get("valueFrom", {})
    }


# --- images (item: dev and test images match the cluster) -------------------


def test_dev_compose_and_integration_tests_use_exactly_the_cluster_images():
    pg = _values()["postgres"]["image"]
    nats = yaml.safe_load((ROOT / "infra/terraform/platform/values/nats.yaml").read_text())
    nats_image = f"{nats['container']['image']['repository']}:{nats['container']['image']['tag']}"
    pg_image = f"{pg['repository']}:{pg['tag']}"

    compose = yaml.safe_load((ROOT / "docker-compose.dev.yml").read_text())
    assert compose["services"]["postgres"]["image"] == pg_image
    assert compose["services"]["nats"]["image"] == nats_image

    from tests.integration.conftest import NATS_IMAGE, POSTGRES_IMAGE

    assert (POSTGRES_IMAGE, NATS_IMAGE) == (pg_image, nats_image)


# --- secrets: each component gets only its own keys ---------------------------

EXPECTED_SECRETS = {
    "web": {"POSTGRES_PASSWORD": False, "SESSION_SECRET": False, "SKILL_API_TOKEN": True},
    "poller": {
        "POSTGRES_PASSWORD": False,
        "GRAPH_MAILBOX": True,
        "GRAPH_TENANT_ID": True,
        "GRAPH_CLIENT_ID": True,
        "GRAPH_CLIENT_SECRET": True,
        "MAIL_FROM": True,
    },
    "worker": {
        "POSTGRES_PASSWORD": False,
        "OPENAI_API_KEY": True,
        "OPENAI_ORG": True,
        "OPENAI_PROJECT": True,
        "OPENAI_MODEL": True,
        "OPENAI_BASE_URL": True,
        "SENDGRID_API_KEY": True,
        "MAIL_FROM": True,
        "MAIL_ALLOWLIST": True,
        "GRAPH_MAILBOX": True,
        "SNOWFLAKE_API_URL": True,
        "SNOWFLAKE_API_KEY": True,
        "ZENTEK_CONNECT_API_URL": True,
        "ZENTEK_CONNECT_API_USERNAME": True,
        "ZENTEK_CONNECT_API_PASSWORD": True,
    },
    "scheduler": {
        "POSTGRES_PASSWORD": False,
        "SNOWFLAKE_API_URL": True,
        "SNOWFLAKE_API_KEY": True,
        "SENDGRID_API_KEY": True,
        "MAIL_FROM": True,
        "MAIL_ALLOWLIST": True,
        "GRAPH_MAILBOX": True,
        "SALESFORCE_CASE_ENABLED": True,
        "SALESFORCE_URL": True,
        "SALESFORCE_CLIENT_ID": True,
        "SALESFORCE_CLIENT_SECRET": True,
    },
    "migrate": {"POSTGRES_PASSWORD": False, "ADMIN_USERNAME": False, "ADMIN_PASSWORD": False},
}


@needs_helm
@pytest.mark.parametrize("component", sorted(EXPECTED_SECRETS))
def test_each_component_reads_only_its_own_secret_keys(manifests, component):
    container = _container(manifests, component)
    assert "envFrom" not in container  # never the whole alc-secrets
    assert _secret_refs(container) == EXPECTED_SECRETS[component]


# --- liveness: a hung main loop is restarted ---------------------------------


@needs_helm
@pytest.mark.parametrize("component", ["poller", "worker", "scheduler"])
def test_background_services_have_an_exec_liveness_probe_on_the_main_loop_file(
    manifests, component
):
    container = _container(manifests, component)
    command = container["livenessProbe"]["exec"]["command"]
    assert command[:3] == ["python", "-m", "alc.liveness"]
    assert 60 <= int(command[3]) <= 600
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["LIVENESS_FILE"].startswith("/tmp/")
    mounts = {m["mountPath"] for m in container["volumeMounts"]}
    assert "/tmp" in mounts


# --- web: proxy headers, the same as the image's default command -------------


@needs_helm
def test_web_command_matches_the_dockerfile_cmd(manifests):
    command = _container(manifests, "web")["command"]
    cmd = re.search(r"^CMD (\[.*\])$", (ROOT / "Dockerfile").read_text(), re.M)[1]
    assert command == yaml.safe_load(cmd)
    assert "--proxy-headers" in command


# --- network policy -----------------------------------------------------------


def _policies(manifests) -> list[dict]:
    return [d for d in manifests if d["kind"] == "NetworkPolicy"]


def _selects(policy: dict, component: str) -> bool:
    sel = policy["spec"]["podSelector"]
    if not sel:
        return True
    if sel.get("matchLabels", {}).get("app.kubernetes.io/component") == component:
        return True
    return any(
        e["key"] == "app.kubernetes.io/component" and component in e["values"]
        for e in sel.get("matchExpressions", [])
    )


def _egress(manifests, component: str) -> list[dict]:
    return [
        rule
        for p in _policies(manifests)
        if _selects(p, component) and "Egress" in p["spec"]["policyTypes"]
        for rule in p["spec"].get("egress", [])
    ]


def _allows_port(rule: dict, port: int) -> bool:
    return any(p.get("port") == port for p in rule.get("ports", []))


@needs_helm
@pytest.mark.parametrize("component", ["web", "migrate"])
def test_only_poller_worker_and_scheduler_reach_external_https(manifests, component):
    assert not [r for r in _egress(manifests, component) if _allows_port(r, 443)]


@needs_helm
@pytest.mark.parametrize("component", ["poller", "worker", "scheduler"])
def test_external_https_excludes_the_cluster_networks(manifests, component):
    values = _values()["networkPolicy"]
    (rule,) = [r for r in _egress(manifests, component) if _allows_port(r, 443)]
    assert [p["port"] for p in rule["ports"]] == [443]
    ((peer),) = rule["to"]
    assert peer["ipBlock"]["cidr"] == "0.0.0.0/0"
    assert set(peer["ipBlock"]["except"]) == {values["podCIDR"], values["serviceCIDR"]}
    assert (values["podCIDR"], values["serviceCIDR"]) == ("10.42.0.0/16", "10.43.0.0/16")


@needs_helm
def test_every_egress_rule_names_a_destination(manifests):
    for component in ("web", "poller", "worker", "scheduler", "migrate"):
        for rule in _egress(manifests, component):
            assert rule.get("to"), (component, rule)


@needs_helm
def test_web_reaches_only_the_kubernetes_api_server_besides_database_and_queue(manifests):
    api = [r for r in _egress(manifests, "web") if _allows_port(r, 6443)]
    ((rule),) = api
    assert rule["to"] == [{"ipBlock": {"cidr": KUBE_API}}]


@needs_helm
def test_without_a_known_api_address_web_gets_no_api_egress():
    out = subprocess.run(  # noqa: S603
        ["helm", "template", "alc", str(CHART), "--namespace", "alc"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    assert not [r for r in _egress(docs, "web") if _allows_port(r, 6443)]


# --- RBAC ---------------------------------------------------------------------


@needs_helm
def test_web_may_only_get_the_four_named_deployments(manifests):
    (role,) = [d for d in manifests if d["kind"] == "Role"]
    (rule,) = role["rules"]
    assert rule["verbs"] == ["get"]
    assert rule["resources"] == ["deployments"]
    assert set(rule["resourceNames"]) == set(c.DEPLOYMENTS.values())


def test_web_code_only_reads_named_deployments():
    """What the Role allows is all alc.status.k8s needs: GET .../deployments/{name}."""
    source = (ROOT / "src/alc/status/k8s.py").read_text()
    assert re.findall(r"client\.(\w+)\(", source) == ["get"]
    assert '/deployments/{deployment}"' in source


@needs_helm
def test_dev_tools_are_off_by_default_and_the_new_settings_are_named(manifests):
    env = {e["name"]: e.get("value") for e in _container(manifests, "web")["env"]}
    assert env["DEV_TOOLS_ENABLED"] == "false"
    assert _values()["config"]["devToolsEnabled"] is False
    scheduler = {e["name"]: e.get("value") for e in _container(manifests, "scheduler")["env"]}
    assert scheduler["DIRECTORY_REFRESH_MAX_CALLS"] == "300"
    assert (scheduler["REMINDER_AFTER_DAYS"], scheduler["STALL_AFTER_DAYS"]) == ("3", "7")
    assert scheduler["TIMER_EVERY_MINUTES"] == "5"
    # the sandbox-only guard is never relaxed by the chart
    assert scheduler["SALESFORCE_ALLOW_NON_SANDBOX"] == "false"


@needs_helm
def test_the_local_values_file_switches_dev_tools_on():
    out = subprocess.run(  # noqa: S603 - fixed arguments
        [  # noqa: S607
            "helm",
            "template",
            "alc",
            str(CHART),
            "--namespace",
            "alc",
            "-f",
            str(CHART / "values.local.yaml"),
            "--set-json",
            f'networkPolicy.kubeApi.cidrs=["{KUBE_API}"]',
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    local = [d for d in yaml.safe_load_all(out) if d]
    env = {e["name"]: e.get("value") for e in _container(local, "web")["env"]}
    assert env["DEV_TOOLS_ENABLED"] == "true"


def test_the_local_deployment_uses_the_local_values_file():
    """`make up` applies the platform stage, whose app release adds values.local.yaml."""
    main = (ROOT / "infra/terraform/platform/main.tf").read_text()
    app = main[main.index('resource "helm_release" "app"') :]
    app = app[: app.index("\n}\n")]
    assert 'file("${local.chart_dir}/values.local.yaml")' in app


def test_secret_key_names_are_required_by_terraform_and_listed_in_the_example():
    example = (ROOT / "infra" / "local.env.example").read_text()
    terraform = (ROOT / "infra" / "terraform" / "platform" / "secrets.tf").read_text()
    for key in (
        "SNOWFLAKE_API_URL",
        "SNOWFLAKE_API_KEY",
        "ZENTEK_CONNECT_API_URL",
        "ZENTEK_CONNECT_API_USERNAME",
        "ZENTEK_CONNECT_API_PASSWORD",
        "SENDGRID_API_KEY",
        "MAIL_FROM",
        "MAIL_ALLOWLIST",
        "SALESFORCE_CASE_ENABLED",
        "SALESFORCE_URL",
        "SALESFORCE_CLIENT_ID",
        "SALESFORCE_CLIENT_SECRET",
    ):
        assert re.search(rf"^{key}=$", example, re.M), key
        assert f'"{key}"' in terraform, key


GENERATED_SECRETS = {"SESSION_SECRET", "ADMIN_USERNAME", "ADMIN_PASSWORD", "POSTGRES_PASSWORD"}


def test_every_secret_key_a_component_reads_is_named_in_the_example():
    """Optional keys Terraform does not require may be commented out (`# KEY=`)."""
    example = (ROOT / "infra" / "local.env.example").read_text()
    keys = {k["name"] for keys in _values()["secretKeys"].values() for k in keys}
    for key in sorted(keys - GENERATED_SECRETS):
        assert re.search(rf"^(# ?)?{key}=$", example, re.M), key


# --- review fixes: tracing, access log, migrate egress, secrets documented ---------

APP_COMPONENTS = ["web", "poller", "worker", "scheduler", "migrate"]
# Every name langsmith reads for its switch (langsmith.utils.tracing_is_enabled): the
# *_TRACING_V2 names win over *_TRACING, so one forced name alone is not enough.
TRACING_SWITCHES = [
    "LANGSMITH_TRACING_V2",
    "LANGCHAIN_TRACING_V2",
    "LANGSMITH_TRACING",
    "LANGCHAIN_TRACING",
]


@needs_helm
@pytest.mark.parametrize("component", APP_COMPONENTS)
def test_langsmith_tracing_is_switched_off_explicitly(manifests, component):
    """No trace of a graph run (it would hold mail text) leaves for LangSmith, whatever
    a developer's environment says (checklist A5, A7)."""
    env = {e["name"]: e.get("value") for e in _container(manifests, component)["env"]}
    for name in TRACING_SWITCHES:
        assert env[name] == "false", name


def test_the_image_switches_tracing_off_too():
    """An image run outside the chart (docker run) traces nothing either."""
    dockerfile = (ROOT / "Dockerfile").read_text()
    for name in TRACING_SWITCHES:
        assert re.search(rf"^\s*{name}=false\b", dockerfile, re.M), name


@needs_helm
def test_web_writes_no_access_log(manifests):
    """Request lines carry query strings (Inbox search terms, `next`), so uvicorn's
    access log is off (checklist A7); the Dockerfile CMD is the same command."""
    assert "--no-access-log" in _container(manifests, "web")["command"]


@needs_helm
def test_migrate_reaches_only_postgres_not_the_queue(manifests):
    nats_port = _values()["nats"]["clientPort"]
    assert not [r for r in _egress(manifests, "migrate") if _allows_port(r, nats_port)]
    assert [r for r in _egress(manifests, "migrate") if _allows_port(r, 5432)]
    (nats,) = [p for p in _policies(manifests) if p["metadata"]["name"] == "alc-nats"]
    for rule in nats["spec"]["ingress"]:
        for peer in rule["from"]:
            for e in peer.get("podSelector", {}).get("matchExpressions", []):
                assert "migrate" not in e["values"]
    for component in ("web", "poller", "worker", "scheduler"):
        assert [r for r in _egress(manifests, component) if _allows_port(r, nats_port)]


def _documented_secret_keys() -> dict[str, set[str]]:
    """The table under "Secret keys per component" in docs/architecture.md."""
    doc = (ROOT / "docs/architecture.md").read_text()
    section = doc[doc.index("### Secret keys per component") :]
    section = section[: section.index("\n#", 1)]
    table: dict[str, set[str]] = {}
    for line in section.splitlines():
        m = re.match(r"^\| \*\*(\w+)\*\* \|(.*)\|$", line)
        if m:
            table[m[1].lower()] = set(re.findall(r"`([A-Z0-9_]+)`", m[2]))
    return table


@needs_helm
def test_the_documented_secret_keys_match_the_chart(manifests):
    documented = _documented_secret_keys()
    assert set(documented) == set(APP_COMPONENTS)
    for component in APP_COMPONENTS:
        rendered = set(_secret_refs(_container(manifests, component)))
        assert documented[component] == rendered, component


@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
def test_make_skill_env_output_is_safe_to_eval(tmp_path):
    """`eval "$(make skill-env)"` sets the token verbatim and runs nothing in it."""
    import base64
    import sys

    token = 't0k\'en $(touch PWNED) `touch PWNED2`; "x" \\ end'
    stub = tmp_path / "kubectl"
    encoded = base64.b64encode(token.encode()).decode()
    stub.write_text(f"#!{sys.executable}\nprint({encoded!r})\n")
    stub.chmod(0o755)
    out = subprocess.run(  # noqa: S603
        ["make", "-s", "-C", str(ROOT), "skill-env", f"KUBECTL={stub}"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    seen = subprocess.run(  # noqa: S603
        ["bash", "-c", 'eval "$1"; printf %s "$SKILL_API_TOKEN"', "_", out],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        cwd=tmp_path,
    ).stdout
    assert seen == token
    assert not (tmp_path / "PWNED").exists() and not (tmp_path / "PWNED2").exists()


def _gitleaks(source: str, cwd: Path, *, git: bool = False) -> subprocess.CompletedProcess:
    args = ["gitleaks", "detect", "--no-banner", "--redact"]
    args += [] if git else ["--no-git"]
    args += ["--config", str(ROOT / ".gitleaks.toml"), "--source", source]
    return subprocess.run(args, capture_output=True, text=True, cwd=cwd)  # noqa: S603


def _orders_copy(root: Path, extra: str = "") -> None:
    """A copy of orders.py at its repository path under `root`, with `extra` appended."""
    target = root / "src/alc/domain/orders.py"
    target.parent.mkdir(parents=True)
    target.write_text((ROOT / "src/alc/domain/orders.py").read_text() + extra)


def _git_commit_all(repo: Path) -> None:
    for cmd in (
        ["git", "init", "-q", "."],
        ["git", "add", "-A"],
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "x"],
    ):
        subprocess.run(cmd, check=True, cwd=repo, capture_output=True)  # noqa: S603


@pytest.mark.skipif(shutil.which("gitleaks") is None, reason="gitleaks not installed")
@pytest.mark.parametrize("git", [False, True], ids=["no-git", "git"])
def test_gitleaks_allows_the_thread_token_alphabet_line_and_nothing_else(tmp_path, git):
    """The allowlist in .gitleaks.toml hides one line (path AND exact content), in both modes."""
    import random
    import string

    from alc.domain.orders import _TOKEN_ALPHABET

    # A synthetic key, made up here (seeded: a random hex string sometimes falls under
    # gitleaks' entropy threshold and the test would flake) and never stored.
    rng = random.Random(20261203)  # noqa: S311 - test data only
    key = "".join(rng.choice(string.ascii_letters + string.digits) for _ in range(40))

    clean, dirty, other = tmp_path / "clean", tmp_path / "dirty", tmp_path / "other"
    _orders_copy(clean)
    # A synthetic key on another line of the same file, made up here and never stored.
    _orders_copy(dirty, f'\napi_key = "{key}"\n')
    # The same line in another file (built here, so this file holds no such literal).
    other.mkdir()
    (other / "other.py").write_text(f'_TOKEN_ALPHABET = "{_TOKEN_ALPHABET}"  # noqa: S105\n')
    for repo in (clean, dirty, other) if git else ():
        _git_commit_all(repo)
    source = "." if git else None

    ok = _gitleaks(source or "src/alc/domain/orders.py", clean, git=git)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    leak = _gitleaks(source or "src/alc/domain/orders.py", dirty, git=git)
    assert leak.returncode == 1, leak.stdout + leak.stderr
    assert "leaks found: 1" in leak.stderr
    moved = _gitleaks(source or "other.py", other, git=git)
    assert moved.returncode == 1, moved.stdout + moved.stderr
