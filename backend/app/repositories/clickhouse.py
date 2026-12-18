"""ClickHouse analytical OLAP adapter communicating via parameterized HTTP queries."""

from __future__ import annotations

import json
import math
import re
import threading
from collections.abc import Sequence
from datetime import date
from typing import Any

import httpx

from app.repositories.olap import (
    _AT_RISK_CHURN_THRESHOLD,
    AccountSnapshot,
    KPIFactRecord,
    KPISeriesPoint,
    OverviewMetrics,
    ParetoContributor,
    SKUChannelRecord,
    _is_ratio_metric,
    _validate_tenant_id,
    validate_dimension,
)

_VALID_DATABASE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

_DDL_KPI_FACT_DAILY = """
CREATE TABLE IF NOT EXISTS kpi_fact_daily (
    tenant_id String,
    metric_date Date,
    metric_name String,
    region String,
    channel String,
    segment String,
    plan_tier String,
    metric_value Float64
)
ENGINE = ReplacingMergeTree()
PARTITION BY toYYYYMM(metric_date)
ORDER BY (tenant_id, metric_date, metric_name, region, channel, segment, plan_tier)
"""

_DDL_ACCOUNT_SNAPSHOTS = """
CREATE TABLE IF NOT EXISTS account_feature_snapshots (
    tenant_id String,
    account_id String,
    account_name String,
    snapshot_date Date,
    region String,
    channel String,
    segment String,
    plan_tier String,
    arr Float64,
    churn_probability Float64,
    saveability Float64,
    usage_score Float64 DEFAULT 0.0,
    tenure_months Int32 DEFAULT 0,
    seats Int32 DEFAULT 1,
    discount_pct Float64 DEFAULT 0.0,
    top_driver Nullable(String)
)
ENGINE = ReplacingMergeTree()
ORDER BY (tenant_id, account_id, snapshot_date)
"""

_DDL_SKU_CHANNEL_PRICING = """
CREATE TABLE IF NOT EXISTS sku_channel_pricing (
    tenant_id String,
    sku_id String,
    sku_name String,
    channel String,
    list_price Float64,
    unit_cost Float64,
    channel_fee_pct Float64,
    discount_pct Float64,
    net_price Float64,
    cost_floor Float64,
    margin_pct Float64,
    is_floor_breach Bool,
    effective_date Date
)
ENGINE = ReplacingMergeTree()
ORDER BY (tenant_id, sku_id, channel, effective_date)
"""

_INSERT_KPI_FACT_DAILY = "INSERT INTO kpi_fact_daily FORMAT JSONEachRow"
_INSERT_ACCOUNT_SNAPSHOTS = "INSERT INTO account_feature_snapshots FORMAT JSONEachRow"
_INSERT_SKU_CHANNEL_PRICING = "INSERT INTO sku_channel_pricing FORMAT JSONEachRow"

_SQL_KPI_SERIES_SUM = """
SELECT
    metric_date,
    metric_name,
    SUM(metric_value) AS total_value,
    COUNT(*) AS sample_count
FROM kpi_fact_daily FINAL
WHERE tenant_id = {tenant_id:String}
  AND metric_name = {metric_name:String}
  AND metric_date >= {start_date:Date}
  AND metric_date <= {end_date:Date}
  AND ({has_region:UInt8} = 0 OR region = {region:String})
  AND ({has_channel:UInt8} = 0 OR channel = {channel:String})
  AND ({has_segment:UInt8} = 0 OR segment = {segment:String})
  AND ({has_plan_tier:UInt8} = 0 OR plan_tier = {plan_tier:String})
GROUP BY metric_date, metric_name
ORDER BY metric_date ASC
FORMAT JSONEachRow
"""

_SQL_KPI_SERIES_AVG = """
SELECT
    metric_date,
    metric_name,
    AVG(metric_value) AS total_value,
    COUNT(*) AS sample_count
FROM kpi_fact_daily FINAL
WHERE tenant_id = {tenant_id:String}
  AND metric_name = {metric_name:String}
  AND metric_date >= {start_date:Date}
  AND metric_date <= {end_date:Date}
  AND ({has_region:UInt8} = 0 OR region = {region:String})
  AND ({has_channel:UInt8} = 0 OR channel = {channel:String})
  AND ({has_segment:UInt8} = 0 OR segment = {segment:String})
  AND ({has_plan_tier:UInt8} = 0 OR plan_tier = {plan_tier:String})
GROUP BY metric_date, metric_name
ORDER BY metric_date ASC
FORMAT JSONEachRow
"""

_PARETO_TEMPLATE_SUM = """
WITH current_slice AS (
    SELECT
        __DIM__ AS dim_val,
        SUM(metric_value) AS current_val
    FROM kpi_fact_daily FINAL
    WHERE tenant_id = {tenant_id:String}
      AND metric_name = {metric_name:String}
      AND metric_date = {target_date:Date}
    GROUP BY __DIM__
),
baseline_slice AS (
    SELECT
        dim_val,
        AVG(daily_val) AS baseline_val
    FROM (
        SELECT
            __DIM__ AS dim_val,
            metric_date,
            SUM(metric_value) AS daily_val
        FROM kpi_fact_daily FINAL
        WHERE tenant_id = {tenant_id:String}
          AND metric_name = {metric_name:String}
          AND metric_date >= {baseline_start:Date}
          AND metric_date <= {baseline_end:Date}
        GROUP BY __DIM__, metric_date
    )
    GROUP BY dim_val
)
SELECT
    coalesce(nullIf(c.dim_val, ''), b.dim_val) AS dimension_value,
    coalesce(c.current_val, 0.0) AS current_value,
    coalesce(b.baseline_val, 0.0) AS baseline_value
FROM current_slice AS c
FULL OUTER JOIN baseline_slice AS b
  ON c.dim_val = b.dim_val
FORMAT JSONEachRow
"""

_PARETO_TEMPLATE_AVG = """
WITH current_slice AS (
    SELECT
        __DIM__ AS dim_val,
        AVG(metric_value) AS current_val
    FROM kpi_fact_daily FINAL
    WHERE tenant_id = {tenant_id:String}
      AND metric_name = {metric_name:String}
      AND metric_date = {target_date:Date}
    GROUP BY __DIM__
),
baseline_slice AS (
    SELECT
        dim_val,
        AVG(daily_val) AS baseline_val
    FROM (
        SELECT
            __DIM__ AS dim_val,
            metric_date,
            AVG(metric_value) AS daily_val
        FROM kpi_fact_daily FINAL
        WHERE tenant_id = {tenant_id:String}
          AND metric_name = {metric_name:String}
          AND metric_date >= {baseline_start:Date}
          AND metric_date <= {baseline_end:Date}
        GROUP BY __DIM__, metric_date
    )
    GROUP BY dim_val
)
SELECT
    coalesce(nullIf(c.dim_val, ''), b.dim_val) AS dimension_value,
    coalesce(c.current_val, 0.0) AS current_value,
    coalesce(b.baseline_val, 0.0) AS baseline_value
FROM current_slice AS c
FULL OUTER JOIN baseline_slice AS b
  ON c.dim_val = b.dim_val
FORMAT JSONEachRow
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
FROM (
    SELECT
        *,
        row_number() OVER (PARTITION BY account_id ORDER BY snapshot_date DESC) AS rn
    FROM account_feature_snapshots FINAL
    WHERE tenant_id = {tenant_id:String}
)
WHERE rn = 1
ORDER BY expected_save_value DESC, account_id ASC
FORMAT JSONEachRow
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
FROM account_feature_snapshots FINAL
WHERE tenant_id = {tenant_id:String}
  AND account_id = {account_id:String}
ORDER BY snapshot_date DESC
LIMIT 1
FORMAT JSONEachRow
"""

_SQL_GET_SKU_RECORDS = """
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
FROM (
    SELECT
        *,
        row_number() OVER (PARTITION BY sku_id, channel ORDER BY effective_date DESC) AS rn
    FROM sku_channel_pricing FINAL
    WHERE tenant_id = {tenant_id:String}
      AND ({has_channel:UInt8} = 0 OR channel = {channel:String})
)
WHERE rn = 1
ORDER BY is_floor_breach DESC, margin_pct ASC, sku_id ASC, channel ASC
FORMAT JSONEachRow
"""

_SQL_OVERVIEW_KPIS = """
SELECT
    coalesce(
        avgOrNull(if(metric_name = 'net_revenue_retention', metric_value, NULL)),
        0.0
    ) AS net_revenue_retention,
    coalesce(
        avgOrNull(if(metric_name = 'gross_margin_pct', metric_value, NULL)),
        0.0
    ) AS gross_margin_pct,
    COUNT(*) AS kpi_observation_count
FROM kpi_fact_daily FINAL
WHERE tenant_id = {tenant_id:String}
  AND metric_date >= {start_date:Date}
  AND metric_date <= {end_date:Date}
FORMAT JSONEachRow
"""

_SQL_OVERVIEW_ACCOUNTS = """
SELECT
    coalesce(sum(arr), 0.0) AS total_arr,
    coalesce(sum(arr * churn_probability * saveability), 0.0) AS expected_save_value_at_risk,
    COUNT(*) AS total_accounts,
    coalesce(sum(if(churn_probability >= {threshold:Float64}, 1, 0)), 0) AS at_risk_accounts
FROM (
    SELECT
        account_id,
        arr,
        churn_probability,
        saveability,
        row_number() OVER (PARTITION BY account_id ORDER BY snapshot_date DESC) AS rn
    FROM account_feature_snapshots FINAL
    WHERE tenant_id = {tenant_id:String}
      AND snapshot_date <= {end_date:Date}
)
WHERE rn = 1
FORMAT JSONEachRow
"""

_SQL_OVERVIEW_PRICING = """
SELECT
    coalesce(sum(if(is_floor_breach, 1, 0)), 0) AS floor_breach_count
FROM (
    SELECT
        sku_id,
        channel,
        is_floor_breach,
        row_number() OVER (PARTITION BY sku_id, channel ORDER BY effective_date DESC) AS rn
    FROM sku_channel_pricing FINAL
    WHERE tenant_id = {tenant_id:String}
      AND effective_date <= {end_date:Date}
)
WHERE rn = 1
FORMAT JSONEachRow
"""


class ClickHouseOLAPRepository:
    """ClickHouse implementation of ``OLAPRepository`` over ClickHouse HTTP."""

    def __init__(
        self,
        url: str = "http://localhost:8123",
        database: str = "udios",
        user: str | None = None,
        password: str | None = None,
        timeout_seconds: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        normalized_url = url.strip().rstrip("/")
        if not normalized_url.startswith(("http://", "https://")):
            raise ValueError("ClickHouse URL must start with http:// or https://")
        normalized_db = database.strip()
        if not _VALID_DATABASE_RE.fullmatch(normalized_db):
            raise ValueError(
                "ClickHouse database name must be a valid alphanumeric/underscore identifier."
            )

        self._database = normalized_db
        self._lock = threading.RLock()
        auth = (user, password or "") if user else None
        self._client = httpx.Client(
            base_url=normalized_url,
            timeout=timeout_seconds,
            auth=auth,
            transport=transport,
        )

    def _execute(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        *,
        database: str | None = None,
        content: bytes | None = None,
    ) -> list[dict[str, Any]]:
        query_params: dict[str, str] = {"query": sql}
        if database is not None:
            query_params["database"] = database
        if params:
            for key, value in params.items():
                query_params[f"param_{key}"] = str(value)

        with self._lock:
            response = self._client.post(
                "/",
                params=query_params,
                content=content,
            )
            response.raise_for_status()

        text = response.text.strip()
        if not text:
            return []
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def ensure_schema(self) -> None:
        """Ensure target database and analytical tables exist in ClickHouse."""
        # Validated via _VALID_DATABASE_RE in __init__.
        create_db_sql = f"CREATE DATABASE IF NOT EXISTS {self._database}"
        self._execute(create_db_sql)
        for ddl in (_DDL_KPI_FACT_DAILY, _DDL_ACCOUNT_SNAPSHOTS, _DDL_SKU_CHANNEL_PRICING):
            self._execute(ddl, database=self._database)

    def upsert_kpi_facts(self, records: Sequence[KPIFactRecord]) -> None:
        """Insert or replace daily dimensional KPI facts into ``kpi_fact_daily``."""
        if not records:
            return
        payload_lines = [
            json.dumps(
                {
                    "tenant_id": _validate_tenant_id(record.tenant_id),
                    "metric_date": record.metric_date.isoformat(),
                    "metric_name": record.metric_name,
                    "region": record.region,
                    "channel": record.channel,
                    "segment": record.segment,
                    "plan_tier": record.plan_tier,
                    "metric_value": float(record.metric_value),
                }
            )
            for record in records
        ]
        self._execute(
            _INSERT_KPI_FACT_DAILY,
            database=self._database,
            content="\n".join(payload_lines).encode("utf-8"),
        )

    def upsert_account_snapshots(self, snapshots: Sequence[AccountSnapshot]) -> None:
        """Insert or replace customer account feature snapshots."""
        if not snapshots:
            return
        payload_lines = [
            json.dumps(
                {
                    "tenant_id": _validate_tenant_id(snap.tenant_id),
                    "account_id": snap.account_id,
                    "account_name": snap.account_name,
                    "snapshot_date": snap.snapshot_date.isoformat(),
                    "region": snap.region,
                    "channel": snap.channel,
                    "segment": snap.segment,
                    "plan_tier": snap.plan_tier,
                    "arr": float(snap.arr),
                    "churn_probability": float(snap.churn_probability),
                    "saveability": float(snap.saveability),
                    "usage_score": float(snap.usage_score),
                    "tenure_months": int(snap.tenure_months),
                    "seats": int(snap.seats),
                    "discount_pct": float(snap.discount_pct),
                    "top_driver": snap.top_driver,
                }
            )
            for snap in snapshots
        ]
        self._execute(
            _INSERT_ACCOUNT_SNAPSHOTS,
            database=self._database,
            content="\n".join(payload_lines).encode("utf-8"),
        )

    def upsert_sku_channel_records(self, records: Sequence[SKUChannelRecord]) -> None:
        """Insert or replace SKU channel pricing and margin rows."""
        if not records:
            return
        payload_lines = [
            json.dumps(
                {
                    "tenant_id": _validate_tenant_id(record.tenant_id),
                    "sku_id": record.sku_id,
                    "sku_name": record.sku_name,
                    "channel": record.channel,
                    "list_price": float(record.list_price),
                    "unit_cost": float(record.unit_cost),
                    "channel_fee_pct": float(record.channel_fee_pct),
                    "discount_pct": float(record.discount_pct),
                    "net_price": float(record.net_price),
                    "cost_floor": float(record.cost_floor),
                    "margin_pct": float(record.margin_pct),
                    "is_floor_breach": bool(record.is_floor_breach),
                    "effective_date": record.effective_date.isoformat(),
                }
            )
            for record in records
        ]
        self._execute(
            _INSERT_SKU_CHANNEL_PRICING,
            database=self._database,
            content="\n".join(payload_lines).encode("utf-8"),
        )

    def get_kpi_series(
        self,
        tenant_id: str,
        metric_name: str,
        start_date: date,
        end_date: date,
        dimension_filters: dict[str, str] | None = None,
    ) -> list[KPISeriesPoint]:
        """Return a tenant-scoped daily KPI series with optional allowlisted filters."""
        validated_tenant = _validate_tenant_id(tenant_id)
        filters = dimension_filters or {}
        for key in filters:
            validate_dimension(key)

        region = filters.get("region")
        channel = filters.get("channel")
        segment = filters.get("segment")
        plan_tier = filters.get("plan_tier")

        sql = _SQL_KPI_SERIES_AVG if _is_ratio_metric(metric_name) else _SQL_KPI_SERIES_SUM
        rows = self._execute(
            sql,
            params={
                "tenant_id": validated_tenant,
                "metric_name": metric_name,
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "has_region": 1 if region is not None else 0,
                "region": region or "",
                "has_channel": 1 if channel is not None else 0,
                "channel": channel or "",
                "has_segment": 1 if segment is not None else 0,
                "segment": segment or "",
                "has_plan_tier": 1 if plan_tier is not None else 0,
                "plan_tier": plan_tier or "",
            },
            database=self._database,
        )
        return [
            KPISeriesPoint(
                metric_date=date.fromisoformat(str(row["metric_date"])),
                metric_name=str(row["metric_name"]),
                value=float(row["total_value"]),
                sample_count=int(row["sample_count"]),
            )
            for row in rows
        ]

    def get_dimensional_pareto(
        self,
        tenant_id: str,
        metric_name: str,
        dimension: str,
        target_date: date,
        baseline_start: date,
        baseline_end: date,
    ) -> list[ParetoContributor]:
        """Decompose KPI variance for ``target_date`` across an allowlisted dimension."""
        validated_tenant = _validate_tenant_id(tenant_id)
        dim_col = validate_dimension(dimension)
        template = _PARETO_TEMPLATE_AVG if _is_ratio_metric(metric_name) else _PARETO_TEMPLATE_SUM
        sql = template.replace("__DIM__", dim_col)

        rows = self._execute(
            sql,
            params={
                "tenant_id": validated_tenant,
                "metric_name": metric_name,
                "target_date": target_date.isoformat(),
                "baseline_start": baseline_start.isoformat(),
                "baseline_end": baseline_end.isoformat(),
            },
            database=self._database,
        )

        deltas: list[tuple[str, float, float, float]] = []
        total_abs_delta = 0.0
        for row in rows:
            dim_val = str(row["dimension_value"])
            current_val = float(row["current_value"])
            baseline_val = float(row["baseline_value"])
            delta = current_val - baseline_val
            total_abs_delta += abs(delta)
            deltas.append((dim_val, current_val, baseline_val, delta))

        deltas.sort(key=lambda item: (-abs(item[3]), item[0]))
        contributors: list[ParetoContributor] = []
        cumulative_pct = 0.0
        for dim_val, current_val, baseline_val, delta in deltas:
            delta_pct = (delta / abs(baseline_val) * 100.0) if baseline_val != 0.0 else 0.0
            contribution_pct = (
                (abs(delta) / total_abs_delta * 100.0) if total_abs_delta > 0.0 else 0.0
            )
            cumulative_pct = min(100.0, cumulative_pct + contribution_pct)
            contributors.append(
                ParetoContributor(
                    dimension=dim_col,
                    dimension_value=dim_val,
                    current_value=current_val,
                    baseline_value=baseline_val,
                    delta=delta,
                    delta_pct=delta_pct,
                    contribution_pct=contribution_pct,
                    cumulative_pct=cumulative_pct,
                )
            )
        return contributors

    def get_accounts(self, tenant_id: str) -> list[AccountSnapshot]:
        """Return latest account feature snapshots for ``tenant_id`` sorted by save value."""
        validated_tenant = _validate_tenant_id(tenant_id)
        rows = self._execute(
            _SQL_GET_ACCOUNTS,
            params={"tenant_id": validated_tenant},
            database=self._database,
        )
        return [self._row_to_account_snapshot(row) for row in rows]

    def get_account_by_id(self, tenant_id: str, account_id: str) -> AccountSnapshot | None:
        """Return the latest snapshot for a single tenant-scoped ``account_id``."""
        validated_tenant = _validate_tenant_id(tenant_id)
        if not account_id or not account_id.strip():
            return None
        rows = self._execute(
            _SQL_GET_ACCOUNT_BY_ID,
            params={"tenant_id": validated_tenant, "account_id": account_id},
            database=self._database,
        )
        if not rows:
            return None
        return self._row_to_account_snapshot(rows[0])

    def get_sku_channel_records(
        self,
        tenant_id: str,
        channel: str | None = None,
    ) -> list[SKUChannelRecord]:
        """Return latest SKU channel pricing records, optionally filtered by channel."""
        validated_tenant = _validate_tenant_id(tenant_id)
        rows = self._execute(
            _SQL_GET_SKU_RECORDS,
            params={
                "tenant_id": validated_tenant,
                "has_channel": 1 if channel is not None else 0,
                "channel": channel or "",
            },
            database=self._database,
        )
        return [
            SKUChannelRecord(
                tenant_id=str(row["tenant_id"]),
                sku_id=str(row["sku_id"]),
                sku_name=str(row["sku_name"]),
                channel=str(row["channel"]),
                list_price=float(row["list_price"]),
                unit_cost=float(row["unit_cost"]),
                channel_fee_pct=float(row["channel_fee_pct"]),
                discount_pct=float(row["discount_pct"]),
                net_price=float(row["net_price"]),
                cost_floor=float(row["cost_floor"]),
                margin_pct=float(row["margin_pct"]),
                is_floor_breach=bool(row["is_floor_breach"]),
                effective_date=date.fromisoformat(str(row["effective_date"])),
            )
            for row in rows
        ]

    def get_overview_metrics(
        self,
        tenant_id: str,
        start_date: date,
        end_date: date,
    ) -> OverviewMetrics:
        """Compute cross-domain executive overview KPIs scoped to a tenant and window."""
        validated_tenant = _validate_tenant_id(tenant_id)
        kpi_rows = self._execute(
            _SQL_OVERVIEW_KPIS,
            params={
                "tenant_id": validated_tenant,
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
            },
            database=self._database,
        )
        acct_rows = self._execute(
            _SQL_OVERVIEW_ACCOUNTS,
            params={
                "tenant_id": validated_tenant,
                "end_date": end_date.isoformat(),
                "threshold": _AT_RISK_CHURN_THRESHOLD,
            },
            database=self._database,
        )
        pricing_rows = self._execute(
            _SQL_OVERVIEW_PRICING,
            params={
                "tenant_id": validated_tenant,
                "end_date": end_date.isoformat(),
            },
            database=self._database,
        )

        kpi_row = kpi_rows[0] if kpi_rows else {}
        acct_row = acct_rows[0] if acct_rows else {}
        pricing_row = pricing_rows[0] if pricing_rows else {}

        nrr = self._finite_or_zero(kpi_row.get("net_revenue_retention"))
        gross_margin_pct = self._finite_or_zero(kpi_row.get("gross_margin_pct"))
        obs_count = int(kpi_row.get("kpi_observation_count") or 0)

        total_arr = self._finite_or_zero(acct_row.get("total_arr"))
        esv_at_risk = self._finite_or_zero(acct_row.get("expected_save_value_at_risk"))
        total_accounts = int(acct_row.get("total_accounts") or 0)
        at_risk_accounts = int(acct_row.get("at_risk_accounts") or 0)
        floor_breach_count = int(pricing_row.get("floor_breach_count") or 0)

        return OverviewMetrics(
            tenant_id=validated_tenant,
            start_date=start_date,
            end_date=end_date,
            net_revenue_retention=nrr,
            gross_margin_pct=gross_margin_pct,
            total_arr=total_arr,
            expected_save_value_at_risk=esv_at_risk,
            total_accounts=total_accounts,
            at_risk_accounts=at_risk_accounts,
            floor_breach_count=floor_breach_count,
            kpi_observation_count=obs_count,
        )

    @staticmethod
    def _finite_or_zero(value: Any) -> float:
        if value is None:
            return 0.0
        parsed = float(value)
        return 0.0 if math.isnan(parsed) else parsed

    def close(self) -> None:
        """Close the underlying ClickHouse HTTP client."""
        with self._lock:
            self._client.close()

    @staticmethod
    def _row_to_account_snapshot(row: dict[str, Any]) -> AccountSnapshot:
        top_driver_raw = row.get("top_driver")
        return AccountSnapshot(
            tenant_id=str(row["tenant_id"]),
            account_id=str(row["account_id"]),
            account_name=str(row["account_name"]),
            snapshot_date=date.fromisoformat(str(row["snapshot_date"])),
            region=str(row["region"]),
            channel=str(row["channel"]),
            segment=str(row["segment"]),
            plan_tier=str(row["plan_tier"]),
            arr=float(row["arr"]),
            churn_probability=float(row["churn_probability"]),
            saveability=float(row["saveability"]),
            expected_save_value=float(row["expected_save_value"]),
            usage_score=float(row["usage_score"]),
            tenure_months=int(row["tenure_months"]),
            seats=int(row["seats"]),
            discount_pct=float(row["discount_pct"]),
            top_driver=str(top_driver_raw) if top_driver_raw is not None else None,
        )
