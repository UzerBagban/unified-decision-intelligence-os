"""KPI Anomaly Detection, Dimensional Pareto Drill-down, and Investigation router."""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import CurrentUser, Role, require_roles
from app.dependencies import get_db_session, get_kpi_engine, get_olap_repo
from app.engines.kpi_anomaly import KPIAnomalyEngine, validate_dimension
from app.models.oltp import AuditLog, Investigation, User
from app.repositories.olap import OLAPRepository
from app.schemas.api import (
    InvestigationCreateRequest,
    InvestigationResponse,
    KPIDrilldownResponse,
    KPISeriesResponse,
)

router = APIRouter(prefix="/api/kpis", tags=["kpis"])

_DEFAULT_SERIES_DAYS = 30
_DEFAULT_BASELINE_DAYS = 14


@router.get("/series", response_model=KPISeriesResponse)
async def get_kpi_series(
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Viewer, Role.Analyst, Role.CSM, Role.Admin)),
    ],
    olap_repo: Annotated[OLAPRepository, Depends(get_olap_repo)],
    kpi_engine: Annotated[KPIAnomalyEngine, Depends(get_kpi_engine)],
    metric_name: Annotated[str, Query(min_length=1)],
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
    region: Annotated[str | None, Query()] = None,
    channel: Annotated[str | None, Query()] = None,
    segment: Annotated[str | None, Query()] = None,
    plan_tier: Annotated[str | None, Query()] = None,
    z_threshold: Annotated[float | None, Query(gt=0.0)] = None,
) -> KPISeriesResponse:
    """Return KPI time-series with Holt-Winters baseline, `|Z|` corridor, and anomalies."""
    cleaned_metric = metric_name.strip()
    if not cleaned_metric:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="metric_name must be a non-empty string.",
        )

    effective_end = end_date or date.today()
    effective_start = start_date or (effective_end - timedelta(days=_DEFAULT_SERIES_DAYS))
    if effective_start > effective_end:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date must be on or before end_date.",
        )

    dimension_filters: dict[str, str] = {}
    if region is not None and region.strip():
        dimension_filters["region"] = region.strip()
    if channel is not None and channel.strip():
        dimension_filters["channel"] = channel.strip()
    if segment is not None and segment.strip():
        dimension_filters["segment"] = segment.strip()
    if plan_tier is not None and plan_tier.strip():
        dimension_filters["plan_tier"] = plan_tier.strip()

    report = await asyncio.to_thread(
        kpi_engine.detect_from_repository,
        tenant_id=current_user.tenant_id,
        metric_name=cleaned_metric,
        start_date=effective_start,
        end_date=effective_end,
        dimension_filters=dimension_filters or None,
        z_threshold=z_threshold,
        olap_repo=olap_repo,
    )
    return KPISeriesResponse(
        tenant_id=report.tenant_id,
        metric_name=report.metric_name,
        start_date=effective_start,
        end_date=effective_end,
        z_threshold=report.z_threshold,
        method=report.method,
        points=report.points,
        anomalies=report.anomalies,
    )


@router.get("/drilldown", response_model=KPIDrilldownResponse)
async def get_kpi_drilldown(
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Viewer, Role.Analyst, Role.CSM, Role.Admin)),
    ],
    olap_repo: Annotated[OLAPRepository, Depends(get_olap_repo)],
    kpi_engine: Annotated[KPIAnomalyEngine, Depends(get_kpi_engine)],
    metric_name: Annotated[str, Query(min_length=1)],
    dimension: Annotated[str, Query(min_length=1)],
    target_date: Annotated[date, Query()],
    baseline_start: Annotated[date | None, Query()] = None,
    baseline_end: Annotated[date | None, Query()] = None,
) -> KPIDrilldownResponse:
    """Return Pareto-ranked dimensional contributors for an anomalous KPI date."""
    cleaned_metric = metric_name.strip()
    if not cleaned_metric:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="metric_name must be a non-empty string.",
        )
    try:
        canonical_dim = validate_dimension(dimension.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    effective_baseline_end = baseline_end or (target_date - timedelta(days=1))
    effective_baseline_start = baseline_start or (
        effective_baseline_end - timedelta(days=_DEFAULT_BASELINE_DAYS - 1)
    )
    if effective_baseline_start > effective_baseline_end:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="baseline_start must be on or before baseline_end.",
        )

    drilldown = await kpi_engine.drilldown_pareto(
        tenant_id=current_user.tenant_id,
        metric_name=cleaned_metric,
        dimension=canonical_dim,
        target_date=target_date,
        baseline_start=effective_baseline_start,
        baseline_end=effective_baseline_end,
        olap_repo=olap_repo,
    )
    return KPIDrilldownResponse(
        tenant_id=drilldown.tenant_id,
        metric_name=drilldown.metric_name,
        dimension=drilldown.dimension,
        target_date=drilldown.target_date,
        baseline_start=effective_baseline_start,
        baseline_end=effective_baseline_end,
        contributors=drilldown.contributors,
    )


@router.get("/investigations", response_model=list[InvestigationResponse])
async def list_investigations(
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Viewer, Role.Analyst, Role.CSM, Role.Admin)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[InvestigationResponse]:
    """List tenant-scoped KPI anomaly investigations."""
    stmt = select(Investigation).where(Investigation.tenant_id == current_user.tenant_id)
    if status_filter is not None and status_filter.strip():
        stmt = stmt.where(Investigation.status == status_filter.strip())
    stmt = stmt.order_by(Investigation.created_at.desc()).limit(limit)

    rows = (await session.execute(stmt)).scalars().all()
    return [InvestigationResponse.model_validate(row) for row in rows]


@router.post(
    "/investigations",
    response_model=InvestigationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_investigation(
    payload: InvestigationCreateRequest,
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Analyst, Role.CSM, Role.Admin)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> InvestigationResponse:
    """Create a KPI anomaly investigation and append an immutable `AuditLog` record."""
    cleaned_assigned_to: str | None = None
    if payload.assigned_to is not None and payload.assigned_to.strip():
        cleaned_assigned_to = payload.assigned_to.strip()
        assignee = (
            await session.execute(
                select(User).where(
                    User.id == cleaned_assigned_to,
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

    investigation_id = str(uuid.uuid4())
    corr_id = (
        payload.correlation_id.strip()
        if payload.correlation_id is not None and payload.correlation_id.strip()
        else str(uuid.uuid4())
    )

    investigation = Investigation(
        id=investigation_id,
        tenant_id=current_user.tenant_id,
        anomaly_id=payload.anomaly_id.strip(),
        kpi_name=payload.kpi_name.strip(),
        title=payload.title.strip(),
        summary=payload.summary,
        severity=payload.severity,
        status="open",
        dimension_slice=payload.dimension_slice,
        affected_account_ids=payload.affected_account_ids,
        affected_sku_ids=payload.affected_sku_ids,
        created_by=current_user.user_id,
        assigned_to=cleaned_assigned_to,
        correlation_id=corr_id,
    )

    audit_severity = (
        "critical"
        if payload.severity == "critical"
        else ("warning" if payload.severity in {"high", "warning"} else "info")
    )
    audit_entry = AuditLog(
        id=str(uuid.uuid4()),
        tenant_id=current_user.tenant_id,
        actor_id=current_user.user_id,
        actor_email=current_user.email,
        actor_role=current_user.role.value,
        module="kpis",
        action="investigation.created",
        severity=audit_severity,
        entity_type="investigation",
        entity_id=investigation_id,
        rationale=payload.rationale or payload.summary or payload.title.strip(),
        correlation_id=corr_id,
        idempotency_key=f"kpis:investigation.created:{investigation_id}",
        metadata_json={
            "anomaly_id": investigation.anomaly_id,
            "kpi_name": investigation.kpi_name,
            "severity": investigation.severity,
            "dimension_slice": investigation.dimension_slice,
            "affected_account_ids": investigation.affected_account_ids,
            "affected_sku_ids": investigation.affected_sku_ids,
        },
    )

    session.add(investigation)
    session.add(audit_entry)
    await session.commit()
    await session.refresh(investigation)
    return InvestigationResponse.model_validate(investigation)
