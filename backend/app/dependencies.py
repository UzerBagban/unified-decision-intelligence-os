"""FastAPI dependency providers reading from `request.app.state` with clean defaults."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, cast

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheBackend, create_cache
from app.core.config import get_settings
from app.core.database import DatabaseManager, get_database_manager
from app.engines.churn_decision import (
    ChurnDecisionEngine,
    ModelArtifactNotFoundError,
)
from app.engines.churn_decision import (
    InMemoryCache as ChurnInMemoryCache,
)
from app.engines.event_bus import CrossModuleEventBus
from app.engines.kpi_anomaly import KPIAnomalyEngine
from app.engines.pricing_guardrail import PricingGuardrailEngine
from app.repositories.olap import DuckDBOLAPRepository, OLAPRepository


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield an async OLTP session from `app.state.db_manager` or the default manager."""
    db_manager = getattr(request.app.state, "db_manager", None)
    if not isinstance(db_manager, DatabaseManager):
        db_manager = get_database_manager()
        request.app.state.db_manager = db_manager
    async for session in db_manager.get_session():
        yield session


def get_olap_repo(request: Request) -> OLAPRepository:
    """Return the OLAP repository from `app.state.olap_repo` or initialize DuckDB default."""
    repo = getattr(request.app.state, "olap_repo", None)
    if isinstance(repo, OLAPRepository):
        return repo
    settings = get_settings()
    if settings.olap_engine == "clickhouse":
        raise NotImplementedError(
            "ClickHouse OLAPRepository is not implemented; configure OLAP_ENGINE=duckdb."
        )
    default_repo = DuckDBOLAPRepository(db_path=settings.olap_db_path)
    default_repo.ensure_schema()
    request.app.state.olap_repo = default_repo
    return default_repo


def get_cache(request: Request) -> CacheBackend:
    """Return the async cache backend from `app.state.cache` or create a default instance."""
    cache = getattr(request.app.state, "cache", None)
    if isinstance(cache, CacheBackend):
        return cache
    default_cache = create_cache(get_settings())
    request.app.state.cache = default_cache
    return default_cache


def get_kpi_engine(
    request: Request,
    olap_repo: Annotated[OLAPRepository, Depends(get_olap_repo)],
    cache: Annotated[CacheBackend, Depends(get_cache)],
) -> KPIAnomalyEngine:
    """Return `KPIAnomalyEngine` from `app.state.kpi_engine` or construct one."""
    engine = getattr(request.app.state, "kpi_engine", None)
    if isinstance(engine, KPIAnomalyEngine):
        return engine
    settings = get_settings()
    return KPIAnomalyEngine(
        olap_repo=olap_repo,
        cache=cache,
        z_threshold=settings.kpi_anomaly_z_threshold,
    )


def get_churn_engine(request: Request) -> ChurnDecisionEngine | None:
    """Return `ChurnDecisionEngine` from `app.state.churn_engine` or load from registry."""
    engine = getattr(request.app.state, "churn_engine", None)
    if isinstance(engine, ChurnDecisionEngine):
        return engine
    settings = get_settings()
    try:
        loaded = ChurnDecisionEngine.from_registry(
            settings.model_registry_dir,
            cache=ChurnInMemoryCache(),
        )
    except ModelArtifactNotFoundError:
        return None
    request.app.state.churn_engine = loaded
    return loaded


def get_pricing_engine(request: Request) -> PricingGuardrailEngine:
    """Return `PricingGuardrailEngine` from `app.state.pricing_engine` or construct one."""
    engine = getattr(request.app.state, "pricing_engine", None)
    if isinstance(engine, PricingGuardrailEngine):
        return engine
    default_engine = PricingGuardrailEngine()
    request.app.state.pricing_engine = default_engine
    return default_engine


def get_event_bus(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    olap_repo: Annotated[OLAPRepository, Depends(get_olap_repo)],
    kpi_engine: Annotated[KPIAnomalyEngine, Depends(get_kpi_engine)],
) -> CrossModuleEventBus:
    """Return `CrossModuleEventBus` from `app.state.event_bus` or construct per-request."""
    bus = getattr(request.app.state, "event_bus", None)
    if isinstance(bus, CrossModuleEventBus):
        return bus
    # DuckDBOLAPRepository / OLAPRepository implementations used here support get_accounts.
    return CrossModuleEventBus(
        session=session,
        olap_repo=cast("DuckDBOLAPRepository", olap_repo),
        kpi_engine=kpi_engine,
    )
