"""Pricing & Margin Guardrail Rules, Discount Simulation, and Override Approvals router."""

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import CurrentUser, Role, enforce_tenant_access, require_roles
from app.dependencies import (
    get_db_session,
    get_event_bus,
    get_olap_repo,
    get_pricing_engine,
)
from app.engines.event_bus import CrossModuleEventBus, GuardrailBreachedEvent
from app.engines.pricing_guardrail import PricingGuardrailEngine
from app.models.oltp import ApprovalRequest, AuditLog, GuardrailRule
from app.repositories.olap import OLAPRepository
from app.schemas.api import (
    ApprovalDecisionRequest,
    ApprovalRequestResponse,
    DiscountSimulateRequest,
    DiscountSimulateResponse,
    GuardrailRuleCreateRequest,
    GuardrailRuleResponse,
    GuardrailRuleUpdateRequest,
    OverrideCreateRequest,
)

router = APIRouter(prefix="/api/pricing", tags=["pricing"])


@router.get("/rules", response_model=list[GuardrailRuleResponse])
async def list_guardrail_rules(
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Viewer, Role.Analyst, Role.CSM, Role.Admin)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    channel: Annotated[str | None, Query()] = None,
    active_only: Annotated[bool, Query()] = True,
) -> list[GuardrailRuleResponse]:
    """List tenant-scoped pricing and margin guardrail rules."""
    stmt = select(GuardrailRule).where(GuardrailRule.tenant_id == current_user.tenant_id)
    if channel is not None and channel.strip():
        stmt = stmt.where(GuardrailRule.channel == channel.strip())
    if active_only:
        stmt = stmt.where(GuardrailRule.is_active.is_(True))
    stmt = stmt.order_by(GuardrailRule.created_at.desc())

    rows = (await session.execute(stmt)).scalars().all()
    return [GuardrailRuleResponse.model_validate(row) for row in rows]


@router.post("/rules", response_model=GuardrailRuleResponse, status_code=status.HTTP_201_CREATED)
async def create_guardrail_rule(
    payload: GuardrailRuleCreateRequest,
    current_user: Annotated[CurrentUser, Depends(require_roles(Role.Admin))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> GuardrailRuleResponse:
    """Create a new tenant-scoped pricing guardrail rule and append an AuditLog entry."""
    rule_id = str(uuid.uuid4())
    corr_id = f"rule-{uuid.uuid4().hex[:12]}"
    rule = GuardrailRule(
        id=rule_id,
        tenant_id=current_user.tenant_id,
        name=payload.name,
        description=payload.description.strip() if payload.description else None,
        channel=payload.channel,
        segment=payload.segment,
        plan_tier=payload.plan_tier,
        min_gross_margin_pct=payload.min_gross_margin_pct,
        max_discount_pct=payload.max_discount_pct,
        cost_floor=Decimal(str(payload.cost_floor)),
        requires_approval=payload.requires_approval,
        is_active=payload.is_active,
        created_by=current_user.user_id,
    )
    rationale = (
        payload.rationale.strip()
        if payload.rationale and payload.rationale.strip()
        else (
            f"Created pricing guardrail rule '{payload.name}' "
            f"(min_margin={payload.min_gross_margin_pct:.1f}%, "
            f"max_discount={payload.max_discount_pct:.1f}%, cost_floor={payload.cost_floor:.2f})."
        )
    )
    audit_entry = AuditLog(
        id=str(uuid.uuid4()),
        tenant_id=current_user.tenant_id,
        actor_id=current_user.user_id,
        actor_email=current_user.email,
        actor_role=current_user.role.value,
        module="pricing",
        action="rule.created",
        severity="info",
        entity_type="guardrail_rule",
        entity_id=rule_id,
        rationale=rationale,
        correlation_id=corr_id,
        idempotency_key=f"pricing:rule.created:{rule_id}",
        metadata_json={
            "name": payload.name,
            "channel": payload.channel,
            "segment": payload.segment,
            "plan_tier": payload.plan_tier,
            "min_gross_margin_pct": payload.min_gross_margin_pct,
            "max_discount_pct": payload.max_discount_pct,
            "cost_floor": payload.cost_floor,
            "requires_approval": payload.requires_approval,
            "is_active": payload.is_active,
        },
    )
    session.add(rule)
    session.add(audit_entry)
    await session.commit()
    await session.refresh(rule)
    return GuardrailRuleResponse.model_validate(rule)


@router.patch("/rules/{rule_id}", response_model=GuardrailRuleResponse)
async def update_guardrail_rule(
    rule_id: str,
    payload: GuardrailRuleUpdateRequest,
    current_user: Annotated[CurrentUser, Depends(require_roles(Role.Admin))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> GuardrailRuleResponse:
    """Update pricing guardrail thresholds, scope, or active state (Admin only)."""
    rule = (
        await session.execute(select(GuardrailRule).where(GuardrailRule.id == rule_id))
    ).scalar_one_or_none()
    if rule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Guardrail rule not found.",
        )
    enforce_tenant_access(current_user, rule.tenant_id)

    changes: dict[str, Any] = {}
    if payload.name is not None and payload.name != rule.name:
        changes["name"] = {"from": rule.name, "to": payload.name}
        rule.name = payload.name
    if payload.description is not None:
        cleaned_desc = payload.description.strip() or None
        if cleaned_desc != rule.description:
            changes["description"] = {"from": rule.description, "to": cleaned_desc}
            rule.description = cleaned_desc
    if payload.channel is not None and payload.channel != rule.channel:
        changes["channel"] = {"from": rule.channel, "to": payload.channel}
        rule.channel = payload.channel
    if payload.segment is not None and payload.segment != rule.segment:
        changes["segment"] = {"from": rule.segment, "to": payload.segment}
        rule.segment = payload.segment
    if payload.plan_tier is not None and payload.plan_tier != rule.plan_tier:
        changes["plan_tier"] = {"from": rule.plan_tier, "to": payload.plan_tier}
        rule.plan_tier = payload.plan_tier
    if (
        payload.min_gross_margin_pct is not None
        and payload.min_gross_margin_pct != rule.min_gross_margin_pct
    ):
        changes["min_gross_margin_pct"] = {
            "from": float(rule.min_gross_margin_pct),
            "to": payload.min_gross_margin_pct,
        }
        rule.min_gross_margin_pct = payload.min_gross_margin_pct
    if payload.max_discount_pct is not None and payload.max_discount_pct != rule.max_discount_pct:
        changes["max_discount_pct"] = {
            "from": float(rule.max_discount_pct),
            "to": payload.max_discount_pct,
        }
        rule.max_discount_pct = payload.max_discount_pct
    if payload.cost_floor is not None and Decimal(str(payload.cost_floor)) != rule.cost_floor:
        changes["cost_floor"] = {
            "from": float(rule.cost_floor),
            "to": payload.cost_floor,
        }
        rule.cost_floor = Decimal(str(payload.cost_floor))
    if (
        payload.requires_approval is not None
        and payload.requires_approval != rule.requires_approval
    ):
        changes["requires_approval"] = {
            "from": rule.requires_approval,
            "to": payload.requires_approval,
        }
        rule.requires_approval = payload.requires_approval
    if payload.is_active is not None and payload.is_active != rule.is_active:
        changes["is_active"] = {"from": rule.is_active, "to": payload.is_active}
        rule.is_active = payload.is_active

    corr_id = f"rule-{uuid.uuid4().hex[:12]}"
    rationale = (
        payload.rationale.strip()
        if payload.rationale and payload.rationale.strip()
        else (
            f"Updated pricing guardrail rule '{rule.name}' "
            f"(fields: {', '.join(sorted(changes)) or 'no-op'})."
        )
    )
    audit_entry = AuditLog(
        id=str(uuid.uuid4()),
        tenant_id=rule.tenant_id,
        actor_id=current_user.user_id,
        actor_email=current_user.email,
        actor_role=current_user.role.value,
        module="pricing",
        action="rule.updated",
        severity="warning"
        if ("is_active" in changes or "min_gross_margin_pct" in changes)
        else "info",
        entity_type="guardrail_rule",
        entity_id=rule.id,
        rationale=rationale,
        correlation_id=corr_id,
        idempotency_key=f"pricing:rule.updated:{rule.id}:{uuid.uuid4().hex[:12]}",
        metadata_json={"changes": changes},
    )
    session.add(audit_entry)
    await session.commit()
    await session.refresh(rule)
    return GuardrailRuleResponse.model_validate(rule)


@router.delete("/rules/{rule_id}", response_model=GuardrailRuleResponse)
async def deactivate_guardrail_rule(
    rule_id: str,
    current_user: Annotated[CurrentUser, Depends(require_roles(Role.Admin))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    rationale: Annotated[str | None, Query(max_length=1000)] = None,
) -> GuardrailRuleResponse:
    """Soft-deactivate a pricing guardrail rule while preserving audit history (Admin only)."""
    rule = (
        await session.execute(select(GuardrailRule).where(GuardrailRule.id == rule_id))
    ).scalar_one_or_none()
    if rule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Guardrail rule not found.",
        )
    enforce_tenant_access(current_user, rule.tenant_id)

    was_active = rule.is_active
    rule.is_active = False
    corr_id = f"rule-{uuid.uuid4().hex[:12]}"
    resolved_rationale = (
        rationale.strip()
        if rationale and rationale.strip()
        else f"Deactivated pricing guardrail rule '{rule.name}'."
    )
    audit_entry = AuditLog(
        id=str(uuid.uuid4()),
        tenant_id=rule.tenant_id,
        actor_id=current_user.user_id,
        actor_email=current_user.email,
        actor_role=current_user.role.value,
        module="pricing",
        action="rule.deactivated",
        severity="warning",
        entity_type="guardrail_rule",
        entity_id=rule.id,
        rationale=resolved_rationale,
        correlation_id=corr_id,
        idempotency_key=f"pricing:rule.deactivated:{rule.id}:{uuid.uuid4().hex[:12]}",
        metadata_json={"was_active": was_active, "is_active": False},
    )
    session.add(audit_entry)
    await session.commit()
    await session.refresh(rule)
    return GuardrailRuleResponse.model_validate(rule)


@router.post("/simulate", response_model=DiscountSimulateResponse)
async def simulate_discount(
    payload: DiscountSimulateRequest,
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Analyst, Role.CSM, Role.Admin)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    pricing_engine: Annotated[PricingGuardrailEngine, Depends(get_pricing_engine)],
) -> DiscountSimulateResponse:
    """Run a what-if discount simulation against channel cost floors and guardrail rules."""
    rule: GuardrailRule | None = None
    if payload.rule_id is not None and payload.rule_id.strip():
        rule = await session.get(GuardrailRule, payload.rule_id.strip())
        if rule is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"GuardrailRule {payload.rule_id!r} was not found.",
            )
        if rule.tenant_id != current_user.tenant_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cross-tenant GuardrailRule reference is forbidden.",
            )
        if not rule.is_active:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"GuardrailRule {payload.rule_id.strip()!r} is inactive.",
            )
    elif payload.channel is not None and payload.channel.strip():
        stmt = (
            select(GuardrailRule)
            .where(
                GuardrailRule.tenant_id == current_user.tenant_id,
                GuardrailRule.channel == payload.channel.strip(),
                GuardrailRule.is_active.is_(True),
            )
            .order_by(GuardrailRule.created_at.desc())
            .limit(1)
        )
        rule = (await session.execute(stmt)).scalar_one_or_none()

    try:
        sim = pricing_engine.simulate_discount(
            list_price=payload.list_price,
            unit_cost=payload.unit_cost,
            channel_fee_pct=payload.channel_fee_pct,
            fulfillment_cost=payload.fulfillment_cost,
            current_discount_pct=payload.current_discount_pct,
            proposed_discount_pct=payload.proposed_discount_pct,
            rule=rule,
            baseline_churn_probability=payload.baseline_churn_probability,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return DiscountSimulateResponse(
        current_discount_pct=sim.current_discount_pct,
        proposed_discount_pct=sim.proposed_discount_pct,
        current_net_price=sim.current_net_price,
        projected_net_price=sim.projected_net_price,
        cost_floor=sim.cost_floor,
        current_gross_margin_pct=sim.current_gross_margin_pct,
        projected_gross_margin_pct=sim.projected_gross_margin_pct,
        floor_breached=sim.floor_breached,
        margin_breached=sim.margin_breached,
        discount_breached=sim.discount_breached,
        estimated_churn_delta=sim.estimated_churn_delta,
        requires_approval=sim.requires_approval,
        rule_id=rule.id if rule is not None else None,
    )


@router.get("/approvals", response_model=list[ApprovalRequestResponse])
async def list_approvals(
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Viewer, Role.Analyst, Role.CSM, Role.Admin)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ApprovalRequestResponse]:
    """List tenant-scoped pricing override approval requests."""
    stmt = select(ApprovalRequest).where(ApprovalRequest.tenant_id == current_user.tenant_id)
    if status_filter is not None and status_filter.strip():
        stmt = stmt.where(ApprovalRequest.status == status_filter.strip())
    stmt = stmt.order_by(ApprovalRequest.created_at.desc()).limit(limit)

    rows = (await session.execute(stmt)).scalars().all()
    return [ApprovalRequestResponse.model_validate(row) for row in rows]


@router.post(
    "/overrides",
    response_model=ApprovalRequestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_pricing_override(
    payload: OverrideCreateRequest,
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Analyst, Role.CSM, Role.Admin)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    olap_repo: Annotated[OLAPRepository, Depends(get_olap_repo)],
    pricing_engine: Annotated[PricingGuardrailEngine, Depends(get_pricing_engine)],
    event_bus: Annotated[CrossModuleEventBus, Depends(get_event_bus)],
) -> ApprovalRequestResponse:
    """Submit a pricing override request and emit `GuardrailBreachedEvent` on breach."""
    rule: GuardrailRule | None = None
    cleaned_rule_id = (
        payload.rule_id.strip() if payload.rule_id and payload.rule_id.strip() else None
    )
    if cleaned_rule_id is not None:
        rule = await session.get(GuardrailRule, cleaned_rule_id)
        if rule is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"GuardrailRule {cleaned_rule_id!r} was not found.",
            )
        if rule.tenant_id != current_user.tenant_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cross-tenant GuardrailRule reference is forbidden.",
            )
        if not rule.is_active:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"GuardrailRule {cleaned_rule_id!r} is inactive.",
            )

    # Recompute/enforce authoritative floor and projected margin server-side.
    authoritative_floor = payload.cost_floor
    if rule is not None:
        authoritative_floor = max(authoritative_floor, float(rule.cost_floor))
    resolved_sku_channel: str | None = None
    if payload.sku_id is not None and payload.sku_id.strip():
        target_sku = payload.sku_id.strip()
        channel_filter = None if (rule is None or rule.channel == "all") else rule.channel
        sku_records = await asyncio.to_thread(
            olap_repo.get_sku_channel_records,
            current_user.tenant_id,
            channel_filter,
        )
        matched_skus = [rec for rec in sku_records if rec.sku_id == target_sku]
        if matched_skus:
            authoritative_floor = max(
                authoritative_floor,
                max(rec.cost_floor for rec in matched_skus),
            )
            resolved_sku_channel = matched_skus[0].channel

    if payload.proposed_price > 0.0:
        authoritative_margin = round(
            ((payload.proposed_price - authoritative_floor) / payload.proposed_price) * 100.0,
            4,
        )
    elif authoritative_floor > 0.0:
        authoritative_margin = -100.0
    else:
        authoritative_margin = 0.0

    try:
        result = await pricing_engine.create_override_request(
            session,
            actor=current_user,
            account_id=payload.account_id,
            current_price=payload.current_price,
            proposed_price=payload.proposed_price,
            cost_floor=authoritative_floor,
            projected_margin_pct=authoritative_margin,
            rationale=payload.rationale,
            rule_id=cleaned_rule_id,
            sku_id=payload.sku_id,
            correlation_id=payload.correlation_id,
            commit=False,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    floor_breached = result.proposed_price < result.cost_floor
    margin_breached = (
        rule is not None and result.projected_margin_pct < rule.min_gross_margin_pct
    ) or (rule is not None and result.proposed_price < float(rule.cost_floor))

    if floor_breached or margin_breached:
        channel = (
            rule.channel
            if (rule is not None and rule.channel != "all")
            else (resolved_sku_channel or "direct")
        )
        if rule is None or rule.channel == "all":
            acct = await asyncio.to_thread(
                olap_repo.get_account_by_id, current_user.tenant_id, result.account_id
            )
            if acct is not None and acct.channel and resolved_sku_channel is None:
                channel = acct.channel

        breach_event = GuardrailBreachedEvent(
            tenant_id=current_user.tenant_id,
            correlation_id=result.correlation_id,
            idempotency_key=f"pricing:guardrail.breached:{result.approval_request_id}",
            rule_id=rule.id if rule is not None else "ad-hoc-floor",
            sku_id=result.sku_id or "default-sku",
            channel=channel,
            account_id=result.account_id,
            proposed_price=result.proposed_price,
            cost_floor=result.cost_floor,
            projected_margin_pct=result.projected_margin_pct,
            min_gross_margin_pct=rule.min_gross_margin_pct if rule is not None else 0.0,
            rationale=payload.rationale,
        )
        await event_bus.publish(
            breach_event,
            actor_id=current_user.user_id,
            actor_email=current_user.email,
            actor_role=current_user.role.value,
        )

    await session.commit()
    approval = await session.get(ApprovalRequest, result.approval_request_id)
    if approval is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Created ApprovalRequest could not be reloaded.",
        )
    return ApprovalRequestResponse.model_validate(approval)


@router.post("/approvals/{approval_id}/decision", response_model=ApprovalRequestResponse)
async def decide_pricing_approval(
    approval_id: str,
    payload: ApprovalDecisionRequest,
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Admin)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    pricing_engine: Annotated[PricingGuardrailEngine, Depends(get_pricing_engine)],
) -> ApprovalRequestResponse:
    """Approve or reject a pending pricing override request (Admin only)."""
    try:
        result = await pricing_engine.decide_override(
            session,
            actor=current_user,
            approval_request_id=approval_id,
            decision=payload.decision,
            review_note=payload.review_note,
            correlation_id=payload.correlation_id,
            commit=True,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        msg = str(exc)
        status_code = (
            status.HTTP_404_NOT_FOUND
            if "was not found" in msg
            else status.HTTP_422_UNPROCESSABLE_ENTITY
        )
        raise HTTPException(status_code=status_code, detail=msg) from exc

    approval = await session.get(ApprovalRequest, result.approval_request_id)
    if approval is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"ApprovalRequest {approval_id!r} was not found.",
        )
    return ApprovalRequestResponse.model_validate(approval)
