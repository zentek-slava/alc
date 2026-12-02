"""The LangGraph Postgres checkpointer: one thread per Conversation (thread id = its id).

Its tables (checkpoints, checkpoint_blobs, checkpoint_writes, checkpoint_migrations) are
created by `python -m alc.migrate`, not by the services, and are not part of the
SQLAlchemy models. The retention purge deletes the threads of purged Conversations.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

CHECKPOINT_TABLES = (
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
    "checkpoint_migrations",
)


def psycopg_url(database_url: str) -> str:
    """The SQLAlchemy asyncpg URL as a libpq URL for psycopg."""
    for prefix in ("postgresql+asyncpg://", "postgresql+psycopg://", "postgres://"):
        if database_url.startswith(prefix):
            return "postgresql://" + database_url[len(prefix) :]
    return database_url


@asynccontextmanager
async def open_checkpointer(database_url: str):
    async with AsyncPostgresSaver.from_conn_string(psycopg_url(database_url)) as saver:
        yield saver


@asynccontextmanager
async def open_pooled_checkpointer(database_url: str, max_size: int = 4):
    """For the worker: a small pool that replaces broken connections (a database
    restart does not leave the agent with a dead connection)."""
    pool = AsyncConnectionPool(
        psycopg_url(database_url),
        min_size=1,
        max_size=max_size,
        open=False,
        check=AsyncConnectionPool.check_connection,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    await pool.open()
    try:
        yield AsyncPostgresSaver(conn=pool)
    finally:
        await pool.close()


async def setup_checkpointer(database_url: str) -> None:
    async with open_checkpointer(database_url) as saver:
        await saver.setup()
