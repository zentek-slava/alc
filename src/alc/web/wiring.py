"""Builds the production WebServices (PostgreSQL, NATS, Kubernetes) for the web app."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from alc.agent.checkpoint import open_pooled_checkpointer
from alc.agent.graph import OrderDraftSteps, build_graph
from alc.agent.inspect import AgentInspector
from alc.config import Settings
from alc.db.agent_steps import SqlAgentLog
from alc.db.conversations import SqlConversationStore
from alc.db.directory import SqlLocationDirectory
from alc.db.feedback import SqlFeedbackStore
from alc.db.knowledge import SqlEmbeddingHealth, SqlKnowledgeStore
from alc.db.llm_usage import SqlAppSettings, SqlUsageStore
from alc.db.nav import SqlNavCounts
from alc.db.repositories import (
    SqlAuditLog,
    SqlLoginThrottle,
    SqlMailStore,
    SqlStatusStore,
    SqlUserStore,
    ping,
)
from alc.db.scaling import SqlBurstMail, SqlScalingSamples
from alc.db.session import make_engine, make_sessionmaker
from alc.llm_prices import load_prices
from alc.llm_usage import CostService, LlmMeter
from alc.runtime import instance_name, run_heartbeat
from alc.status import components as c
from alc.status.collect import PROBE_TIMEOUT, LazyQueue, StatusCollector
from alc.status.k8s import KubernetesReplicas
from alc.web.services import WebServices


@asynccontextmanager
async def production_services(settings: Settings) -> AsyncIterator[WebServices]:
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    status = SqlStatusStore(sessions)
    queue = LazyQueue(settings.nats_url)
    replicas = KubernetesReplicas(namespace=settings.k8s_namespace)
    mails = SqlMailStore(sessions)
    conversations = SqlConversationStore(sessions)
    usage, app_settings = SqlUsageStore(sessions), SqlAppSettings(sessions)
    prices = load_prices(settings.llm_prices_json)
    budget = LlmMeter(usage=usage, settings=app_settings, prices=prices)
    collector = StatusCollector(
        status=status,
        queue=queue,
        replicas=replicas,
        poll_interval_seconds=settings.poll_interval_seconds,
        unclassifiable=lambda: mails.count_exhausted(settings.classify_max_attempts),
        directory_stats=SqlLocationDirectory(sessions).stats,
        outbound_counts=conversations.outbound_counts,
        llm_budget=budget.state,
        salesforce_cases=conversations.salesforce_counts,
    )

    async def readiness() -> dict[str, bool]:
        try:
            async with asyncio.timeout(PROBE_TIMEOUT):
                await ping(sessions)
            database = True
        except Exception:
            database = False
        return {"database": database, "queue": await queue.get() is not None}

    stop = asyncio.Event()
    heartbeat = asyncio.create_task(run_heartbeat(status, c.WEB, instance_name(), stop))
    try:
        # The Agent page reads checkpoint history through the compiled graph; the graph's
        # steps never run in the web (OrderDraftSteps without dependencies).
        async with open_pooled_checkpointer(settings.database_url, max_size=2) as checkpointer:
            agent = AgentInspector(
                SqlAgentLog(sessions), build_graph(OrderDraftSteps(None), checkpointer)
            )
            yield WebServices(
                mails=mails,
                users=SqlUserStore(sessions),
                audit=SqlAuditLog(sessions),
                throttle=SqlLoginThrottle(sessions),
                components=collector.collect,
                readiness=readiness,
                conversations=conversations,
                publisher=queue.get,
                agent=agent,
                knowledge=SqlKnowledgeStore(sessions),
                embeddings=SqlEmbeddingHealth(sessions, actor="web"),
                costs=CostService(usage=usage, settings=app_settings, prices=prices),
                burst=SqlBurstMail(sessions),
                scaling_history=SqlScalingSamples(sessions).recent,
                feedback=SqlFeedbackStore(sessions),
                directory=SqlLocationDirectory(sessions),
                nav_counts=SqlNavCounts(sessions).counts,
            )
    finally:
        stop.set()
        await heartbeat
        await queue.close()
        await replicas.aclose()
        await engine.dispose()
