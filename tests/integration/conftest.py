"""Real PostgreSQL and NATS JetStream via testcontainers (requires Docker)."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from alc.config import Settings
from alc.db.session import make_engine, make_sessionmaker
from alc.migrate import run as run_migrations

# Exactly the tags the cluster runs (infra/helm/alc/values.yaml, platform/values/nats.yaml);
# tests/test_infra.py keeps them in step.
POSTGRES_IMAGE = "pgvector/pgvector:0.8.7-pg17"
NATS_IMAGE = "nats:2.15.3-alpine"


def pytest_collection_modifyitems(items):
    for item in items:
        if "/integration/" in str(item.fspath):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def postgres_url():
    with PostgresContainer(POSTGRES_IMAGE, driver="asyncpg") as pg:
        yield pg.get_connection_url()


@pytest.fixture(scope="session")
def nats_url():
    container = (
        DockerContainer(NATS_IMAGE)
        .with_command("-js")
        .with_exposed_ports(4222)
        .waiting_for(LogMessageWaitStrategy("Server is ready"))
    )
    with container:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(4222)
        yield f"nats://{host}:{port}"


@pytest.fixture(scope="session")
async def migrated(postgres_url):
    settings = Settings(
        database_url=postgres_url, admin_username="admin", admin_password="test-only-password"
    )
    await run_migrations(settings)
    await run_migrations(settings)  # idempotent
    return settings


@pytest.fixture
async def sessions(migrated):
    engine = make_engine(migrated.database_url)
    maker = make_sessionmaker(engine)
    yield maker
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "TRUNCATE inbound_mail, audit_log, component_status, login_attempt, "
                "directory_entry, directory_scan_state, conversation, order_draft, "
                "agent_reply, outbound_request, checkpoints, checkpoint_blobs, "
                "checkpoint_writes, knowledge_use, knowledge_entry_version, "
                "knowledge_proposal, knowledge_entry, llm_usage, app_setting, scaling_sample, "
                "benchmark_result, benchmark_run, feedback_case, conversation_candidate CASCADE"
            )
        )
    await engine.dispose()
