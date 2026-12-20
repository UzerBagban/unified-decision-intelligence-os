"""External Data Connectors & Settings router with SSRF protection and secret masking."""

from __future__ import annotations

import asyncio
import csv
import io
import ipaddress
import json
import logging
import math
import re
import socket
import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any
from urllib.parse import urlparse, urlunparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import CurrentUser, Role, require_roles
from app.dependencies import get_db_session, get_olap_repo
from app.models.oltp import AuditLog, ConnectorConfig
from app.repositories.olap import KPIFactRecord, OLAPRepository
from app.schemas.api import (
    ConnectorCreateRequest,
    ConnectorResponse,
    ConnectorSyncResponse,
)

router = APIRouter(prefix="/api/connectors", tags=["connectors"])
logger = logging.getLogger(__name__)

_SENSITIVE_KEY_MARKERS: tuple[str, ...] = (
    "secret",
    "password",
    "token",
    "api_key",
    "apikey",
    "x_api_key",
    "access_key",
    "private_key",
    "credential",
    "auth",
    "bearer",
    "dsn",
    "connection_string",
)

_DISALLOWED_HOSTNAMES: frozenset[str] = frozenset(
    {"localhost", "localhost.localdomain", "metadata.google.internal"}
)
_DISALLOWED_HOST_SUFFIXES: tuple[str, ...] = (".localhost", ".local", ".internal")
_MAX_REST_PAYLOAD_BYTES = 1_048_576
_REST_URL_KEYS: tuple[str, ...] = ("url", "endpoint", "base_url")
_OBFUSCATED_IP_SEGMENT_RE = re.compile(r"^(?:0[xX][0-9a-fA-F]+|0[0-7]+|[0-9]+)$")


def _scrub_url_userinfo(raw_url: str) -> str:
    """Strip embedded user:pass@ credentials from URL strings before returning."""
    try:
        parsed = urlparse(raw_url)
    except ValueError:
        return raw_url
    if parsed.username is None and parsed.password is None:
        return raw_url
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"***@{host}:{parsed.port}" if parsed.port else f"***@{host}"
    return urlunparse(parsed._replace(netloc=netloc))


def _mask_secrets(value: Any) -> Any:
    """Recursively mask secret values inside connector `config_json` payloads."""
    if isinstance(value, dict):
        masked: dict[str, Any] = {}
        for key, item in value.items():
            key_norm = str(key).lower().replace("-", "_")
            if any(marker in key_norm for marker in _SENSITIVE_KEY_MARKERS):
                masked[key] = "***" if item not in (None, "") else item
            elif isinstance(item, str) and (key_norm in _REST_URL_KEYS or "://" in item):
                masked[key] = _scrub_url_userinfo(item)
            else:
                masked[key] = _mask_secrets(item)
        return masked
    if isinstance(value, list):
        return [_mask_secrets(item) for item in value]
    if isinstance(value, str) and "://" in value:
        return _scrub_url_userinfo(value)
    return value


def _to_connector_response(connector: ConnectorConfig) -> ConnectorResponse:
    """Convert `ConnectorConfig` ORM model to `ConnectorResponse` with secrets masked."""
    resp = ConnectorResponse.model_validate(connector)
    return resp.model_copy(update={"config_json": _mask_secrets(resp.config_json)})


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if an IP address is non-global, private, loopback, link-local, or reserved."""
    base_check = (
        not ip_obj.is_global
        or ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None and _is_disallowed_ip(ip_obj.ipv4_mapped):
            return True
        if ip_obj.sixtofour is not None and _is_disallowed_ip(ip_obj.sixtofour):
            return True
        if ip_obj.teredo is not None:
            server_ip, client_ip = ip_obj.teredo
            if _is_disallowed_ip(server_ip) or _is_disallowed_ip(client_ip):
                return True
    return base_check


def _is_obfuscated_ip_host(hostname: str) -> bool:
    """Detect integer, hex, or octal IPv4 literal bypasses like 2130706433 or 0x7f.0.0.1."""
    parts = hostname.split(".")
    if len(parts) == 1 and _OBFUSCATED_IP_SEGMENT_RE.match(hostname):
        return True
    # Standard dotted-quad decimal IPs are handled by ipaddress.ip_address;
    # anything with leading-zero octal or 0x hex or < 4 parts is obfuscated.
    return (
        1 <= len(parts) <= 4
        and all(_OBFUSCATED_IP_SEGMENT_RE.match(p) for p in parts)
        and (
            len(parts) != 4
            or any(p.lower().startswith("0x") or (len(p) > 1 and p.startswith("0")) for p in parts)
        )
    )


async def _validate_single_rest_url(
    raw_url: str,
    *,
    fail_on_dns_error: bool = False,
) -> str:
    """Validate a single REST URL against SSRF vectors (schemes, IPs, obfuscation, DNS)."""
    cleaned_url = raw_url.strip()
    parsed = urlparse(cleaned_url)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unsupported URL scheme {parsed.scheme!r}; only http and https are allowed.",
        )

    if parsed.username is not None or parsed.password is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="REST connector URL must not contain embedded userinfo credentials.",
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

    if _is_obfuscated_ip_host(normalized_host):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Disallowed obfuscated IP hostname {hostname!r} for REST connector.",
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
        return cleaned_url

    try:
        addr_info = await asyncio.to_thread(socket.getaddrinfo, normalized_host, None)
    except OSError as exc:
        if fail_on_dns_error:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"DNS resolution failed for REST connector host {hostname!r}.",
            ) from exc
        return cleaned_url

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
    return cleaned_url


async def _validate_rest_connector_url(
    config_json: dict[str, Any],
    *,
    fail_on_dns_error: bool = False,
) -> str:
    """Validate all URL fields in REST connector `config_json` and return the primary URL."""
    found_urls: list[str] = []
    for key in _REST_URL_KEYS:
        if key in config_json and config_json[key] is not None:
            val = config_json[key]
            if not isinstance(val, str) or not val.strip():
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"REST connector config_json[{key!r}] must be a non-empty string.",
                )
            found_urls.append(
                await _validate_single_rest_url(val, fail_on_dns_error=fail_on_dns_error)
            )
    if not found_urls:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="REST connector config_json must include a non-empty 'url'.",
        )
    return found_urls[0]


def _parse_kpi_records_from_rows(
    tenant_id: str,
    rows: list[Any],
) -> list[KPIFactRecord]:
    """Parse and validate inline or fetched KPI dictionaries into `KPIFactRecord`s."""
    facts: list[KPIFactRecord] = []
    for raw in rows:
        if not isinstance(raw, dict):
            raise ValueError("Each KPI record must be a JSON object or CSV row mapping.")
        metric_date_val = raw.get("metric_date")
        if isinstance(metric_date_val, date):
            parsed_date = metric_date_val
        elif isinstance(metric_date_val, str) and metric_date_val.strip():
            parsed_date = date.fromisoformat(metric_date_val.strip()[:10])
        else:
            raise ValueError("KPI record must include a valid ISO metric_date.")
        raw_metric_name = raw.get("metric_name")
        metric_name = raw_metric_name.strip() if isinstance(raw_metric_name, str) else ""
        if not metric_name:
            raise ValueError("KPI record must include metric_name.")
        if "metric_value" not in raw or raw["metric_value"] is None:
            raise ValueError("KPI record must include metric_value.")
        metric_value = float(raw["metric_value"])
        if not math.isfinite(metric_value):
            raise ValueError("KPI metric_value must be a finite number.")
        facts.append(
            KPIFactRecord(
                tenant_id=tenant_id,
                metric_date=parsed_date,
                metric_name=metric_name,
                region=str(raw.get("region") or "na").strip() or "na",
                channel=str(raw.get("channel") or "direct").strip() or "direct",
                segment=str(raw.get("segment") or "enterprise").strip() or "enterprise",
                plan_tier=str(raw.get("plan_tier") or "enterprise").strip() or "enterprise",
                metric_value=metric_value,
            )
        )
    return facts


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
        await _validate_rest_connector_url(payload.config_json)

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
    olap_repo: Annotated[OLAPRepository, Depends(get_olap_repo)],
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
    if not connector.is_enabled:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Connector {connector.name!r} is disabled.",
        )

    records_processed = 0
    sync_status = "success"
    sync_message = f"Connector '{connector.name}' synced successfully."
    cfg = connector.config_json if isinstance(connector.config_json, dict) else {}

    try:
        if connector.connector_type == "rest":
            target_url = await _validate_rest_connector_url(
                cfg,
                fail_on_dns_error=bool(cfg.get("live_fetch")),
            )
            if cfg.get("live_fetch"):
                async with (
                    httpx.AsyncClient(
                        timeout=httpx.Timeout(5.0),
                        follow_redirects=False,
                    ) as client,
                    client.stream("GET", target_url) as resp,
                ):
                    resp.raise_for_status()
                    chunks: list[bytes] = []
                    total_bytes = 0
                    async for chunk in resp.aiter_bytes():
                        total_bytes += len(chunk)
                        if total_bytes > _MAX_REST_PAYLOAD_BYTES:
                            raise HTTPException(
                                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                                detail="REST connector response exceeded 1 MB payload limit.",
                            )
                        chunks.append(chunk)
                    body = json.loads(b"".join(chunks).decode("utf-8"))
                    raw_rows = body.get("records", []) if isinstance(body, dict) else body
                    if isinstance(raw_rows, list) and raw_rows:
                        facts = _parse_kpi_records_from_rows(current_user.tenant_id, raw_rows)
                        await asyncio.to_thread(olap_repo.upsert_kpi_facts, facts)
                        records_processed = len(facts)
            elif isinstance(cfg.get("records"), list) and cfg["records"]:
                facts = _parse_kpi_records_from_rows(current_user.tenant_id, cfg["records"])
                await asyncio.to_thread(olap_repo.upsert_kpi_facts, facts)
                records_processed = len(facts)
        elif connector.connector_type == "csv":
            csv_content = cfg.get("csv_content")
            if isinstance(csv_content, str) and csv_content.strip():
                reader = csv.DictReader(io.StringIO(csv_content))
                facts = _parse_kpi_records_from_rows(current_user.tenant_id, list(reader))
                if facts:
                    await asyncio.to_thread(olap_repo.upsert_kpi_facts, facts)
                    records_processed = len(facts)
            elif isinstance(cfg.get("records"), list) and cfg["records"]:
                facts = _parse_kpi_records_from_rows(current_user.tenant_id, cfg["records"])
                await asyncio.to_thread(olap_repo.upsert_kpi_facts, facts)
                records_processed = len(facts)
    except httpx.HTTPError as exc:
        logger.warning("REST connector '%s' upstream fetch failed: %s", connector.id, exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="REST connector upstream fetch failed.",
        ) from exc
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid connector payload: {exc}",
        ) from exc

    synced_at = datetime.now(UTC)
    connector.last_synced_at = synced_at
    connector.last_sync_status = sync_status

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
            "status": sync_status,
            "records_processed": records_processed,
        },
    )

    session.add(audit_entry)
    await session.commit()

    return ConnectorSyncResponse(
        connector_id=connector.id,
        tenant_id=current_user.tenant_id,
        status=sync_status,
        records_processed=records_processed,
        synced_at=synced_at,
        message=sync_message,
    )
