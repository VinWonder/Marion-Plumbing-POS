"""Async PostgreSQL pool (psycopg 3). Connections are autocommit; multi-statement units use conn.transaction()."""
from __future__ import annotations

from typing import AsyncIterator

from fastapi import Request
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .settings import settings


def conninfo() -> str:
    return settings.database_url.replace("postgresql+psycopg://", "postgresql://", 1)


CONNECT_KWARGS = {
    "autocommit": True,
    "row_factory": dict_row,
    "options": f"-c search_path={settings.db_schema},public -c timezone=UTC",
}


def create_pool() -> AsyncConnectionPool:
    return AsyncConnectionPool(conninfo(), kwargs=CONNECT_KWARGS, min_size=settings.db_pool_min,
                               max_size=settings.db_pool_max, open=False, name="marion-api")


async def get_conn(request: Request) -> AsyncIterator[AsyncConnection]:
    async with request.app.state.pool.connection() as conn:
        yield conn
