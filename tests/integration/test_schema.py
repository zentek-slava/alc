"""The models in alc.db.models and the Alembic migrations describe the same schema."""

import asyncio

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import text
from sqlalchemy.engine import make_url

from alc.config import Settings
from alc.db.models import Base
from alc.db.repositories import SqlUserStore
from alc.db.session import make_engine, make_sessionmaker
from alc.migrate import run as run_migrations


def _diff(sync_conn):
    from alc.agent.checkpoint import CHECKPOINT_TABLES

    def include_name(name, type_, parent_names):
        return not (type_ == "table" and name in CHECKPOINT_TABLES)

    ctx = MigrationContext.configure(
        sync_conn, opts={"compare_type": True, "include_name": include_name}
    )
    return compare_metadata(ctx, Base.metadata)


async def test_autogenerate_finds_no_difference(migrated):
    engine = make_engine(migrated.database_url)
    try:
        async with engine.connect() as conn:
            diff = await conn.run_sync(_diff)
    finally:
        await engine.dispose()
    assert diff == []


async def _fresh_database(base_url: str, name: str) -> str:
    admin = make_engine(base_url)
    try:
        async with admin.connect() as conn:
            conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await admin.dispose()
    return make_url(base_url).set(database=name).render_as_string(hide_password=False)


async def test_concurrent_migrations_seed_the_admin_exactly_once(postgres_url):
    url = await _fresh_database(postgres_url, "alc_seed_race")
    settings = Settings(
        database_url=url, admin_username="admin", admin_password="test-only-password"
    )

    await asyncio.gather(*(run_migrations(settings) for _ in range(4)))

    engine = make_engine(url)
    try:
        assert await SqlUserStore(make_sessionmaker(engine)).count() == 1
    finally:
        await engine.dispose()


async def test_check_constraints_are_declared_in_the_models(migrated):
    """Autogenerate does not compare CHECK constraints, so compare their names directly."""
    from sqlalchemy import CheckConstraint

    engine = make_engine(migrated.database_url)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT rel.relname, con.conname FROM pg_constraint con "
                    "JOIN pg_class rel ON rel.oid = con.conrelid "
                    "JOIN pg_namespace ns ON ns.oid = rel.relnamespace "
                    "WHERE con.contype = 'c' AND ns.nspname = 'public'"
                )
            )
            in_database = {(table, name) for table, name in rows}
    finally:
        await engine.dispose()
    in_models = {
        (table.name, constraint.name)
        for table in Base.metadata.tables.values()
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert in_database == in_models
    assert ("inbound_mail", "ck_inbound_mail_category") in in_models
