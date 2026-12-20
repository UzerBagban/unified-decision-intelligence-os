"""FastAPI application entrypoint, lifespan management, health checks, and router mounting."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheBackend, RedisCache, create_cache
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.dependencies import build_olap_repository, get_churn_engine, get_db_session, get_olap_repo
from app.engines.churn_decision import (
    ChurnDecisionEngine,
    ModelArtifactNotFoundError,
)
from app.engines.churn_decision import (
    InMemoryCache as ChurnInMemoryCache,
)
from app.engines.kpi_anomaly import KPIAnomalyEngine
from app.engines.pricing_guardrail import PricingGuardrailEngine
from app.repositories import ClickHouseOLAPRepository, DuckDBOLAPRepository, OLAPRepository
from app.routers import (
    audit_router,
    auth_router,
    churn_router,
    connectors_router,
    kpis_router,
    overview_router,
    pricing_router,
    users_router,
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize and cleanly tear down OLTP, OLAP, cache, and domain engines."""
    settings = getattr(app.state, "settings", None)
    if not isinstance(settings, Settings):
        settings = get_settings()
        app.state.settings = settings

    created_db = False
    created_olap = False
    created_cache = False
    db_manager: DatabaseManager | None = None
    olap_repo: OLAPRepository | None = None
    cache: CacheBackend | None = None

    async def _cleanup() -> None:
        if created_cache and isinstance(cache, RedisCache):
            await cache.close()
        if created_olap and isinstance(olap_repo, (DuckDBOLAPRepository, ClickHouseOLAPRepository)):
            olap_repo.close()
        if created_db and db_manager is not None:
            await db_manager.dispose()

    try:
        existing_db = getattr(app.state, "db_manager", None)
        if isinstance(existing_db, DatabaseManager):
            db_manager = existing_db
        else:
            db_manager = DatabaseManager(settings.database_url)
            app.state.db_manager = db_manager
            created_db = True

        existing_olap = getattr(app.state, "olap_repo", None)
        if isinstance(existing_olap, OLAPRepository):
            olap_repo = existing_olap
        else:
            olap_repo = build_olap_repository(settings)
            olap_repo.ensure_schema()
            app.state.olap_repo = olap_repo
            created_olap = True

        existing_cache = getattr(app.state, "cache", None)
        if isinstance(existing_cache, CacheBackend):
            cache = existing_cache
        else:
            cache = create_cache(settings)
            app.state.cache = cache
            created_cache = True

        if not isinstance(getattr(app.state, "kpi_engine", None), KPIAnomalyEngine):
            app.state.kpi_engine = KPIAnomalyEngine(
                olap_repo=olap_repo,
                cache=cache,
                z_threshold=settings.kpi_anomaly_z_threshold,
            )

        if getattr(app.state, "churn_engine", None) is None:
            try:
                app.state.churn_engine = ChurnDecisionEngine.from_registry(
                    settings.model_registry_dir,
                    cache=ChurnInMemoryCache(),
                )
            except ModelArtifactNotFoundError:
                logger.info(
                    "No churn model artifact found in %s; "
                    "/api/churn/accounts/{id} will omit ML outputs.",
                    settings.model_registry_dir,
                )
                app.state.churn_engine = None
        app.state.churn_engine_initialized = True

        if not isinstance(getattr(app.state, "pricing_engine", None), PricingGuardrailEngine):
            app.state.pricing_engine = PricingGuardrailEngine()
    except Exception:
        await _cleanup()
        raise

    try:
        yield
    finally:
        await _cleanup()


def _sanitize_json_value(value: Any) -> Any:
    """Replace non-finite floats so RequestValidationError responses serialize safely."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _sanitize_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_json_value(item) for item in value]
    return value


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construct and configure the FastAPI application."""
    resolved_settings = settings or get_settings()
    application = FastAPI(
        title="Unified Decision Intelligence OS",
        version="0.1.0",
        description="Cross-module KPI Anomaly, Churn Retention, and Pricing Guardrail API.",
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings

    @application.exception_handler(RequestValidationError)
    async def _validation_exception_handler(
        _request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        sanitized = _sanitize_json_value(jsonable_encoder(exc.errors()))
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={"detail": sanitized},
        )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Accept", "X-Request-ID"],
    )

    @application.middleware("http")
    async def add_security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        if resolved_settings.app_env.strip().lower() not in {
            "development",
            "dev",
            "test",
            "testing",
        }:
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

    @application.get("/health", tags=["system"])
    async def health_check() -> dict[str, str]:
        """Liveness probe returning process health."""
        return {
            "status": "ok",
            "service": "udios-api",
            "env": resolved_settings.app_env,
        }

    @application.get("/ready", tags=["system"])
    async def readiness_check(
        request: Request,
        session: Annotated[AsyncSession, Depends(get_db_session)],
        olap_repo: Annotated[OLAPRepository, Depends(get_olap_repo)],
    ) -> dict[str, Any]:
        """Readiness probe verifying OLTP, OLAP, and model registry availability."""
        try:
            await session.execute(text("SELECT 1"))
            await asyncio.to_thread(olap_repo.get_accounts, "__healthcheck__")
        except Exception as exc:
            logger.error("Readiness check failed: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Service dependencies not ready.",
            ) from exc

        churn_engine = get_churn_engine(request)
        return {
            "status": "ready",
            "oltp": "ok",
            "olap": "ok",
            "churn_model_loaded": churn_engine is not None,
        }

    application.include_router(auth_router)
    application.include_router(overview_router)
    application.include_router(kpis_router)
    application.include_router(churn_router)
    application.include_router(pricing_router)
    application.include_router(audit_router)
    application.include_router(connectors_router)
    application.include_router(users_router)

    return application


app = create_app()
