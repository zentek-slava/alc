"""Alembic environment. Invoked from `python -m alc.migrate`, which passes a connection."""

from __future__ import annotations

from alembic import context

from alc.db.models import Base

target_metadata = Base.metadata
# Created by the LangGraph checkpointer (alc.agent.checkpoint), not by these migrations.
EXTERNAL_TABLES = {"checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations"}


def include_name(name, type_, parent_names) -> bool:
    return not (type_ == "table" and name in EXTERNAL_TABLES)


def run_migrations_online() -> None:
    connection = context.config.attributes.get("connection")
    if connection is None:
        raise RuntimeError("Run migrations with `python -m alc.migrate`.")
    context.configure(
        connection=connection, target_metadata=target_metadata, include_name=include_name
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    raise RuntimeError("Offline migrations are not supported.")
run_migrations_online()
