import httpx

from alc.status.derive import Replicas
from alc.status.k8s import KubernetesReplicas


def deployment(name, desired, ready):
    status = {"replicas": desired}
    if ready:
        status["readyReplicas"] = ready
    return {"metadata": {"name": name}, "spec": {"replicas": desired}, "status": status}


async def test_reads_replicas_for_each_deployment_with_service_account_token(tmp_path):
    token = tmp_path / "token"
    token.write_text("sa-token-not-real")
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        name = request.url.path.rsplit("/", 1)[-1]
        if name == "alc-scheduler":
            return httpx.Response(404, json={})
        return httpx.Response(200, json=deployment(name, 0 if name == "alc-worker" else 2, 1))

    reader = KubernetesReplicas(
        namespace="alc",
        token_path=token,
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    replicas = await reader.fetch()

    assert replicas == {"web": Replicas(1, 2), "poller": Replicas(1, 2), "worker": Replicas(1, 0)}
    assert {r.method for r in seen} == {"GET"}
    assert all(r.headers["Authorization"] == "Bearer sa-token-not-real" for r in seen)
    assert all(r.url.path.startswith("/apis/apps/v1/namespaces/alc/deployments/") for r in seen)


async def test_outside_cluster_returns_none(tmp_path):
    reader = KubernetesReplicas(namespace="", token_path=tmp_path / "missing")
    assert await reader.fetch() is None
    reader = KubernetesReplicas(namespace="alc", token_path=tmp_path / "missing")
    assert await reader.fetch() is None


async def test_api_failure_returns_none(tmp_path):
    token = tmp_path / "token"
    token.write_text("t")
    reader = KubernetesReplicas(
        namespace="alc",
        token_path=token,
        http=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("x")))
        ),
    )
    assert await reader.fetch() is None
