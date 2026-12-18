"""Admin-only RBAC user management endpoints."""

from __future__ import annotations

import asyncio
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import (
    CurrentUser,
    Role,
    enforce_tenant_access,
    hash_password,
    require_roles,
)
from app.dependencies import get_db_session
from app.models.oltp import AuditLog, Tenant, User
from app.schemas.api import (
    UserCreateRequest,
    UserListResponse,
    UserProfileResponse,
    UserUpdateRequest,
)

router = APIRouter(prefix="/api/users", tags=["users"])


def _user_to_profile(user: User) -> UserProfileResponse:
    return UserProfileResponse(
        user_id=user.id,
        tenant_id=user.tenant_id,
        email=user.email,
        full_name=user.full_name,
        role=Role(user.role),
        is_active=user.is_active,
    )


@router.get("", response_model=UserListResponse)
async def list_users(
    current_user: Annotated[CurrentUser, Depends(require_roles(Role.Admin))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant_id: Annotated[str | None, Query(min_length=1, max_length=36)] = None,
) -> UserListResponse:
    """List tenant-scoped user accounts (Admin only)."""
    resolved_tenant = tenant_id or current_user.tenant_id
    enforce_tenant_access(current_user, resolved_tenant)
    stmt = (
        select(User)
        .where(User.tenant_id == resolved_tenant)
        .order_by(User.created_at.asc(), User.email.asc())
    )
    users = (await session.execute(stmt)).scalars().all()
    return UserListResponse(
        tenant_id=resolved_tenant,
        items=[_user_to_profile(user) for user in users],
    )


@router.post("", response_model=UserProfileResponse, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: UserCreateRequest,
    current_user: Annotated[CurrentUser, Depends(require_roles(Role.Admin))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> UserProfileResponse:
    """Provision a new tenant-scoped user account with Argon2 hashing (Admin only)."""
    existing_stmt = select(User.id).where(
        User.tenant_id == current_user.tenant_id,
        func.lower(User.email) == payload.email.lower(),
    )
    if (await session.execute(existing_stmt)).scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"User with email {payload.email!r} already exists in this workspace.",
        )

    user_id = str(uuid.uuid4())
    pw_hash = await asyncio.to_thread(hash_password, payload.password)
    corr_id = f"usr-{uuid.uuid4().hex[:12]}"

    user = User(
        id=user_id,
        tenant_id=current_user.tenant_id,
        email=payload.email,
        full_name=payload.full_name,
        password_hash=pw_hash,
        role=payload.role.value,
        is_active=True,
    )
    audit_entry = AuditLog(
        id=str(uuid.uuid4()),
        tenant_id=current_user.tenant_id,
        actor_id=current_user.user_id,
        actor_email=current_user.email,
        actor_role=current_user.role.value,
        module="rbac",
        action="user.created",
        severity="info",
        entity_type="user",
        entity_id=user_id,
        rationale=f"Provisioned {payload.role.value} account for '{payload.email}'.",
        correlation_id=corr_id,
        idempotency_key=f"rbac:user.created:{user_id}",
        metadata_json={
            "email": payload.email,
            "full_name": payload.full_name,
            "role": payload.role.value,
        },
    )

    session.add(user)
    session.add(audit_entry)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"User with email {payload.email!r} already exists in this workspace.",
        ) from exc

    await session.refresh(user)
    return _user_to_profile(user)


@router.patch("/{user_id}", response_model=UserProfileResponse)
async def update_user(
    user_id: str,
    payload: UserUpdateRequest,
    current_user: Annotated[CurrentUser, Depends(require_roles(Role.Admin))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> UserProfileResponse:
    """Update a user's display name, RBAC role, or active status (Admin only)."""
    target_user = (
        await session.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none()
    if target_user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    enforce_tenant_access(current_user, target_user.tenant_id)

    demoting_admin = payload.role is not None and payload.role != Role.Admin
    deactivating_admin = payload.is_active is False
    if (
        target_user.role == Role.Admin.value
        and target_user.is_active
        and (demoting_admin or deactivating_admin)
    ):
        # Serialize concurrent admin role/status changes per tenant in OLTP.
        await session.execute(
            select(Tenant.id).where(Tenant.id == target_user.tenant_id).with_for_update()
        )
        active_admins_stmt = select(func.count(User.id)).where(
            User.tenant_id == target_user.tenant_id,
            User.role == Role.Admin.value,
            User.is_active.is_(True),
        )
        active_admin_count = int((await session.execute(active_admins_stmt)).scalar_one() or 0)
        if active_admin_count <= 1:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Cannot demote or deactivate the sole active Admin in the tenant.",
            )

    changes: dict[str, Any] = {}
    if payload.full_name is not None and payload.full_name != target_user.full_name:
        changes["full_name"] = {"from": target_user.full_name, "to": payload.full_name}
        target_user.full_name = payload.full_name
    if payload.role is not None and payload.role.value != target_user.role:
        changes["role"] = {"from": target_user.role, "to": payload.role.value}
        target_user.role = payload.role.value
    if payload.is_active is not None and payload.is_active != target_user.is_active:
        changes["is_active"] = {"from": target_user.is_active, "to": payload.is_active}
        target_user.is_active = payload.is_active

    corr_id = f"usr-{uuid.uuid4().hex[:12]}"
    audit_entry = AuditLog(
        id=str(uuid.uuid4()),
        tenant_id=target_user.tenant_id,
        actor_id=current_user.user_id,
        actor_email=current_user.email,
        actor_role=current_user.role.value,
        module="rbac",
        action="user.updated",
        severity="warning" if ("role" in changes or "is_active" in changes) else "info",
        entity_type="user",
        entity_id=target_user.id,
        rationale=(
            f"Updated user '{target_user.email}' (fields: {', '.join(sorted(changes)) or 'no-op'})."
        ),
        correlation_id=corr_id,
        idempotency_key=f"rbac:user.updated:{target_user.id}:{uuid.uuid4().hex[:12]}",
        metadata_json={"changes": changes},
    )

    session.add(audit_entry)
    await session.commit()
    await session.refresh(target_user)
    return _user_to_profile(target_user)
