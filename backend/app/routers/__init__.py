"""FastAPI domain routers."""

from app.routers.audit import router as audit_router
from app.routers.auth import router as auth_router
from app.routers.churn import router as churn_router
from app.routers.connectors import router as connectors_router
from app.routers.kpis import router as kpis_router
from app.routers.overview import router as overview_router
from app.routers.pricing import router as pricing_router
from app.routers.users import router as users_router

__all__ = [
    "audit_router",
    "auth_router",
    "churn_router",
    "connectors_router",
    "kpis_router",
    "overview_router",
    "pricing_router",
    "users_router",
]
