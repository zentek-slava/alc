"""Apply database migrations and seed the admin user.

Run with `python -m alc.migrate`. Safe to run concurrently (advisory lock) and repeatedly.
"""

from __future__ import annotations

import asyncio
from importlib import resources

from alembic import command
from alembic.config import Config
from sqlalchemy import func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from alc.agent.checkpoint import setup_checkpointer
from alc.auth import hash_password
from alc.config import Settings, get_settings
from alc.db.models import AppUserRow
from alc.db.session import make_engine
from alc.logging import configure_logging, get_logger

log = get_logger(__name__)

MIGRATION_LOCK_ID = 0x414C43  # "ALC"
CHECKPOINT_LOCK_ID = 0x414C4347  # "ALCG"


def alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(resources.files("alc.db") / "migrations"))
    return cfg


def _upgrade(sync_connection) -> None:
    cfg = alembic_config()
    cfg.attributes["connection"] = sync_connection
    command.upgrade(cfg, "head")


async def lock(conn: AsyncConnection) -> None:
    """Serialise concurrent migrate runs until the surrounding transaction ends."""
    await conn.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": MIGRATION_LOCK_ID})


async def upgrade(conn: AsyncConnection) -> None:
    await lock(conn)
    await conn.run_sync(_upgrade)


async def seed_admin(conn: AsyncConnection, settings: Settings) -> bool:
    """Create the admin user if no user exists yet. Returns True if one was created.

    Runs on the connection that holds the migration lock, so two concurrent runs cannot
    both see an empty app_user table.
    """
    password = settings.admin_password.get_secret_value()
    if not settings.admin_username or not password:
        log.warning("admin_not_seeded", reason="ADMIN_USERNAME or ADMIN_PASSWORD empty")
        return False
    if (await conn.scalar(select(func.count()).select_from(AppUserRow))) > 0:
        return False
    password_hash = await asyncio.to_thread(hash_password, password)
    await conn.execute(
        insert(AppUserRow).values(username=settings.admin_username, password_hash=password_hash)
    )
    log.info("admin_seeded")
    return True


async def run(settings: Settings) -> None:
    engine = make_engine(settings.database_url)
    try:
        # One transaction: the advisory lock covers the upgrade and the seed.
        async with engine.begin() as conn:
            await upgrade(conn)
            log.info("migrations_applied")
            await seed_admin(conn, settings)
        # The LangGraph checkpoint tables. Its migrations build indexes CONCURRENTLY,
        # which would wait for the transaction above, so they run after it under a
        # session-level lock on an autocommit connection. The lock is polled, not awaited:
        # a session blocked inside pg_advisory_lock holds a snapshot that the other
        # run's CONCURRENTLY build would wait for.
        async with engine.connect() as conn:
            conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            lock_sql = text("SELECT pg_try_advisory_lock(:id)")
            while not await conn.scalar(lock_sql, {"id": CHECKPOINT_LOCK_ID}):  # noqa: ASYNC110
                await asyncio.sleep(0.5)
            try:
                await setup_checkpointer(settings.database_url)
            finally:
                await conn.execute(
                    text("SELECT pg_advisory_unlock(:id)"), {"id": CHECKPOINT_LOCK_ID}
                )
        log.info("checkpointer_ready")
    finally:
        await engine.dispose()


def main() -> None:
    configure_logging("migrate")
    asyncio.run(run(get_settings()))


if __name__ == "__main__":
    main()
