"""Repository abstractions and storage adapters."""

from app.repositories.clickhouse import ClickHouseOLAPRepository
from app.repositories.olap import (
    ALLOWED_DIMENSIONS,
    AccountSnapshot,
    DuckDBOLAPRepository,
    KPIFactRecord,
    KPISeriesPoint,
    OLAPRepository,
    OverviewMetrics,
    ParetoContributor,
    SKUChannelRecord,
    validate_dimension,
)

__all__ = [
    "ALLOWED_DIMENSIONS",
    "AccountSnapshot",
    "ClickHouseOLAPRepository",
    "DuckDBOLAPRepository",
    "KPIFactRecord",
    "KPISeriesPoint",
    "OLAPRepository",
    "OverviewMetrics",
    "ParetoContributor",
    "SKUChannelRecord",
    "validate_dimension",
]
