"""Authentication router: login and current-user profile endpoints."""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.security import (
    CurrentUser,
    Role,
    create_access_token,
    get_active_settings,
    get_current_user,
    hash_password,
    verify_password,
)
from app.dependencies import get_db_session
from app.models.oltp import Tenant, User
from app.schemas.api import LoginRequest, TokenResponse, UserProfileResponse

router = APIRouter(prefix="/api/auth", tags=["auth"])
logger = logging.getLogger(__name__)
_DUMMY_PASSWORD_HASH = hash_password("__udios-timing-equalization-dummy__")


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_active_settings)],
) -> TokenResponse:
    """Verify email and Argon2 password against OLTP `users` and issue a signed JWT."""
    normalized_email = payload.email.strip().lower()
    stmt = (
        select(User, Tenant)
        .join(Tenant, User.tenant_id == Tenant.id)
        .where(func.lower(User.email) == normalized_email)
    )
    if payload.tenant_id is not None and payload.tenant_id.strip():
        stmt = stmt.where(User.tenant_id == payload.tenant_id.strip())

    result = await session.execute(stmt)
    candidates = list(result.all())

    matched_users: list[User] = []
    verified_any = False
    for candidate, tenant in candidates:
        if candidate.is_active and tenant.is_active:
            verified_any = True
            if await asyncio.to_thread(verify_password, payload.password, candidate.password_hash):
                matched_users.append(candidate)

    if not verified_any:
        await asyncio.to_thread(verify_password, payload.password, _DUMMY_PASSWORD_HASH)

    if len(matched_users) > 1:
        logger.warning("Login conflict: multiple active tenants matched login attempt")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Multiple tenants match these credentials; please specify tenant_id.",
        )

    matched_user = matched_users[0] if matched_users else None
    if matched_user is None:
        logger.warning(
            "Failed login attempt (tenant_filter=%s, candidate_count=%d)",
            bool(payload.tenant_id and payload.tenant_id.strip()),
            len(candidates),
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_role = Role(matched_user.role)
    access_token = create_access_token(
        subject=matched_user.id,
        tenant_id=matched_user.tenant_id,
        role=user_role,
        email=matched_user.email,
        settings=settings,
    )
    profile = UserProfileResponse(
        user_id=matched_user.id,
        tenant_id=matched_user.tenant_id,
        email=matched_user.email,
        full_name=matched_user.full_name,
        role=user_role,
        is_active=matched_user.is_active,
    )
    return TokenResponse(
        access_token=access_token,
        token_type="bearer",  # nosec B106 - standard OAuth2 token type, not a secret
        expires_in=settings.jwt_access_token_expire_minutes * 60,
        user=profile,
    )


@router.get("/me", response_model=UserProfileResponse)
async def get_me(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> UserProfileResponse:
    """Return the authenticated user's profile scoped to their tenant."""
    stmt = (
        select(User, Tenant)
        .join(Tenant, User.tenant_id == Tenant.id)
        .where(
            User.id == current_user.user_id,
            User.tenant_id == current_user.tenant_id,
        )
    )
    result = await session.execute(stmt)
    row = result.first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user or tenant no longer exists.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user, tenant = row
    if not user.is_active or not tenant.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User or tenant account is inactive.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return UserProfileResponse(
        user_id=user.id,
        tenant_id=user.tenant_id,
        email=user.email,
        full_name=user.full_name,
        role=Role(user.role),
        is_active=user.is_active,
    )
