"""Async OLTP SQLAlchemy database manager and thread-safe DuckDB OLAP manager."""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

import duckdb
from fastapi import Depends
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings


def normalize_async_database_url(database_url: str) -> str:
    """Normalize PostgreSQL and SQLite URLs to their async SQLAlchemy driver variants."""
    if database_url.startswith("postgres://"):
        return "postgresql+asyncpg://" + database_url[len("postgres://") :]
    if database_url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + database_url[len("postgresql://") :]
    if database_url.startswith("sqlite://") and not database_url.startswith("sqlite+aiosqlite://"):
        return "sqlite+aiosqlite://" + database_url[len("sqlite://") :]
    return database_url


class DatabaseManager:
    """Manages an async SQLAlchemy 2.0 engine and `async_sessionmaker`."""

    def __init__(self, database_url: str, *, echo: bool = False) -> None:
        self.database_url = normalize_async_database_url(database_url)
        engine_kwargs: dict[str, Any] = {"echo": echo, "pool_pre_ping": True}
        if self.database_url.startswith("sqlite+aiosqlite"):
            engine_kwargs["connect_args"] = {"check_same_thread": False}
            if ":memory:" in self.database_url:
                engine_kwargs["poolclass"] = StaticPool
        else:
            engine_kwargs["pool_size"] = 10
            engine_kwargs["max_overflow"] = 20

        self.engine: AsyncEngine = create_async_engine(self.database_url, **engine_kwargs)
        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )

    async def get_session(self) -> AsyncIterator[AsyncSession]:
        """Yield an async session with rollback-on-error semantics."""
        async with self.session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    async def dispose(self) -> None:
        """Dispose the underlying async engine pool."""
        await self.engine.dispose()


class DuckDBManager:
    """Thread-safe manager for a local DuckDB OLAP database connection."""

    def __init__(self, olap_db_path: str | Path = ":memory:") -> None:
        self._olap_db_path = str(olap_db_path)
        self._lock = threading.RLock()
        self._conn: duckdb.DuckDBPyConnection | None = None

    @property
    def olap_db_path(self) -> str:
        """Configured DuckDB file path or `:memory:`."""
        return self._olap_db_path

    def _ensure_connection(self) -> duckdb.DuckDBPyConnection:
        if self._conn is None:
            if self._olap_db_path != ":memory:":
                Path(self._olap_db_path).parent.mkdir(parents=True, exist_ok=True)
            self._conn = duckdb.connect(self._olap_db_path)
        return self._conn

    @contextmanager
    def connection(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """Acquire the RLock and yield the DuckDB connection for thread-safe work."""
        with self._lock:
            yield self._ensure_connection()

    def execute(
        self,
        sql: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> list[tuple[Any, ...]]:
        """Execute a SQL statement under the RLock and return fetched rows if available."""
        with self._lock:
            conn = self._ensure_connection()
            cursor = conn.execute(sql, params) if params is not None else conn.execute(sql)
            if cursor.description is None:
                return []
            return cursor.fetchall()

    def close(self) -> None:
        """Close the DuckDB connection if open."""
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> DuckDBManager:
        with self._lock:
            self._ensure_connection()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


@lru_cache(maxsize=1)
def get_database_manager() -> DatabaseManager:
    """Return a cached DatabaseManager bound to application settings."""
    settings = get_settings()
    return DatabaseManager(settings.database_url)


@lru_cache(maxsize=1)
def get_duckdb_manager() -> DuckDBManager:
    """Return a cached DuckDBManager bound to application settings."""
    settings = get_settings()
    return DuckDBManager(settings.olap_db_path)


async def get_db_session(
    db_manager: Annotated[DatabaseManager, Depends(get_database_manager)],
) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding an async OLTP database session."""
    async for session in db_manager.get_session():
        yield session
