"""Unit and integration tests for DuckDBOLAPRepository and OLAPRepository."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb
import pytest

from app.repositories import (
    ALLOWED_DIMENSIONS,
    AccountSnapshot,
    DuckDBOLAPRepository,
    KPIFactRecord,
    OLAPRepository,
    SKUChannelRecord,
    validate_dimension,
)


@pytest.fixture
def repo() -> DuckDBOLAPRepository:
    """Provide an isolated in-memory DuckDB OLAP repository with initialized schema."""
    repository = DuckDBOLAPRepository(db_path=":memory:")
    repository.ensure_schema()
    return repository


def _seed_tenant_a(repo: DuckDBOLAPRepository) -> None:
    """Seed representative multi-module OLAP rows for tenant-a."""
    repo.upsert_kpi_facts(
        [
            # Baseline window: 2026-11-01 to 2026-11-02 (revenue)
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=date(2026, 11, 1),
                metric_name="revenue",
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=1000.0,
            ),
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=date(2026, 11, 1),
                metric_name="revenue",
                region="EMEA",
                channel="partner",
                segment="mid_market",
                plan_tier="growth",
                metric_value=500.0,
            ),
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=date(2026, 11, 2),
                metric_name="revenue",
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=1000.0,
            ),
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=date(2026, 11, 2),
                metric_name="revenue",
                region="EMEA",
                channel="partner",
                segment="mid_market",
                plan_tier="growth",
                metric_value=500.0,
            ),
            # Target date: 2026-11-03 (EMEA drops by 300, NA increases by 100)
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=date(2026, 11, 3),
                metric_name="revenue",
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=1100.0,
            ),
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=date(2026, 11, 3),
                metric_name="revenue",
                region="EMEA",
                channel="partner",
                segment="mid_market",
                plan_tier="growth",
                metric_value=200.0,
            ),
            # Executive KPIs for overview
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=date(2026, 11, 1),
                metric_name="net_revenue_retention",
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=112.0,
            ),
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=date(2026, 11, 3),
                metric_name="net_revenue_retention",
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=108.0,
            ),
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=date(2026, 11, 1),
                metric_name="gross_margin_pct",
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=74.0,
            ),
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=date(2026, 11, 3),
                metric_name="gross_margin_pct",
                region="EMEA",
                channel="partner",
                segment="mid_market",
                plan_tier="growth",
                metric_value=66.0,
            ),
        ]
    )

    repo.upsert_account_snapshots(
        [
            # Older snapshot for acct-1 (should be superseded by 2026-11-03)
            AccountSnapshot(
                tenant_id="tenant-a",
                account_id="acct-1",
                account_name="Acme Corp",
                snapshot_date=date(2026, 11, 1),
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                arr=100_000.0,
                churn_probability=0.30,
                saveability=0.50,
                expected_save_value=15_000.0,
                usage_score=78.0,
                tenure_months=24,
                seats=120,
                discount_pct=10.0,
                top_driver="seat_utilization_drop",
            ),
            # Latest snapshot for acct-1: ESV = 100000 * 0.60 * 0.50 = 30000
            AccountSnapshot(
                tenant_id="tenant-a",
                account_id="acct-1",
                account_name="Acme Corp",
                snapshot_date=date(2026, 11, 3),
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                arr=100_000.0,
                churn_probability=0.60,
                saveability=0.50,
                expected_save_value=30_000.0,
                usage_score=52.0,
                tenure_months=24,
                seats=120,
                discount_pct=15.0,
                top_driver="support_tickets_spike",
            ),
            # acct-2: ESV = 200000 * 0.80 * 0.50 = 80000 (highest ESV)
            AccountSnapshot(
                tenant_id="tenant-a",
                account_id="acct-2",
                account_name="Globex Industries",
                snapshot_date=date(2026, 11, 2),
                region="EMEA",
                channel="partner",
                segment="enterprise",
                plan_tier="scale",
                arr=200_000.0,
                churn_probability=0.80,
                saveability=0.50,
                expected_save_value=80_000.0,
                usage_score=41.0,
                tenure_months=36,
                seats=250,
                discount_pct=22.0,
                top_driver="price_sensitivity",
            ),
            # acct-3: low risk, ESV = 50000 * 0.10 * 0.40 = 2000
            AccountSnapshot(
                tenant_id="tenant-a",
                account_id="acct-3",
                account_name="Initech LLC",
                snapshot_date=date(2026, 11, 2),
                region="NA",
                channel="self_serve",
                segment="smb",
                plan_tier="starter",
                arr=50_000.0,
                churn_probability=0.10,
                saveability=0.40,
                expected_save_value=2_000.0,
                usage_score=91.0,
                tenure_months=12,
                seats=25,
                discount_pct=0.0,
                top_driver=None,
            ),
        ]
    )

    repo.upsert_sku_channel_records(
        [
            # Older record superseded by 2026-11-03
            SKUChannelRecord(
                tenant_id="tenant-a",
                sku_id="SKU-100",
                sku_name="Core Platform",
                channel="marketplace",
                list_price=100.0,
                unit_cost=40.0,
                channel_fee_pct=15.0,
                discount_pct=10.0,
                net_price=90.0,
                cost_floor=55.0,
                margin_pct=38.89,
                is_floor_breach=False,
                effective_date=date(2026, 10, 15),
            ),
            # Latest marketplace SKU-100: floor breach!
            SKUChannelRecord(
                tenant_id="tenant-a",
                sku_id="SKU-100",
                sku_name="Core Platform",
                channel="marketplace",
                list_price=100.0,
                unit_cost=40.0,
                channel_fee_pct=15.0,
                discount_pct=50.0,
                net_price=50.0,
                cost_floor=55.0,
                margin_pct=-10.0,
                is_floor_breach=True,
                effective_date=date(2026, 11, 3),
            ),
            SKUChannelRecord(
                tenant_id="tenant-a",
                sku_id="SKU-200",
                sku_name="Analytics Add-on",
                channel="direct",
                list_price=200.0,
                unit_cost=50.0,
                channel_fee_pct=0.0,
                discount_pct=10.0,
                net_price=180.0,
                cost_floor=70.0,
                margin_pct=72.22,
                is_floor_breach=False,
                effective_date=date(2026, 11, 2),
            ),
        ]
    )


def _seed_tenant_b(repo: DuckDBOLAPRepository) -> None:
    """Seed disjoint tenant-b rows to verify strict tenant isolation."""
    repo.upsert_kpi_facts(
        [
            KPIFactRecord(
                tenant_id="tenant-b",
                metric_date=date(2026, 11, 1),
                metric_name="revenue",
                region="APAC",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=99_999.0,
            ),
            KPIFactRecord(
                tenant_id="tenant-b",
                metric_date=date(2026, 11, 3),
                metric_name="net_revenue_retention",
                region="APAC",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=140.0,
            ),
        ]
    )
    repo.upsert_account_snapshots(
        [
            AccountSnapshot(
                tenant_id="tenant-b",
                account_id="acct-1",
                account_name="Tenant B Secret Account",
                snapshot_date=date(2026, 11, 3),
                region="APAC",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                arr=999_000.0,
                churn_probability=0.95,
                saveability=0.90,
                expected_save_value=854_145.0,
            )
        ]
    )
    repo.upsert_sku_channel_records(
        [
            SKUChannelRecord(
                tenant_id="tenant-b",
                sku_id="SKU-999",
                sku_name="Hidden SKU",
                channel="direct",
                list_price=500.0,
                unit_cost=100.0,
                channel_fee_pct=0.0,
                discount_pct=85.0,
                net_price=75.0,
                cost_floor=150.0,
                margin_pct=-33.33,
                is_floor_breach=True,
                effective_date=date(2026, 11, 3),
            )
        ]
    )


def test_protocol_conformance(repo: DuckDBOLAPRepository) -> None:
    """DuckDBOLAPRepository satisfies the runtime-checkable OLAPRepository Protocol."""
    assert isinstance(repo, OLAPRepository)


def test_ensure_schema_is_idempotent(repo: DuckDBOLAPRepository) -> None:
    """Calling ensure_schema repeatedly preserves existing tables and data."""
    _seed_tenant_a(repo)
    repo.ensure_schema()
    assert len(repo.get_accounts("tenant-a")) == 3


def test_get_kpi_series_unfiltered_and_filtered(repo: DuckDBOLAPRepository) -> None:
    """Verify daily KPI aggregation with and without dimension filters."""
    _seed_tenant_a(repo)

    all_series = repo.get_kpi_series(
        tenant_id="tenant-a",
        metric_name="revenue",
        start_date=date(2026, 11, 1),
        end_date=date(2026, 11, 3),
    )
    assert [(p.metric_date, p.value, p.sample_count) for p in all_series] == [
        (date(2026, 11, 1), 1500.0, 2),
        (date(2026, 11, 2), 1500.0, 2),
        (date(2026, 11, 3), 1300.0, 2),
    ]

    emea_partner = repo.get_kpi_series(
        tenant_id="tenant-a",
        metric_name="revenue",
        start_date=date(2026, 11, 1),
        end_date=date(2026, 11, 3),
        dimension_filters={"region": "EMEA", "channel": "partner"},
    )
    assert [(p.metric_date, p.value, p.sample_count) for p in emea_partner] == [
        (date(2026, 11, 1), 500.0, 1),
        (date(2026, 11, 2), 500.0, 1),
        (date(2026, 11, 3), 200.0, 1),
    ]

    empty_series = repo.get_kpi_series(
        tenant_id="tenant-a",
        metric_name="nonexistent_metric",
        start_date=date(2026, 11, 1),
        end_date=date(2026, 11, 3),
    )
    assert empty_series == []


def test_get_dimensional_pareto_ranking(repo: DuckDBOLAPRepository) -> None:
    """Pareto contributors are ranked by abs(delta) with exact contribution percentages."""
    _seed_tenant_a(repo)

    pareto = repo.get_dimensional_pareto(
        tenant_id="tenant-a",
        metric_name="revenue",
        dimension="region",
        target_date=date(2026, 11, 3),
        baseline_start=date(2026, 11, 1),
        baseline_end=date(2026, 11, 2),
    )

    assert len(pareto) == 2
    first, second = pareto

    # EMEA: current 200 vs baseline 500 -> delta -300 (75% of total abs delta 400)
    assert first.dimension == "region"
    assert first.dimension_value == "EMEA"
    assert first.current_value == pytest.approx(200.0)
    assert first.baseline_value == pytest.approx(500.0)
    assert first.delta == pytest.approx(-300.0)
    assert first.delta_pct == pytest.approx(-60.0)
    assert first.contribution_pct == pytest.approx(75.0)
    assert first.cumulative_pct == pytest.approx(75.0)

    # NA: current 1100 vs baseline 1000 -> delta +100 (25% of total abs delta 400)
    assert second.dimension_value == "NA"
    assert second.current_value == pytest.approx(1100.0)
    assert second.baseline_value == pytest.approx(1000.0)
    assert second.delta == pytest.approx(100.0)
    assert second.delta_pct == pytest.approx(10.0)
    assert second.contribution_pct == pytest.approx(25.0)
    assert second.cumulative_pct == pytest.approx(100.0)


@pytest.mark.parametrize("dimension", sorted(ALLOWED_DIMENSIONS))
def test_get_dimensional_pareto_supports_all_allowed_dimensions(
    repo: DuckDBOLAPRepository, dimension: str
) -> None:
    """Every dimension in ALLOWED_DIMENSIONS executes cleanly and returns contributors."""
    _seed_tenant_a(repo)
    results = repo.get_dimensional_pareto(
        tenant_id="tenant-a",
        metric_name="revenue",
        dimension=dimension,
        target_date=date(2026, 11, 3),
        baseline_start=date(2026, 11, 1),
        baseline_end=date(2026, 11, 2),
    )
    assert len(results) == 2
    assert all(item.dimension == dimension for item in results)


def test_get_accounts_and_get_account_by_id(repo: DuckDBOLAPRepository) -> None:
    """Accounts return latest snapshots ranked by Expected Save Value descending."""
    _seed_tenant_a(repo)

    accounts = repo.get_accounts("tenant-a")
    assert [a.account_id for a in accounts] == ["acct-2", "acct-1", "acct-3"]
    assert accounts[0].expected_save_value == pytest.approx(80_000.0)
    assert accounts[1].expected_save_value == pytest.approx(30_000.0)
    assert accounts[1].snapshot_date == date(2026, 11, 3)

    acct1 = repo.get_account_by_id("tenant-a", "acct-1")
    assert acct1 is not None
    assert acct1.snapshot_date == date(2026, 11, 3)
    assert acct1.top_driver == "support_tickets_spike"

    assert repo.get_account_by_id("tenant-a", "missing-acct") is None
    assert repo.get_account_by_id("tenant-a", "   ") is None


def test_get_sku_channel_records(repo: DuckDBOLAPRepository) -> None:
    """SKU channel records return latest effective pricing and support channel filtering."""
    _seed_tenant_a(repo)

    all_records = repo.get_sku_channel_records("tenant-a")
    assert len(all_records) == 2
    # Floor breaches are surfaced first
    assert all_records[0].sku_id == "SKU-100"
    assert all_records[0].is_floor_breach is True
    assert all_records[0].effective_date == date(2026, 11, 3)
    assert all_records[1].sku_id == "SKU-200"
    assert all_records[1].is_floor_breach is False

    direct_only = repo.get_sku_channel_records("tenant-a", channel="direct")
    assert [r.sku_id for r in direct_only] == ["SKU-200"]


def test_get_overview_metrics(repo: DuckDBOLAPRepository) -> None:
    """OverviewMetrics aggregates KPI strip, ARR at risk, and floor breaches."""
    _seed_tenant_a(repo)

    overview = repo.get_overview_metrics(
        tenant_id="tenant-a",
        start_date=date(2026, 11, 1),
        end_date=date(2026, 11, 3),
    )
    assert overview.tenant_id == "tenant-a"
    assert overview.net_revenue_retention == pytest.approx(110.0)
    assert overview.gross_margin_pct == pytest.approx(70.0)
    assert overview.total_arr == pytest.approx(350_000.0)
    assert overview.expected_save_value_at_risk == pytest.approx(112_000.0)
    assert overview.total_accounts == 3
    assert overview.at_risk_accounts == 2
    assert overview.floor_breach_count == 1
    assert overview.kpi_observation_count == 10

    empty_overview = repo.get_overview_metrics(
        tenant_id="tenant-empty",
        start_date=date(2026, 11, 1),
        end_date=date(2026, 11, 3),
    )
    assert empty_overview.total_arr == 0.0
    assert empty_overview.floor_breach_count == 0
    assert empty_overview.kpi_observation_count == 0


def test_tenant_isolation(repo: DuckDBOLAPRepository) -> None:
    """Tenant A never observes Tenant B rows across any OLAP query."""
    _seed_tenant_a(repo)
    _seed_tenant_b(repo)

    # acct-1 exists in both tenants; tenant-a must only see Acme Corp
    acct_a = repo.get_account_by_id("tenant-a", "acct-1")
    acct_b = repo.get_account_by_id("tenant-b", "acct-1")
    assert acct_a is not None and acct_a.account_name == "Acme Corp"
    assert acct_b is not None and acct_b.account_name == "Tenant B Secret Account"

    assert len(repo.get_accounts("tenant-a")) == 3
    assert len(repo.get_accounts("tenant-b")) == 1

    # SKU-999 belongs only to tenant-b
    tenant_a_skus = {r.sku_id for r in repo.get_sku_channel_records("tenant-a")}
    assert "SKU-999" not in tenant_a_skus

    # Revenue on 2026-11-01 for tenant-a excludes tenant-b's 99,999.0
    series_a = repo.get_kpi_series("tenant-a", "revenue", date(2026, 11, 1), date(2026, 11, 1))
    assert len(series_a) == 1
    assert series_a[0].value == pytest.approx(1500.0)

    # Pareto for tenant-a excludes tenant-b's APAC slice
    pareto_a = repo.get_dimensional_pareto(
        "tenant-a",
        "revenue",
        "region",
        date(2026, 11, 3),
        date(2026, 11, 1),
        date(2026, 11, 2),
    )
    assert {c.dimension_value for c in pareto_a} == {"NA", "EMEA"}

    # Overview for tenant-a excludes tenant-b's NRR=140 and ARR=999k
    overview_a = repo.get_overview_metrics("tenant-a", date(2026, 11, 1), date(2026, 11, 3))
    assert overview_a.total_arr == pytest.approx(350_000.0)
    assert overview_a.net_revenue_retention == pytest.approx(110.0)


@pytest.mark.parametrize(
    "bad_dimension",
    [
        "region; DROP TABLE kpi_fact_daily",
        "region OR 1=1",
        "tenant_id",
        "metric_value",
        "unknown_dim",
        "",
    ],
)
def test_disallowed_dimensions_rejected(repo: DuckDBOLAPRepository, bad_dimension: str) -> None:
    """SQL injection payloads and unapproved dimensions raise ValueError."""
    _seed_tenant_a(repo)

    with pytest.raises(ValueError, match="Unsupported dimension"):
        validate_dimension(bad_dimension)

    with pytest.raises(ValueError, match="Unsupported dimension"):
        repo.get_dimensional_pareto(
            tenant_id="tenant-a",
            metric_name="revenue",
            dimension=bad_dimension,
            target_date=date(2026, 11, 3),
            baseline_start=date(2026, 11, 1),
            baseline_end=date(2026, 11, 2),
        )

    with pytest.raises(ValueError, match="Unsupported dimension"):
        repo.get_kpi_series(
            tenant_id="tenant-a",
            metric_name="revenue",
            start_date=date(2026, 11, 1),
            end_date=date(2026, 11, 3),
            dimension_filters={bad_dimension: "NA"},
        )

    # Confirm table was not dropped or corrupted
    series = repo.get_kpi_series("tenant-a", "revenue", date(2026, 11, 1), date(2026, 11, 3))
    assert len(series) == 3


def test_blank_tenant_id_rejected(repo: DuckDBOLAPRepository) -> None:
    """Empty or whitespace-only tenant_id fails closed with ValueError."""
    with pytest.raises(ValueError, match="tenant_id"):
        repo.get_accounts("   ")


def test_external_connection_and_file_backed_lifecycle(tmp_path: Path) -> None:
    """Repository supports injected connections and owned file-backed DuckDB paths."""
    ext_conn = duckdb.connect(":memory:")
    ext_repo = DuckDBOLAPRepository(connection=ext_conn)
    ext_repo.ensure_schema()
    ext_repo.close()  # Does not close externally owned connection
    assert ext_conn.execute("SELECT 1").fetchone() == (1,)
    ext_conn.close()

    db_file = tmp_path / "nested" / "olap.duckdb"
    owned_repo = DuckDBOLAPRepository(db_path=str(db_file))
    owned_repo.ensure_schema()
    _seed_tenant_a(owned_repo)
    assert len(owned_repo.get_accounts("tenant-a")) == 3
    owned_repo.close()
    assert db_file.exists()


def test_ratio_metrics_use_avg_across_slices_and_overview_uses_latest_accounts(
    repo: DuckDBOLAPRepository,
) -> None:
    """Ratio metrics average across slices and overview keeps older account snapshots."""
    repo.upsert_kpi_facts(
        [
            KPIFactRecord(
                tenant_id="tenant-ratio",
                metric_date=date(2026, 11, 1),
                metric_name="gross_margin_pct",
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=70.0,
            ),
            KPIFactRecord(
                tenant_id="tenant-ratio",
                metric_date=date(2026, 11, 1),
                metric_name="gross_margin_pct",
                region="EMEA",
                channel="partner",
                segment="enterprise",
                plan_tier="scale",
                metric_value=50.0,
            ),
            KPIFactRecord(
                tenant_id="tenant-ratio",
                metric_date=date(2026, 11, 2),
                metric_name="gross_margin_pct",
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=68.0,
            ),
            KPIFactRecord(
                tenant_id="tenant-ratio",
                metric_date=date(2026, 11, 2),
                metric_name="gross_margin_pct",
                region="EMEA",
                channel="partner",
                segment="mid_market",
                plan_tier="growth",
                metric_value=48.0,
            ),
        ]
    )
    series = repo.get_kpi_series(
        "tenant-ratio",
        "gross_margin_pct",
        date(2026, 11, 1),
        date(2026, 11, 2),
    )
    assert [pt.value for pt in series] == [pytest.approx(60.0), pytest.approx(58.0)]

    pareto = repo.get_dimensional_pareto(
        tenant_id="tenant-ratio",
        metric_name="gross_margin_pct",
        dimension="segment",
        target_date=date(2026, 11, 2),
        baseline_start=date(2026, 11, 1),
        baseline_end=date(2026, 11, 1),
    )
    by_seg = {c.dimension_value: c for c in pareto}
    assert by_seg["enterprise"].baseline_value == pytest.approx(60.0)
    assert by_seg["enterprise"].current_value == pytest.approx(68.0)

    # Account snapshot captured 45 days before overview window still counts in overview.
    repo.upsert_account_snapshots(
        [
            AccountSnapshot(
                tenant_id="tenant-ratio",
                account_id="acct-old",
                account_name="Legacy Snapshot Co",
                snapshot_date=date(2026, 9, 15),
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                arr=120_000.0,
                churn_probability=0.5,
                saveability=0.5,
                expected_save_value=30_000.0,
                usage_score=50.0,
                tenure_months=12,
                seats=10,
                discount_pct=0.0,
            )
        ]
    )
    overview = repo.get_overview_metrics("tenant-ratio", date(2026, 11, 1), date(2026, 11, 2))
    assert overview.total_accounts == 1
    assert overview.total_arr == pytest.approx(120_000.0)
