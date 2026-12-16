"""Pydantic v2 API request and response contracts for all domain routers and auth."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.security import Role
from app.engines.churn_decision import ChurnExplanation, CounterfactualRecourse
from app.engines.kpi_anomaly import AnomalyPoint, DetectionMethod, ParetoContributor

# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class LoginRequest(BaseModel):
    """Email and password login payload."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=512)
    tenant_id: str | None = Field(default=None, min_length=1, max_length=36)


class UserProfileResponse(BaseModel):
    """Authenticated user profile returned by `/api/auth/me` and login."""

    model_config = ConfigDict(from_attributes=True)

    user_id: str
    tenant_id: str
    email: str
    full_name: str
    role: Role
    is_active: bool = True


class TokenResponse(BaseModel):
    """JWT access token response payload."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(gt=0)
    user: UserProfileResponse


# ---------------------------------------------------------------------------
# Executive Overview
# ---------------------------------------------------------------------------


class OverviewKPIStrip(BaseModel):
    """Executive KPI strip aggregating OLAP metrics and active critical anomalies."""

    net_revenue_retention: float
    gross_margin_pct: float
    active_critical_anomalies: int = Field(ge=0)
    expected_save_value_at_risk: float = Field(ge=0.0)
    total_arr: float = Field(default=0.0, ge=0.0)
    total_accounts: int = Field(default=0, ge=0)
    at_risk_accounts: int = Field(default=0, ge=0)
    floor_breach_count: int = Field(default=0, ge=0)


class IncidentFeedItem(BaseModel):
    """Recent cross-module incident or decision record sourced from `audit_log`."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    module: str
    action: str
    severity: str
    entity_type: str
    entity_id: str
    rationale: str | None = None
    actor_email: str | None = None
    actor_role: str | None = None
    correlation_id: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class OverviewResponse(BaseModel):
    """Executive overview payload combining KPI strip and incident feed."""

    tenant_id: str
    start_date: date
    end_date: date
    kpis: OverviewKPIStrip
    incidents: list[IncidentFeedItem]


# ---------------------------------------------------------------------------
# KPI Anomaly & Dimensional Pareto Drill-down
# ---------------------------------------------------------------------------


class KPISeriesResponse(BaseModel):
    """KPI time-series with Holt-Winters baseline corridor and detected anomalies."""

    tenant_id: str
    metric_name: str
    start_date: date
    end_date: date
    z_threshold: float = Field(gt=0.0)
    method: DetectionMethod
    points: list[AnomalyPoint]
    anomalies: list[AnomalyPoint]


class KPIDrilldownResponse(BaseModel):
    """Dimensional Pareto contributor ranking for an anomalous KPI date."""

    tenant_id: str
    metric_name: str
    dimension: str
    target_date: date
    baseline_start: date
    baseline_end: date
    contributors: list[ParetoContributor]


class InvestigationCreateRequest(BaseModel):
    """Request payload to open a KPI anomaly investigation."""

    model_config = ConfigDict(extra="forbid")

    anomaly_id: str = Field(min_length=1, max_length=128)
    kpi_name: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=255)
    summary: str | None = None
    severity: Literal["info", "warning", "low", "medium", "high", "critical"] = "medium"
    dimension_slice: dict[str, Any] = Field(default_factory=dict)
    affected_account_ids: list[str] = Field(default_factory=list)
    affected_sku_ids: list[str] = Field(default_factory=list)
    assigned_to: str | None = Field(default=None, max_length=36)
    rationale: str | None = None
    correlation_id: str | None = Field(default=None, max_length=64)


class InvestigationResponse(BaseModel):
    """Persisted KPI anomaly investigation record."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    anomaly_id: str
    kpi_name: str
    title: str
    summary: str | None = None
    severity: str
    status: str
    dimension_slice: dict[str, Any] = Field(default_factory=dict)
    affected_account_ids: list[str] = Field(default_factory=list)
    affected_sku_ids: list[str] = Field(default_factory=list)
    created_by: str | None = None
    assigned_to: str | None = None
    correlation_id: str | None = None
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Churn & Retention Save Queue
# ---------------------------------------------------------------------------


class ChurnQueueItem(BaseModel):
    """Account entry in the Expected Save Value (ESV) prioritized churn queue."""

    tenant_id: str
    account_id: str
    account_name: str
    arr: float = Field(ge=0.0)
    churn_probability: float = Field(ge=0.0, le=1.0)
    saveability: float = Field(ge=0.0, le=1.0)
    expected_save_value: float = Field(ge=0.0)
    region: str | None = None
    channel: str | None = None
    segment: str | None = None
    plan_tier: str | None = None
    top_driver: str | None = None
    model_version: str | None = None


class ChurnQueueResponse(BaseModel):
    """Prioritized churn save queue response."""

    tenant_id: str
    total_count: int = Field(ge=0)
    total_expected_save_value: float = Field(ge=0.0)
    items: list[ChurnQueueItem]


class ChurnDetailResponse(BaseModel):
    """Account-level churn detail combining TreeSHAP explanation and counterfactual recourse."""

    account: ChurnQueueItem
    explanation: ChurnExplanation | None = None
    recourse: CounterfactualRecourse | None = None


class InterventionCreateRequest(BaseModel):
    """Request payload to assign a customer success retention playbook."""

    model_config = ConfigDict(extra="forbid")

    account_id: str = Field(min_length=1, max_length=128)
    playbook_name: str = Field(min_length=1, max_length=255)
    assigned_to: str | None = Field(default=None, max_length=36)
    expected_save_value: float = Field(default=0.0, ge=0.0)
    churn_probability: float = Field(default=0.0, ge=0.0, le=1.0)
    recommended_actions: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = None
    rationale: str | None = None
    correlation_id: str | None = Field(default=None, max_length=64)


class InterventionResponse(BaseModel):
    """Persisted customer success intervention record."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    account_id: str
    assigned_to: str | None = None
    created_by: str | None = None
    playbook_name: str
    status: str
    expected_save_value: float
    churn_probability: float
    recommended_actions: dict[str, Any] = Field(default_factory=dict)
    outcome: str | None = None
    notes: str | None = None
    correlation_id: str | None = None
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Pricing & Margin Guardrails
# ---------------------------------------------------------------------------


class GuardrailRuleResponse(BaseModel):
    """Pricing and margin defense guardrail rule."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    name: str
    description: str | None = None
    channel: str
    segment: str
    plan_tier: str
    min_gross_margin_pct: float
    max_discount_pct: float
    cost_floor: float
    requires_approval: bool
    is_active: bool
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime


class DiscountSimulateRequest(BaseModel):
    """What-if discount simulation input payload."""

    model_config = ConfigDict(extra="forbid")

    sku_id: str | None = Field(default=None, max_length=128)
    channel: str | None = Field(default=None, max_length=64)
    rule_id: str | None = Field(default=None, max_length=36)
    list_price: float = Field(gt=0.0)
    unit_cost: float = Field(ge=0.0)
    channel_fee_pct: float = Field(ge=0.0, le=100.0)
    fulfillment_cost: float = Field(default=0.0, ge=0.0)
    current_discount_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    proposed_discount_pct: float = Field(ge=0.0, le=100.0)
    baseline_churn_probability: float | None = Field(default=None, ge=0.0, le=1.0)


class DiscountSimulateResponse(BaseModel):
    """What-if discount simulation output projecting margin, floor, and churn impact."""

    current_discount_pct: float
    proposed_discount_pct: float
    current_net_price: float
    projected_net_price: float
    cost_floor: float
    current_gross_margin_pct: float
    projected_gross_margin_pct: float
    floor_breached: bool
    margin_breached: bool
    discount_breached: bool
    estimated_churn_delta: float
    requires_approval: bool
    rule_id: str | None = None


class OverrideCreateRequest(BaseModel):
    """Request payload to submit a pricing override for approval."""

    model_config = ConfigDict(extra="forbid")

    account_id: str = Field(min_length=1, max_length=128)
    sku_id: str | None = Field(default=None, max_length=128)
    rule_id: str | None = Field(default=None, max_length=36)
    current_price: float = Field(gt=0.0)
    proposed_price: float = Field(ge=0.0)
    cost_floor: float = Field(ge=0.0)
    projected_margin_pct: float
    rationale: str = Field(min_length=1)
    correlation_id: str | None = Field(default=None, max_length=64)


class ApprovalDecisionRequest(BaseModel):
    """Admin decision payload to approve or reject a pricing override request."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected"]
    review_note: str = Field(min_length=1)
    correlation_id: str | None = Field(default=None, max_length=64)


class ApprovalRequestResponse(BaseModel):
    """Pricing override approval queue item."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    rule_id: str | None = None
    account_id: str
    sku_id: str | None = None
    requested_by: str | None = None
    reviewed_by: str | None = None
    status: str
    current_price: float
    proposed_price: float
    cost_floor: float
    projected_margin_pct: float
    rationale: str
    review_note: str | None = None
    correlation_id: str | None = None
    reviewed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Audit Log
# ---------------------------------------------------------------------------


class AuditLogEntryResponse(BaseModel):
    """Immutable append-only audit log entry."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    actor_id: str | None = None
    actor_email: str | None = None
    actor_role: str | None = None
    module: str
    action: str
    severity: str
    entity_type: str
    entity_id: str
    rationale: str | None = None
    correlation_id: str | None = None
    idempotency_key: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class AuditLogListResponse(BaseModel):
    """Paginated/filtered audit log list response."""

    tenant_id: str
    total_count: int = Field(ge=0)
    items: list[AuditLogEntryResponse]


# ---------------------------------------------------------------------------
# Connectors & Settings
# ---------------------------------------------------------------------------


class ConnectorCreateRequest(BaseModel):
    """Request payload to register a tenant-scoped data connector."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    connector_type: Literal["csv", "postgres", "rest"]
    config_json: dict[str, Any] = Field(default_factory=dict)
    refresh_schedule: str = Field(default="0 * * * *", min_length=1, max_length=64)
    is_enabled: bool = True


class ConnectorResponse(BaseModel):
    """Persisted external data connector configuration."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    name: str
    connector_type: str
    config_json: dict[str, Any] = Field(default_factory=dict)
    refresh_schedule: str
    is_enabled: bool
    last_sync_status: str | None = None
    last_synced_at: datetime | None = None
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime


class ConnectorSyncResponse(BaseModel):
    """Result of triggering an on-demand connector sync."""

    connector_id: str
    tenant_id: str
    status: str
    records_processed: int = Field(default=0, ge=0)
    synced_at: datetime
    message: str = ""
