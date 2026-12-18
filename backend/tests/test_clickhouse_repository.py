"""Unit tests for the ClickHouse OLAP repository and settings wiring."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.dependencies import build_olap_repository
from app.repositories import (
    AccountSnapshot,
    ClickHouseOLAPRepository,
    KPIFactRecord,
    OLAPRepository,
    SKUChannelRecord,
)


def _ndjson(rows: list[dict[str, Any]]) -> str:
    return "\n".join(json.dumps(row) for row in rows)


def test_clickhouse_validation_and_protocol() -> None:
    """ClickHouseOLAPRepository honors OLAPRepository protocol and validates inputs."""
    repo = ClickHouseOLAPRepository(
        url="http://localhost:8123",
        database="udios_test",
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, text="")),
    )
    assert isinstance(repo, OLAPRepository)
    repo.close()

    with pytest.raises(ValueError, match="http://"):
        ClickHouseOLAPRepository(url="ftp://localhost:8123")
    with pytest.raises(ValueError, match="database name"):
        ClickHouseOLAPRepository(database="udios; DROP TABLE users")
    with pytest.raises(ValueError, match="tenant_id"):
        repo.get_accounts("  ")
    with pytest.raises(ValueError, match="Unsupported dimension"):
        repo.get_dimensional_pareto(
            "tenant-a",
            "revenue",
            "region; DROP TABLE kpi_fact_daily",
            date(2026, 11, 5),
            date(2026, 11, 1),
            date(2026, 11, 4),
        )


def test_clickhouse_schema_and_upserts() -> None:
    """ensure_schema issues DDL and upsert_* sends JSONEachRow NDJSON payloads."""
    captured: list[tuple[dict[str, str], str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        body = request.content.decode("utf-8") if request.content else ""
        captured.append((params, body))
        return httpx.Response(200, text="")

    repo = ClickHouseOLAPRepository(
        url="http://clickhouse.internal:8123/",
        database="udios_prod",
        user="writer",
        password="secret",
        transport=httpx.MockTransport(handler),
    )

    repo.ensure_schema()
    assert len(captured) == 4
    assert captured[0][0]["query"] == "CREATE DATABASE IF NOT EXISTS udios_prod"
    for idx in (1, 2, 3):
        assert captured[idx][0]["database"] == "udios_prod"
        assert "ReplacingMergeTree()" in captured[idx][0]["query"]

    captured.clear()
    repo.upsert_kpi_facts(
        [
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=date(2026, 11, 1),
                metric_name="revenue",
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=12500.5,
            )
        ]
    )
    repo.upsert_account_snapshots(
        [
            AccountSnapshot(
                tenant_id="tenant-a",
                account_id="acc-1",
                account_name="Acme Corp",
                snapshot_date=date(2026, 11, 1),
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                arr=48000.0,
                churn_probability=0.72,
                saveability=0.65,
                expected_save_value=22464.0,
                top_driver="support_tickets",
            )
        ]
    )
    repo.upsert_sku_channel_records(
        [
            SKUChannelRecord(
                tenant_id="tenant-a",
                sku_id="SKU-1",
                sku_name="Enterprise Seat",
                channel="partner",
                list_price=100.0,
                unit_cost=30.0,
                channel_fee_pct=10.0,
                discount_pct=20.0,
                net_price=80.0,
                cost_floor=44.44,
                margin_pct=50.0,
                is_floor_breach=False,
                effective_date=date(2026, 11, 1),
            )
        ]
    )

    assert len(captured) == 3
    assert captured[0][0]["query"] == "INSERT INTO kpi_fact_daily FORMAT JSONEachRow"
    assert json.loads(captured[0][1])["metric_value"] == 12500.5
    assert captured[1][0]["query"] == "INSERT INTO account_feature_snapshots FORMAT JSONEachRow"
    assert json.loads(captured[1][1])["account_id"] == "acc-1"
    assert captured[2][0]["query"] == "INSERT INTO sku_channel_pricing FORMAT JSONEachRow"
    assert json.loads(captured[2][1])["sku_id"] == "SKU-1"

    # Empty batches issue no HTTP requests.
    captured.clear()
    repo.upsert_kpi_facts([])
    repo.upsert_account_snapshots([])
    repo.upsert_sku_channel_records([])
    assert captured == []
    repo.close()


def test_clickhouse_queries_pareto_accounts_skus_and_overview() -> None:
    """ClickHouse queries use bound parameters and match DuckDB return shapes."""
    calls: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        calls.append(params)
        sql = params["query"]

        if "FROM kpi_fact_daily FINAL" in sql and "GROUP BY metric_date, metric_name" in sql:
            return httpx.Response(
                200,
                text=_ndjson(
                    [
                        {
                            "metric_date": "2026-11-01",
                            "metric_name": params["param_metric_name"],
                            "total_value": 42.5,
                            "sample_count": "3",  # ClickHouse quotes UInt64 as JSON string.
                        }
                    ]
                ),
            )
        if "AS kpi_observation_count" in sql:
            return httpx.Response(
                200,
                text=_ndjson(
                    [
                        {
                            "net_revenue_retention": 104.5,
                            "gross_margin_pct": 0.0,
                            "kpi_observation_count": "12",
                        }
                    ]
                ),
            )
        if "AS expected_save_value_at_risk" in sql:
            return httpx.Response(
                200,
                text=_ndjson(
                    [
                        {
                            "total_arr": 62000.0,
                            "expected_save_value_at_risk": 15960.0,
                            "total_accounts": "2",
                            "at_risk_accounts": "1",
                        }
                    ]
                ),
            )
        if "AS floor_breach_count" in sql:
            return httpx.Response(200, text=_ndjson([{"floor_breach_count": "1"}]))
        if "FULL OUTER JOIN baseline_slice" in sql:
            return httpx.Response(
                200,
                text=_ndjson(
                    [
                        {
                            "dimension_value": "ZETA",
                            "current_value": 5.0,
                            "baseline_value": -10.0,
                        },
                        {
                            "dimension_value": "ALPHA",
                            "current_value": 35.0,
                            "baseline_value": 20.0,
                        },
                        {
                            "dimension_value": "NA",
                            "current_value": 800.0,
                            "baseline_value": 1000.0,
                        },
                        {
                            "dimension_value": "EMEA",
                            "current_value": 550.0,
                            "baseline_value": 500.0,
                        },
                    ]
                ),
            )
        if "FROM account_feature_snapshots" in sql and "LIMIT 1" in sql:
            if params["param_account_id"] == "missing":
                return httpx.Response(200, text="")
            return httpx.Response(
                200,
                text=_ndjson(
                    [
                        {
                            "tenant_id": "tenant-a",
                            "account_id": "acc-1",
                            "account_name": "Acme",
                            "snapshot_date": "2026-11-05",
                            "region": "NA",
                            "channel": "direct",
                            "segment": "enterprise",
                            "plan_tier": "scale",
                            "arr": 50000.0,
                            "churn_probability": 0.6,
                            "saveability": 0.5,
                            "expected_save_value": 15000.0,
                            "usage_score": 45.0,
                            "tenure_months": 18,
                            "seats": 25,
                            "discount_pct": 10.0,
                            "top_driver": "usage_drop",
                        }
                    ]
                ),
            )
        if "FROM account_feature_snapshots" in sql:
            return httpx.Response(
                200,
                text=_ndjson(
                    [
                        {
                            "tenant_id": "tenant-a",
                            "account_id": "acc-1",
                            "account_name": "Acme",
                            "snapshot_date": "2026-11-05",
                            "region": "NA",
                            "channel": "direct",
                            "segment": "enterprise",
                            "plan_tier": "scale",
                            "arr": 50000.0,
                            "churn_probability": 0.6,
                            "saveability": 0.5,
                            "expected_save_value": 15000.0,
                            "usage_score": 45.0,
                            "tenure_months": 18,
                            "seats": 25,
                            "discount_pct": 10.0,
                            "top_driver": "usage_drop",
                        },
                        {
                            "tenant_id": "tenant-a",
                            "account_id": "acc-2",
                            "account_name": "Beta",
                            "snapshot_date": "2026-11-05",
                            "region": "EMEA",
                            "channel": "partner",
                            "segment": "smb",
                            "plan_tier": "starter",
                            "arr": 12000.0,
                            "churn_probability": 0.2,
                            "saveability": 0.4,
                            "expected_save_value": 960.0,
                            "usage_score": 82.0,
                            "tenure_months": 8,
                            "seats": 5,
                            "discount_pct": 0.0,
                            "top_driver": None,
                        },
                    ]
                ),
            )
        if "FROM sku_channel_pricing" in sql:
            return httpx.Response(
                200,
                text=_ndjson(
                    [
                        {
                            "tenant_id": "tenant-a",
                            "sku_id": "SKU-1",
                            "sku_name": "Core",
                            "channel": "partner",
                            "list_price": 100.0,
                            "unit_cost": 40.0,
                            "channel_fee_pct": 10.0,
                            "discount_pct": 35.0,
                            "net_price": 65.0,
                            "cost_floor": 70.0,
                            "margin_pct": 23.0,
                            "is_floor_breach": True,
                            "effective_date": "2026-11-05",
                        }
                    ]
                ),
            )
        raise AssertionError(f"Unexpected SQL: {sql}")

    repo = ClickHouseOLAPRepository(transport=httpx.MockTransport(handler))

    # Ratio metric should select AVG query.
    series = repo.get_kpi_series(
        "tenant-a",
        "gross_margin_pct",
        date(2026, 11, 1),
        date(2026, 11, 5),
        dimension_filters={"region": "NA"},
    )
    assert len(series) == 1
    assert series[0].sample_count == 3
    assert "AVG(metric_value)" in calls[-1]["query"]
    assert calls[-1]["param_has_region"] == "1"
    assert calls[-1]["param_region"] == "NA"
    assert calls[-1]["param_has_channel"] == "0"

    pareto = repo.get_dimensional_pareto(
        "tenant-a",
        "revenue",
        "region",
        date(2026, 11, 5),
        date(2026, 11, 1),
        date(2026, 11, 4),
    )
    # Sorted by (-abs(delta), dimension_value); negative baseline yields positive delta_pct.
    assert [c.dimension_value for c in pareto] == ["NA", "EMEA", "ALPHA", "ZETA"]
    assert pareto[0].delta == -200.0
    assert pareto[3].delta == 15.0
    assert pareto[3].delta_pct == 150.0
    assert pareto[-1].cumulative_pct == 100.0

    # Blank account_id returns None early without an HTTP round-trip.
    pre_call_count = len(calls)
    assert repo.get_account_by_id("tenant-a", "   ") is None
    assert len(calls) == pre_call_count
    assert repo.get_account_by_id("tenant-a", "acc-1") is not None
    assert repo.get_account_by_id("tenant-a", "missing") is None

    overview = repo.get_overview_metrics("tenant-a", date(2026, 11, 1), date(2026, 11, 5))
    assert overview.net_revenue_retention == 104.5
    # Window has no gross_margin_pct rows -> 0.0 (no cross-table SKU fallback).
    assert overview.gross_margin_pct == 0.0
    assert overview.total_arr == 62000.0
    assert overview.expected_save_value_at_risk == 15960.0
    assert overview.at_risk_accounts == 1
    assert overview.floor_breach_count == 1
    assert overview.kpi_observation_count == 12
    assert calls[-1]["param_end_date"] == "2026-11-05"
    repo.close()


def test_build_olap_repository_supports_clickhouse() -> None:
    """build_olap_repository constructs ClickHouseOLAPRepository when olap_engine=clickhouse."""
    settings = Settings(
        olap_engine="clickhouse",
        clickhouse_url="http://ch.local:8123",
        clickhouse_database="analytics_prod",
    )
    repo = build_olap_repository(settings)
    assert isinstance(repo, ClickHouseOLAPRepository)
    repo.close()
