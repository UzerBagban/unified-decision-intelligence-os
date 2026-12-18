"""End-to-end FastAPI integration tests with seeded SQLite, DuckDB, and .joblib model."""

from __future__ import annotations

import uuid
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.core.cache import InMemoryCache
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import Role, hash_password
from app.engines.churn_decision import (
    ChurnDecisionEngine,
    train_and_save_churn_model,
)
from app.engines.churn_decision import (
    InMemoryCache as ChurnInMemoryCache,
)
from app.engines.kpi_anomaly import KPIAnomalyEngine
from app.engines.pricing_guardrail import PricingGuardrailEngine
from app.main import create_app
from app.models.oltp import AuditLog, Base, GuardrailRule, Tenant, User
from app.repositories.olap import (
    AccountSnapshot,
    DuckDBOLAPRepository,
    KPIFactRecord,
    SKUChannelRecord,
)

TENANT_ID = "tenant-test-001"
USER_PASSWORD = "StrongTestPassword!123"


@pytest.fixture()
def api_client(tmp_path: Path) -> Generator[TestClient, None, None]:
    """Build a TestClient backed by seeded SQLite, DuckDB, and a trained .joblib model."""
    import asyncio

    db_manager = DatabaseManager("sqlite:///:memory:")

    @event.listens_for(db_manager.engine.sync_engine, "connect")
    def _enable_sqlite_fk(dbapi_conn: object, _record: object) -> None:
        cursor = dbapi_conn.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    olap_repo = DuckDBOLAPRepository(db_path=":memory:")
    olap_repo.ensure_schema()

    model_dir = tmp_path / "models"
    artifact = train_and_save_churn_model(
        model_dir,
        version="v1.0.0",
        n_samples=120,
        random_state=42,
        model_type="xgboost",
    )
    churn_engine = ChurnDecisionEngine(artifact=artifact, cache=ChurnInMemoryCache())
    cache = InMemoryCache()
    kpi_engine = KPIAnomalyEngine(olap_repo=olap_repo, cache=cache, z_threshold=2.5)
    pricing_engine = PricingGuardrailEngine()

    rule_id = "rule-partner-001"

    async def _seed_oltp() -> None:
        async with db_manager.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with db_manager.session_factory() as session:
            tenant = Tenant(
                id=TENANT_ID,
                name="Acme Decision Corp",
                slug="acme-decision",
                is_active=True,
            )
            session.add(tenant)
            await session.flush()

            users = [
                User(
                    id="user-viewer-1",
                    tenant_id=TENANT_ID,
                    email="viewer@acme.test",
                    full_name="Victor Viewer",
                    password_hash=hash_password(USER_PASSWORD),
                    role=Role.Viewer.value,
                    is_active=True,
                ),
                User(
                    id="user-analyst-1",
                    tenant_id=TENANT_ID,
                    email="analyst@acme.test",
                    full_name="Alice Analyst",
                    password_hash=hash_password(USER_PASSWORD),
                    role=Role.Analyst.value,
                    is_active=True,
                ),
                User(
                    id="user-csm-1",
                    tenant_id=TENANT_ID,
                    email="csm@acme.test",
                    full_name="Carla CSM",
                    password_hash=hash_password(USER_PASSWORD),
                    role=Role.CSM.value,
                    is_active=True,
                ),
                User(
                    id="user-admin-1",
                    tenant_id=TENANT_ID,
                    email="admin@acme.test",
                    full_name="Adam Admin",
                    password_hash=hash_password(USER_PASSWORD),
                    role=Role.Admin.value,
                    is_active=True,
                ),
            ]
            session.add_all(users)
            await session.flush()

            rule = GuardrailRule(
                id=rule_id,
                tenant_id=TENANT_ID,
                name="Partner Margin Floor",
                description="Protect partner channel gross margin >= 25%",
                channel="partner",
                segment="enterprise",
                plan_tier="enterprise",
                min_gross_margin_pct=25.0,
                max_discount_pct=20.0,
                cost_floor=Decimal("60.0000"),
                requires_approval=True,
                is_active=True,
                created_by="user-admin-1",
            )
            session.add(rule)

            seed_audit = AuditLog(
                id=str(uuid.uuid4()),
                tenant_id=TENANT_ID,
                actor_id="user-admin-1",
                actor_email="admin@acme.test",
                actor_role=Role.Admin.value,
                module="system",
                action="workspace.seeded",
                severity="info",
                entity_type="tenant",
                entity_id=TENANT_ID,
                rationale="Initial workspace seed",
                correlation_id="corr-seed-001",
                idempotency_key="seed:workspace:001",
                metadata_json={"source": "test_fixture"},
                created_at=datetime.now(UTC),
            )
            session.add(seed_audit)
            await session.commit()

    asyncio.run(_seed_oltp())

    today = date.today()
    kpi_records: list[KPIFactRecord] = []
    for offset in range(30, 0, -1):
        day = today - timedelta(days=offset)
        # Keep baseline steady at 42.0 for partner gross_margin_pct, then drop sharply on today - 1
        partner_margin = 12.0 if offset == 1 else 42.0
        kpi_records.append(
            KPIFactRecord(
                tenant_id=TENANT_ID,
                metric_date=day,
                metric_name="gross_margin_pct",
                region="na",
                channel="partner",
                segment="enterprise",
                plan_tier="enterprise",
                metric_value=partner_margin,
            )
        )
        kpi_records.append(
            KPIFactRecord(
                tenant_id=TENANT_ID,
                metric_date=day,
                metric_name="net_revenue_retention",
                region="na",
                channel="direct",
                segment="mid_market",
                plan_tier="growth",
                metric_value=112.0,
            )
        )
    # Also add today's observation so default end_date=today includes recent data
    kpi_records.append(
        KPIFactRecord(
            tenant_id=TENANT_ID,
            metric_date=today,
            metric_name="gross_margin_pct",
            region="na",
            channel="partner",
            segment="enterprise",
            plan_tier="enterprise",
            metric_value=14.0,
        )
    )
    olap_repo.upsert_kpi_facts(kpi_records)

    olap_repo.upsert_account_snapshots(
        [
            AccountSnapshot(
                tenant_id=TENANT_ID,
                account_id="acct-001",
                account_name="Globex Enterprise",
                snapshot_date=today,
                region="na",
                channel="partner",
                segment="enterprise",
                plan_tier="enterprise",
                arr=240000.0,
                churn_probability=0.84,
                saveability=0.75,
                expected_save_value=240000.0 * 0.84 * 0.75,
                usage_score=32.0,
                tenure_months=14,
                seats=120,
                discount_pct=18.0,
                top_driver="support_response_hrs",
            ),
            AccountSnapshot(
                tenant_id=TENANT_ID,
                account_id="acct-002",
                account_name="Initech MidMarket",
                snapshot_date=today,
                region="emea",
                channel="direct",
                segment="mid_market",
                plan_tier="growth",
                arr=60000.0,
                churn_probability=0.25,
                saveability=0.60,
                expected_save_value=60000.0 * 0.25 * 0.60,
                usage_score=78.0,
                tenure_months=28,
                seats=40,
                discount_pct=5.0,
                top_driver="seat_utilization_pct",
            ),
        ]
    )

    olap_repo.upsert_sku_channel_records(
        [
            SKUChannelRecord(
                tenant_id=TENANT_ID,
                sku_id="sku-ent-01",
                sku_name="Enterprise Platform Seat",
                channel="partner",
                list_price=100.0,
                unit_cost=40.0,
                channel_fee_pct=15.0,
                discount_pct=10.0,
                net_price=90.0,
                cost_floor=55.0,
                margin_pct=38.89,
                is_floor_breach=False,
                effective_date=today,
            )
        ]
    )

    settings = Settings(
        app_env="testing",
        database_url="sqlite:///:memory:",
        olap_db_path=":memory:",
        model_registry_dir=str(model_dir),
    )
    application = create_app(settings=settings)
    application.state.db_manager = db_manager
    application.state.olap_repo = olap_repo
    application.state.cache = cache
    application.state.kpi_engine = kpi_engine
    application.state.churn_engine = churn_engine
    application.state.pricing_engine = pricing_engine

    try:
        with TestClient(application) as client:
            yield client
    finally:
        olap_repo.close()
        asyncio.run(db_manager.dispose())


def _login(client: TestClient, email: str, tenant_id: str | None = TENANT_ID) -> str:
    payload: dict[str, str] = {"email": email, "password": USER_PASSWORD}
    if tenant_id is not None:
        payload["tenant_id"] = tenant_id
    resp = client.post("/api/auth/login", json=payload)
    assert resp.status_code == 200, resp.text
    return str(resp.json()["access_token"])


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_health_ready_and_auth(api_client: TestClient) -> None:
    health = api_client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    ready = api_client.get("/ready")
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"
    assert ready.json()["churn_model_loaded"] is True

    bad_login = api_client.post(
        "/api/auth/login",
        json={"email": "admin@acme.test", "password": "wrong-password"},
    )
    assert bad_login.status_code == 401

    token = _login(api_client, "admin@acme.test")
    me = api_client.get("/api/auth/me", headers=_auth_headers(token))
    assert me.status_code == 200
    assert me.json()["email"] == "admin@acme.test"
    assert me.json()["role"] == "Admin"


def test_overview_and_kpis_endpoints(api_client: TestClient) -> None:
    viewer_token = _login(api_client, "viewer@acme.test")
    analyst_token = _login(api_client, "analyst@acme.test")

    overview = api_client.get("/api/overview", headers=_auth_headers(viewer_token))
    assert overview.status_code == 200
    ov_data = overview.json()
    assert ov_data["tenant_id"] == TENANT_ID
    assert ov_data["kpis"]["total_accounts"] == 2
    assert len(ov_data["incidents"]) >= 1

    series = api_client.get(
        "/api/kpis/series",
        params={"metric_name": "gross_margin_pct", "channel": "partner"},
        headers=_auth_headers(viewer_token),
    )
    assert series.status_code == 200
    series_data = series.json()
    assert len(series_data["points"]) >= 30
    assert len(series_data["anomalies"]) >= 1

    target_day = (date.today() - timedelta(days=1)).isoformat()
    drilldown = api_client.get(
        "/api/kpis/drilldown",
        params={
            "metric_name": "gross_margin_pct",
            "dimension": "channel",
            "target_date": target_day,
        },
        headers=_auth_headers(viewer_token),
    )
    assert drilldown.status_code == 200
    assert drilldown.json()["dimension"] == "channel"
    assert len(drilldown.json()["contributors"]) >= 1

    invalid_dim = api_client.get(
        "/api/kpis/drilldown",
        params={
            "metric_name": "gross_margin_pct",
            "dimension": "DROP TABLE kpi_fact_daily",
            "target_date": target_day,
        },
        headers=_auth_headers(viewer_token),
    )
    assert invalid_dim.status_code == 422

    # Investigations RBAC: Viewer -> 403, Analyst -> 201
    inv_payload = {
        "anomaly_id": "anom-partner-margin-001",
        "kpi_name": "gross_margin_pct",
        "title": "Partner channel margin drop",
        "severity": "critical",
    }
    viewer_inv = api_client.post(
        "/api/kpis/investigations",
        json=inv_payload,
        headers=_auth_headers(viewer_token),
    )
    assert viewer_inv.status_code == 403

    analyst_inv = api_client.post(
        "/api/kpis/investigations",
        json=inv_payload,
        headers=_auth_headers(analyst_token),
    )
    assert analyst_inv.status_code == 201
    assert analyst_inv.json()["status"] == "open"

    list_inv = api_client.get("/api/kpis/investigations", headers=_auth_headers(viewer_token))
    assert list_inv.status_code == 200
    assert len(list_inv.json()) == 1


def test_churn_queue_detail_and_interventions(api_client: TestClient) -> None:
    viewer_token = _login(api_client, "viewer@acme.test")
    analyst_token = _login(api_client, "analyst@acme.test")
    csm_token = _login(api_client, "csm@acme.test")

    queue = api_client.get("/api/churn/queue", headers=_auth_headers(viewer_token))
    assert queue.status_code == 200
    q_data = queue.json()
    assert q_data["total_count"] == 2
    assert q_data["items"][0]["account_id"] == "acct-001"
    assert q_data["items"][0]["expected_save_value"] >= q_data["items"][1]["expected_save_value"]

    detail = api_client.get("/api/churn/accounts/acct-001", headers=_auth_headers(viewer_token))
    assert detail.status_code == 200
    d_data = detail.json()
    assert d_data["account"]["account_id"] == "acct-001"
    assert d_data["explanation"] is not None
    assert len(d_data["explanation"]["attributions"]) == 8
    assert d_data["recourse"] is not None
    assert d_data["recourse"]["locked_features_preserved"] is True

    missing = api_client.get("/api/churn/accounts/nonexistent", headers=_auth_headers(viewer_token))
    assert missing.status_code == 404

    intervention_payload = {
        "account_id": "acct-001",
        "playbook_name": "Executive QBR + Support SLA Escalation",
        "expected_save_value": 151200.0,
        "churn_probability": 0.84,
        "notes": "Urgent outreach",
    }
    assert (
        api_client.post(
            "/api/churn/interventions",
            json=intervention_payload,
            headers=_auth_headers(viewer_token),
        ).status_code
        == 403
    )
    assert (
        api_client.post(
            "/api/churn/interventions",
            json=intervention_payload,
            headers=_auth_headers(analyst_token),
        ).status_code
        == 403
    )

    csm_resp = api_client.post(
        "/api/churn/interventions",
        json=intervention_payload,
        headers=_auth_headers(csm_token),
    )
    assert csm_resp.status_code == 201
    assert csm_resp.json()["account_id"] == "acct-001"
    assert csm_resp.json()["status"] == "assigned"

    list_resp = api_client.get("/api/churn/interventions", headers=_auth_headers(viewer_token))
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 1


def test_pricing_simulation_override_cascade_and_approval(api_client: TestClient) -> None:
    viewer_token = _login(api_client, "viewer@acme.test")
    analyst_token = _login(api_client, "analyst@acme.test")
    csm_token = _login(api_client, "csm@acme.test")
    admin_token = _login(api_client, "admin@acme.test")

    rules = api_client.get("/api/pricing/rules", headers=_auth_headers(viewer_token))
    assert rules.status_code == 200
    assert len(rules.json()) == 1
    assert rules.json()[0]["id"] == "rule-partner-001"

    sim_payload = {
        "rule_id": "rule-partner-001",
        "list_price": 100.0,
        "unit_cost": 40.0,
        "channel_fee_pct": 15.0,
        "current_discount_pct": 10.0,
        "proposed_discount_pct": 45.0,
        "baseline_churn_probability": 0.5,
    }
    assert (
        api_client.post(
            "/api/pricing/simulate",
            json=sim_payload,
            headers=_auth_headers(viewer_token),
        ).status_code
        == 403
    )
    sim_resp = api_client.post(
        "/api/pricing/simulate",
        json=sim_payload,
        headers=_auth_headers(analyst_token),
    )
    assert sim_resp.status_code == 200
    sim_data = sim_resp.json()
    assert sim_data["floor_breached"] is True
    assert sim_data["margin_breached"] is True
    assert sim_data["requires_approval"] is True

    # Submit override below floor to trigger:
    # guardrail.breached -> anomaly.detected -> churn.risk_spiked
    corr_id = "corr-cascade-test-001"
    override_payload = {
        "account_id": "acct-001",
        "sku_id": "sku-ent-01",
        "rule_id": "rule-partner-001",
        "current_price": 90.0,
        "proposed_price": 50.0,
        "cost_floor": 60.0,
        "projected_margin_pct": -20.0,
        "rationale": "Competitive displacement deal",
        "correlation_id": corr_id,
    }
    override_resp = api_client.post(
        "/api/pricing/overrides",
        json=override_payload,
        headers=_auth_headers(csm_token),
    )
    assert override_resp.status_code == 201
    approval_id = override_resp.json()["id"]
    assert override_resp.json()["status"] == "pending"

    # Verify cross-module cascade in AuditLog via correlation_id
    audit_resp = api_client.get(
        "/api/audit",
        params={"correlation_id": corr_id},
        headers=_auth_headers(viewer_token),
    )
    assert audit_resp.status_code == 200
    actions = {item["action"] for item in audit_resp.json()["items"]}
    assert "override.requested" in actions
    assert "guardrail.breached" in actions
    assert "anomaly.detected" in actions
    assert "churn.risk_spiked" in actions

    # Approval decision: CSM -> 403, Admin -> 200
    decision_payload = {
        "decision": "approved",
        "review_note": "Approved for strategic renewal",
        "correlation_id": corr_id,
    }
    assert (
        api_client.post(
            f"/api/pricing/approvals/{approval_id}/decision",
            json=decision_payload,
            headers=_auth_headers(csm_token),
        ).status_code
        == 403
    )

    admin_decision = api_client.post(
        f"/api/pricing/approvals/{approval_id}/decision",
        json=decision_payload,
        headers=_auth_headers(admin_token),
    )
    assert admin_decision.status_code == 200
    assert admin_decision.json()["status"] == "approved"

    approvals_list = api_client.get(
        "/api/pricing/approvals",
        params={"status": "approved"},
        headers=_auth_headers(viewer_token),
    )
    assert approvals_list.status_code == 200
    assert len(approvals_list.json()) == 1


def test_audit_filtering(api_client: TestClient) -> None:
    viewer_token = _login(api_client, "viewer@acme.test")

    by_module = api_client.get(
        "/api/audit",
        params={"module": "system", "actor_email": "admin@acme.test"},
        headers=_auth_headers(viewer_token),
    )
    assert by_module.status_code == 200
    data = by_module.json()
    assert data["total_count"] >= 1
    assert all(item["module"] == "system" for item in data["items"])


def test_connectors_ssrf_and_rbac(api_client: TestClient) -> None:
    analyst_token = _login(api_client, "analyst@acme.test")
    admin_token = _login(api_client, "admin@acme.test")

    valid_payload = {
        "name": "External Billing Webhook",
        "connector_type": "rest",
        "config_json": {
            "url": "https://api.example.com/v1/billing",
            "api_key": "super-secret-api-key-1234",
            "nested": {"client_secret": "shhh"},
        },
        "refresh_schedule": "0 * * * *",
        "is_enabled": True,
    }
    # Analyst cannot create connectors -> 403
    assert (
        api_client.post(
            "/api/connectors",
            json=valid_payload,
            headers=_auth_headers(analyst_token),
        ).status_code
        == 403
    )

    # SSRF rejections for Admin -> 422
    ssrf_urls = [
        "http://169.254.169.254/latest/meta-data",
        "http://127.0.0.1:8080/internal",
        "http://10.0.0.1/admin",
        "http://localhost:9000/metrics",
        "file:///etc/passwd",
    ]
    for bad_url in ssrf_urls:
        bad_payload = {
            "name": "Bad SSRF Connector",
            "connector_type": "rest",
            "config_json": {"url": bad_url},
        }
        resp = api_client.post(
            "/api/connectors",
            json=bad_payload,
            headers=_auth_headers(admin_token),
        )
        assert resp.status_code == 422, f"Expected 422 for {bad_url}, got {resp.status_code}"

    # Valid REST connector succeeds and masks secrets
    created = api_client.post(
        "/api/connectors",
        json=valid_payload,
        headers=_auth_headers(admin_token),
    )
    assert created.status_code == 201
    c_data = created.json()
    assert c_data["config_json"]["api_key"] == "***"
    assert c_data["config_json"]["nested"]["client_secret"] == "***"
    connector_id = c_data["id"]

    listed = api_client.get("/api/connectors", headers=_auth_headers(analyst_token))
    assert listed.status_code == 200
    assert listed.json()[0]["config_json"]["api_key"] == "***"

    synced = api_client.post(
        f"/api/connectors/{connector_id}/sync",
        headers=_auth_headers(analyst_token),
    )
    assert synced.status_code == 200
    assert synced.json()["status"] == "success"

    # Disabled connector sync fails with 422; CSV inline sync ingests records
    disabled_conn = api_client.post(
        "/api/connectors",
        json={
            "name": "Paused CSV Feed",
            "connector_type": "csv",
            "config_json": {"records": []},
            "is_enabled": False,
        },
        headers=_auth_headers(admin_token),
    )
    assert disabled_conn.status_code == 201
    assert (
        api_client.post(
            f"/api/connectors/{disabled_conn.json()['id']}/sync",
            headers=_auth_headers(analyst_token),
        ).status_code
        == 422
    )

    csv_conn = api_client.post(
        "/api/connectors",
        json={
            "name": "Active CSV Feed",
            "connector_type": "csv",
            "config_json": {
                "csv_content": (
                    "metric_date,metric_name,metric_value,region,channel,segment,plan_tier\n"
                    f"{date.today().isoformat()},daily_revenue,42000,na,direct,enterprise,enterprise\n"
                )
            },
            "is_enabled": True,
        },
        headers=_auth_headers(admin_token),
    )
    assert csv_conn.status_code == 201
    csv_sync = api_client.post(
        f"/api/connectors/{csv_conn.json()['id']}/sync",
        headers=_auth_headers(analyst_token),
    )
    assert csv_sync.status_code == 200
    assert csv_sync.json()["records_processed"] == 1


def test_cross_tenant_isolation_fk_and_server_override_recompute(
    tmp_path: Path,
) -> None:
    """Verify FK enforcement, server-side override recomputation, and tenant isolation."""
    import asyncio

    db_manager = DatabaseManager("sqlite:///:memory:")

    @event.listens_for(db_manager.engine.sync_engine, "connect")
    def _enable_sqlite_fk(dbapi_conn: object, _record: object) -> None:
        cursor = dbapi_conn.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    olap_repo = DuckDBOLAPRepository(db_path=":memory:")
    olap_repo.ensure_schema()

    async def _seed_two_tenants() -> None:
        async with db_manager.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with db_manager.session_factory() as session:
            session.add_all(
                [
                    Tenant(id="t-alpha", name="Alpha", slug="alpha", is_active=True),
                    Tenant(id="t-beta", name="Beta", slug="beta", is_active=True),
                    Tenant(id="t-inactive", name="Inactive", slug="inactive", is_active=False),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    User(
                        id="u-alpha-admin",
                        tenant_id="t-alpha",
                        email="admin@alpha.test",
                        full_name="Alpha Admin",
                        password_hash=hash_password(USER_PASSWORD),
                        role=Role.Admin.value,
                        is_active=True,
                    ),
                    User(
                        id="u-beta-admin",
                        tenant_id="t-beta",
                        email="admin@beta.test",
                        full_name="Beta Admin",
                        password_hash=hash_password(USER_PASSWORD),
                        role=Role.Admin.value,
                        is_active=True,
                    ),
                    User(
                        id="u-inactive-admin",
                        tenant_id="t-inactive",
                        email="admin@inactive.test",
                        full_name="Inactive Admin",
                        password_hash=hash_password(USER_PASSWORD),
                        role=Role.Admin.value,
                        is_active=True,
                    ),
                ]
            )
            await session.flush()
            session.add(
                GuardrailRule(
                    id="rule-alpha-1",
                    tenant_id="t-alpha",
                    name="Alpha Floor",
                    channel="partner",
                    segment="enterprise",
                    plan_tier="enterprise",
                    min_gross_margin_pct=25.0,
                    max_discount_pct=20.0,
                    cost_floor=Decimal("60.0000"),
                    requires_approval=True,
                    is_active=True,
                    created_by="u-alpha-admin",
                )
            )
            await session.commit()

    asyncio.run(_seed_two_tenants())
    olap_repo.upsert_account_snapshots(
        [
            AccountSnapshot(
                tenant_id="t-alpha",
                account_id="acct-alpha-1",
                account_name="Alpha Co",
                snapshot_date=date.today(),
                region="na",
                channel="partner",
                segment="enterprise",
                plan_tier="enterprise",
                arr=100_000.0,
                churn_probability=0.75,
                saveability=0.7,
                expected_save_value=52_500.0,
                usage_score=40.0,
                tenure_months=12,
                seats=20,
                discount_pct=10.0,
            )
        ]
    )

    app = create_app(
        Settings(
            app_env="testing",
            database_url="sqlite:///:memory:",
            olap_db_path=":memory:",
            model_registry_dir=str(tmp_path / "empty-models"),
        )
    )
    app.state.db_manager = db_manager
    app.state.olap_repo = olap_repo
    app.state.cache = InMemoryCache()
    app.state.kpi_engine = KPIAnomalyEngine(olap_repo=olap_repo, cache=app.state.cache)
    app.state.pricing_engine = PricingGuardrailEngine()

    try:
        with TestClient(app) as client:
            # Inactive tenant login rejected with 401
            assert (
                client.post(
                    "/api/auth/login",
                    json={"email": "admin@inactive.test", "password": USER_PASSWORD},
                ).status_code
                == 401
            )

            alpha_tok = client.post(
                "/api/auth/login",
                json={"email": "admin@alpha.test", "password": USER_PASSWORD},
            ).json()["access_token"]
            beta_tok = client.post(
                "/api/auth/login",
                json={"email": "admin@beta.test", "password": USER_PASSWORD},
            ).json()["access_token"]

            # Invalid or cross-tenant assigned_to returns 422 instead of 500 IntegrityError
            bad_inv = client.post(
                "/api/churn/interventions",
                json={
                    "account_id": "acct-alpha-1",
                    "playbook_name": "Executive Sponsor Check-In",
                    "assigned_to": "u-beta-admin",
                },
                headers=_auth_headers(alpha_tok),
            )
            assert bad_inv.status_code == 422

            # Server recomputes cost_floor & projected_margin_pct instead of trusting client claims
            ov = client.post(
                "/api/pricing/overrides",
                json={
                    "account_id": "acct-alpha-1",
                    "rule_id": "rule-alpha-1",
                    "current_price": 100.0,
                    "proposed_price": 50.0,
                    "cost_floor": 5.0,
                    "projected_margin_pct": 90.0,
                    "rationale": "Attempted under-reported floor",
                },
                headers=_auth_headers(alpha_tok),
            )
            assert ov.status_code == 201
            assert float(ov.json()["cost_floor"]) == pytest.approx(60.0)
            assert float(ov.json()["projected_margin_pct"]) == pytest.approx(-20.0)

            # Cross-tenant access checks
            assert (
                client.get(
                    "/api/churn/accounts/acct-alpha-1",
                    headers=_auth_headers(beta_tok),
                ).status_code
                == 404
            )
            assert (
                client.post(
                    f"/api/pricing/approvals/{ov.json()['id']}/decision",
                    json={"decision": "approved", "review_note": "Cross-tenant"},
                    headers=_auth_headers(beta_tok),
                ).status_code
                == 403
            )

            # Whitespace-only metric_name returns 422 instead of 500
            assert (
                client.get(
                    "/api/kpis/series",
                    params={"metric_name": "   "},
                    headers=_auth_headers(alpha_tok),
                ).status_code
                == 422
            )

            # Substring audit search works case-insensitively
            sub_audit = client.get(
                "/api/audit",
                params={"actor_email": "alpha.test"},
                headers=_auth_headers(alpha_tok),
            )
            assert sub_audit.status_code == 200
            assert sub_audit.json()["total_count"] >= 1

            # Connector URL userinfo credentials & non-finite CSV values rejected with 422
            userinfo_conn = client.post(
                "/api/connectors",
                json={
                    "name": "Leaky URL",
                    "connector_type": "rest",
                    "config_json": {"url": "https://svc:plainpass@api.example.com/v1"},
                },
                headers=_auth_headers(alpha_tok),
            )
            assert userinfo_conn.status_code == 422

            nan_csv_conn = client.post(
                "/api/connectors",
                json={
                    "name": "NaN CSV",
                    "connector_type": "csv",
                    "config_json": {
                        "csv_content": (
                            "metric_date,metric_name,metric_value\n"
                            f"{date.today().isoformat()},gross_margin_pct,NaN\n"
                        )
                    },
                },
                headers=_auth_headers(alpha_tok),
            )
            assert nan_csv_conn.status_code == 201
            assert (
                client.post(
                    f"/api/connectors/{nan_csv_conn.json()['id']}/sync",
                    headers=_auth_headers(alpha_tok),
                ).status_code
                == 422
            )
    finally:
        olap_repo.close()
        asyncio.run(db_manager.dispose())


def test_pricing_rule_crud_user_management_whitespace_and_settings_propagation(
    tmp_path: Path,
) -> None:
    """Verify pricing rule CRUD, RBAC user management, whitespace checks, and app settings."""
    import asyncio

    db_manager = DatabaseManager("sqlite:///:memory:")
    olap_repo = DuckDBOLAPRepository(db_path=":memory:")
    olap_repo.ensure_schema()

    async def _seed_tenants_and_admins() -> None:
        async with db_manager.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with db_manager.session_factory() as session:
            session.add_all(
                [
                    Tenant(id="t-one", name="Tenant One", slug="tenant-one", is_active=True),
                    Tenant(id="t-two", name="Tenant Two", slug="tenant-two", is_active=True),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    User(
                        id="u-one-admin",
                        tenant_id="t-one",
                        email="admin@one.test",
                        full_name="One Admin",
                        password_hash=hash_password(USER_PASSWORD),
                        role=Role.Admin.value,
                        is_active=True,
                    ),
                    User(
                        id="u-one-analyst",
                        tenant_id="t-one",
                        email="analyst@one.test",
                        full_name="One Analyst",
                        password_hash=hash_password(USER_PASSWORD),
                        role=Role.Analyst.value,
                        is_active=True,
                    ),
                    User(
                        id="u-two-admin",
                        tenant_id="t-two",
                        email="admin@two.test",
                        full_name="Two Admin",
                        password_hash=hash_password(USER_PASSWORD),
                        role=Role.Admin.value,
                        is_active=True,
                    ),
                ]
            )
            await session.commit()

    asyncio.run(_seed_tenants_and_admins())

    custom_settings = Settings(
        app_env="testing",
        database_url="sqlite:///:memory:",
        olap_db_path=":memory:",
        model_registry_dir=str(tmp_path / "no-models"),
        jwt_secret_key="custom-propagated-secret-key-for-testing-001",
    )
    app = create_app(custom_settings)
    app.state.db_manager = db_manager
    app.state.olap_repo = olap_repo
    app.state.cache = InMemoryCache()
    app.state.kpi_engine = KPIAnomalyEngine(olap_repo=olap_repo, cache=app.state.cache)

    try:
        with TestClient(app) as client:
            # 1. Custom Settings JWT secret must be used by /api/auth/login and protected routes.
            one_admin_tok = _login(client, "admin@one.test", tenant_id="t-one")
            one_analyst_tok = _login(client, "analyst@one.test", tenant_id="t-one")
            two_admin_tok = _login(client, "admin@two.test", tenant_id="t-two")
            me_res = client.get("/api/auth/me", headers=_auth_headers(one_admin_tok))
            assert me_res.status_code == 200

            # 2. Whitespace-only payloads fail Pydantic StringConstraints validation cleanly.
            ws_inv = client.post(
                "/api/kpis/investigations",
                json={"anomaly_id": "anom-1", "kpi_name": "revenue", "title": "   "},
                headers=_auth_headers(one_analyst_tok),
            )
            assert ws_inv.status_code == 422

            ws_override = client.post(
                "/api/pricing/overrides",
                json={
                    "account_id": "acc-1",
                    "current_price": 100.0,
                    "proposed_price": 90.0,
                    "cost_floor": 70.0,
                    "projected_margin_pct": 25.0,
                    "rationale": "   ",
                },
                headers=_auth_headers(one_analyst_tok),
            )
            assert ws_override.status_code == 422

            # 3. Pricing rule CRUD: non-Admin blocked; Admin creates, updates, soft-deactivates.
            forbidden_rule = client.post(
                "/api/pricing/rules",
                json={
                    "name": "Analyst Attempt",
                    "min_gross_margin_pct": 30.0,
                    "max_discount_pct": 20.0,
                    "cost_floor": 50.0,
                },
                headers=_auth_headers(one_analyst_tok),
            )
            assert forbidden_rule.status_code == 403

            created_rule_res = client.post(
                "/api/pricing/rules",
                json={
                    "name": "Partner Floor Guardrail",
                    "description": "Enforce 35% partner margin floor",
                    "channel": "partner",
                    "segment": "enterprise",
                    "plan_tier": "scale",
                    "min_gross_margin_pct": 35.0,
                    "max_discount_pct": 20.0,
                    "cost_floor": 65.0,
                    "requires_approval": True,
                },
                headers=_auth_headers(one_admin_tok),
            )
            assert created_rule_res.status_code == 201
            rule_id = created_rule_res.json()["id"]

            # Cross-tenant Admin cannot update or deactivate Tenant One's rule.
            cross_patch = client.patch(
                f"/api/pricing/rules/{rule_id}",
                json={"max_discount_pct": 10.0},
                headers=_auth_headers(two_admin_tok),
            )
            assert cross_patch.status_code == 403

            updated_rule = client.patch(
                f"/api/pricing/rules/{rule_id}",
                json={"min_gross_margin_pct": 38.0, "max_discount_pct": 18.0},
                headers=_auth_headers(one_admin_tok),
            )
            assert updated_rule.status_code == 200
            assert updated_rule.json()["min_gross_margin_pct"] == 38.0

            deactivated_rule = client.delete(
                f"/api/pricing/rules/{rule_id}",
                headers=_auth_headers(one_admin_tok),
            )
            assert deactivated_rule.status_code == 200
            assert deactivated_rule.json()["is_active"] is False

            active_rules = client.get(
                "/api/pricing/rules", headers=_auth_headers(one_admin_tok)
            ).json()
            assert all(r["id"] != rule_id for r in active_rules)
            all_rules = client.get(
                "/api/pricing/rules",
                params={"active_only": "false"},
                headers=_auth_headers(one_admin_tok),
            ).json()
            assert any(r["id"] == rule_id and not r["is_active"] for r in all_rules)

            # 4. RBAC user management (/api/users): Admin only, sole-Admin protection, audit logs.
            assert (
                client.get("/api/users", headers=_auth_headers(one_analyst_tok)).status_code == 403
            )

            users_before = client.get("/api/users", headers=_auth_headers(one_admin_tok))
            assert users_before.status_code == 200
            assert len(users_before.json()["items"]) == 2

            # Cannot demote or deactivate sole active Admin in t-one.
            sole_demote = client.patch(
                "/api/users/u-one-admin",
                json={"role": "Analyst"},
                headers=_auth_headers(one_admin_tok),
            )
            assert sole_demote.status_code == 422
            sole_deactivate = client.patch(
                "/api/users/u-one-admin",
                json={"is_active": False},
                headers=_auth_headers(one_admin_tok),
            )
            assert sole_deactivate.status_code == 422

            # Provision user; check duplicate 409, login works, role update, cross-tenant 403.
            new_user_res = client.post(
                "/api/users",
                json={
                    "email": "CSM.New@one.test",
                    "full_name": "New CSM",
                    "password": USER_PASSWORD,
                    "role": "CSM",
                },
                headers=_auth_headers(one_admin_tok),
            )
            assert new_user_res.status_code == 201
            new_user_id = new_user_res.json()["user_id"]
            assert new_user_res.json()["email"] == "csm.new@one.test"

            dup_user_res = client.post(
                "/api/users",
                json={
                    "email": "csm.new@one.test",
                    "full_name": "Duplicate",
                    "password": USER_PASSWORD,
                    "role": "Viewer",
                },
                headers=_auth_headers(one_admin_tok),
            )
            assert dup_user_res.status_code == 409

            new_user_tok = _login(client, "csm.new@one.test", tenant_id="t-one")
            assert (
                client.get("/api/auth/me", headers=_auth_headers(new_user_tok)).json()["role"]
                == "CSM"
            )

            assert (
                client.patch(
                    f"/api/users/{new_user_id}",
                    json={"role": "Viewer"},
                    headers=_auth_headers(two_admin_tok),
                ).status_code
                == 403
            )

            patched_user = client.patch(
                f"/api/users/{new_user_id}",
                json={"role": "Analyst", "is_active": False},
                headers=_auth_headers(one_admin_tok),
            )
            assert patched_user.status_code == 200
            assert patched_user.json()["role"] == "Analyst"
            assert patched_user.json()["is_active"] is False

            # Verify immutable AuditLog entries recorded for both pricing rules and RBAC actions.
            pricing_audit = client.get(
                "/api/audit",
                params={"module": "pricing"},
                headers=_auth_headers(one_admin_tok),
            ).json()["items"]
            pricing_actions = {item["action"] for item in pricing_audit}
            assert {"rule.created", "rule.updated", "rule.deactivated"}.issubset(pricing_actions)

            rbac_audit = client.get(
                "/api/audit",
                params={"module": "rbac"},
                headers=_auth_headers(one_admin_tok),
            ).json()["items"]
            rbac_actions = {item["action"] for item in rbac_audit}
            assert {"user.created", "user.updated"}.issubset(rbac_actions)

            # 5. Live token revocation & demotion enforcement inside get_current_user:
            # Deactivated user's previously issued token must immediately return 401.
            assert (
                client.get("/api/pricing/rules", headers=_auth_headers(new_user_tok)).status_code
                == 401
            )

            # Provision a second active Admin, confirm access, then demote to Viewer -> 403.
            sec_admin = client.post(
                "/api/users",
                json={
                    "email": "admin2@one.test",
                    "full_name": "Second Admin",
                    "password": USER_PASSWORD,
                    "role": "Admin",
                },
                headers=_auth_headers(one_admin_tok),
            )
            assert sec_admin.status_code == 201
            sec_admin_id = sec_admin.json()["user_id"]
            sec_admin_tok = _login(client, "admin2@one.test", tenant_id="t-one")
            assert client.get("/api/users", headers=_auth_headers(sec_admin_tok)).status_code == 200
            assert (
                client.patch(
                    f"/api/users/{sec_admin_id}",
                    json={"role": "Viewer"},
                    headers=_auth_headers(one_admin_tok),
                ).status_code
                == 200
            )
            assert client.get("/api/users", headers=_auth_headers(sec_admin_tok)).status_code == 403

            # 6. Non-finite cost_floor (Infinity) is rejected cleanly with 422.
            inf_resp = client.post(
                "/api/pricing/rules",
                content=(
                    '{"name":"InfRule","min_gross_margin_pct":10.0,'
                    '"max_discount_pct":10.0,"cost_floor":1e309}'
                ),
                headers={**_auth_headers(one_admin_tok), "Content-Type": "application/json"},
            )
            assert inf_resp.status_code == 422

            # 7. Tenant-wide rule (channel='all') enforces SKU cost floor & emits concrete channel.
            olap_repo.upsert_sku_channel_records(
                [
                    SKUChannelRecord(
                        tenant_id="t-one",
                        sku_id="sku-partner-01",
                        sku_name="Partner SKU",
                        channel="partner",
                        list_price=100.0,
                        unit_cost=40.0,
                        channel_fee_pct=10.0,
                        discount_pct=15.0,
                        net_price=85.0,
                        cost_floor=75.0,
                        margin_pct=47.0,
                        is_floor_breach=False,
                        effective_date=date.today(),
                    )
                ]
            )
            all_rule_res = client.post(
                "/api/pricing/rules",
                json={
                    "name": "Global Fallback Guard",
                    "channel": "all",
                    "min_gross_margin_pct": 30.0,
                    "max_discount_pct": 25.0,
                    "cost_floor": 20.0,
                },
                headers=_auth_headers(one_admin_tok),
            )
            assert all_rule_res.status_code == 201
            all_rule_id = all_rule_res.json()["id"]

            override_res = client.post(
                "/api/pricing/overrides",
                json={
                    "account_id": "acc-global-1",
                    "sku_id": "sku-partner-01",
                    "rule_id": all_rule_id,
                    "current_price": 100.0,
                    "proposed_price": 60.0,
                    "cost_floor": 20.0,
                    "projected_margin_pct": 30.0,
                    "rationale": "Global channel='all' SKU floor enforcement check",
                },
                headers=_auth_headers(one_analyst_tok),
            )
            assert override_res.status_code == 201
            # Must use partner SKU floor (75.0), not client's 20.0.
            assert override_res.json()["cost_floor"] == 75.0
    finally:
        olap_repo.close()
        asyncio.run(db_manager.dispose())

    # 8. get_kpi_engine / get_churn_engine respect app.state.settings without lifespan warmup.
    standalone_app = create_app(
        Settings(
            app_env="testing",
            database_url="sqlite:///:memory:",
            olap_db_path=":memory:",
            model_registry_dir=str(tmp_path / "empty-models-standalone"),
            kpi_anomaly_z_threshold=4.25,
        )
    )
    standalone_app.state.olap_repo = DuckDBOLAPRepository(db_path=":memory:")
    standalone_app.state.olap_repo.ensure_schema()
    try:
        from starlette.requests import Request as StarletteRequest

        from app.dependencies import get_cache, get_churn_engine, get_kpi_engine

        fake_req = StarletteRequest({"type": "http", "app": standalone_app, "headers": []})
        assert (
            get_kpi_engine(
                fake_req,
                standalone_app.state.olap_repo,
                get_cache(fake_req),
            )._z_threshold
            == 4.25
        )
        assert get_churn_engine(fake_req) is None
    finally:
        standalone_app.state.olap_repo.close()
