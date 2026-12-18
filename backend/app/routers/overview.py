"""Executive Overview router aggregating OLAP metrics, anomalies, and audit incidents."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import CurrentUser, Role, require_roles
from app.dependencies import get_db_session, get_kpi_engine, get_olap_repo
from app.engines.kpi_anomaly import KPIAnomalyEngine
from app.models.oltp import AuditLog
from app.repositories.olap import OLAPRepository
from app.schemas.api import IncidentFeedItem, OverviewKPIStrip, OverviewResponse

router = APIRouter(prefix="/api/overview", tags=["overview"])

_OVERVIEW_METRICS: tuple[str, ...] = ("net_revenue_retention", "gross_margin_pct")
_DEFAULT_LOOKBACK_DAYS = 30


@router.get("", response_model=OverviewResponse)
async def get_overview(
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Viewer, Role.Analyst, Role.CSM, Role.Admin)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    olap_repo: Annotated[OLAPRepository, Depends(get_olap_repo)],
    kpi_engine: Annotated[KPIAnomalyEngine, Depends(get_kpi_engine)],
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> OverviewResponse:
    """Return executive KPI strip and recent cross-module `AuditLog` incidents."""
    effective_end = end_date or date.today()
    effective_start = start_date or (effective_end - timedelta(days=_DEFAULT_LOOKBACK_DAYS))
    if effective_start > effective_end:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date must be on or before end_date.",
        )

    metrics = await asyncio.to_thread(
        olap_repo.get_overview_metrics,
        tenant_id=current_user.tenant_id,
        start_date=effective_start,
        end_date=effective_end,
    )

    critical_count = 0
    for metric_name in _OVERVIEW_METRICS:
        report = await asyncio.to_thread(
            kpi_engine.detect_from_repository,
            tenant_id=current_user.tenant_id,
            metric_name=metric_name,
            start_date=effective_start,
            end_date=effective_end,
            olap_repo=olap_repo,
        )
        critical_count += sum(1 for point in report.anomalies if point.severity == "critical")

    stmt = (
        select(AuditLog)
        .where(AuditLog.tenant_id == current_user.tenant_id)
        .order_by(AuditLog.created_at.desc())
        .limit(limit)
    )
    rows = (await session.execute(stmt)).scalars().all()
    incidents = [IncidentFeedItem.model_validate(row) for row in rows]

    kpi_strip = OverviewKPIStrip(
        net_revenue_retention=metrics.net_revenue_retention,
        gross_margin_pct=metrics.gross_margin_pct,
        active_critical_anomalies=critical_count,
        expected_save_value_at_risk=metrics.expected_save_value_at_risk,
        total_arr=metrics.total_arr,
        total_accounts=metrics.total_accounts,
        at_risk_accounts=metrics.at_risk_accounts,
        floor_breach_count=metrics.floor_breach_count,
    )
    return OverviewResponse(
        tenant_id=current_user.tenant_id,
        start_date=effective_start,
        end_date=effective_end,
        kpis=kpi_strip,
        incidents=incidents,
    )
