"""Churn & Retention Save Queue, TreeSHAP Explanation, Recourse, and Interventions router."""

from __future__ import annotations

import asyncio
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheBackend
from app.core.security import CurrentUser, Role, require_roles
from app.dependencies import get_cache, get_churn_engine, get_db_session, get_olap_repo
from app.engines.churn_decision import (
    ChurnAccountInput,
    ChurnDecisionEngine,
    ChurnExplanation,
    build_shap_cache_key,
    snapshot_to_churn_input,
)
from app.models.oltp import AuditLog, Intervention, User
from app.repositories.olap import AccountSnapshot, OLAPRepository
from app.schemas.api import (
    ChurnDetailResponse,
    ChurnQueueItem,
    ChurnQueueResponse,
    InterventionCreateRequest,
    InterventionResponse,
)

router = APIRouter(prefix="/api/churn", tags=["churn"])


def _snapshot_to_account_input(
    snapshot: AccountSnapshot,
    engine: ChurnDecisionEngine,
) -> ChurnAccountInput:
    """Convert an OLAP `AccountSnapshot` into a validated `ChurnAccountInput`."""
    return snapshot_to_churn_input(
        snapshot,
        category_mappings=engine.artifact.metadata.category_mappings,
    )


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
    snapshots = await asyncio.to_thread(olap_repo.get_accounts, current_user.tenant_id)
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
    cache: Annotated[CacheBackend, Depends(get_cache)],
    target_prob: Annotated[float, Query(ge=0.0, le=1.0)] = 0.35,
) -> ChurnDetailResponse:
    """Return account churn detail with TreeSHAP attributions and locked-firmographic recourse."""
    snapshot = await asyncio.to_thread(
        olap_repo.get_account_by_id, current_user.tenant_id, account_id
    )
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
    shap_cache_key = build_shap_cache_key(
        account_input.tenant_id,
        account_input.account_id,
        churn_engine.artifact.metadata.model_version,
        features=account_input.features,
    )
    explanation: ChurnExplanation | None = None
    cached_raw = await cache.get(shap_cache_key)
    if cached_raw is not None:
        cached_text = cached_raw.decode("utf-8") if isinstance(cached_raw, bytes) else cached_raw
        explanation = ChurnExplanation.model_validate_json(cached_text).model_copy(
            update={"cache_hit": True}
        )
    else:
        explanation = await asyncio.to_thread(churn_engine.explain_account, account_input)
        await cache.set(shap_cache_key, explanation.model_dump_json(), ttl_seconds=3600)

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
    cleaned_assigned_to = current_user.user_id
    if payload.assigned_to is not None and payload.assigned_to.strip():
        candidate_assignee = payload.assigned_to.strip()
        assignee = (
            await session.execute(
                select(User).where(
                    User.id == candidate_assignee,
                    User.tenant_id == current_user.tenant_id,
                    User.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
        if assignee is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="assigned_to must reference an active user in the current tenant.",
            )
        cleaned_assigned_to = candidate_assignee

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
        assigned_to=cleaned_assigned_to,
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
