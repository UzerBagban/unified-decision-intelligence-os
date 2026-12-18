"""Tests for CrossModuleEventBus, seed_and_train pipeline, and background workers."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import Role, verify_password
from app.engines.churn_decision import ChurnDecisionEngine
from app.engines.event_bus import (
    AnomalyDetectedEvent,
    AnyDomainEvent,
    ChurnRiskSpikedEvent,
    CrossModuleEventBus,
    GuardrailBreachedEvent,
)
from app.models.oltp import AuditLog, Base, ConnectorConfig, GuardrailRule, Tenant, User
from app.repositories.olap import AccountSnapshot, DuckDBOLAPRepository, KPIFactRecord
from workers.main import run_churn_precompute, run_kpi_anomaly_scan, run_once
from workers.seed_and_train import DEFAULT_DEMO_PASSWORD, seed_and_train


@pytest.fixture
async def db_session() -> AsyncSession:
    """Provide an isolated in-memory async SQLite session with all OLTP tables."""
    manager = DatabaseManager("sqlite+aiosqlite:///:memory:")
    async with manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with manager.session_factory() as session:
        yield session

    await manager.dispose()


@pytest.fixture
def olap_repo() -> DuckDBOLAPRepository:
    """Provide an isolated in-memory DuckDB OLAP repository."""
    repo = DuckDBOLAPRepository(db_path=":memory:")
    repo.ensure_schema()
    yield repo
    repo.close()


async def _create_tenant(session: AsyncSession, slug: str = "test-tenant") -> Tenant:
    tenant = Tenant(name="Test Tenant", slug=slug, is_active=True)
    session.add(tenant)
    await session.flush()
    return tenant


def _seed_margin_drop_series(
    olap_repo: DuckDBOLAPRepository,
    tenant_id: str,
    *,
    channel: str = "partner",
    target_date: date,
) -> None:
    facts: list[KPIFactRecord] = []
    for offset in range(30):
        day = target_date - timedelta(days=29 - offset)
        val = 50.0 if offset == 29 else 70.0 + (offset % 3) * 0.2
        facts.append(
            KPIFactRecord(
                tenant_id=tenant_id,
                metric_date=day,
                metric_name="gross_margin_pct",
                region="emea",
                channel=channel,
                segment="mid_market",
                plan_tier="growth",
                metric_value=val,
            )
        )
    olap_repo.upsert_kpi_facts(facts)


async def test_event_bus_idempotency_and_audit_log(
    db_session: AsyncSession,
) -> None:
    tenant = await _create_tenant(db_session)
    bus = CrossModuleEventBus(db_session)
    received: list[AnyDomainEvent] = []

    async def _subscriber(evt: AnyDomainEvent) -> None:
        received.append(evt)

    bus.subscribe("churn.risk_spiked", _subscriber)

    event = ChurnRiskSpikedEvent(
        tenant_id=tenant.id,
        correlation_id="corr-001",
        idempotency_key="idem-churn-001",
        account_id="acct-001",
        account_name="Acme Customer 01",
        previous_probability=0.35,
        new_probability=0.78,
        expected_save_value=45000.0,
        top_driver="support_response_hrs",
    )

    first = await bus.publish(event, actor_email="csm@udios.local", actor_role="CSM")
    second = await bus.publish(event, actor_email="csm@udios.local", actor_role="CSM")
    await db_session.commit()

    assert first.deduplicated is False
    assert first.audit_log_id is not None
    assert second.deduplicated is True
    assert second.audit_log_id is None
    assert len(received) == 1

    logs = (await db_session.execute(select(AuditLog))).scalars().all()
    assert len(logs) == 1
    assert logs[0].action == "churn.risk_spiked"
    assert logs[0].correlation_id == "corr-001"
    assert logs[0].idempotency_key == "idem-churn-001"
    assert logs[0].module == "churn"


async def test_event_bus_cascades_guardrail_to_anomaly_and_churn(
    db_session: AsyncSession,
    olap_repo: DuckDBOLAPRepository,
) -> None:
    tenant = await _create_tenant(db_session)
    ref_date = date(2026, 6, 15)
    _seed_margin_drop_series(olap_repo, tenant.id, channel="partner", target_date=ref_date)

    olap_repo.upsert_account_snapshots(
        [
            AccountSnapshot(
                tenant_id=tenant.id,
                account_id="acct-risk-1",
                account_name="High Risk Partner Co",
                snapshot_date=ref_date,
                region="emea",
                channel="partner",
                segment="mid_market",
                plan_tier="growth",
                arr=120000.0,
                churn_probability=0.81,
                saveability=0.75,
                expected_save_value=72900.0,
                usage_score=32.0,
                tenure_months=14,
                seats=40,
                discount_pct=22.0,
                top_driver="support_response_hrs",
            )
        ]
    )

    bus = CrossModuleEventBus(db_session, olap_repo=olap_repo, lookback_days=30)
    breach = GuardrailBreachedEvent(
        tenant_id=tenant.id,
        correlation_id="corr-cascade-1",
        idempotency_key="idem-breach-1",
        rule_id="rule-partner-1",
        sku_id="sku-ml-02",
        channel="partner",
        account_id="acct-risk-1",
        proposed_price=500.0,
        cost_floor=560.0,
        projected_margin_pct=45.0,
        min_gross_margin_pct=58.0,
        metric_date=ref_date,
    )

    result = await bus.publish(breach, actor_email="analyst@udios.local", actor_role="Analyst")
    await db_session.commit()

    assert result.deduplicated is False
    assert "anomaly.detected" in result.cascaded_events
    assert "churn.risk_spiked" in result.cascaded_events

    logs = (
        (
            await db_session.execute(
                select(AuditLog)
                .where(AuditLog.correlation_id == "corr-cascade-1")
                .order_by(AuditLog.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    assert [log.action for log in logs] == [
        "guardrail.breached",
        "anomaly.detected",
        "churn.risk_spiked",
    ]


async def test_seed_and_train_is_deterministic_and_idempotent(
    db_session: AsyncSession,
    olap_repo: DuckDBOLAPRepository,
    tmp_path: Path,
) -> None:
    ref_date = date(2026, 6, 15)
    registry_dir = tmp_path / "models"

    first = await seed_and_train(
        db_session,
        olap_repo,
        model_registry_dir=registry_dir,
        reference_date=ref_date,
    )
    assert first.tenant_slug == "acme-saas"
    assert first.users_created == 4
    assert first.guardrail_rules_created == 3
    assert first.connectors_created == 2
    assert first.kpi_facts_upserted == 180 * 3 * 3
    assert first.accounts_upserted == 24
    assert first.sku_records_upserted == 8
    assert Path(first.model_artifact_path).is_file()
    assert (Path(first.model_artifact_path).parent / "metadata.json").is_file()

    # Verify Argon2 hashes & RBAC roles
    users = (
        (await db_session.execute(select(User).where(User.tenant_id == first.tenant_id)))
        .scalars()
        .all()
    )
    by_email = {u.email: u for u in users}
    assert set(by_email) == {
        "viewer@udios.local",
        "analyst@udios.local",
        "csm@udios.local",
        "admin@udios.local",
    }
    assert by_email["viewer@udios.local"].role == Role.Viewer.value
    assert by_email["analyst@udios.local"].role == Role.Analyst.value
    assert by_email["csm@udios.local"].role == Role.CSM.value
    assert by_email["admin@udios.local"].role == Role.Admin.value
    assert verify_password(DEFAULT_DEMO_PASSWORD, by_email["admin@udios.local"].password_hash)

    # Verify GuardrailRules & ConnectorConfigs
    rules = (await db_session.execute(select(GuardrailRule))).scalars().all()
    connectors = (await db_session.execute(select(ConnectorConfig))).scalars().all()
    assert len(rules) == 3
    assert len(connectors) == 2

    # Verify ChurnDecisionEngine loads and verifies SHA-256 of the trained model
    churn_engine = ChurnDecisionEngine.from_registry(registry_dir, version=first.model_version)
    assert churn_engine.artifact.metadata.sha256 == first.model_sha256

    # Re-running seed_and_train is idempotent
    second = await seed_and_train(
        db_session,
        olap_repo,
        model_registry_dir=registry_dir,
        reference_date=ref_date,
    )
    assert second.tenant_id == first.tenant_id
    assert second.users_created == 0
    assert second.guardrail_rules_created == 0
    assert second.connectors_created == 0


async def test_workers_scan_precompute_and_run_once(
    db_session: AsyncSession,
    olap_repo: DuckDBOLAPRepository,
    tmp_path: Path,
) -> None:
    ref_date = date(2026, 6, 15)
    registry_dir = tmp_path / "models"

    seed_res = await seed_and_train(
        db_session,
        olap_repo,
        model_registry_dir=registry_dir,
        reference_date=ref_date,
    )

    bus = CrossModuleEventBus(db_session, olap_repo=olap_repo, lookback_days=90)
    scan_res = await run_kpi_anomaly_scan(
        db_session,
        olap_repo,
        bus,
        tenant_id=seed_res.tenant_id,
        reference_date=ref_date,
        lookback_days=90,
    )
    assert scan_res.metrics_scanned == 2
    assert scan_res.anomalies_detected >= 1
    assert scan_res.events_published >= 1
    assert scan_res.events_deduplicated == 0

    # Second scan with same reference_date deduplicates all previously published anomalies
    scan_res_2 = await run_kpi_anomaly_scan(
        db_session,
        olap_repo,
        bus,
        tenant_id=seed_res.tenant_id,
        reference_date=ref_date,
        lookback_days=90,
    )
    assert scan_res_2.events_published == 0
    assert scan_res_2.events_deduplicated == scan_res.anomalies_detected

    precompute_res = await run_churn_precompute(
        olap_repo,
        tenant_id=seed_res.tenant_id,
        registry_dir=registry_dir,
        snapshot_date=ref_date,
    )
    assert precompute_res.accounts_scored == 24
    assert precompute_res.total_expected_save_value > 0.0

    # Verify run_once orchestrates both steps cleanly
    settings = Settings(
        app_env="test",
        model_registry_dir=str(registry_dir),
    )
    once_res = await run_once(
        settings=settings,
        session=db_session,
        olap_repo=olap_repo,
        tenant_slug="acme-saas",
        lookback_days=90,
        reference_date=ref_date,
    )
    assert once_res.tenant_id == seed_res.tenant_id
    assert once_res.churn_precompute.accounts_scored == 24
    assert isinstance(
        AnomalyDetectedEvent(
            tenant_id=seed_res.tenant_id,
            correlation_id="c1",
            idempotency_key="k1",
            anomaly_id="a1",
            metric_name="gross_margin_pct",
            metric_date=ref_date,
            actual=50.0,
            baseline=70.0,
            z_score=-4.0,
            severity="critical",
        ),
        AnomalyDetectedEvent,
    )


async def test_cascading_idempotency_keys_stay_within_varchar_128(
    db_session: AsyncSession,
    olap_repo: DuckDBOLAPRepository,
) -> None:
    """Verify UUID-length breach/account keys stay <=128 chars in AuditLog.idempotency_key."""
    tenant = await _create_tenant(db_session, slug="long-key-tenant")
    ref_date = date(2026, 6, 15)
    _seed_margin_drop_series(olap_repo, tenant.id, channel="partner", target_date=ref_date)

    long_account_id = "11111111-2222-3333-4444-555555555555-extra-segment"
    olap_repo.upsert_account_snapshots(
        [
            AccountSnapshot(
                tenant_id=tenant.id,
                account_id=long_account_id,
                account_name="Long UUID Account",
                snapshot_date=ref_date,
                region="emea",
                channel="partner",
                segment="mid_market",
                plan_tier="growth",
                arr=120_000.0,
                churn_probability=0.82,
                saveability=0.75,
                expected_save_value=73_800.0,
                usage_score=30.0,
                tenure_months=12,
                seats=40,
                discount_pct=20.0,
                top_driver="support_response_hrs",
            )
        ]
    )

    bus = CrossModuleEventBus(db_session, olap_repo=olap_repo, lookback_days=30)
    breach = GuardrailBreachedEvent(
        tenant_id=tenant.id,
        correlation_id="corr-long-key",
        idempotency_key="pricing:guardrail.breached:aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        rule_id="rule-partner-1",
        sku_id="sku-ml-02",
        channel="partner",
        account_id=long_account_id,
        proposed_price=500.0,
        cost_floor=560.0,
        projected_margin_pct=45.0,
        min_gross_margin_pct=58.0,
        metric_date=ref_date,
    )
    res = await bus.publish(breach, actor_email="analyst@udios.local", actor_role="Analyst")
    await db_session.commit()

    assert "anomaly.detected" in res.cascaded_events
    assert "churn.risk_spiked" in res.cascaded_events
    logs = (
        (
            await db_session.execute(
                select(AuditLog).where(AuditLog.correlation_id == "corr-long-key")
            )
        )
        .scalars()
        .all()
    )
    assert len(logs) == 3
    assert all(log.idempotency_key is not None and len(log.idempotency_key) <= 128 for log in logs)


async def test_worker_idempotency_keys_stay_within_varchar_128(
    db_session: AsyncSession,
    olap_repo: DuckDBOLAPRepository,
) -> None:
    """Verify worker scan & churn precompute bound long idempotency keys to <=128 chars."""
    tenant = await _create_tenant(db_session, slug="worker-long-key-tenant")
    ref_date = date(2026, 7, 1)
    long_metric = "metric_" + ("x" * 130)
    _seed_margin_drop_series(olap_repo, tenant.id, target_date=ref_date)

    # Insert 15 days of long_metric ending with a dramatic spike on ref_date.
    from app.repositories.olap import KPIFactRecord

    facts = [
        KPIFactRecord(
            tenant_id=tenant.id,
            metric_date=ref_date - timedelta(days=offset),
            metric_name=long_metric,
            region="na",
            channel="direct",
            segment="enterprise",
            plan_tier="enterprise",
            metric_value=5000.0 if offset == 0 else 100.0 + (offset % 3),
        )
        for offset in range(15)
    ]
    olap_repo.upsert_kpi_facts(facts)

    bus = CrossModuleEventBus(db_session, olap_repo=olap_repo, lookback_days=20)
    scan_res = await run_kpi_anomaly_scan(
        db_session,
        olap_repo,
        bus,
        tenant_id=tenant.id,
        metric_names=[long_metric],
        lookback_days=20,
        reference_date=ref_date,
    )
    assert scan_res.anomalies_detected >= 1
    assert scan_res.events_published >= 1

    # Second identical run deduplicates cleanly using the same bounded digest key.
    repeat_res = await run_kpi_anomaly_scan(
        db_session,
        olap_repo,
        bus,
        tenant_id=tenant.id,
        metric_names=[long_metric],
        lookback_days=20,
        reference_date=ref_date,
    )
    assert repeat_res.events_deduplicated == scan_res.events_published

    logs = (
        (
            await db_session.execute(
                select(AuditLog).where(
                    AuditLog.tenant_id == tenant.id,
                    AuditLog.module == "kpis",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(logs) >= 1
    assert all(
        log.idempotency_key is not None
        and log.idempotency_key.startswith("wscan:")
        and len(log.idempotency_key) <= 128
        for log in logs
    )


async def test_workers_and_seed_cli_support_clickhouse_engine(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify run_all_active_tenants and seed_and_train._run_cli use ClickHouse when configured."""
    import httpx

    from app.core.config import Settings
    from app.models.oltp import Base
    from app.repositories import ClickHouseOLAPRepository
    from workers import main as worker_main
    from workers import seed_and_train as seed_mod

    db_path = tmp_path / "worker_ch.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    ch_calls: list[str] = []

    def _ch_transport(request: httpx.Request) -> httpx.Response:
        sql = dict(request.url.params).get("query", "")
        ch_calls.append(sql)
        if "AS sample_count" in sql or "FROM account_feature_snapshots" in sql:
            return httpx.Response(200, text="")
        return httpx.Response(200, text="")

    built_repos: list[ClickHouseOLAPRepository] = []

    def _mock_build_olap(settings: Settings) -> ClickHouseOLAPRepository:
        repo = ClickHouseOLAPRepository(
            url=settings.clickhouse_url,
            database=settings.clickhouse_database,
            transport=httpx.MockTransport(_ch_transport),
        )
        built_repos.append(repo)
        return repo

    monkeypatch.setattr(worker_main, "build_olap_repository", _mock_build_olap)
    monkeypatch.setattr(seed_mod, "build_olap_repository", _mock_build_olap)

    db_manager = DatabaseManager(db_url)
    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await db_manager.dispose()

    ch_settings = Settings(
        app_env="testing",
        database_url=db_url,
        olap_engine="clickhouse",
        clickhouse_url="http://ch.local:8123",
        clickhouse_database="udios_worker_test",
        model_registry_dir=str(tmp_path / "models"),
    )

    seed_res = await seed_mod._run_cli(ch_settings, "acme-saas", "v1.0.0-ch")
    assert seed_res.tenant_slug == "acme-saas"
    assert len(built_repos) == 1
    assert any("INSERT INTO kpi_fact_daily FORMAT JSONEachRow" in sql for sql in ch_calls)

    worker_results = await worker_main.run_all_active_tenants(
        settings=ch_settings,
        lookback_days=30,
        reference_date=date(2026, 7, 1),
    )
    assert len(worker_results) == 1
    assert len(built_repos) == 2
