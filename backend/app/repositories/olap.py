"""OLAP repository abstraction and DuckDB analytical adapter."""

from __future__ import annotations

import math
import threading
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Protocol, runtime_checkable

import duckdb
from pydantic import BaseModel, ConfigDict, Field

ALLOWED_DIMENSIONS: frozenset[str] = frozenset({"region", "channel", "segment", "plan_tier"})

_DIMENSION_COLUMNS: dict[str, str] = {
    "region": "region",
    "channel": "channel",
    "segment": "segment",
    "plan_tier": "plan_tier",
}

_AT_RISK_CHURN_THRESHOLD = 0.5


def validate_dimension(dimension: str) -> str:
    """Validate and resolve a drill-down dimension against ALLOWED_DIMENSIONS."""
    resolved = _DIMENSION_COLUMNS.get(dimension)
    if resolved is None:
        allowed = ", ".join(sorted(ALLOWED_DIMENSIONS))
        raise ValueError(f"Unsupported dimension {dimension!r}; allowed dimensions: {allowed}")
    return resolved


def _validate_tenant_id(tenant_id: str) -> str:
    """Ensure every OLAP query receives a non-empty tenant identifier."""
    if not tenant_id or not tenant_id.strip():
        raise ValueError("tenant_id must be a non-empty string")
    return tenant_id


class KPIFactRecord(BaseModel):
    """Single daily dimensional KPI observation stored in ``kpi_fact_daily``."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    metric_date: date
    metric_name: str
    region: str
    channel: str
    segment: str
    plan_tier: str
    metric_value: float


class KPISeriesPoint(BaseModel):
    """Aggregated daily KPI time-series point."""

    model_config = ConfigDict(frozen=True)

    metric_date: date
    metric_name: str
    value: float
    sample_count: int = Field(ge=0)


class ParetoContributor(BaseModel):
    """Dimensional Pareto contributor comparing target date against a baseline window."""

    model_config = ConfigDict(frozen=True)

    dimension: str
    dimension_value: str
    current_value: float
    baseline_value: float
    delta: float
    delta_pct: float
    contribution_pct: float
    cumulative_pct: float


class AccountSnapshot(BaseModel):
    """Latest account risk and firmographic/behavioral feature snapshot."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    account_id: str
    account_name: str
    snapshot_date: date
    region: str
    channel: str
    segment: str
    plan_tier: str
    arr: float
    churn_probability: float
    saveability: float
    expected_save_value: float
    usage_score: float = 0.0
    tenure_months: int = 0
    seats: int = 1
    discount_pct: float = 0.0
    top_driver: str | None = None


class SKUChannelRecord(BaseModel):
    """SKU pricing, unit-cost floor, and margin state for a sales channel."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    sku_id: str
    sku_name: str
    channel: str
    list_price: float
    unit_cost: float
    channel_fee_pct: float
    discount_pct: float
    net_price: float
    cost_floor: float
    margin_pct: float
    is_floor_breach: bool
    effective_date: date


class OverviewMetrics(BaseModel):
    """Cross-domain executive overview KPIs scoped to a tenant and date window."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    start_date: date
    end_date: date
    net_revenue_retention: float
    gross_margin_pct: float
    total_arr: float
    expected_save_value_at_risk: float
    total_accounts: int
    at_risk_accounts: int
    floor_breach_count: int
    kpi_observation_count: int


@runtime_checkable
class OLAPRepository(Protocol):
    """Liskov-substitutable analytical storage interface (DuckDB / ClickHouse)."""

    def ensure_schema(self) -> None:
        """Create analytical tables and indexes if they do not exist."""
        ...

    def upsert_kpi_facts(self, records: Sequence[KPIFactRecord]) -> None:
        """Insert or replace daily KPI fact records."""
        ...

    def get_kpi_series(
        self,
        tenant_id: str,
        metric_name: str,
        start_date: date,
        end_date: date,
        dimension_filters: dict[str, str] | None = None,
    ) -> list[KPISeriesPoint]:
        """Return ordered daily KPI points for a tenant, metric, date window, and filters."""
        ...

    def get_dimensional_pareto(
        self,
        tenant_id: str,
        metric_name: str,
        dimension: str,
        target_date: date,
        baseline_start: date,
        baseline_end: date,
    ) -> list[ParetoContributor]:
        """Rank dimension contributors by absolute delta from baseline to target_date."""
        ...

    def get_accounts(self, tenant_id: str) -> list[AccountSnapshot]:
        """Return latest account snapshots for a tenant ordered by Expected Save Value."""
        ...

    def get_account_by_id(self, tenant_id: str, account_id: str) -> AccountSnapshot | None:
        """Return the latest snapshot for a single account within a tenant, or None."""
        ...

    def get_sku_channel_records(
        self,
        tenant_id: str,
        channel: str | None = None,
    ) -> list[SKUChannelRecord]:
        """Return latest SKU-channel pricing records for a tenant, optionally filtered."""
        ...

    def get_overview_metrics(
        self,
        tenant_id: str,
        start_date: date,
        end_date: date,
    ) -> OverviewMetrics:
        """Return aggregated cross-module KPIs for the executive overview."""
        ...


_DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS kpi_fact_daily (
        tenant_id VARCHAR NOT NULL,
        metric_date DATE NOT NULL,
        metric_name VARCHAR NOT NULL,
        region VARCHAR NOT NULL,
        channel VARCHAR NOT NULL,
        segment VARCHAR NOT NULL,
        plan_tier VARCHAR NOT NULL,
        metric_value DOUBLE NOT NULL,
        PRIMARY KEY (
            tenant_id,
            metric_date,
            metric_name,
            region,
            channel,
            segment,
            plan_tier
        )
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS account_feature_snapshots (
        tenant_id VARCHAR NOT NULL,
        account_id VARCHAR NOT NULL,
        account_name VARCHAR NOT NULL,
        snapshot_date DATE NOT NULL,
        region VARCHAR NOT NULL,
        channel VARCHAR NOT NULL,
        segment VARCHAR NOT NULL,
        plan_tier VARCHAR NOT NULL,
        arr DOUBLE NOT NULL,
        churn_probability DOUBLE NOT NULL,
        saveability DOUBLE NOT NULL,
        usage_score DOUBLE NOT NULL DEFAULT 0.0,
        tenure_months INTEGER NOT NULL DEFAULT 0,
        seats INTEGER NOT NULL DEFAULT 1,
        discount_pct DOUBLE NOT NULL DEFAULT 0.0,
        top_driver VARCHAR,
        PRIMARY KEY (tenant_id, account_id, snapshot_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sku_channel_pricing (
        tenant_id VARCHAR NOT NULL,
        sku_id VARCHAR NOT NULL,
        sku_name VARCHAR NOT NULL,
        channel VARCHAR NOT NULL,
        list_price DOUBLE NOT NULL,
        unit_cost DOUBLE NOT NULL,
        channel_fee_pct DOUBLE NOT NULL,
        discount_pct DOUBLE NOT NULL,
        net_price DOUBLE NOT NULL,
        cost_floor DOUBLE NOT NULL,
        margin_pct DOUBLE NOT NULL,
        is_floor_breach BOOLEAN NOT NULL,
        effective_date DATE NOT NULL,
        PRIMARY KEY (tenant_id, sku_id, channel, effective_date)
    )
    """,
)

_RATIO_METRICS: frozenset[str] = frozenset({"gross_margin_pct", "net_revenue_retention"})


def _is_ratio_metric(metric_name: str) -> bool:
    """Return True when a metric represents a percentage/rate and must be averaged across slices."""
    normalized = metric_name.strip().lower()
    return (
        normalized in _RATIO_METRICS
        or normalized.endswith("_pct")
        or normalized.endswith("_rate")
        or normalized.endswith("_ratio")
        or "retention" in normalized
    )


_SQL_KPI_SERIES_SUM = """
SELECT
    metric_date,
    metric_name,
    SUM(metric_value) AS total_value,
    COUNT(*) AS sample_count
FROM kpi_fact_daily
WHERE tenant_id = ?
  AND metric_name = ?
  AND metric_date >= ?
  AND metric_date <= ?
  AND (CAST(? AS VARCHAR) IS NULL OR region = CAST(? AS VARCHAR))
  AND (CAST(? AS VARCHAR) IS NULL OR channel = CAST(? AS VARCHAR))
  AND (CAST(? AS VARCHAR) IS NULL OR segment = CAST(? AS VARCHAR))
  AND (CAST(? AS VARCHAR) IS NULL OR plan_tier = CAST(? AS VARCHAR))
GROUP BY metric_date, metric_name
ORDER BY metric_date ASC
"""

_SQL_KPI_SERIES_AVG = """
SELECT
    metric_date,
    metric_name,
    AVG(metric_value) AS total_value,
    COUNT(*) AS sample_count
FROM kpi_fact_daily
WHERE tenant_id = ?
  AND metric_name = ?
  AND metric_date >= ?
  AND metric_date <= ?
  AND (CAST(? AS VARCHAR) IS NULL OR region = CAST(? AS VARCHAR))
  AND (CAST(? AS VARCHAR) IS NULL OR channel = CAST(? AS VARCHAR))
  AND (CAST(? AS VARCHAR) IS NULL OR segment = CAST(? AS VARCHAR))
  AND (CAST(? AS VARCHAR) IS NULL OR plan_tier = CAST(? AS VARCHAR))
GROUP BY metric_date, metric_name
ORDER BY metric_date ASC
"""

_SQL_DIMENSIONAL_PARETO_SUM = """
WITH daily_by_dim AS (
    SELECT
        CASE CAST(? AS VARCHAR)
            WHEN 'region' THEN region
            WHEN 'channel' THEN channel
            WHEN 'segment' THEN segment
            WHEN 'plan_tier' THEN plan_tier
        END AS dimension_value,
        metric_date,
        SUM(metric_value) AS day_value
    FROM kpi_fact_daily
    WHERE tenant_id = ?
      AND metric_name = ?
      AND (metric_date = ? OR (metric_date >= ? AND metric_date <= ?))
    GROUP BY 1, metric_date
)
SELECT
    dimension_value,
    COALESCE(SUM(CASE WHEN metric_date = ? THEN day_value ELSE 0.0 END), 0.0) AS current_value,
    COALESCE(
        AVG(CASE WHEN metric_date >= ? AND metric_date <= ? THEN day_value END),
        0.0
    ) AS baseline_value
FROM daily_by_dim
GROUP BY dimension_value
"""

_SQL_DIMENSIONAL_PARETO_AVG = """
WITH daily_by_dim AS (
    SELECT
        CASE CAST(? AS VARCHAR)
            WHEN 'region' THEN region
            WHEN 'channel' THEN channel
            WHEN 'segment' THEN segment
            WHEN 'plan_tier' THEN plan_tier
        END AS dimension_value,
        metric_date,
        AVG(metric_value) AS day_value
    FROM kpi_fact_daily
    WHERE tenant_id = ?
      AND metric_name = ?
      AND (metric_date = ? OR (metric_date >= ? AND metric_date <= ?))
    GROUP BY 1, metric_date
)
SELECT
    dimension_value,
    COALESCE(SUM(CASE WHEN metric_date = ? THEN day_value ELSE 0.0 END), 0.0) AS current_value,
    COALESCE(
        AVG(CASE WHEN metric_date >= ? AND metric_date <= ? THEN day_value END),
        0.0
    ) AS baseline_value
FROM daily_by_dim
GROUP BY dimension_value
"""

_SQL_GET_ACCOUNTS = """
SELECT
    tenant_id,
    account_id,
    account_name,
    snapshot_date,
    region,
    channel,
    segment,
    plan_tier,
    arr,
    churn_probability,
    saveability,
    (arr * churn_probability * saveability) AS expected_save_value,
    usage_score,
    tenure_months,
    seats,
    discount_pct,
    top_driver
FROM account_feature_snapshots
WHERE tenant_id = ?
QUALIFY ROW_NUMBER() OVER (PARTITION BY account_id ORDER BY snapshot_date DESC) = 1
ORDER BY expected_save_value DESC, account_id ASC
"""

_SQL_GET_ACCOUNT_BY_ID = """
SELECT
    tenant_id,
    account_id,
    account_name,
    snapshot_date,
    region,
    channel,
    segment,
    plan_tier,
    arr,
    churn_probability,
    saveability,
    (arr * churn_probability * saveability) AS expected_save_value,
    usage_score,
    tenure_months,
    seats,
    discount_pct,
    top_driver
FROM account_feature_snapshots
WHERE tenant_id = ?
  AND account_id = ?
QUALIFY ROW_NUMBER() OVER (PARTITION BY account_id ORDER BY snapshot_date DESC) = 1
"""

_SQL_GET_SKU_CHANNEL_RECORDS = """
SELECT
    tenant_id,
    sku_id,
    sku_name,
    channel,
    list_price,
    unit_cost,
    channel_fee_pct,
    discount_pct,
    net_price,
    cost_floor,
    margin_pct,
    is_floor_breach,
    effective_date
FROM sku_channel_pricing
WHERE tenant_id = ?
  AND (CAST(? AS VARCHAR) IS NULL OR channel = CAST(? AS VARCHAR))
QUALIFY ROW_NUMBER() OVER (PARTITION BY sku_id, channel ORDER BY effective_date DESC) = 1
ORDER BY is_floor_breach DESC, margin_pct ASC, sku_id ASC, channel ASC
"""

_SQL_OVERVIEW_KPIS = """
SELECT
    COALESCE(
        AVG(CASE WHEN metric_name = 'net_revenue_retention' THEN metric_value END),
        0.0
    ) AS net_revenue_retention,
    COALESCE(
        AVG(CASE WHEN metric_name = 'gross_margin_pct' THEN metric_value END),
        0.0
    ) AS gross_margin_pct,
    COUNT(*) AS kpi_observation_count
FROM kpi_fact_daily
WHERE tenant_id = ?
  AND metric_date >= ?
  AND metric_date <= ?
"""

_SQL_OVERVIEW_ACCOUNTS = """
WITH latest_accounts AS (
    SELECT
        account_id,
        arr,
        churn_probability,
        saveability
    FROM account_feature_snapshots
    WHERE tenant_id = ?
      AND snapshot_date <= ?
    QUALIFY ROW_NUMBER() OVER (PARTITION BY account_id ORDER BY snapshot_date DESC) = 1
)
SELECT
    COALESCE(SUM(arr), 0.0) AS total_arr,
    COALESCE(SUM(arr * churn_probability * saveability), 0.0) AS expected_save_value_at_risk,
    COUNT(*) AS total_accounts,
    COALESCE(SUM(CASE WHEN churn_probability >= ? THEN 1 ELSE 0 END), 0) AS at_risk_accounts
FROM latest_accounts
"""

_SQL_OVERVIEW_PRICING = """
WITH latest_skus AS (
    SELECT
        sku_id,
        channel,
        is_floor_breach
    FROM sku_channel_pricing
    WHERE tenant_id = ?
      AND effective_date <= ?
    QUALIFY ROW_NUMBER() OVER (PARTITION BY sku_id, channel ORDER BY effective_date DESC) = 1
)
SELECT
    COALESCE(SUM(CASE WHEN is_floor_breach THEN 1 ELSE 0 END), 0) AS floor_breach_count
FROM latest_skus
"""


def _row_to_account_snapshot(row: tuple[object, ...]) -> AccountSnapshot:
    """Map a SQL row from ``account_feature_snapshots`` into ``AccountSnapshot``."""
    snapshot_date = row[3]
    if not isinstance(snapshot_date, date):
        raise TypeError(f"Expected date for snapshot_date, got {type(snapshot_date).__name__}")
    return AccountSnapshot(
        tenant_id=str(row[0]),
        account_id=str(row[1]),
        account_name=str(row[2]),
        snapshot_date=snapshot_date,
        region=str(row[4]),
        channel=str(row[5]),
        segment=str(row[6]),
        plan_tier=str(row[7]),
        arr=float(row[8]),  # type: ignore[arg-type]
        churn_probability=float(row[9]),  # type: ignore[arg-type]
        saveability=float(row[10]),  # type: ignore[arg-type]
        expected_save_value=float(row[11]),  # type: ignore[arg-type]
        usage_score=float(row[12]),  # type: ignore[arg-type]
        tenure_months=int(row[13]),  # type: ignore[call-overload]
        seats=int(row[14]),  # type: ignore[call-overload]
        discount_pct=float(row[15]),  # type: ignore[arg-type]
        top_driver=str(row[16]) if row[16] is not None else None,
    )


def _finite_or_zero(value: object) -> float:
    """Convert an OLAP numeric value to float, replacing None/NaN/Inf/invalid with 0.0."""
    if value is None or isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float, Decimal, str)):
        try:
            parsed = float(value)
        except (ValueError, TypeError):
            return 0.0
        return parsed if math.isfinite(parsed) else 0.0
    return 0.0


class DuckDBOLAPRepository:
    """Thread-safe DuckDB implementation of :class:`OLAPRepository`."""

    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection | None = None,
        *,
        db_path: str = ":memory:",
        lock: threading.RLock | None = None,
    ) -> None:
        self._owns_connection = connection is None
        if connection is not None:
            self._conn = connection
        else:
            if db_path != ":memory:":
                Path(db_path).parent.mkdir(parents=True, exist_ok=True)
            self._conn = duckdb.connect(db_path)
        self._lock = lock if lock is not None else threading.RLock()

    def close(self) -> None:
        """Close the underlying DuckDB connection if owned by this repository."""
        if self._owns_connection:
            with self._lock:
                self._conn.close()

    def ensure_schema(self) -> None:
        """Create analytical tables if they do not already exist."""
        with self._lock:
            for ddl in _DDL_STATEMENTS:
                self._conn.execute(ddl)

    def upsert_kpi_facts(self, records: Sequence[KPIFactRecord]) -> None:
        """Insert or replace daily KPI fact rows."""
        if not records:
            return
        rows = [
            (
                _validate_tenant_id(r.tenant_id),
                r.metric_date,
                r.metric_name,
                r.region,
                r.channel,
                r.segment,
                r.plan_tier,
                r.metric_value,
            )
            for r in records
        ]
        sql = """
        INSERT OR REPLACE INTO kpi_fact_daily (
            tenant_id, metric_date, metric_name, region, channel, segment, plan_tier, metric_value
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """
        with self._lock:
            self._conn.executemany(sql, rows)

    def upsert_account_snapshots(self, snapshots: Sequence[AccountSnapshot]) -> None:
        """Insert or replace account feature snapshot rows."""
        if not snapshots:
            return
        rows = [
            (
                _validate_tenant_id(s.tenant_id),
                s.account_id,
                s.account_name,
                s.snapshot_date,
                s.region,
                s.channel,
                s.segment,
                s.plan_tier,
                s.arr,
                s.churn_probability,
                s.saveability,
                s.usage_score,
                s.tenure_months,
                s.seats,
                s.discount_pct,
                s.top_driver,
            )
            for s in snapshots
        ]
        sql = """
        INSERT OR REPLACE INTO account_feature_snapshots (
            tenant_id, account_id, account_name, snapshot_date,
            region, channel, segment, plan_tier,
            arr, churn_probability, saveability, usage_score,
            tenure_months, seats, discount_pct, top_driver
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        with self._lock:
            self._conn.executemany(sql, rows)

    def upsert_sku_channel_records(self, records: Sequence[SKUChannelRecord]) -> None:
        """Insert or replace SKU-channel pricing rows."""
        if not records:
            return
        rows = [
            (
                _validate_tenant_id(r.tenant_id),
                r.sku_id,
                r.sku_name,
                r.channel,
                r.list_price,
                r.unit_cost,
                r.channel_fee_pct,
                r.discount_pct,
                r.net_price,
                r.cost_floor,
                r.margin_pct,
                r.is_floor_breach,
                r.effective_date,
            )
            for r in records
        ]
        sql = """
        INSERT OR REPLACE INTO sku_channel_pricing (
            tenant_id, sku_id, sku_name, channel, list_price, unit_cost,
            channel_fee_pct, discount_pct, net_price, cost_floor,
            margin_pct, is_floor_breach, effective_date
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        with self._lock:
            self._conn.executemany(sql, rows)

    def get_kpi_series(
        self,
        tenant_id: str,
        metric_name: str,
        start_date: date,
        end_date: date,
        dimension_filters: dict[str, str] | None = None,
    ) -> list[KPISeriesPoint]:
        """Return daily aggregated KPI time series filtered by tenant and optional dimensions."""
        validated_tenant = _validate_tenant_id(tenant_id)
        normalized_filters: dict[str, str] = {}
        if dimension_filters:
            for key, value in dimension_filters.items():
                canonical = validate_dimension(key)
                normalized_filters[canonical] = value

        region_val = normalized_filters.get("region")
        channel_val = normalized_filters.get("channel")
        segment_val = normalized_filters.get("segment")
        plan_tier_val = normalized_filters.get("plan_tier")

        params = (
            validated_tenant,
            metric_name,
            start_date,
            end_date,
            region_val,
            region_val,
            channel_val,
            channel_val,
            segment_val,
            segment_val,
            plan_tier_val,
            plan_tier_val,
        )
        series_sql = _SQL_KPI_SERIES_AVG if _is_ratio_metric(metric_name) else _SQL_KPI_SERIES_SUM
        with self._lock:
            rows = self._conn.execute(series_sql, params).fetchall()

        points: list[KPISeriesPoint] = []
        for row in rows:
            metric_date = row[0]
            if not isinstance(metric_date, date):
                raise TypeError(f"Expected date for metric_date, got {type(metric_date).__name__}")
            points.append(
                KPISeriesPoint(
                    metric_date=metric_date,
                    metric_name=str(row[1]),
                    value=float(row[2]),
                    sample_count=int(row[3]),
                )
            )
        return points

    def get_dimensional_pareto(
        self,
        tenant_id: str,
        metric_name: str,
        dimension: str,
        target_date: date,
        baseline_start: date,
        baseline_end: date,
    ) -> list[ParetoContributor]:
        """Rank allowlisted dimension slices by absolute delta from baseline to target_date."""
        validated_tenant = _validate_tenant_id(tenant_id)
        canonical_dim = validate_dimension(dimension)

        params = (
            canonical_dim,
            validated_tenant,
            metric_name,
            target_date,
            baseline_start,
            baseline_end,
            target_date,
            baseline_start,
            baseline_end,
        )
        pareto_sql = (
            _SQL_DIMENSIONAL_PARETO_AVG
            if _is_ratio_metric(metric_name)
            else _SQL_DIMENSIONAL_PARETO_SUM
        )
        with self._lock:
            rows = self._conn.execute(pareto_sql, params).fetchall()

        raw_entries: list[tuple[str, float, float, float]] = []
        for row in rows:
            dim_value = str(row[0])
            current_val = float(row[1])
            baseline_val = float(row[2])
            delta = current_val - baseline_val
            raw_entries.append((dim_value, current_val, baseline_val, delta))

        raw_entries.sort(key=lambda item: (-abs(item[3]), item[0]))
        total_abs_delta = sum(abs(item[3]) for item in raw_entries)

        contributors: list[ParetoContributor] = []
        running_pct = 0.0
        for dim_value, current_val, baseline_val, delta in raw_entries:
            delta_pct = (delta / abs(baseline_val) * 100.0) if baseline_val != 0.0 else 0.0
            contribution_pct = (
                (abs(delta) / total_abs_delta * 100.0) if total_abs_delta > 0.0 else 0.0
            )
            running_pct = min(100.0, running_pct + contribution_pct)
            contributors.append(
                ParetoContributor(
                    dimension=canonical_dim,
                    dimension_value=dim_value,
                    current_value=current_val,
                    baseline_value=baseline_val,
                    delta=delta,
                    delta_pct=delta_pct,
                    contribution_pct=contribution_pct,
                    cumulative_pct=running_pct,
                )
            )
        return contributors

    def get_accounts(self, tenant_id: str) -> list[AccountSnapshot]:
        """Return latest account snapshots for a tenant ranked by Expected Save Value."""
        validated_tenant = _validate_tenant_id(tenant_id)
        with self._lock:
            rows = self._conn.execute(_SQL_GET_ACCOUNTS, (validated_tenant,)).fetchall()
        return [_row_to_account_snapshot(row) for row in rows]

    def get_account_by_id(self, tenant_id: str, account_id: str) -> AccountSnapshot | None:
        """Return the latest snapshot for ``account_id`` scoped to ``tenant_id``."""
        validated_tenant = _validate_tenant_id(tenant_id)
        if not account_id or not account_id.strip():
            return None
        with self._lock:
            row = self._conn.execute(
                _SQL_GET_ACCOUNT_BY_ID, (validated_tenant, account_id)
            ).fetchone()
        if row is None:
            return None
        return _row_to_account_snapshot(row)

    def get_sku_channel_records(
        self,
        tenant_id: str,
        channel: str | None = None,
    ) -> list[SKUChannelRecord]:
        """Return latest SKU-channel pricing records for a tenant."""
        validated_tenant = _validate_tenant_id(tenant_id)
        with self._lock:
            rows = self._conn.execute(
                _SQL_GET_SKU_CHANNEL_RECORDS,
                (validated_tenant, channel, channel),
            ).fetchall()

        records: list[SKUChannelRecord] = []
        for row in rows:
            effective_date = row[12]
            if not isinstance(effective_date, date):
                raise TypeError(
                    f"Expected date for effective_date, got {type(effective_date).__name__}"
                )
            records.append(
                SKUChannelRecord(
                    tenant_id=str(row[0]),
                    sku_id=str(row[1]),
                    sku_name=str(row[2]),
                    channel=str(row[3]),
                    list_price=float(row[4]),
                    unit_cost=float(row[5]),
                    channel_fee_pct=float(row[6]),
                    discount_pct=float(row[7]),
                    net_price=float(row[8]),
                    cost_floor=float(row[9]),
                    margin_pct=float(row[10]),
                    is_floor_breach=bool(row[11]),
                    effective_date=effective_date,
                )
            )
        return records

    def get_overview_metrics(
        self,
        tenant_id: str,
        start_date: date,
        end_date: date,
    ) -> OverviewMetrics:
        """Return aggregated cross-module KPIs scoped to a tenant and date range."""
        validated_tenant = _validate_tenant_id(tenant_id)
        with self._lock:
            kpi_row = self._conn.execute(
                _SQL_OVERVIEW_KPIS, (validated_tenant, start_date, end_date)
            ).fetchone()
            acct_row = self._conn.execute(
                _SQL_OVERVIEW_ACCOUNTS,
                (validated_tenant, end_date, _AT_RISK_CHURN_THRESHOLD),
            ).fetchone()
            pricing_row = self._conn.execute(
                _SQL_OVERVIEW_PRICING, (validated_tenant, end_date)
            ).fetchone()

        nrr = _finite_or_zero(kpi_row[0]) if kpi_row is not None else 0.0
        margin_pct = _finite_or_zero(kpi_row[1]) if kpi_row is not None else 0.0
        kpi_count = int(kpi_row[2]) if kpi_row is not None else 0

        total_arr = _finite_or_zero(acct_row[0]) if acct_row is not None else 0.0
        esv_at_risk = _finite_or_zero(acct_row[1]) if acct_row is not None else 0.0
        total_accounts = int(acct_row[2]) if acct_row is not None else 0
        at_risk_accounts = int(acct_row[3]) if acct_row is not None else 0

        floor_breach_count = int(pricing_row[0]) if pricing_row is not None else 0

        return OverviewMetrics(
            tenant_id=validated_tenant,
            start_date=start_date,
            end_date=end_date,
            net_revenue_retention=nrr,
            gross_margin_pct=margin_pct,
            total_arr=total_arr,
            expected_save_value_at_risk=esv_at_risk,
            total_accounts=total_accounts,
            at_risk_accounts=at_risk_accounts,
            floor_breach_count=floor_breach_count,
            kpi_observation_count=kpi_count,
        )
