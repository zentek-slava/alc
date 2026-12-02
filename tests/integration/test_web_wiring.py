"""The production web wiring against real PostgreSQL and NATS."""

import re

from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text

from alc.db.repositories import SqlMailStore
from alc.db.session import make_engine, make_sessionmaker
from alc.web.app import create_app
from alc.web.wiring import production_services
from tests.fakes import fetched_mail


async def test_readiness_and_components_with_real_services(migrated, nats_url, sessions):
    settings = migrated.model_copy(update={"nats_url": nats_url})
    async with production_services(settings) as services:
        assert await services.readiness() == {"database": True, "queue": True}
        views = {v.key: v for v in await services.components()}
    assert views["postgres"].state == "online"
    assert views["nats"].state == "online"
    assert views["nats"].queue_depth is not None
    assert views["web"].state == "online"  # the web heartbeat ran on start
    assert views["web"].replicas is None  # not in a cluster
    # the unclassifiable count was read (zero) and the daily budget too (issue #12)
    assert views["openai"].notes == ("Today ≈ $0.00 of $5.00",)


async def test_the_agent_page_reads_the_step_log_and_checkpoints(migrated, nats_url, sessions):
    import uuid

    settings = migrated.model_copy(update={"nats_url": nats_url})
    async with production_services(settings) as services:
        activity = await services.agent.activity()
        assert all(n >= 0 for n in activity.counts.values())
        assert await services.agent.run(uuid.uuid4()) is None
        assert isinstance(await services.agent.recent(), list)


async def test_openai_shows_mails_that_could_not_be_categorised(migrated, nats_url, sessions):
    from sqlalchemy import update

    from alc.db.models import InboundMailRow

    (mail_id,) = await SqlMailStore(sessions).insert_new([fetched_mail(77)])
    async with sessions.begin() as s:
        await s.execute(
            update(InboundMailRow)
            .where(InboundMailRow.id == mail_id)
            .values(classify_attempts=migrated.classify_max_attempts)
        )
    settings = migrated.model_copy(update={"nats_url": nats_url})
    async with production_services(settings) as services:
        views = {v.key: v for v in await services.components()}
    assert "1 mail could not be categorised" in views["openai"].notes


async def test_readiness_fails_when_nats_is_unreachable(migrated):
    settings = migrated.model_copy(update={"nats_url": "nats://127.0.0.1:1"})
    async with production_services(settings) as services:
        assert await services.readiness() == {"database": True, "queue": False}
        views = {v.key: v for v in await services.components()}
    assert views["nats"].state == "offline"


async def _with_store(database_url, action):
    """Run against a dedicated engine on the caller's event loop (TestClient has its own)."""
    engine = make_engine(database_url)
    try:
        if action == "insert":
            await SqlMailStore(make_sessionmaker(engine)).insert_new([fetched_mail(42)])
        else:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "TRUNCATE inbound_mail, audit_log, component_status, login_attempt, "
                        "conversation CASCADE"
                    )
                )
    finally:
        await engine.dispose()


def test_login_and_inbox_end_to_end(migrated, nats_url):
    settings = migrated.model_copy(
        update={"nats_url": nats_url, "session_secret": SecretStr("integration-secret-not-real")}
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        client.portal.call(_with_store, settings.database_url, "insert")
        token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text)[1]
        r = client.post(
            "/login",
            data={"username": "admin", "password": "test-only-password", "csrf_token": token},
            follow_redirects=False,
        )
        assert r.status_code == 303
        inbox = client.get("/inbox").text
        assert "Bitte Abholung Container 42" in inbox
        assert client.get("/readyz").status_code == 200
        assert "NATS JetStream" in client.get("/architecture/diagram").text
        client.portal.call(_with_store, settings.database_url, "truncate")
