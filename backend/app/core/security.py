"""Authentication, Argon2 password hashing, JWT utilities, and RBAC/tenant guards."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any, cast

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.config import Settings, get_settings

_password_hasher = PasswordHasher()
_bearer_scheme = HTTPBearer(auto_error=False)
_REQUIRED_JWT_CLAIMS: list[str] = ["sub", "tenant_id", "role", "email", "exp", "iat"]


class Role(StrEnum):
    """Supported RBAC roles aligned with `AGENTS.md` and `docs/PRD.md`."""

    Viewer = "Viewer"
    Analyst = "Analyst"
    CSM = "CSM"
    Admin = "Admin"


class CurrentUser(BaseModel):
    """Authenticated user identity derived from verified JWT claims."""

    model_config = ConfigDict(frozen=True)

    user_id: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    role: Role
    email: str = Field(min_length=1)


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    if not plain_password:
        raise ValueError("Password must not be empty.")
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored Argon2 hash."""
    if not plain_password or not password_hash:
        return False
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


def create_access_token(
    *,
    subject: str,
    tenant_id: str,
    role: Role | str,
    email: str,
    settings: Settings | None = None,
    expires_delta: timedelta | None = None,
) -> str:
    """Issue a signed JWT carrying required identity, tenant, and role claims."""
    cfg = settings or get_settings()
    validated_role = Role(role)
    now = datetime.now(UTC)
    lifetime = expires_delta or timedelta(minutes=cfg.jwt_access_token_expire_minutes)
    payload: dict[str, Any] = {
        "sub": subject,
        "tenant_id": tenant_id,
        "role": validated_role.value,
        "email": email,
        "iat": int(now.timestamp()),
        "exp": int((now + lifetime).timestamp()),
    }
    return jwt.encode(payload, cfg.jwt_secret_key, algorithm=cfg.jwt_algorithm)


def decode_access_token(token: str, settings: Settings | None = None) -> CurrentUser:
    """Decode and validate a JWT while pinning the configured HMAC algorithm."""
    cfg = settings or get_settings()
    try:
        payload = jwt.decode(
            token,
            cfg.jwt_secret_key,
            algorithms=[cfg.jwt_algorithm],
            options={"require": _REQUIRED_JWT_CLAIMS},
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    try:
        return CurrentUser(
            user_id=str(payload["sub"]).strip(),
            tenant_id=str(payload["tenant_id"]).strip(),
            role=Role(str(payload["role"])),
            email=str(payload["email"]).strip(),
        )
    except (KeyError, ValueError, ValidationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token is missing valid claims.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def get_active_settings(request: Request) -> Settings:
    """Resolve overridden test settings, app-scoped settings, or cached process settings."""
    override = request.app.dependency_overrides.get(get_settings)
    if override is not None:
        return cast(Settings, override())
    state_settings = getattr(request.app.state, "settings", None)
    if isinstance(state_settings, Settings):
        return state_settings
    return get_settings()


async def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    settings: Annotated[Settings, Depends(get_active_settings)],
) -> CurrentUser:
    """FastAPI dependency extracting, decoding, and verifying active RBAC claims."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication credentials were not provided.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token_user = decode_access_token(credentials.credentials, settings=settings)

    db_manager = getattr(request.app.state, "db_manager", None)
    if db_manager is None or not hasattr(db_manager, "session_factory"):
        return token_user

    from sqlalchemy import select

    from app.models.oltp import Tenant, User

    stmt = (
        select(User.role, User.is_active, Tenant.is_active)
        .join(Tenant, User.tenant_id == Tenant.id)
        .where(
            User.id == token_user.user_id,
            User.tenant_id == token_user.tenant_id,
        )
    )
    async with db_manager.session_factory() as session:
        row = (await session.execute(stmt)).first()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user or tenant no longer exists.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    db_role, user_active, tenant_active = row
    if not user_active or not tenant_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User or tenant account is inactive.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return CurrentUser(
        user_id=token_user.user_id,
        tenant_id=token_user.tenant_id,
        email=token_user.email,
        role=Role(db_role),
    )


def require_roles(*allowed_roles: Role) -> Callable[..., CurrentUser]:
    """Return a FastAPI dependency enforcing that the caller holds one of `allowed_roles`."""
    if not allowed_roles:
        raise ValueError("require_roles requires at least one allowed Role.")
    allowed_set = frozenset(allowed_roles)

    def _role_guard(
        current_user: Annotated[CurrentUser, Depends(get_current_user)],
    ) -> CurrentUser:
        if current_user.role not in allowed_set:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions for this operation.",
            )
        return current_user

    return _role_guard


def enforce_tenant_access(current_user: CurrentUser, requested_tenant_id: str) -> None:
    """Enforce server-side tenant isolation between the caller and target tenant."""
    if not requested_tenant_id or current_user.tenant_id != requested_tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-tenant access is forbidden.",
        )
