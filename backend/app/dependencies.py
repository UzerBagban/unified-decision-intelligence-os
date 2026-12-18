"""FastAPI dependency providers reading from `request.app.state` with clean defaults."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, cast

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheBackend, create_cache
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.core.security import get_active_settings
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
from app.repositories import ClickHouseOLAPRepository, DuckDBOLAPRepository, OLAPRepository


def build_olap_repository(
    settings: Settings,
) -> DuckDBOLAPRepository | ClickHouseOLAPRepository:
    """Construct the configured OLAP repository adapter."""
    if settings.olap_engine == "clickhouse":
        return ClickHouseOLAPRepository(
            url=settings.clickhouse_url,
            database=settings.clickhouse_database,
            user=settings.clickhouse_user,
            password=settings.clickhouse_password,
            timeout_seconds=settings.clickhouse_timeout_seconds,
        )
    return DuckDBOLAPRepository(db_path=settings.olap_db_path)


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield an async OLTP session from `app.state.db_manager` or active settings."""
    db_manager = getattr(request.app.state, "db_manager", None)
    if not isinstance(db_manager, DatabaseManager):
        settings = get_active_settings(request) if hasattr(request, "app") else get_settings()
        db_manager = DatabaseManager(settings.database_url)
        request.app.state.db_manager = db_manager
    async for session in db_manager.get_session():
        yield session


def get_olap_repo(request: Request) -> OLAPRepository:
    """Return the OLAP repository from `app.state.olap_repo` or initialize default."""
    repo = getattr(request.app.state, "olap_repo", None)
    if isinstance(repo, OLAPRepository):
        return repo
    settings = get_active_settings(request) if hasattr(request, "app") else get_settings()
    default_repo = build_olap_repository(settings)
    default_repo.ensure_schema()
    request.app.state.olap_repo = default_repo
    return default_repo


def get_cache(request: Request) -> CacheBackend:
    """Return the async cache backend from `app.state.cache` or create a default instance."""
    cache = getattr(request.app.state, "cache", None)
    if isinstance(cache, CacheBackend):
        return cache
    settings = get_active_settings(request) if hasattr(request, "app") else get_settings()
    default_cache = create_cache(settings)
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
    settings = get_active_settings(request) if hasattr(request, "app") else get_settings()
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
    if getattr(request.app.state, "churn_engine_initialized", False):
        return None
    settings = get_active_settings(request) if hasattr(request, "app") else get_settings()
    try:
        loaded = ChurnDecisionEngine.from_registry(
            settings.model_registry_dir,
            cache=ChurnInMemoryCache(),
        )
    except ModelArtifactNotFoundError:
        request.app.state.churn_engine_initialized = True
        return None
    request.app.state.churn_engine = loaded
    request.app.state.churn_engine_initialized = True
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
