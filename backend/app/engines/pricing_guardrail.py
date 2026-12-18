"""Pricing & Margin Guardrail Engine: cost-floor evaluation, discount simulation, and approvals."""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import CurrentUser, Role
from app.models.oltp import ApprovalRequest, AuditLog, GuardrailRule
from app.repositories.olap import SKUChannelRecord

ApprovalStatus = Literal["pending", "approved", "rejected"]
OverrideDecision = Literal["approved", "rejected"]

_DEFAULT_CHURN_ELASTICITY = -0.004
_VALID_OVERRIDE_DECISIONS: frozenset[str] = frozenset({"approved", "rejected"})
_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset({"approved", "rejected"}),
    "approved": frozenset(),
    "rejected": frozenset(),
}


def _validate_non_empty(value: str, field_name: str) -> str:
    """Validate that a string identifier or note is non-empty after stripping."""
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must be a non-empty string.")
    return cleaned


def _validate_finite(value: float, field_name: str) -> float:
    """Validate that a numeric float input is finite."""
    if not math.isfinite(value):
        raise ValueError(f"{field_name} must be a finite number.")
    return float(value)


def _to_decimal(value: float) -> Decimal:
    """Convert a float to a 4-decimal-place Decimal for OLTP Numeric(14, 4) columns."""
    return Decimal(f"{value:.4f}")


class FloorEvaluationResult(BaseModel):
    """Immutable result of multi-channel cost-floor and margin guardrail evaluation."""

    model_config = ConfigDict(frozen=True)

    list_price: float
    unit_cost: float
    channel_fee_pct: float
    fulfillment_cost: float
    discount_pct: float
    net_price: float
    cost_floor: float
    gross_margin_pct: float
    floor_breached: bool
    margin_breached: bool
    discount_breached: bool = False
    requires_approval: bool = False
    rule_id: str | None = None


class DiscountSimulationResult(BaseModel):
    """Immutable what-if discount simulation projecting margin, floor, and churn impact."""

    model_config = ConfigDict(frozen=True)

    current_discount_pct: float
    proposed_discount_pct: float
    current_net_price: float
    projected_net_price: float
    cost_floor: float
    current_gross_margin_pct: float
    projected_gross_margin_pct: float
    floor_breached: bool
    margin_breached: bool
    discount_breached: bool = False
    estimated_churn_delta: float
    requires_approval: bool = False


class OverrideDecisionResult(BaseModel):
    """Immutable outcome of creating or deciding a pricing override approval request."""

    model_config = ConfigDict(frozen=True)

    approval_request_id: str
    tenant_id: str
    status: ApprovalStatus
    previous_status: ApprovalStatus | None = None
    account_id: str
    sku_id: str | None = None
    current_price: float
    proposed_price: float
    cost_floor: float
    projected_margin_pct: float
    actor_id: str
    correlation_id: str
    audit_log_id: str
    decided_at: datetime | None = None


class PricingGuardrailEngine:
    """Engine for multi-channel cost-floor evaluation, simulation, and override governance."""

    def evaluate_floor(
        self,
        *,
        list_price: float,
        unit_cost: float,
        channel_fee_pct: float,
        fulfillment_cost: float = 0.0,
        discount_pct: float = 0.0,
        rule: GuardrailRule | None = None,
    ) -> FloorEvaluationResult:
        """Compute net price, channel cost floor, gross margin %, and guardrail breach flags."""
        validated_list_price = _validate_finite(list_price, "list_price")
        validated_unit_cost = _validate_finite(unit_cost, "unit_cost")
        validated_fee_pct = _validate_finite(channel_fee_pct, "channel_fee_pct")
        validated_fulfillment = _validate_finite(fulfillment_cost, "fulfillment_cost")
        validated_discount_pct = _validate_finite(discount_pct, "discount_pct")

        if validated_list_price <= 0.0:
            raise ValueError("list_price must be greater than 0.")
        if validated_unit_cost < 0.0:
            raise ValueError("unit_cost must be non-negative.")
        if validated_fulfillment < 0.0:
            raise ValueError("fulfillment_cost must be non-negative.")
        if not 0.0 <= validated_fee_pct <= 100.0:
            raise ValueError("channel_fee_pct must be between 0 and 100.")
        if not 0.0 <= validated_discount_pct <= 100.0:
            raise ValueError("discount_pct must be between 0 and 100.")

        net_price = round(validated_list_price * (1.0 - validated_discount_pct / 100.0), 4)
        computed_floor = (
            validated_unit_cost
            + validated_fulfillment
            + validated_list_price * (validated_fee_pct / 100.0)
        )
        effective_floor = (
            max(computed_floor, float(rule.cost_floor)) if rule is not None else computed_floor
        )
        cost_floor = round(effective_floor, 4)

        if net_price > 0.0:
            gross_margin_pct = round(((net_price - cost_floor) / net_price) * 100.0, 4)
        elif cost_floor > 0.0:
            gross_margin_pct = -100.0
        else:
            gross_margin_pct = 0.0

        floor_breached = net_price < cost_floor
        margin_breached = (
            gross_margin_pct < rule.min_gross_margin_pct if rule is not None else False
        )
        discount_breached = (
            validated_discount_pct > rule.max_discount_pct if rule is not None else False
        )
        any_breach = floor_breached or margin_breached or discount_breached
        requires_approval = any_breach and (rule.requires_approval if rule is not None else True)

        return FloorEvaluationResult(
            list_price=validated_list_price,
            unit_cost=validated_unit_cost,
            channel_fee_pct=validated_fee_pct,
            fulfillment_cost=validated_fulfillment,
            discount_pct=validated_discount_pct,
            net_price=net_price,
            cost_floor=cost_floor,
            gross_margin_pct=gross_margin_pct,
            floor_breached=floor_breached,
            margin_breached=margin_breached,
            discount_breached=discount_breached,
            requires_approval=requires_approval,
            rule_id=rule.id if rule is not None else None,
        )

    def evaluate_sku_record(
        self,
        record: SKUChannelRecord,
        *,
        rule: GuardrailRule | None = None,
        fulfillment_cost: float = 0.0,
    ) -> FloorEvaluationResult:
        """Evaluate an OLAP `SKUChannelRecord` against an optional `GuardrailRule`."""
        return self.evaluate_floor(
            list_price=record.list_price,
            unit_cost=record.unit_cost,
            channel_fee_pct=record.channel_fee_pct,
            fulfillment_cost=fulfillment_cost,
            discount_pct=record.discount_pct,
            rule=rule,
        )

    def simulate_discount(
        self,
        *,
        list_price: float,
        unit_cost: float,
        channel_fee_pct: float,
        fulfillment_cost: float = 0.0,
        current_discount_pct: float = 0.0,
        proposed_discount_pct: float = 0.0,
        rule: GuardrailRule | None = None,
        churn_elasticity: float = _DEFAULT_CHURN_ELASTICITY,
        baseline_churn_probability: float | None = None,
    ) -> DiscountSimulationResult:
        """Simulate a proposed discount change and project price, margin, breaches, and churn."""
        validated_elasticity = _validate_finite(churn_elasticity, "churn_elasticity")
        if baseline_churn_probability is not None:
            validated_baseline = _validate_finite(
                baseline_churn_probability, "baseline_churn_probability"
            )
            if not 0.0 <= validated_baseline <= 1.0:
                raise ValueError("baseline_churn_probability must be between 0.0 and 1.0.")
        else:
            validated_baseline = None

        current_eval = self.evaluate_floor(
            list_price=list_price,
            unit_cost=unit_cost,
            channel_fee_pct=channel_fee_pct,
            fulfillment_cost=fulfillment_cost,
            discount_pct=current_discount_pct,
            rule=rule,
        )
        projected_eval = self.evaluate_floor(
            list_price=list_price,
            unit_cost=unit_cost,
            channel_fee_pct=channel_fee_pct,
            fulfillment_cost=fulfillment_cost,
            discount_pct=proposed_discount_pct,
            rule=rule,
        )

        discount_delta = projected_eval.discount_pct - current_eval.discount_pct
        raw_churn_delta = discount_delta * validated_elasticity
        if validated_baseline is not None:
            projected_churn = min(1.0, max(0.0, validated_baseline + raw_churn_delta))
            estimated_churn_delta = round(projected_churn - validated_baseline, 6)
        else:
            estimated_churn_delta = round(min(1.0, max(-1.0, raw_churn_delta)), 6)

        return DiscountSimulationResult(
            current_discount_pct=current_eval.discount_pct,
            proposed_discount_pct=projected_eval.discount_pct,
            current_net_price=current_eval.net_price,
            projected_net_price=projected_eval.net_price,
            cost_floor=projected_eval.cost_floor,
            current_gross_margin_pct=current_eval.gross_margin_pct,
            projected_gross_margin_pct=projected_eval.gross_margin_pct,
            floor_breached=projected_eval.floor_breached,
            margin_breached=projected_eval.margin_breached,
            discount_breached=projected_eval.discount_breached,
            estimated_churn_delta=estimated_churn_delta,
            requires_approval=projected_eval.requires_approval,
        )

    async def create_override_request(
        self,
        session: AsyncSession,
        *,
        actor: CurrentUser,
        account_id: str,
        current_price: float,
        proposed_price: float,
        cost_floor: float,
        projected_margin_pct: float,
        rationale: str,
        rule_id: str | None = None,
        sku_id: str | None = None,
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> OverrideDecisionResult:
        """Create a pending pricing override request and append an AuditLog row atomically."""
        if actor.role == Role.Viewer:
            raise PermissionError("Viewer role cannot create pricing override requests.")

        cleaned_account_id = _validate_non_empty(account_id, "account_id")
        cleaned_rationale = _validate_non_empty(rationale, "rationale")
        cleaned_sku_id = _validate_non_empty(sku_id, "sku_id") if sku_id is not None else None
        cleaned_rule_id = _validate_non_empty(rule_id, "rule_id") if rule_id is not None else None

        validated_current = _validate_finite(current_price, "current_price")
        validated_proposed = _validate_finite(proposed_price, "proposed_price")
        validated_floor = _validate_finite(cost_floor, "cost_floor")
        validated_margin = _validate_finite(projected_margin_pct, "projected_margin_pct")

        if validated_current <= 0.0:
            raise ValueError("current_price must be greater than 0.")
        if validated_proposed < 0.0:
            raise ValueError("proposed_price must be non-negative.")
        if validated_floor < 0.0:
            raise ValueError("cost_floor must be non-negative.")

        rule: GuardrailRule | None = None
        if cleaned_rule_id is not None:
            rule = await session.get(GuardrailRule, cleaned_rule_id)
            if rule is None:
                raise ValueError(f"GuardrailRule {cleaned_rule_id!r} was not found.")
            if rule.tenant_id != actor.tenant_id:
                raise PermissionError("Cross-tenant GuardrailRule reference is forbidden.")
            if not rule.is_active:
                raise ValueError(f"GuardrailRule {cleaned_rule_id!r} is inactive.")
            if float(rule.cost_floor) > validated_floor:
                validated_floor = float(rule.cost_floor)
                validated_margin = (
                    round(((validated_proposed - validated_floor) / validated_proposed) * 100.0, 4)
                    if validated_proposed > 0.0
                    else (-100.0 if validated_floor > 0.0 else 0.0)
                )

        corr_id = (
            correlation_id.strip()
            if correlation_id is not None and correlation_id.strip()
            else str(uuid.uuid4())
        )
        request_id = str(uuid.uuid4())

        approval_request = ApprovalRequest(
            id=request_id,
            tenant_id=actor.tenant_id,
            rule_id=cleaned_rule_id,
            account_id=cleaned_account_id,
            sku_id=cleaned_sku_id,
            requested_by=actor.user_id,
            status="pending",
            current_price=_to_decimal(validated_current),
            proposed_price=_to_decimal(validated_proposed),
            cost_floor=_to_decimal(validated_floor),
            projected_margin_pct=validated_margin,
            rationale=cleaned_rationale,
            correlation_id=corr_id,
        )

        audit_id = str(uuid.uuid4())
        audit_entry = AuditLog(
            id=audit_id,
            tenant_id=actor.tenant_id,
            actor_id=actor.user_id,
            actor_email=actor.email,
            actor_role=actor.role.value,
            module="pricing",
            action="override.requested",
            severity="warning" if validated_proposed < validated_floor else "info",
            entity_type="approval_request",
            entity_id=request_id,
            rationale=cleaned_rationale,
            correlation_id=corr_id,
            idempotency_key=f"pricing:override.requested:{request_id}",
            metadata_json={
                "account_id": cleaned_account_id,
                "sku_id": cleaned_sku_id,
                "rule_id": cleaned_rule_id,
                "current_price": validated_current,
                "proposed_price": validated_proposed,
                "cost_floor": validated_floor,
                "projected_margin_pct": validated_margin,
            },
        )

        session.add(approval_request)
        session.add(audit_entry)
        await session.flush()
        if commit:
            await session.commit()

        return OverrideDecisionResult(
            approval_request_id=approval_request.id,
            tenant_id=actor.tenant_id,
            status="pending",
            previous_status=None,
            account_id=cleaned_account_id,
            sku_id=cleaned_sku_id,
            current_price=float(approval_request.current_price),
            proposed_price=float(approval_request.proposed_price),
            cost_floor=float(approval_request.cost_floor),
            projected_margin_pct=approval_request.projected_margin_pct,
            actor_id=actor.user_id,
            correlation_id=corr_id,
            audit_log_id=audit_entry.id,
            decided_at=None,
        )

    async def decide_override(
        self,
        session: AsyncSession,
        *,
        actor: CurrentUser,
        approval_request_id: str,
        decision: OverrideDecision,
        review_note: str,
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> OverrideDecisionResult:
        """Approve or reject a pending pricing override request with Admin RBAC and AuditLog."""
        if actor.role != Role.Admin:
            raise PermissionError("Admin role is required to approve or reject pricing overrides.")

        if decision not in _VALID_OVERRIDE_DECISIONS:
            raise ValueError(
                f"Unsupported override decision {decision!r}; expected 'approved' or 'rejected'."
            )

        cleaned_request_id = _validate_non_empty(approval_request_id, "approval_request_id")
        cleaned_note = _validate_non_empty(review_note, "review_note")

        stmt = select(ApprovalRequest).where(ApprovalRequest.id == cleaned_request_id)
        result = await session.execute(stmt)
        approval_request = result.scalar_one_or_none()

        if approval_request is None:
            raise ValueError(f"ApprovalRequest {cleaned_request_id!r} was not found.")

        if approval_request.tenant_id != actor.tenant_id:
            raise PermissionError("Cross-tenant override decision is forbidden.")

        previous_status = approval_request.status
        allowed_targets = _ALLOWED_TRANSITIONS.get(previous_status, frozenset())
        if decision not in allowed_targets:
            raise ValueError(
                f"ApprovalRequest {cleaned_request_id!r} is in status {previous_status!r} "
                f"and cannot transition to {decision!r}."
            )

        decided_at = datetime.now(UTC)
        corr_id = (
            correlation_id.strip()
            if correlation_id is not None and correlation_id.strip()
            else (approval_request.correlation_id or str(uuid.uuid4()))
        )

        # Atomic compare-and-set prevents concurrent pending -> approved & rejected transitions.
        cas_stmt = (
            update(ApprovalRequest)
            .where(
                ApprovalRequest.id == cleaned_request_id,
                ApprovalRequest.tenant_id == actor.tenant_id,
                ApprovalRequest.status == "pending",
            )
            .values(
                status=decision,
                reviewed_by=actor.user_id,
                review_note=cleaned_note,
                reviewed_at=decided_at,
                correlation_id=corr_id,
            )
        )
        cas_result = await session.execute(cas_stmt)
        if getattr(cas_result, "rowcount", 0) != 1:
            raise ValueError(
                f"ApprovalRequest {cleaned_request_id!r} was concurrently modified "
                f"and is no longer in status 'pending'."
            )
        await session.refresh(approval_request)

        audit_id = str(uuid.uuid4())
        audit_entry = AuditLog(
            id=audit_id,
            tenant_id=actor.tenant_id,
            actor_id=actor.user_id,
            actor_email=actor.email,
            actor_role=actor.role.value,
            module="pricing",
            action=f"override.{decision}",
            severity="info" if decision == "approved" else "warning",
            entity_type="approval_request",
            entity_id=approval_request.id,
            rationale=cleaned_note,
            correlation_id=corr_id,
            idempotency_key=f"pricing:override.{decision}:{approval_request.id}",
            metadata_json={
                "previous_status": previous_status,
                "new_status": decision,
                "account_id": approval_request.account_id,
                "sku_id": approval_request.sku_id,
                "current_price": float(approval_request.current_price),
                "proposed_price": float(approval_request.proposed_price),
                "cost_floor": float(approval_request.cost_floor),
                "projected_margin_pct": approval_request.projected_margin_pct,
            },
        )

        session.add(audit_entry)
        await session.flush()
        if commit:
            await session.commit()

        return OverrideDecisionResult(
            approval_request_id=approval_request.id,
            tenant_id=actor.tenant_id,
            status=decision,
            previous_status="pending",
            account_id=approval_request.account_id,
            sku_id=approval_request.sku_id,
            current_price=float(approval_request.current_price),
            proposed_price=float(approval_request.proposed_price),
            cost_floor=float(approval_request.cost_floor),
            projected_margin_pct=approval_request.projected_margin_pct,
            actor_id=actor.user_id,
            correlation_id=corr_id,
            audit_log_id=audit_entry.id,
            decided_at=decided_at,
        )
