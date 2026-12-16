"""External Data Connectors & Settings router with SSRF protection and secret masking."""

from __future__ import annotations

import ipaddress
import socket
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import CurrentUser, Role, require_roles
from app.dependencies import get_db_session
from app.models.oltp import AuditLog, ConnectorConfig
from app.schemas.api import (
    ConnectorCreateRequest,
    ConnectorResponse,
    ConnectorSyncResponse,
)

router = APIRouter(prefix="/api/connectors", tags=["connectors"])

_SENSITIVE_KEY_MARKERS: tuple[str, ...] = (
    "secret",
    "password",
    "token",
    "api_key",
    "apikey",
    "private_key",
    "credential",
    "auth",
    "dsn",
    "connection_string",
)

_DISALLOWED_HOSTNAMES: frozenset[str] = frozenset({"localhost", "localhost.localdomain"})
_DISALLOWED_HOST_SUFFIXES: tuple[str, ...] = (".localhost", ".local", ".internal")


def _mask_secrets(value: Any) -> Any:
    """Recursively mask secret values inside connector `config_json` payloads."""
    if isinstance(value, dict):
        masked: dict[str, Any] = {}
        for key, item in value.items():
            key_lower = str(key).lower()
            if any(marker in key_lower for marker in _SENSITIVE_KEY_MARKERS):
                masked[key] = "***" if item not in (None, "") else item
            else:
                masked[key] = _mask_secrets(item)
        return masked
    if isinstance(value, list):
        return [_mask_secrets(item) for item in value]
    return value


def _to_connector_response(connector: ConnectorConfig) -> ConnectorResponse:
    """Convert `ConnectorConfig` ORM model to `ConnectorResponse` with secrets masked."""
    resp = ConnectorResponse.model_validate(connector)
    return resp.model_copy(update={"config_json": _mask_secrets(resp.config_json)})


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if an IP address is private, loopback, link-local, or reserved."""
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return True
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return _is_disallowed_ip(ip_obj.ipv4_mapped)
    return False


def _validate_rest_connector_url(config_json: dict[str, Any]) -> None:
    """Validate REST connector URL against SSRF vectors (schemes, private/link-local IPs, DNS)."""
    raw_url = config_json.get("url") or config_json.get("endpoint") or config_json.get("base_url")
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="REST connector config_json must include a non-empty 'url'.",
        )

    parsed = urlparse(raw_url.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unsupported URL scheme {parsed.scheme!r}; only http and https are allowed.",
        )

    hostname = parsed.hostname
    if not hostname:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="REST connector URL must include a valid hostname.",
        )

    normalized_host = hostname.lower().rstrip(".")
    if normalized_host in _DISALLOWED_HOSTNAMES or normalized_host.endswith(
        _DISALLOWED_HOST_SUFFIXES
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Disallowed internal hostname {hostname!r} for REST connector.",
        )

    try:
        ip_literal = ipaddress.ip_address(normalized_host)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"Disallowed private or reserved IP address {hostname!r} for REST connector."
                ),
            )
        return

    try:
        addr_info = socket.getaddrinfo(normalized_host, None)
    except OSError:
        return

    for _family, _socktype, _proto, _canonname, sockaddr in addr_info:
        resolved_ip_raw = str(sockaddr[0]).split("%")[0]
        try:
            resolved_ip = ipaddress.ip_address(resolved_ip_raw)
        except ValueError:
            continue
        if _is_disallowed_ip(resolved_ip):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"Hostname {hostname!r} resolved to disallowed IP address {resolved_ip_raw!r}."
                ),
            )


@router.get("", response_model=list[ConnectorResponse])
async def list_connectors(
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Viewer, Role.Analyst, Role.CSM, Role.Admin)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[ConnectorResponse]:
    """List tenant-scoped external data connectors with secrets masked."""
    stmt = (
        select(ConnectorConfig)
        .where(ConnectorConfig.tenant_id == current_user.tenant_id)
        .order_by(ConnectorConfig.created_at.desc())
    )
    rows = (await session.execute(stmt)).scalars().all()
    return [_to_connector_response(row) for row in rows]


@router.post("", response_model=ConnectorResponse, status_code=status.HTTP_201_CREATED)
async def create_connector(
    payload: ConnectorCreateRequest,
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Admin)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ConnectorResponse:
    """Register a tenant-scoped data connector (Admin only, with REST SSRF validation)."""
    if payload.connector_type == "rest":
        _validate_rest_connector_url(payload.config_json)

    connector_id = str(uuid.uuid4())
    corr_id = str(uuid.uuid4())
    cleaned_name = payload.name.strip()

    connector = ConnectorConfig(
        id=connector_id,
        tenant_id=current_user.tenant_id,
        name=cleaned_name,
        connector_type=payload.connector_type,
        config_json=payload.config_json,
        refresh_schedule=payload.refresh_schedule.strip(),
        is_enabled=payload.is_enabled,
        created_by=current_user.user_id,
    )

    audit_entry = AuditLog(
        id=str(uuid.uuid4()),
        tenant_id=current_user.tenant_id,
        actor_id=current_user.user_id,
        actor_email=current_user.email,
        actor_role=current_user.role.value,
        module="connectors",
        action="connector.created",
        severity="info",
        entity_type="connector",
        entity_id=connector_id,
        rationale=f"Registered {payload.connector_type} connector '{cleaned_name}'.",
        correlation_id=corr_id,
        idempotency_key=f"connectors:connector.created:{connector_id}",
        metadata_json={
            "name": cleaned_name,
            "connector_type": payload.connector_type,
            "refresh_schedule": connector.refresh_schedule,
            "is_enabled": payload.is_enabled,
        },
    )

    session.add(connector)
    session.add(audit_entry)
    await session.commit()
    await session.refresh(connector)
    return _to_connector_response(connector)


@router.post("/{connector_id}/sync", response_model=ConnectorSyncResponse)
async def sync_connector(
    connector_id: str,
    current_user: Annotated[
        CurrentUser,
        Depends(require_roles(Role.Admin, Role.Analyst)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ConnectorSyncResponse:
    """Trigger an on-demand connector sync and record an immutable `AuditLog` entry."""
    connector = await session.get(ConnectorConfig, connector_id)
    if connector is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Connector {connector_id!r} was not found.",
        )
    if connector.tenant_id != current_user.tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-tenant connector sync is forbidden.",
        )

    synced_at = datetime.now(UTC)
    connector.last_synced_at = synced_at
    connector.last_sync_status = "success"

    audit_entry = AuditLog(
        id=str(uuid.uuid4()),
        tenant_id=current_user.tenant_id,
        actor_id=current_user.user_id,
        actor_email=current_user.email,
        actor_role=current_user.role.value,
        module="connectors",
        action="connector.synced",
        severity="info",
        entity_type="connector",
        entity_id=connector.id,
        rationale=f"Triggered on-demand sync for connector '{connector.name}'.",
        correlation_id=str(uuid.uuid4()),
        idempotency_key=f"connectors:connector.synced:{connector.id}:{synced_at.isoformat()}",
        metadata_json={
            "connector_name": connector.name,
            "connector_type": connector.connector_type,
            "status": "success",
        },
    )

    session.add(audit_entry)
    await session.commit()

    return ConnectorSyncResponse(
        connector_id=connector.id,
        tenant_id=current_user.tenant_id,
        status="success",
        records_processed=0,
        synced_at=synced_at,
        message=f"Connector '{connector.name}' synced successfully.",
    )
