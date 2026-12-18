"""Cross-module typed event bus with idempotency, append-only AuditLog, and cascades."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.engines.kpi_anomaly import KPIAnomalyEngine, OLAPRepositoryProtocol, SeverityLevel
from app.models.oltp import AuditLog
from app.repositories.olap import AccountSnapshot

logger = logging.getLogger(__name__)

EventType = Literal["guardrail.breached", "anomaly.detected", "churn.risk_spiked"]

_DEFAULT_MARGIN_METRIC = "gross_margin_pct"
_DEFAULT_CHURN_SPIKE_THRESHOLD = 0.5
_DEFAULT_SCAN_LOOKBACK_DAYS = 60


class DomainEvent(BaseModel):
    """Base typed domain event carrying tenant, correlation, and idempotency metadata."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1)
    correlation_id: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class GuardrailBreachedEvent(DomainEvent):
    """Emitted when a pricing proposal or SKU-channel record breaches a guardrail."""

    event_type: Literal["guardrail.breached"] = "guardrail.breached"
    rule_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    channel: str = Field(min_length=1)
    account_id: str | None = None
    proposed_price: float
    cost_floor: float
    projected_margin_pct: float
    min_gross_margin_pct: float
    metric_date: date | None = None
    rationale: str = ""


class AnomalyDetectedEvent(DomainEvent):
    """Emitted when Holt-Winters / rolling KPI scan detects a statistical anomaly."""

    event_type: Literal["anomaly.detected"] = "anomaly.detected"
    anomaly_id: str = Field(min_length=1)
    metric_name: str = Field(min_length=1)
    metric_date: date
    actual: float
    baseline: float
    z_score: float
    severity: SeverityLevel
    channel: str | None = None
    affected_account_ids: list[str] = Field(default_factory=list)


class ChurnRiskSpikedEvent(DomainEvent):
    """Emitted when an account's churn risk spikes in correlation with an anomaly or trigger."""

    event_type: Literal["churn.risk_spiked"] = "churn.risk_spiked"
    account_id: str = Field(min_length=1)
    account_name: str = ""
    previous_probability: float = Field(ge=0.0, le=1.0)
    new_probability: float = Field(ge=0.0, le=1.0)
    expected_save_value: float = Field(ge=0.0)
    top_driver: str | None = None
    trigger_anomaly_id: str | None = None


AnyDomainEvent = GuardrailBreachedEvent | AnomalyDetectedEvent | ChurnRiskSpikedEvent
EventHandler = Callable[[AnyDomainEvent], Awaitable[None]]


class EventPublishResult(BaseModel):
    """Outcome of publishing an event through :class:`CrossModuleEventBus`."""

    model_config = ConfigDict(frozen=True)

    event_type: EventType
    idempotency_key: str
    correlation_id: str
    deduplicated: bool
    audit_log_id: str | None = None
    cascaded_events: list[str] = Field(default_factory=list)


@runtime_checkable
class _AccountReaderProtocol(OLAPRepositoryProtocol, Protocol):
    """Extended OLAP protocol supporting account lookup for churn risk correlation."""

    def get_accounts(self, tenant_id: str) -> list[AccountSnapshot]:
        """Return latest account snapshots for a tenant."""
        ...


def bounded_idempotency_key(*parts: str, prefix: str = "evt", max_length: int = 128) -> str:
    """Join parts into a deterministic key bounded to ``max_length`` chars via SHA-256."""
    candidate = ":".join(parts)
    if len(candidate) <= max_length:
        return candidate
    digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
    return f"{prefix}:{digest}"[:max_length]


def _bounded_child_key(parent_key: str, suffix: str) -> str:
    """Build a deterministic key bounded to `AuditLog.idempotency_key` (<=128 chars)."""
    return bounded_idempotency_key(parent_key, suffix, prefix="evt", max_length=128)


def _event_audit_fields(event: AnyDomainEvent) -> tuple[str, str, str, str, str]:
    """Map a typed domain event to ``(module, severity, entity_type, entity_id, rationale)``."""
    if isinstance(event, GuardrailBreachedEvent):
        rationale = event.rationale or (
            f"Pricing guardrail breach on SKU {event.sku_id} ({event.channel}): "
            f"projected margin {event.projected_margin_pct:.2f}% < "
            f"min {event.min_gross_margin_pct:.2f}%."
        )
        return ("pricing", "warning", "guardrail_rule", event.rule_id, rationale)

    if isinstance(event, AnomalyDetectedEvent):
        sev = event.severity if event.severity in {"warning", "critical"} else "info"
        rationale = (
            f"KPI anomaly on {event.metric_name} ({event.metric_date.isoformat()}): "
            f"actual={event.actual:.2f}, baseline={event.baseline:.2f}, z={event.z_score:.2f}."
        )
        return ("kpis", sev, "kpi_anomaly", event.anomaly_id, rationale)

    rationale = (
        f"Churn risk spiked for account {event.account_id}: "
        f"{event.previous_probability:.2f} -> {event.new_probability:.2f} "
        f"(ESV={event.expected_save_value:.2f})."
    )
    return ("churn", "critical", "account", event.account_id, rationale)


class CrossModuleEventBus:
    """Async cross-module event bus with idempotent AuditLog persistence and cascades."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        olap_repo: _AccountReaderProtocol | None = None,
        kpi_engine: KPIAnomalyEngine | None = None,
        churn_risk_threshold: float = _DEFAULT_CHURN_SPIKE_THRESHOLD,
        lookback_days: int = _DEFAULT_SCAN_LOOKBACK_DAYS,
    ) -> None:
        if not 0.0 <= churn_risk_threshold <= 1.0:
            raise ValueError("churn_risk_threshold must be between 0.0 and 1.0")
        if lookback_days < 7:
            raise ValueError("lookback_days must be at least 7")

        self._session = session
        self._olap_repo = olap_repo
        self._kpi_engine = kpi_engine or (
            KPIAnomalyEngine(olap_repo=olap_repo) if olap_repo is not None else None
        )
        self._churn_risk_threshold = churn_risk_threshold
        self._lookback_days = lookback_days
        self._subscribers: dict[EventType, list[EventHandler]] = {}

    def subscribe(self, event_type: EventType, handler: EventHandler) -> None:
        """Register an async subscriber callback for ``event_type``."""
        self._subscribers.setdefault(event_type, []).append(handler)

    async def _is_duplicate(self, tenant_id: str, idempotency_key: str) -> bool:
        stmt = (
            select(AuditLog.id)
            .where(
                AuditLog.tenant_id == tenant_id,
                AuditLog.idempotency_key == idempotency_key,
            )
            .limit(1)
        )
        existing_id = (await self._session.execute(stmt)).scalar_one_or_none()
        return existing_id is not None

    async def _append_audit_log(
        self,
        event: AnyDomainEvent,
        *,
        actor_id: str | None,
        actor_email: str | None,
        actor_role: str | None,
    ) -> AuditLog:
        module, severity, entity_type, entity_id, rationale = _event_audit_fields(event)
        entry = AuditLog(
            tenant_id=event.tenant_id,
            actor_id=actor_id,
            actor_email=actor_email,
            actor_role=actor_role,
            module=module,
            action=event.event_type,
            severity=severity,
            entity_type=entity_type,
            entity_id=entity_id,
            rationale=rationale,
            correlation_id=event.correlation_id,
            idempotency_key=event.idempotency_key,
            metadata_json=event.model_dump(mode="json"),
        )
        self._session.add(entry)
        await self._session.flush()
        return entry

    async def _notify_subscribers(self, event: AnyDomainEvent) -> None:
        handlers = self._subscribers.get(event.event_type, ())
        for handler in handlers:
            await handler(event)

    async def _cascade_guardrail_breach(
        self,
        event: GuardrailBreachedEvent,
        *,
        actor_id: str | None,
        actor_email: str | None,
        actor_role: str | None,
    ) -> list[str]:
        if self._olap_repo is None or self._kpi_engine is None:
            return []

        end_date = event.metric_date or date.today()
        start_date = end_date - timedelta(days=self._lookback_days)
        report = await asyncio.to_thread(
            self._kpi_engine.detect_from_repository,
            tenant_id=event.tenant_id,
            metric_name=_DEFAULT_MARGIN_METRIC,
            start_date=start_date,
            end_date=end_date,
            dimension_filters={"channel": event.channel},
            olap_repo=self._olap_repo,
        )

        # Look for a recent margin drop (negative residual within last 7 days of end_date).
        recent_cutoff = end_date - timedelta(days=7)
        margin_drops = [
            pt for pt in report.anomalies if pt.residual < 0.0 and pt.metric_date >= recent_cutoff
        ]
        if not margin_drops:
            return []

        latest_drop = margin_drops[-1]
        affected_accounts = [event.account_id] if event.account_id else []
        anomaly_id = f"anom-{_DEFAULT_MARGIN_METRIC}-{event.channel}-{latest_drop.metric_date}"
        anomaly_event = AnomalyDetectedEvent(
            tenant_id=event.tenant_id,
            correlation_id=event.correlation_id,
            idempotency_key=_bounded_child_key(
                event.idempotency_key,
                f"anomaly:{_DEFAULT_MARGIN_METRIC}:{latest_drop.metric_date.isoformat()}",
            ),
            anomaly_id=anomaly_id,
            metric_name=_DEFAULT_MARGIN_METRIC,
            metric_date=latest_drop.metric_date,
            actual=latest_drop.actual,
            baseline=latest_drop.baseline,
            z_score=latest_drop.z_score,
            severity=latest_drop.severity,
            channel=event.channel,
            affected_account_ids=affected_accounts,
        )
        child_result = await self.publish(
            anomaly_event,
            actor_id=actor_id,
            actor_email=actor_email,
            actor_role=actor_role,
        )
        emitted: list[str] = []
        if not child_result.deduplicated:
            emitted.append(anomaly_event.event_type)
        emitted.extend(child_result.cascaded_events)
        return emitted

    async def _cascade_anomaly_detected(
        self,
        event: AnomalyDetectedEvent,
        *,
        actor_id: str | None,
        actor_email: str | None,
        actor_role: str | None,
    ) -> list[str]:
        if self._olap_repo is None:
            return []

        accounts = await asyncio.to_thread(self._olap_repo.get_accounts, event.tenant_id)
        if not accounts:
            return []

        affected_set = set(event.affected_account_ids)
        correlated: list[AccountSnapshot] = []
        for acct in accounts:
            if acct.churn_probability < self._churn_risk_threshold:
                continue
            if affected_set and acct.account_id not in affected_set:
                continue
            if event.channel is not None and acct.channel != event.channel:
                continue
            correlated.append(acct)

        emitted: list[str] = []
        for acct in correlated[:5]:
            spike_event = ChurnRiskSpikedEvent(
                tenant_id=event.tenant_id,
                correlation_id=event.correlation_id,
                idempotency_key=_bounded_child_key(
                    event.idempotency_key, f"churn:{acct.account_id}"
                ),
                account_id=acct.account_id,
                account_name=acct.account_name,
                previous_probability=acct.churn_probability,
                new_probability=acct.churn_probability,
                expected_save_value=acct.expected_save_value,
                top_driver=acct.top_driver,
                trigger_anomaly_id=event.anomaly_id,
            )
            child_result = await self.publish(
                spike_event,
                actor_id=actor_id,
                actor_email=actor_email,
                actor_role=actor_role,
            )
            if not child_result.deduplicated:
                emitted.append(spike_event.event_type)
        return emitted

    async def publish(
        self,
        event: AnyDomainEvent,
        *,
        actor_id: str | None = None,
        actor_email: str | None = None,
        actor_role: str | None = None,
    ) -> EventPublishResult:
        """Publish an event idempotently, append to AuditLog, and run cross-module cascades."""
        if await self._is_duplicate(event.tenant_id, event.idempotency_key):
            logger.debug(
                "Deduplicated event %s with idempotency_key=%s",
                event.event_type,
                event.idempotency_key,
            )
            return EventPublishResult(
                event_type=event.event_type,
                idempotency_key=event.idempotency_key,
                correlation_id=event.correlation_id,
                deduplicated=True,
                audit_log_id=None,
                cascaded_events=[],
            )

        try:
            async with self._session.begin_nested():
                audit_entry = await self._append_audit_log(
                    event,
                    actor_id=actor_id,
                    actor_email=actor_email,
                    actor_role=actor_role,
                )
        except IntegrityError:
            logger.debug(
                "Concurrent duplicate event %s with idempotency_key=%s",
                event.event_type,
                event.idempotency_key,
            )
            return EventPublishResult(
                event_type=event.event_type,
                idempotency_key=event.idempotency_key,
                correlation_id=event.correlation_id,
                deduplicated=True,
                audit_log_id=None,
                cascaded_events=[],
            )
        await self._notify_subscribers(event)

        cascaded: list[str] = []
        if isinstance(event, GuardrailBreachedEvent):
            cascaded = await self._cascade_guardrail_breach(
                event,
                actor_id=actor_id,
                actor_email=actor_email,
                actor_role=actor_role,
            )
        elif isinstance(event, AnomalyDetectedEvent):
            cascaded = await self._cascade_anomaly_detected(
                event,
                actor_id=actor_id,
                actor_email=actor_email,
                actor_role=actor_role,
            )

        return EventPublishResult(
            event_type=event.event_type,
            idempotency_key=event.idempotency_key,
            correlation_id=event.correlation_id,
            deduplicated=False,
            audit_log_id=audit_entry.id,
            cascaded_events=cascaded,
        )


__all__ = [
    "AnomalyDetectedEvent",
    "AnyDomainEvent",
    "ChurnRiskSpikedEvent",
    "CrossModuleEventBus",
    "DomainEvent",
    "EventHandler",
    "EventPublishResult",
    "EventType",
    "GuardrailBreachedEvent",
    "bounded_idempotency_key",
]
