"""Deployment replica counts from the in-cluster Kubernetes API (plain httpx, GET only).

Needs a service account allowed to `get` the four ALC Deployments. Outside a cluster
(no K8S_NAMESPACE or no service-account token) replicas are unknown.
"""

from __future__ import annotations

import asyncio
import os
import ssl
from pathlib import Path

import httpx

from alc.logging import get_logger
from alc.status import components as c
from alc.status.derive import Replicas

log = get_logger(__name__)

SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")


def _api_base() -> str:
    host = os.environ.get("KUBERNETES_SERVICE_HOST", "kubernetes.default.svc")
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    if ":" in host:
        host = f"[{host}]"
    return f"https://{host}:{port}"


class KubernetesReplicas:
    def __init__(
        self,
        *,
        namespace: str,
        token_path: Path = SA_DIR / "token",
        ca_path: Path = SA_DIR / "ca.crt",
        http: httpx.AsyncClient | None = None,
        api_base: str | None = None,
    ) -> None:
        self._api_base = api_base or _api_base()
        self._namespace = namespace
        self._token_path = token_path
        self._ca_path = ca_path
        self._http = http

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            verify: ssl.SSLContext | bool = True
            if self._ca_path.exists():
                verify = ssl.create_default_context(cafile=str(self._ca_path))
            self._http = httpx.AsyncClient(verify=verify, timeout=3.0)
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()

    async def fetch(self) -> dict[str, Replicas] | None:
        if not self._namespace or not self._token_path.exists():
            return None
        token = self._token_path.read_text().strip()  # re-read: projected tokens rotate
        client = self._client()

        async def one(component: str, deployment: str) -> tuple[str, Replicas | None]:
            url = f"{self._api_base}/apis/apps/v1/namespaces/{self._namespace}"
            response = await client.get(
                f"{url}/deployments/{deployment}",
                headers={"Authorization": f"Bearer {token}"},
            )
            if response.status_code != 200:
                return component, None
            body = response.json()
            desired = int((body.get("spec") or {}).get("replicas") or 0)
            ready = int((body.get("status") or {}).get("readyReplicas") or 0)
            return component, Replicas(ready=ready, desired=desired)

        try:
            results = await asyncio.gather(*(one(comp, dep) for comp, dep in c.DEPLOYMENTS.items()))
        except httpx.HTTPError as exc:
            log.warning("k8s_replicas_failed", error=type(exc).__name__)
            return None
        return {comp: r for comp, r in results if r is not None}
