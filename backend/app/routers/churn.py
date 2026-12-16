"""Churn & Retention Save Queue, TreeSHAP Explanation, Recourse, and Interventions router."""

from __future__ import annotations

import asyncio
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import CurrentUser, Role, require_roles
from app.dependencies import get_churn_engine, get_db_session, get_olap_repo
from app.engines.churn_decision import (
    DEFAULT_CATEGORY_MAPPINGS,
    ChurnAccountInput,
    ChurnDecisionEngine,
    ChurnFeatureVector,
)
from app.models.oltp import AuditLog, Intervention
from app.repositories.olap import AccountSnapshot, OLAPRepository
from app.schemas.api import (
    ChurnDetailResponse,
    ChurnQueueItem,
    ChurnQueueResponse,
    InterventionCreateRequest,
    InterventionResponse,
)

router = APIRouter(prefix="/api/churn", tags=["churn"])

_SEGMENT_TO_COMPANY_SIZE: dict[str, str] = {
    "smb": "smb",
    "mid_market": "mid_market",
    "mid-market": "mid_market",
    "enterprise": "enterprise",
}

_REGION_ALIASES: dict[str, str] = {
    "na": "na",
    "north_america": "na",
    "americas": "na",
    "us": "na",
    "emea": "emea",
    "eu": "emea",
    "europe": "emea",
    "apac": "apac",
    "latam": "latam",
}


def _to_queue_item(
    snapshot: AccountSnapshot,
    *,
    model_version: str | None,
) -> ChurnQueueItem:
    """Map an OLAP `AccountSnapshot` into the API `ChurnQueueItem` schema."""
    return ChurnQueueItem(
        tenant_id=snapshot.tenant_id,
        account_id=snapshot.account_id,
        account_name=snapshot.account_name,
        arr=snapshot.arr,
        churn_probability=snapshot.churn_probability,
        saveability=snapshot.saveability,
        expected_save_value=snapshot.expected_save_value,
        region=snapshot.region,
        channel=snapshot.channel,
        segment=snapshot.segment,
        plan_tier=snapshot.plan_tier,
        top_driver=snapshot.top_driver,
        model_version=model_version,
    )


def _snapshot_to_account_input(
    snapshot: AccountSnapshot,
    engine: ChurnDecisionEngine,
) -> ChurnAccountInput:
    """Convert an OLAP `AccountSnapshot` into a validated `ChurnAccountInput`."""
    mappings = engine.artifact.metadata.category_mappings
    industry_map = mappings.get("industry", DEFAULT_CATEGORY_MAPPINGS["industry"])
    size_map = mappings.get("company_size", DEFAULT_CATEGORY_MAPPINGS["company_size"])
    region_map = mappings.get("region", DEFAULT_CATEGORY_MAPPINGS["region"])

    industry = "saas" if "saas" in industry_map else next(iter(industry_map))

    raw_segment = snapshot.segment.strip().lower()
    company_size = _SEGMENT_TO_COMPANY_SIZE.get(raw_segment, raw_segment)
    if company_size not in size_map:
        company_size = "mid_market" if "mid_market" in size_map else next(iter(size_map))

    raw_region = snapshot.region.strip().lower()
    region = _REGION_ALIASES.get(raw_region, raw_region)
    if region not in region_map:
        region = "na" if "na" in region_map else next(iter(region_map))

    usage_pct = (
        snapshot.usage_score * 100.0 if 0.0 < snapshot.usage_score <= 1.0 else snapshot.usage_score
    )
    usage_pct = max(0.0, min(100.0, usage_pct if usage_pct > 0.0 else 50.0))
    support_hrs = round(max(1.0, min(72.0, 4.0 + snapshot.churn_probability * 36.0)), 2)

    features = ChurnFeatureVector(
        industry=industry,
        company_size=company_size,
        region=region,
        tenure_months=float(max(0, snapshot.tenure_months)),
        support_response_hrs=support_hrs,
        onboarding_completion_pct=round(usage_pct, 2),
        seat_utilization_pct=round(usage_pct, 2),
        discount_pct=round(max(0.0, min(100.0, snapshot.discount_pct)), 2),
    )
    return ChurnAccountInput(
        tenant_id=snapshot.tenant_id,
        account_id=snapshot.account_id,
        account_name=snapshot.account_name,
        arr=snapshot.arr,
        features=features,
        saveability=snapshot.saveability,
    )


@router.get("/queue", response_model=ChurnQueueResponse)
async def get_churn_queue(
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Viewer, Role.Analyst, Role.CSM, Role.Admin)),
    ],
    olap_repo: Annotated[OLAPRepository, Depends(get_olap_repo)],
    churn_engine: Annotated[ChurnDecisionEngine | None, Depends(get_churn_engine)],
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> ChurnQueueResponse:
    """Return ESV-ranked at-risk accounts for the authenticated tenant."""
    snapshots = olap_repo.get_accounts(current_user.tenant_id)
    model_version = (
        churn_engine.artifact.metadata.model_version if churn_engine is not None else None
    )
    all_items = [_to_queue_item(snap, model_version=model_version) for snap in snapshots]
    total_esv = round(sum(item.expected_save_value for item in all_items), 2)
    return ChurnQueueResponse(
        tenant_id=current_user.tenant_id,
        total_count=len(all_items),
        total_expected_save_value=total_esv,
        items=all_items[:limit],
    )


@router.get("/accounts/{account_id}", response_model=ChurnDetailResponse)
async def get_churn_account_detail(
    account_id: str,
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Viewer, Role.Analyst, Role.CSM, Role.Admin)),
    ],
    olap_repo: Annotated[OLAPRepository, Depends(get_olap_repo)],
    churn_engine: Annotated[ChurnDecisionEngine | None, Depends(get_churn_engine)],
    target_prob: Annotated[float, Query(ge=0.0, le=1.0)] = 0.35,
) -> ChurnDetailResponse:
    """Return account churn detail with TreeSHAP attributions and locked-firmographic recourse."""
    snapshot = olap_repo.get_account_by_id(current_user.tenant_id, account_id)
    if snapshot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Account {account_id!r} was not found.",
        )

    model_version = (
        churn_engine.artifact.metadata.model_version if churn_engine is not None else None
    )
    queue_item = _to_queue_item(snapshot, model_version=model_version)

    if churn_engine is None:
        return ChurnDetailResponse(account=queue_item, explanation=None, recourse=None)

    account_input = _snapshot_to_account_input(snapshot, churn_engine)
    explanation = await asyncio.to_thread(churn_engine.explain_account, account_input)
    recourse = await asyncio.to_thread(
        churn_engine.recommend_recourse,
        account_input,
        target_prob=target_prob,
    )
    return ChurnDetailResponse(
        account=queue_item,
        explanation=explanation,
        recourse=recourse,
    )


@router.get("/interventions", response_model=list[InterventionResponse])
async def list_interventions(
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Viewer, Role.Analyst, Role.CSM, Role.Admin)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    account_id: Annotated[str | None, Query()] = None,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[InterventionResponse]:
    """List tenant-scoped customer success retention interventions."""
    stmt = select(Intervention).where(Intervention.tenant_id == current_user.tenant_id)
    if account_id is not None and account_id.strip():
        stmt = stmt.where(Intervention.account_id == account_id.strip())
    if status_filter is not None and status_filter.strip():
        stmt = stmt.where(Intervention.status == status_filter.strip())
    stmt = stmt.order_by(Intervention.created_at.desc()).limit(limit)

    rows = (await session.execute(stmt)).scalars().all()
    return [InterventionResponse.model_validate(row) for row in rows]


@router.post(
    "/interventions",
    response_model=InterventionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_intervention(
    payload: InterventionCreateRequest,
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.CSM, Role.Admin)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> InterventionResponse:
    """Assign a customer success retention playbook and append an immutable `AuditLog`."""
    intervention_id = str(uuid.uuid4())
    corr_id = (
        payload.correlation_id.strip()
        if payload.correlation_id is not None and payload.correlation_id.strip()
        else str(uuid.uuid4())
    )
    cleaned_account_id = payload.account_id.strip()
    cleaned_playbook = payload.playbook_name.strip()

    intervention = Intervention(
        id=intervention_id,
        tenant_id=current_user.tenant_id,
        account_id=cleaned_account_id,
        assigned_to=payload.assigned_to or current_user.user_id,
        created_by=current_user.user_id,
        playbook_name=cleaned_playbook,
        status="assigned",
        expected_save_value=payload.expected_save_value,
        churn_probability=payload.churn_probability,
        recommended_actions=payload.recommended_actions,
        notes=payload.notes,
        correlation_id=corr_id,
    )

    audit_entry = AuditLog(
        id=str(uuid.uuid4()),
        tenant_id=current_user.tenant_id,
        actor_id=current_user.user_id,
        actor_email=current_user.email,
        actor_role=current_user.role.value,
        module="churn",
        action="intervention.created",
        severity="info",
        entity_type="intervention",
        entity_id=intervention_id,
        rationale=(
            payload.rationale
            or payload.notes
            or f"Assigned retention playbook '{cleaned_playbook}' to account {cleaned_account_id}."
        ),
        correlation_id=corr_id,
        idempotency_key=f"churn:intervention.created:{intervention_id}",
        metadata_json={
            "account_id": cleaned_account_id,
            "playbook_name": cleaned_playbook,
            "expected_save_value": payload.expected_save_value,
            "churn_probability": payload.churn_probability,
            "assigned_to": intervention.assigned_to,
        },
    )

    session.add(intervention)
    session.add(audit_entry)
    await session.commit()
    await session.refresh(intervention)
    return InterventionResponse.model_validate(intervention)
