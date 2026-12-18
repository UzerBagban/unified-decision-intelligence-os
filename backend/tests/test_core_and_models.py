"""Unit and integration tests for backend core modules, OLTP models, and Alembic."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated

import jwt
import pytest
from alembic.config import Config
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import sessionmaker

from alembic import command
from app.core.cache import CacheBackend, InMemoryCache, RedisCache, create_cache
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, DuckDBManager, normalize_async_database_url
from app.core.security import (
    CurrentUser,
    Role,
    create_access_token,
    decode_access_token,
    enforce_tenant_access,
    get_current_user,
    hash_password,
    require_roles,
    verify_password,
)
from app.models.oltp import (
    ApprovalRequest,
    AuditLog,
    AuditLogImmutabilityError,
    Base,
    ConnectorConfig,
    GuardrailRule,
    Intervention,
    Investigation,
    Tenant,
    User,
    _prevent_audit_log_delete,
    _prevent_audit_log_update,
)

_STRONG_PROD_SECRET = "prod-secret-value-that-is-well-over-32-characters-long"
_BACKEND_DIR = Path(__file__).resolve().parent.parent


def _dev_settings(**overrides: object) -> Settings:
    """Create isolated Settings without reading a local .env file."""
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


class TestSettingsValidation:
    """Verify Settings fail-fast secret, algorithm, and CORS rules."""

    @pytest.mark.parametrize("env_name", ["development", "testing", "production"])
    @pytest.mark.parametrize("bad_secret", ["", "   ", "\t\n"])
    def test_rejects_empty_or_whitespace_jwt_secret_in_all_envs(
        self, env_name: str, bad_secret: str
    ) -> None:
        with pytest.raises(ValidationError):
            _dev_settings(app_env=env_name, jwt_secret_key=bad_secret)

    @pytest.mark.parametrize(
        "bad_prod_secret",
        [
            "short-secret",
            "dev-only-change-me-replace-with-secure-random-secret",
            "changeme-and-padded-to-more-than-thirty-two-chars",
        ],
    )
    def test_rejects_short_or_placeholder_secret_in_production(self, bad_prod_secret: str) -> None:
        with pytest.raises(ValidationError):
            _dev_settings(
                app_env="production",
                jwt_secret_key=bad_prod_secret,
                cors_origins=["https://app.example.com"],
            )

    def test_rejects_wildcard_cors_in_production(self) -> None:
        with pytest.raises(ValidationError):
            _dev_settings(
                app_env="production",
                jwt_secret_key=_STRONG_PROD_SECRET,
                cors_origins=["https://app.example.com", "*"],
            )

    def test_rejects_disallowed_jwt_algorithm(self) -> None:
        with pytest.raises(ValidationError):
            _dev_settings(jwt_algorithm="RS256")

    def test_parses_env_vars_and_allows_valid_production_settings(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("APP_ENV", "production")
        monkeypatch.setenv("JWT_SECRET_KEY", _STRONG_PROD_SECRET)
        monkeypatch.setenv("JWT_ALGORITHM", "HS512")
        monkeypatch.setenv("CORS_ORIGINS", "https://app.example.com, https://admin.example.com")
        get_settings.cache_clear()
        try:
            settings = get_settings()
            assert settings.app_env == "production"
            assert settings.jwt_algorithm == "HS512"
            assert settings.cors_origins == [
                "https://app.example.com",
                "https://admin.example.com",
            ]
        finally:
            get_settings.cache_clear()


class TestSecurityAndRBAC:
    """Verify Argon2 hashing, PyJWT token lifecycle, RBAC, and tenant isolation."""

    def test_argon2_hash_and_verify(self) -> None:
        hashed = hash_password("CorrectHorseBatteryStaple!99")
        assert hashed.startswith("$argon2")
        assert verify_password("CorrectHorseBatteryStaple!99", hashed) is True
        assert verify_password("wrong-password", hashed) is False
        assert verify_password("anything", "not-a-valid-hash") is False
        assert verify_password("", hashed) is False
        with pytest.raises(ValueError):
            hash_password("")

    def test_jwt_issue_decode_expiry_and_tamper_rejection(self) -> None:
        settings = _dev_settings(jwt_secret_key=_STRONG_PROD_SECRET, jwt_algorithm="HS256")
        token = create_access_token(
            subject="user-123",
            tenant_id="tenant-abc",
            role=Role.Analyst,
            email="analyst@example.com",
            settings=settings,
        )
        decoded = decode_access_token(token, settings=settings)
        assert decoded == CurrentUser(
            user_id="user-123",
            tenant_id="tenant-abc",
            role=Role.Analyst,
            email="analyst@example.com",
        )

        # Expired token is rejected with 401
        expired_token = create_access_token(
            subject="user-123",
            tenant_id="tenant-abc",
            role=Role.Analyst,
            email="analyst@example.com",
            settings=settings,
            expires_delta=timedelta(seconds=-5),
        )
        with pytest.raises(Exception) as exc_expired:
            decode_access_token(expired_token, settings=settings)
        assert getattr(exc_expired.value, "status_code", None) == 401

        # Tampered token signature is rejected with 401
        tampered = token[:-4] + ("aaaa" if token[-4:] != "aaaa" else "bbbb")
        with pytest.raises(Exception) as exc_tampered:
            decode_access_token(tampered, settings=settings)
        assert getattr(exc_tampered.value, "status_code", None) == 401

        # Token missing required claim (e.g., tenant_id) is rejected with 401
        incomplete_token = jwt.encode(
            {"sub": "user-123", "role": "Analyst", "email": "a@b.com", "iat": 1, "exp": 9999999999},
            _STRONG_PROD_SECRET,
            algorithm="HS256",
        )
        with pytest.raises(Exception) as exc_missing:
            decode_access_token(incomplete_token, settings=settings)
        assert getattr(exc_missing.value, "status_code", None) == 401

    def test_require_roles_rbac_and_tenant_enforcement(self) -> None:
        settings = _dev_settings(jwt_secret_key=_STRONG_PROD_SECRET)
        app = FastAPI()
        app.dependency_overrides[get_settings] = lambda: settings

        @app.get("/protected")
        def protected_endpoint(
            user: Annotated[CurrentUser, Depends(require_roles(Role.Analyst, Role.Admin))],
            tenant_id: str,
        ) -> dict[str, str]:
            enforce_tenant_access(user, tenant_id)
            return {"user_id": user.user_id, "role": user.role.value}

        @app.get("/me")
        def me_endpoint(user: Annotated[CurrentUser, Depends(get_current_user)]) -> CurrentUser:
            return user

        client = TestClient(app)

        # Missing credentials -> 401
        assert client.get("/protected?tenant_id=t1").status_code == 401
        assert client.get("/me").status_code == 401

        # Viewer role -> 403
        viewer_token = create_access_token(
            subject="u-viewer",
            tenant_id="t1",
            role=Role.Viewer,
            email="v@example.com",
            settings=settings,
        )
        assert (
            client.get(
                "/protected?tenant_id=t1",
                headers={"Authorization": f"Bearer {viewer_token}"},
            ).status_code
            == 403
        )

        # Analyst role + matching tenant -> 200
        analyst_token = create_access_token(
            subject="u-analyst",
            tenant_id="t1",
            role=Role.Analyst,
            email="a@example.com",
            settings=settings,
        )
        ok_resp = client.get(
            "/protected?tenant_id=t1",
            headers={"Authorization": f"Bearer {analyst_token}"},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json() == {"user_id": "u-analyst", "role": "Analyst"}

        # Cross-tenant access -> 403
        cross_resp = client.get(
            "/protected?tenant_id=t2",
            headers={"Authorization": f"Bearer {analyst_token}"},
        )
        assert cross_resp.status_code == 403

        with pytest.raises(ValueError):
            require_roles()


class TestCacheBackends:
    """Verify InMemoryCache TTL behavior and RedisCache graceful fallback."""

    async def test_in_memory_cache_ttl_and_json(self) -> None:
        now = 100.0
        cache = InMemoryCache(clock=lambda: now)
        assert isinstance(cache, CacheBackend)

        await cache.set("k1", "v1", ttl_seconds=10)
        assert await cache.get("k1") == "v1"

        now = 109.9
        assert await cache.get("k1") == "v1"

        now = 110.0
        assert await cache.get("k1") is None

        await cache.set_json(
            "shap:acct_1", {"score": 0.82, "drivers": ["usage_drop"]}, ttl_seconds=5
        )
        assert await cache.get_json("shap:acct_1") == {"score": 0.82, "drivers": ["usage_drop"]}

        await cache.delete("shap:acct_1")
        assert await cache.get_json("shap:acct_1") is None

        await cache.set("zero", "nope", ttl_seconds=0)
        assert await cache.get("zero") is None

    async def test_redis_cache_graceful_fallback_on_error(self) -> None:
        class _FailingRedis:
            async def get(self, _key: str) -> None:
                raise RedisConnectionError("redis down")

            async def set(self, _key: str, _value: str, ex: int | None = None) -> None:
                raise RedisConnectionError("redis down")

            async def delete(self, _key: str) -> None:
                raise RedisConnectionError("redis down")

            async def aclose(self) -> None:
                return None

        cache = RedisCache("redis://localhost:6379/0", client=_FailingRedis())  # type: ignore[arg-type]
        await cache.set_json("pareto:rev", {"region": "EMEA"}, ttl_seconds=30)
        assert await cache.get_json("pareto:rev") == {"region": "EMEA"}
        await cache.delete("pareto:rev")
        assert await cache.get_json("pareto:rev") is None
        await cache.close()

        test_cache = create_cache(_dev_settings(app_env="testing"))
        assert isinstance(test_cache, InMemoryCache)


class TestOLTPModelsAndDatabase:
    """Verify async OLTP CRUD, AuditLog immutability, DuckDB concurrency, and Alembic."""

    async def test_async_oltp_crud_and_audit_log_immutability(self) -> None:
        assert normalize_async_database_url("postgresql://u:p@h:5432/db").startswith(
            "postgresql+asyncpg://"
        )
        assert normalize_async_database_url("sqlite:///./test.db").startswith("sqlite+aiosqlite://")

        db = DatabaseManager("sqlite+aiosqlite:///:memory:")
        try:
            async with db.engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)

            async with db.session_factory() as session:
                tenant = Tenant(name="Acme Corp", slug="acme-corp")
                session.add(tenant)
                await session.flush()

                user = User(
                    tenant_id=tenant.id,
                    email="csm@acme.io",
                    full_name="Alex CSM",
                    password_hash=hash_password("StrongPass!123"),
                    role=Role.CSM.value,
                )
                session.add(user)
                await session.flush()

                rule = GuardrailRule(
                    tenant_id=tenant.id,
                    name="EMEA Floor 25%",
                    channel="direct",
                    min_gross_margin_pct=25.0,
                    max_discount_pct=20.0,
                    cost_floor=Decimal("750.0000"),
                    created_by=user.id,
                )
                session.add(rule)
                await session.flush()

                approval = ApprovalRequest(
                    tenant_id=tenant.id,
                    rule_id=rule.id,
                    account_id="acct-100",
                    sku_id="sku-pro",
                    requested_by=user.id,
                    current_price=Decimal("1000.0000"),
                    proposed_price=Decimal("740.0000"),
                    cost_floor=Decimal("750.0000"),
                    projected_margin_pct=22.5,
                    rationale="Strategic renewal match",
                    correlation_id="corr-1",
                )
                session.add(approval)
                await session.flush()  # Generate approval.id before creating AuditLog

                intervention = Intervention(
                    tenant_id=tenant.id,
                    account_id="acct-100",
                    assigned_to=user.id,
                    created_by=user.id,
                    playbook_name="Executive QBR + Enablement",
                    expected_save_value=Decimal("42000.00"),
                    churn_probability=0.68,
                    recommended_actions={"steps": ["Schedule QBR", "Offer onboarding"]},
                )
                investigation = Investigation(
                    tenant_id=tenant.id,
                    anomaly_id="anom-55",
                    kpi_name="gross_margin_pct",
                    title="EMEA Direct Margin Drop",
                    severity="high",
                    dimension_slice={"region": "EMEA", "channel": "direct"},
                    affected_account_ids=["acct-100"],
                    affected_sku_ids=["sku-pro"],
                    created_by=user.id,
                )
                connector = ConnectorConfig(
                    tenant_id=tenant.id,
                    name="Warehouse CSV",
                    connector_type="csv",
                    config_json={"delimiter": ","},
                    created_by=user.id,
                )
                audit = AuditLog(
                    tenant_id=tenant.id,
                    actor_id=user.id,
                    actor_email=user.email,
                    actor_role=user.role,
                    module="pricing",
                    action="approval.requested",
                    severity="warning",
                    entity_type="approval_request",
                    entity_id=approval.id,
                    rationale="Below cost floor",
                    correlation_id="corr-1",
                    idempotency_key="idem-1",
                    metadata_json={"proposed_price": "740.0000"},
                )
                session.add_all([intervention, investigation, connector, audit])
                await session.commit()

                # Verify records persisted
                fetched = (
                    await session.execute(select(AuditLog).where(AuditLog.id == audit.id))
                ).scalar_one()
                assert fetched.action == "approval.requested"

                # Verify before_flush blocks updates to AuditLog
                fetched.rationale = "tampered"
                with pytest.raises(AuditLogImmutabilityError):
                    await session.flush()
                await session.rollback()

            # Verify mapper-level before_update and before_delete hooks directly
            with pytest.raises(AuditLogImmutabilityError):
                _prevent_audit_log_update(None, None, None)
            with pytest.raises(AuditLogImmutabilityError):
                _prevent_audit_log_delete(None, None, None)
        finally:
            await db.dispose()

    async def test_audit_log_delete_blocked(self) -> None:
        """Verify that AuditLog deletions are blocked by before_flush hook."""
        db = DatabaseManager("sqlite+aiosqlite:///:memory:")
        try:
            async with db.engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)

            async with db.session_factory() as session:
                tenant = Tenant(name="Acme Corp", slug="acme-corp")
                session.add(tenant)
                await session.flush()

                user = User(
                    tenant_id=tenant.id,
                    email="csm@acme.io",
                    full_name="Alex CSM",
                    password_hash=hash_password("StrongPass!123"),
                    role=Role.CSM.value,
                )
                session.add(user)
                await session.flush()

                audit = AuditLog(
                    tenant_id=tenant.id,
                    actor_id=user.id,
                    actor_email=user.email,
                    actor_role=user.role,
                    module="pricing",
                    action="approval.requested",
                    severity="warning",
                    entity_type="approval_request",
                    entity_id="test-entity-id",
                    rationale="Test",
                    correlation_id="corr-1",
                    idempotency_key="idem-1",
                    metadata_json={},
                )
                session.add(audit)
                await session.commit()

                # Verify delete is blocked
                fetched = (
                    await session.execute(select(AuditLog).where(AuditLog.id == audit.id))
                ).scalar_one()
                await session.delete(fetched)
                with pytest.raises(AuditLogImmutabilityError):
                    await session.flush()
                await session.rollback()
        finally:
            await db.dispose()

    def test_duckdb_manager_thread_safety(self, tmp_path: Path) -> None:
        olap_path = tmp_path / "olap" / "test.duckdb"
        with DuckDBManager(olap_path) as manager:
            manager.execute("CREATE TABLE metrics (worker_id INTEGER, val DOUBLE)")

            def _insert_worker(worker_id: int) -> None:
                for step in range(10):
                    manager.execute(
                        "INSERT INTO metrics VALUES (?, ?)",
                        [worker_id, float(worker_id * 10 + step)],
                    )

            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(_insert_worker, range(6)))

            rows = manager.execute("SELECT COUNT(*), SUM(worker_id) FROM metrics")
            assert rows == [(60, 150)]
            assert olap_path.exists()

        # Also verify :memory: mode
        with DuckDBManager(":memory:") as mem_mgr:
            assert mem_mgr.olap_db_path == ":memory:"
            assert mem_mgr.execute("SELECT 42") == [(42,)]

    def test_alembic_upgrade_head_on_temp_sqlite(self, tmp_path: Path) -> None:
        db_file = tmp_path / "alembic_test.sqlite3"
        cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
        cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file}")

        command.upgrade(cfg, "head")

        engine = create_engine(f"sqlite:///{db_file}")
        try:
            inspector = inspect(engine)
            tables = set(inspector.get_table_names())
            expected_tables = {
                "tenants",
                "users",
                "guardrail_rules",
                "approval_requests",
                "interventions",
                "investigations",
                "connector_configs",
                "audit_log",
            }
            assert expected_tables.issubset(tables)

            audit_indexes = {idx["name"] for idx in inspector.get_indexes("audit_log")}
            assert "ix_audit_log_tenant_created" in audit_indexes
            assert "ix_audit_log_tenant_module_created" in audit_indexes

            user_fks = inspector.get_foreign_keys("users")
            assert any(fk["referred_table"] == "tenants" for fk in user_fks)

            # Smoke-check Session ORM insert against Alembic-migrated schema
            session_cls = sessionmaker(bind=engine)
            with session_cls() as sync_session:
                t = Tenant(name="Migrated Tenant", slug="migrated-tenant")
                sync_session.add(t)
                sync_session.commit()
                assert sync_session.execute(select(Tenant)).scalar_one().slug == "migrated-tenant"
        finally:
            engine.dispose()

        with pytest.raises(NotImplementedError):
            command.downgrade(cfg, "base")
