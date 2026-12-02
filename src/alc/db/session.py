from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine


def make_engine(database_url: str) -> AsyncEngine:
    # hide_parameters: a failing statement's exception text must not carry bound values
    # (mail subjects, bodies, addresses) into logs (checklist A7).
    return create_async_engine(
        database_url, pool_pre_ping=True, pool_size=5, max_overflow=5, hide_parameters=True
    )


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)
