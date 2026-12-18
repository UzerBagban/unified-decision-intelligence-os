"""Unit and async integration tests for PricingGuardrailEngine."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import DatabaseManager
from app.core.security import CurrentUser, Role
from app.engines.pricing_guardrail import (
    DiscountSimulationResult,
    FloorEvaluationResult,
    OverrideDecisionResult,
    PricingGuardrailEngine,
)
from app.models.oltp import ApprovalRequest, AuditLog, Base, GuardrailRule, Tenant, User
from app.repositories.olap import SKUChannelRecord


@pytest_asyncio.fixture
async def async_session() -> AsyncIterator[AsyncSession]:
    """Provide an isolated in-memory async SQLite session with OLTP schema."""
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with db.session_factory() as session:
        yield session

    await db.dispose()


def _make_user(
    *,
    user_id: str,
    tenant_id: str,
    role: Role,
    email: str = "user@example.com",
) -> CurrentUser:
    return CurrentUser(user_id=user_id, tenant_id=tenant_id, role=role, email=email)


def _make_rule(
    *,
    rule_id: str = "rule-1",
    tenant_id: str = "tenant-a",
    channel: str = "marketplace",
    min_gross_margin_pct: float = 30.0,
    max_discount_pct: float = 20.0,
    cost_floor: Decimal = Decimal("0.0000"),
    requires_approval: bool = True,
) -> GuardrailRule:
    return GuardrailRule(
        id=rule_id,
        tenant_id=tenant_id,
        name="Marketplace Margin Guardrail",
        channel=channel,
        segment="all",
        plan_tier="all",
        min_gross_margin_pct=min_gross_margin_pct,
        max_discount_pct=max_discount_pct,
        cost_floor=cost_floor,
        requires_approval=requires_approval,
        is_active=True,
    )


async def _seed_tenant_and_users(session: AsyncSession) -> tuple[str, str]:
    """Seed two tenants, users, and a guardrail rule for override tests."""
    tenant_a = Tenant(id="tenant-a", name="Tenant A", slug="tenant-a")
    tenant_b = Tenant(id="tenant-b", name="Tenant B", slug="tenant-b")
    session.add_all([tenant_a, tenant_b])

    users = [
        User(
            id="user-analyst",
            tenant_id="tenant-a",
            email="analyst@a.example.com",
            full_name="Alice Analyst",
            password_hash="hashed",
            role=Role.Analyst.value,
        ),
        User(
            id="user-csm",
            tenant_id="tenant-a",
            email="csm@a.example.com",
            full_name="Carl CSM",
            password_hash="hashed",
            role=Role.CSM.value,
        ),
        User(
            id="user-admin-a",
            tenant_id="tenant-a",
            email="admin@a.example.com",
            full_name="Ada Admin",
            password_hash="hashed",
            role=Role.Admin.value,
        ),
        User(
            id="user-viewer-a",
            tenant_id="tenant-a",
            email="viewer@a.example.com",
            full_name="Vic Viewer",
            password_hash="hashed",
            role=Role.Viewer.value,
        ),
        User(
            id="user-admin-b",
            tenant_id="tenant-b",
            email="admin@b.example.com",
            full_name="Bob Admin B",
            password_hash="hashed",
            role=Role.Admin.value,
        ),
    ]
    session.add_all(users)

    rule_a = _make_rule(rule_id="rule-a", tenant_id="tenant-a", cost_floor=Decimal("55.0000"))
    rule_b = _make_rule(rule_id="rule-b", tenant_id="tenant-b", cost_floor=Decimal("55.0000"))
    session.add_all([rule_a, rule_b])
    await session.commit()
    return rule_a.id, rule_b.id


class TestFrozenModels:
    """Verify Pydantic v2 frozen immutability on engine result models."""

    def test_result_models_are_frozen(self) -> None:
        floor_res = FloorEvaluationResult(
            list_price=100.0,
            unit_cost=40.0,
            channel_fee_pct=15.0,
            fulfillment_cost=5.0,
            discount_pct=10.0,
            net_price=90.0,
            cost_floor=60.0,
            gross_margin_pct=33.3333,
            floor_breached=False,
            margin_breached=False,
        )
        sim_res = DiscountSimulationResult(
            current_discount_pct=10.0,
            proposed_discount_pct=25.0,
            current_net_price=90.0,
            projected_net_price=75.0,
            cost_floor=60.0,
            current_gross_margin_pct=33.3333,
            projected_gross_margin_pct=20.0,
            floor_breached=False,
            margin_breached=True,
            estimated_churn_delta=-0.06,
        )
        override_res = OverrideDecisionResult(
            approval_request_id="req-1",
            tenant_id="tenant-a",
            status="pending",
            account_id="acct-1",
            current_price=90.0,
            proposed_price=75.0,
            cost_floor=60.0,
            projected_margin_pct=20.0,
            actor_id="user-1",
            correlation_id="corr-1",
            audit_log_id="audit-1",
        )

        with pytest.raises(ValidationError):
            floor_res.net_price = 80.0  # type: ignore[misc]
        with pytest.raises(ValidationError):
            sim_res.floor_breached = True  # type: ignore[misc]
        with pytest.raises(ValidationError):
            override_res.status = "approved"  # type: ignore[misc]


class TestFloorEvaluation:
    """Verify multi-channel cost-floor and margin calculations."""

    def test_evaluate_floor_no_breach(self) -> None:
        engine = PricingGuardrailEngine()
        rule = _make_rule(min_gross_margin_pct=30.0, max_discount_pct=20.0)

        res = engine.evaluate_floor(
            list_price=100.0,
            unit_cost=40.0,
            channel_fee_pct=15.0,
            fulfillment_cost=5.0,
            discount_pct=10.0,
            rule=rule,
        )

        # net_price = 90.0, cost_floor = 40 + 5 + 15 = 60.0, margin = (90 - 60)/90 = 33.3333%
        assert res.net_price == pytest.approx(90.0)
        assert res.cost_floor == pytest.approx(60.0)
        assert res.gross_margin_pct == pytest.approx(33.3333, abs=1e-4)
        assert res.floor_breached is False
        assert res.margin_breached is False
        assert res.discount_breached is False
        assert res.requires_approval is False
        assert res.rule_id == "rule-1"

    def test_evaluate_floor_breaches_floor_margin_and_discount(self) -> None:
        engine = PricingGuardrailEngine()
        rule = _make_rule(
            min_gross_margin_pct=25.0,
            max_discount_pct=20.0,
            cost_floor=Decimal("65.0000"),
        )

        res = engine.evaluate_floor(
            list_price=100.0,
            unit_cost=40.0,
            channel_fee_pct=15.0,
            fulfillment_cost=5.0,
            discount_pct=40.0,
            rule=rule,
        )

        # computed_floor = 60.0, rule.cost_floor = 65.0 -> effective cost_floor = 65.0
        # net_price = 60.0 < 65.0 -> floor_breached = True
        assert res.net_price == pytest.approx(60.0)
        assert res.cost_floor == pytest.approx(65.0)
        assert res.gross_margin_pct == pytest.approx(-8.3333, abs=1e-4)
        assert res.floor_breached is True
        assert res.margin_breached is True
        assert res.discount_breached is True
        assert res.requires_approval is True

    def test_evaluate_sku_record(self) -> None:
        engine = PricingGuardrailEngine()
        record = SKUChannelRecord(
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
        )
        res = engine.evaluate_sku_record(record)
        assert res.net_price == pytest.approx(90.0)
        assert res.cost_floor == pytest.approx(55.0)
        assert res.gross_margin_pct == pytest.approx(38.8889, abs=1e-4)
        assert res.floor_breached is False

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"list_price": 0.0, "unit_cost": 10.0, "channel_fee_pct": 5.0},
            {"list_price": 100.0, "unit_cost": -1.0, "channel_fee_pct": 5.0},
            {"list_price": 100.0, "unit_cost": 10.0, "channel_fee_pct": 105.0},
            {"list_price": 100.0, "unit_cost": 10.0, "channel_fee_pct": 5.0, "discount_pct": 110.0},
            {"list_price": float("nan"), "unit_cost": 10.0, "channel_fee_pct": 5.0},
        ],
    )
    def test_evaluate_floor_rejects_invalid_inputs(self, kwargs: dict[str, float]) -> None:
        engine = PricingGuardrailEngine()
        with pytest.raises(ValueError):
            engine.evaluate_floor(**kwargs)


class TestDiscountSimulation:
    """Verify what-if discount simulation and churn delta projection."""

    def test_simulate_discount_increase_triggers_margin_breach_and_reduces_churn(self) -> None:
        engine = PricingGuardrailEngine()
        rule = _make_rule(min_gross_margin_pct=25.0, max_discount_pct=20.0)

        sim = engine.simulate_discount(
            list_price=100.0,
            unit_cost=40.0,
            channel_fee_pct=15.0,
            fulfillment_cost=5.0,
            current_discount_pct=10.0,
            proposed_discount_pct=25.0,
            rule=rule,
            baseline_churn_probability=0.35,
        )

        assert sim.current_net_price == pytest.approx(90.0)
        assert sim.projected_net_price == pytest.approx(75.0)
        assert sim.cost_floor == pytest.approx(60.0)
        assert sim.current_gross_margin_pct == pytest.approx(33.3333, abs=1e-4)
        assert sim.projected_gross_margin_pct == pytest.approx(20.0)
        assert sim.floor_breached is False
        assert sim.margin_breached is True
        assert sim.discount_breached is True
        assert sim.requires_approval is True
        # +15% discount * -0.004 = -0.06 churn delta
        assert sim.estimated_churn_delta == pytest.approx(-0.06)

    def test_simulate_discount_clamps_churn_delta_to_probability_bounds(self) -> None:
        engine = PricingGuardrailEngine()
        sim = engine.simulate_discount(
            list_price=100.0,
            unit_cost=30.0,
            channel_fee_pct=10.0,
            current_discount_pct=0.0,
            proposed_discount_pct=20.0,
            baseline_churn_probability=0.02,
        )
        # Raw delta = -0.08, clamped so churn >= 0.0 -> delta = -0.02
        assert sim.estimated_churn_delta == pytest.approx(-0.02)


class TestOverrideWorkflow:
    """Verify override request creation, RBAC, state machine, and atomic AuditLog."""

    async def test_create_and_approve_override_persists_audit_logs_atomically(
        self, async_session: AsyncSession
    ) -> None:
        rule_a_id, _ = await _seed_tenant_and_users(async_session)
        engine = PricingGuardrailEngine()

        analyst = _make_user(
            user_id="user-analyst",
            tenant_id="tenant-a",
            role=Role.Analyst,
            email="analyst@a.example.com",
        )
        admin = _make_user(
            user_id="user-admin-a",
            tenant_id="tenant-a",
            role=Role.Admin,
            email="admin@a.example.com",
        )

        created = await engine.create_override_request(
            async_session,
            actor=analyst,
            account_id="acct-enterprise-1",
            sku_id="SKU-100",
            rule_id=rule_a_id,
            current_price=90.0,
            proposed_price=52.0,
            cost_floor=55.0,
            projected_margin_pct=-5.7692,
            rationale="Strategic multi-year renewal save for flagship account.",
            correlation_id="corr-override-1",
        )
        assert created.status == "pending"
        assert created.previous_status is None
        assert created.correlation_id == "corr-override-1"

        approved = await engine.decide_override(
            async_session,
            actor=admin,
            approval_request_id=created.approval_request_id,
            decision="approved",
            review_note="Approved by VP Finance for 12-month lock-in.",
            commit=True,
        )
        assert approved.status == "approved"
        assert approved.previous_status == "pending"
        assert approved.correlation_id == "corr-override-1"
        assert approved.decided_at is not None

        req_row = await async_session.get(ApprovalRequest, created.approval_request_id)
        assert req_row is not None
        assert req_row.status == "approved"
        assert req_row.reviewed_by == "user-admin-a"

        audit_rows = (
            (
                await async_session.execute(
                    select(AuditLog)
                    .where(
                        AuditLog.tenant_id == "tenant-a",
                        AuditLog.entity_id == created.approval_request_id,
                    )
                    .order_by(AuditLog.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        assert len(audit_rows) == 2
        assert [row.action for row in audit_rows] == ["override.requested", "override.approved"]
        assert all(row.correlation_id == "corr-override-1" for row in audit_rows)

    async def test_decide_override_rejects_non_admin_and_cross_tenant(
        self, async_session: AsyncSession
    ) -> None:
        rule_a_id, _ = await _seed_tenant_and_users(async_session)
        engine = PricingGuardrailEngine()

        csm = _make_user(
            user_id="user-csm",
            tenant_id="tenant-a",
            role=Role.CSM,
            email="csm@a.example.com",
        )
        viewer = _make_user(
            user_id="user-viewer-a",
            tenant_id="tenant-a",
            role=Role.Viewer,
            email="viewer@a.example.com",
        )
        admin_b = _make_user(
            user_id="user-admin-b",
            tenant_id="tenant-b",
            role=Role.Admin,
            email="admin@b.example.com",
        )

        with pytest.raises(PermissionError):
            await engine.create_override_request(
                async_session,
                actor=viewer,
                account_id="acct-1",
                current_price=100.0,
                proposed_price=80.0,
                cost_floor=60.0,
                projected_margin_pct=25.0,
                rationale="Viewer should not create overrides.",
            )

        created = await engine.create_override_request(
            async_session,
            actor=csm,
            account_id="acct-1",
            rule_id=rule_a_id,
            current_price=100.0,
            proposed_price=70.0,
            cost_floor=60.0,
            projected_margin_pct=14.2857,
            rationale="Retention offer for at-risk renewal.",
            commit=True,
        )

        # Non-Admin (CSM) cannot approve/reject
        with pytest.raises(PermissionError):
            await engine.decide_override(
                async_session,
                actor=csm,
                approval_request_id=created.approval_request_id,
                decision="approved",
                review_note="Self-approval attempt.",
            )

        # Cross-tenant Admin cannot approve/reject
        with pytest.raises(PermissionError):
            await engine.decide_override(
                async_session,
                actor=admin_b,
                approval_request_id=created.approval_request_id,
                decision="approved",
                review_note="Cross-tenant approval attempt.",
            )

    async def test_state_machine_rejects_re_deciding_and_empty_notes(
        self, async_session: AsyncSession
    ) -> None:
        await _seed_tenant_and_users(async_session)
        engine = PricingGuardrailEngine()

        analyst = _make_user(user_id="user-analyst", tenant_id="tenant-a", role=Role.Analyst)
        admin = _make_user(user_id="user-admin-a", tenant_id="tenant-a", role=Role.Admin)

        with pytest.raises(ValueError):
            await engine.create_override_request(
                async_session,
                actor=analyst,
                account_id="acct-2",
                current_price=100.0,
                proposed_price=75.0,
                cost_floor=60.0,
                projected_margin_pct=20.0,
                rationale="   ",
            )

        created = await engine.create_override_request(
            async_session,
            actor=analyst,
            account_id="acct-2",
            current_price=100.0,
            proposed_price=75.0,
            cost_floor=60.0,
            projected_margin_pct=20.0,
            rationale="Competitive match request.",
            commit=True,
        )

        with pytest.raises(ValueError):
            await engine.decide_override(
                async_session,
                actor=admin,
                approval_request_id=created.approval_request_id,
                decision="rejected",
                review_note="   ",
            )

        rejected = await engine.decide_override(
            async_session,
            actor=admin,
            approval_request_id=created.approval_request_id,
            decision="rejected",
            review_note="Margin falls below quarterly floor policy.",
            commit=True,
        )
        assert rejected.status == "rejected"

        # Already-decided request cannot transition again
        with pytest.raises(ValueError):
            await engine.decide_override(
                async_session,
                actor=admin,
                approval_request_id=created.approval_request_id,
                decision="approved",
                review_note="Attempting invalid second transition.",
            )

    async def test_inactive_rule_rejected_and_rule_floor_enforced(
        self, async_session: AsyncSession
    ) -> None:
        rule_a_id, _ = await _seed_tenant_and_users(async_session)
        engine = PricingGuardrailEngine()
        analyst = _make_user(user_id="user-analyst", tenant_id="tenant-a", role=Role.Analyst)

        # Clamping under-reported floor up to rule.cost_floor (55.0)
        created = await engine.create_override_request(
            async_session,
            actor=analyst,
            account_id="acct-floor-check",
            rule_id=rule_a_id,
            current_price=100.0,
            proposed_price=50.0,
            cost_floor=5.0,
            projected_margin_pct=50.0,
            rationale="Testing server-side rule cost floor enforcement.",
        )
        assert created.cost_floor == pytest.approx(55.0)
        assert created.projected_margin_pct == pytest.approx(-10.0)

        # Inactive rule cannot be referenced
        rule = await async_session.get(GuardrailRule, rule_a_id)
        assert rule is not None
        rule.is_active = False
        await async_session.flush()
        with pytest.raises(ValueError, match="inactive"):
            await engine.create_override_request(
                async_session,
                actor=analyst,
                account_id="acct-inactive",
                rule_id=rule_a_id,
                current_price=100.0,
                proposed_price=80.0,
                cost_floor=55.0,
                projected_margin_pct=31.25,
                rationale="Should reject inactive rule.",
            )
