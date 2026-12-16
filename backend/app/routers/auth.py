"""Authentication router: login and current-user profile endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.security import (
    CurrentUser,
    Role,
    create_access_token,
    get_current_user,
    verify_password,
)
from app.dependencies import get_db_session
from app.models.oltp import User
from app.schemas.api import LoginRequest, TokenResponse, UserProfileResponse

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenResponse:
    """Verify email and Argon2 password against OLTP `users` and issue a signed JWT."""
    normalized_email = payload.email.strip().lower()
    stmt = select(User).where(func.lower(User.email) == normalized_email)
    if payload.tenant_id is not None:
        stmt = stmt.where(User.tenant_id == payload.tenant_id.strip())

    result = await session.execute(stmt)
    candidates = list(result.scalars().all())

    matched_user: User | None = None
    for candidate in candidates:
        if candidate.is_active and verify_password(payload.password, candidate.password_hash):
            matched_user = candidate
            break

    if matched_user is None:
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
        token_type="bearer",
        expires_in=settings.jwt_access_token_expire_minutes * 60,
        user=profile,
    )


@router.get("/me", response_model=UserProfileResponse)
async def get_me(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> UserProfileResponse:
    """Return the authenticated user's profile scoped to their tenant."""
    stmt = select(User).where(
        User.id == current_user.user_id,
        User.tenant_id == current_user.tenant_id,
    )
    result = await session.execute(stmt)
    user = result.scalar_one_or_none()
    if user is None:
        return UserProfileResponse(
            user_id=current_user.user_id,
            tenant_id=current_user.tenant_id,
            email=current_user.email,
            full_name=current_user.email,
            role=current_user.role,
            is_active=True,
        )

    return UserProfileResponse(
        user_id=user.id,
        tenant_id=user.tenant_id,
        email=user.email,
        full_name=user.full_name,
        role=Role(user.role),
        is_active=user.is_active,
    )
