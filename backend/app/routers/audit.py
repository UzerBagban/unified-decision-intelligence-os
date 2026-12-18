"""Immutable Audit Log query router."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import CurrentUser, Role, require_roles
from app.dependencies import get_db_session
from app.models.oltp import AuditLog
from app.schemas.api import AuditLogEntryResponse, AuditLogListResponse

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("", response_model=AuditLogListResponse)
async def list_audit_logs(
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Viewer, Role.Analyst, Role.CSM, Role.Admin)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    module: Annotated[str | None, Query()] = None,
    severity: Annotated[str | None, Query()] = None,
    actor_email: Annotated[str | None, Query()] = None,
    correlation_id: Annotated[str | None, Query()] = None,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AuditLogListResponse:
    """List tenant-scoped immutable `AuditLog` entries with filtering and pagination."""
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date must be on or before end_date.",
        )

    conditions = [AuditLog.tenant_id == current_user.tenant_id]
    if module is not None and module.strip():
        conditions.append(AuditLog.module == module.strip())
    if severity is not None and severity.strip():
        conditions.append(AuditLog.severity == severity.strip())
    if actor_email is not None and actor_email.strip():
        escaped_actor = (
            actor_email.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        conditions.append(AuditLog.actor_email.ilike(f"%{escaped_actor}%", escape="\\"))
    if correlation_id is not None and correlation_id.strip():
        escaped_corr = (
            correlation_id.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        conditions.append(AuditLog.correlation_id.ilike(f"%{escaped_corr}%", escape="\\"))
    if start_date is not None:
        start_dt = datetime(start_date.year, start_date.month, start_date.day, tzinfo=UTC)
        conditions.append(AuditLog.created_at >= start_dt)
    if end_date is not None:
        end_exclusive = datetime(
            end_date.year, end_date.month, end_date.day, tzinfo=UTC
        ) + timedelta(days=1)
        conditions.append(AuditLog.created_at < end_exclusive)

    count_stmt = select(func.count(AuditLog.id)).where(*conditions)
    total_count = int((await session.execute(count_stmt)).scalar_one())

    items_stmt = (
        select(AuditLog)
        .where(*conditions)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .offset(offset)
        .limit(limit)
    )
    rows = (await session.execute(items_stmt)).scalars().all()
    return AuditLogListResponse(
        tenant_id=current_user.tenant_id,
        total_count=total_count,
        items=[AuditLogEntryResponse.model_validate(row) for row in rows],
    )
