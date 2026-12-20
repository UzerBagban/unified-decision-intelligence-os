import type {
  AllowedDimension,
  AnomalyPoint,
  ApprovalDecisionRequest,
  ApprovalRequestResponse,
  AuditLogEntryResponse,
  AuditLogListResponse,
  ChurnDetailResponse,
  ChurnExplanation,
  ChurnFeatureVector,
  ChurnQueueItem,
  ChurnQueueResponse,
  ConnectorCreateRequest,
  ConnectorResponse,
  ConnectorSyncResponse,
  CounterfactualRecourse,
  DetectionMethod,
  DiscountSimulateRequest,
  DiscountSimulateResponse,
  FeatureAttribution,
  GuardrailRuleCreateRequest,
  GuardrailRuleResponse,
  GuardrailRuleUpdateRequest,
  IncidentFeedItem,
  InterventionCreateRequest,
  InterventionResponse,
  InvestigationCreateRequest,
  InvestigationResponse,
  JsonObject,
  KPIDrilldownResponse,
  KPISeriesResponse,
  LoginRequest,
  OverrideCreateRequest,
  OverviewKPIStrip,
  OverviewResponse,
  ParetoContributor,
  RecourseAction,
  Role,
  SeverityLevel,
  TokenResponse,
  UserCreateRequest,
  UserListResponse,
  UserProfileResponse,
  UserUpdateRequest,
} from './types';

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly payload?: unknown;

  constructor(status: number, detail: string, payload?: unknown) {
    super(detail);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
    this.payload = payload;
  }
}

let authToken: string | null = null;
const API_BASE_URL = '';

export function setApiToken(token: string | null): void {
  authToken = token;
}

export function getApiToken(): string | null {
  return authToken;
}

// ---------------------------------------------------------------------------
// Runtime validation helpers (no unvalidated `as` casts across API boundary)
// ---------------------------------------------------------------------------

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function expectRecord(value: unknown, context: string): Record<string, unknown> {
  if (!isRecord(value)) {
    throw new ApiError(500, `Invalid API response shape: expected object for ${context}`);
  }
  return value;
}

function expectString(value: unknown, field: string): string {
  if (typeof value !== 'string') {
    throw new ApiError(500, `Invalid API response field "${field}": expected string`);
  }
  return value;
}

function expectNullableString(value: unknown, field: string): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  return expectString(value, field);
}

function expectNumber(value: unknown, field: string): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new ApiError(500, `Invalid API response field "${field}": expected finite number`);
  }
  return value;
}

function expectBoolean(value: unknown, field: string): boolean {
  if (typeof value !== 'boolean') {
    throw new ApiError(500, `Invalid API response field "${field}": expected boolean`);
  }
  return value;
}

function expectJsonObject(value: unknown, field: string): JsonObject {
  if (value === null || value === undefined) {
    return {};
  }
  return expectRecord(value, field);
}

function expectStringArray(value: unknown, field: string): string[] {
  if (value === null || value === undefined) {
    return [];
  }
  if (!Array.isArray(value)) {
    throw new ApiError(500, `Invalid API response field "${field}": expected array`);
  }
  return value.map((item, idx) => expectString(item, `${field}[${idx}]`));
}

function expectArray<T>(
  value: unknown,
  field: string,
  mapper: (item: unknown, index: number) => T,
): T[] {
  if (!Array.isArray(value)) {
    throw new ApiError(500, `Invalid API response field "${field}": expected array`);
  }
  return value.map((item, index) => mapper(item, index));
}

function expectRole(value: unknown, field: string): Role {
  const str = expectString(value, field);
  if (str === 'Viewer' || str === 'Analyst' || str === 'CSM' || str === 'Admin') {
    return str;
  }
  throw new ApiError(500, `Invalid role "${str}" in "${field}"`);
}

function expectSeverityLevel(value: unknown, field: string): SeverityLevel {
  const str = expectString(value, field);
  if (str === 'normal' || str === 'warning' || str === 'critical') {
    return str;
  }
  throw new ApiError(500, `Invalid severity "${str}" in "${field}"`);
}

function expectDetectionMethod(value: unknown, field: string): DetectionMethod {
  const str = expectString(value, field);
  if (str === 'holt_winters' || str === 'rolling_fallback') {
    return str;
  }
  throw new ApiError(500, `Invalid detection method "${str}" in "${field}"`);
}

// ---------------------------------------------------------------------------
// Response parsers
// ---------------------------------------------------------------------------

function parseUserProfile(raw: unknown): UserProfileResponse {
  const obj = expectRecord(raw, 'UserProfileResponse');
  return {
    user_id: expectString(obj.user_id, 'user_id'),
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    email: expectString(obj.email, 'email'),
    full_name: expectString(obj.full_name, 'full_name'),
    role: expectRole(obj.role, 'role'),
    is_active: obj.is_active === undefined ? true : expectBoolean(obj.is_active, 'is_active'),
  };
}

function parseUserListResponse(raw: unknown): UserListResponse {
  const obj = expectRecord(raw, 'UserListResponse');
  return {
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    items: expectArray(obj.items, 'items', parseUserProfile),
  };
}

function parseTokenResponse(raw: unknown): TokenResponse {
  const obj = expectRecord(raw, 'TokenResponse');
  const tokenType = expectString(obj.token_type, 'token_type');
  if (tokenType !== 'bearer') {
    throw new ApiError(500, `Invalid token_type "${tokenType}"`);
  }
  return {
    access_token: expectString(obj.access_token, 'access_token'),
    token_type: 'bearer',
    expires_in: expectNumber(obj.expires_in, 'expires_in'),
    user: parseUserProfile(obj.user),
  };
}

function parseOverviewKPIStrip(raw: unknown): OverviewKPIStrip {
  const obj = expectRecord(raw, 'OverviewKPIStrip');
  return {
    net_revenue_retention: expectNumber(obj.net_revenue_retention, 'net_revenue_retention'),
    gross_margin_pct: expectNumber(obj.gross_margin_pct, 'gross_margin_pct'),
    active_critical_anomalies: expectNumber(
      obj.active_critical_anomalies,
      'active_critical_anomalies',
    ),
    expected_save_value_at_risk: expectNumber(
      obj.expected_save_value_at_risk,
      'expected_save_value_at_risk',
    ),
    total_arr: expectNumber(obj.total_arr, 'total_arr'),
    total_accounts: expectNumber(obj.total_accounts, 'total_accounts'),
    at_risk_accounts: expectNumber(obj.at_risk_accounts, 'at_risk_accounts'),
    floor_breach_count: expectNumber(obj.floor_breach_count, 'floor_breach_count'),
  };
}

function parseIncidentFeedItem(raw: unknown): IncidentFeedItem {
  const obj = expectRecord(raw, 'IncidentFeedItem');
  return {
    id: expectString(obj.id, 'id'),
    module: expectString(obj.module, 'module'),
    action: expectString(obj.action, 'action'),
    severity: expectString(obj.severity, 'severity'),
    entity_type: expectString(obj.entity_type, 'entity_type'),
    entity_id: expectString(obj.entity_id, 'entity_id'),
    rationale: expectNullableString(obj.rationale, 'rationale'),
    actor_email: expectNullableString(obj.actor_email, 'actor_email'),
    actor_role: expectNullableString(obj.actor_role, 'actor_role'),
    correlation_id: expectNullableString(obj.correlation_id, 'correlation_id'),
    metadata_json: expectJsonObject(obj.metadata_json, 'metadata_json'),
    created_at: expectString(obj.created_at, 'created_at'),
  };
}

function parseOverviewResponse(raw: unknown): OverviewResponse {
  const obj = expectRecord(raw, 'OverviewResponse');
  return {
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    start_date: expectString(obj.start_date, 'start_date'),
    end_date: expectString(obj.end_date, 'end_date'),
    kpis: parseOverviewKPIStrip(obj.kpis),
    incidents: expectArray(obj.incidents, 'incidents', parseIncidentFeedItem),
  };
}

function parseAnomalyPoint(raw: unknown): AnomalyPoint {
  const obj = expectRecord(raw, 'AnomalyPoint');
  return {
    metric_date: expectString(obj.metric_date, 'metric_date'),
    actual: expectNumber(obj.actual, 'actual'),
    baseline: expectNumber(obj.baseline, 'baseline'),
    lower_bound: expectNumber(obj.lower_bound, 'lower_bound'),
    upper_bound: expectNumber(obj.upper_bound, 'upper_bound'),
    residual: expectNumber(obj.residual, 'residual'),
    z_score: expectNumber(obj.z_score, 'z_score'),
    is_anomaly: expectBoolean(obj.is_anomaly, 'is_anomaly'),
    severity: expectSeverityLevel(obj.severity, 'severity'),
  };
}

function parseParetoContributor(raw: unknown): ParetoContributor {
  const obj = expectRecord(raw, 'ParetoContributor');
  return {
    dimension: expectString(obj.dimension, 'dimension'),
    dimension_value: expectString(obj.dimension_value, 'dimension_value'),
    current_value: expectNumber(obj.current_value, 'current_value'),
    baseline_value: expectNumber(obj.baseline_value, 'baseline_value'),
    delta: expectNumber(obj.delta, 'delta'),
    delta_pct: expectNumber(obj.delta_pct, 'delta_pct'),
    contribution_pct: expectNumber(obj.contribution_pct, 'contribution_pct'),
    cumulative_pct: expectNumber(obj.cumulative_pct, 'cumulative_pct'),
  };
}

function parseKPISeriesResponse(raw: unknown): KPISeriesResponse {
  const obj = expectRecord(raw, 'KPISeriesResponse');
  return {
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    metric_name: expectString(obj.metric_name, 'metric_name'),
    start_date: expectString(obj.start_date, 'start_date'),
    end_date: expectString(obj.end_date, 'end_date'),
    z_threshold: expectNumber(obj.z_threshold, 'z_threshold'),
    method: expectDetectionMethod(obj.method, 'method'),
    points: expectArray(obj.points, 'points', parseAnomalyPoint),
    anomalies: expectArray(obj.anomalies, 'anomalies', parseAnomalyPoint),
  };
}

function parseKPIDrilldownResponse(raw: unknown): KPIDrilldownResponse {
  const obj = expectRecord(raw, 'KPIDrilldownResponse');
  return {
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    metric_name: expectString(obj.metric_name, 'metric_name'),
    dimension: expectString(obj.dimension, 'dimension'),
    target_date: expectString(obj.target_date, 'target_date'),
    baseline_start: expectString(obj.baseline_start, 'baseline_start'),
    baseline_end: expectString(obj.baseline_end, 'baseline_end'),
    contributors: expectArray(obj.contributors, 'contributors', parseParetoContributor),
  };
}

function parseInvestigationResponse(raw: unknown): InvestigationResponse {
  const obj = expectRecord(raw, 'InvestigationResponse');
  return {
    id: expectString(obj.id, 'id'),
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    anomaly_id: expectString(obj.anomaly_id, 'anomaly_id'),
    kpi_name: expectString(obj.kpi_name, 'kpi_name'),
    title: expectString(obj.title, 'title'),
    summary: expectNullableString(obj.summary, 'summary'),
    severity: expectString(obj.severity, 'severity'),
    status: expectString(obj.status, 'status'),
    dimension_slice: expectJsonObject(obj.dimension_slice, 'dimension_slice'),
    affected_account_ids: expectStringArray(obj.affected_account_ids, 'affected_account_ids'),
    affected_sku_ids: expectStringArray(obj.affected_sku_ids, 'affected_sku_ids'),
    created_by: expectNullableString(obj.created_by, 'created_by'),
    assigned_to: expectNullableString(obj.assigned_to, 'assigned_to'),
    correlation_id: expectNullableString(obj.correlation_id, 'correlation_id'),
    created_at: expectString(obj.created_at, 'created_at'),
    updated_at: expectString(obj.updated_at, 'updated_at'),
  };
}

function parseChurnQueueItem(raw: unknown): ChurnQueueItem {
  const obj = expectRecord(raw, 'ChurnQueueItem');
  return {
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    account_id: expectString(obj.account_id, 'account_id'),
    account_name: expectString(obj.account_name, 'account_name'),
    arr: expectNumber(obj.arr, 'arr'),
    churn_probability: expectNumber(obj.churn_probability, 'churn_probability'),
    saveability: expectNumber(obj.saveability, 'saveability'),
    expected_save_value: expectNumber(obj.expected_save_value, 'expected_save_value'),
    region: expectNullableString(obj.region, 'region'),
    channel: expectNullableString(obj.channel, 'channel'),
    segment: expectNullableString(obj.segment, 'segment'),
    plan_tier: expectNullableString(obj.plan_tier, 'plan_tier'),
    top_driver: expectNullableString(obj.top_driver, 'top_driver'),
    model_version: expectNullableString(obj.model_version, 'model_version'),
  };
}

function parseChurnQueueResponse(raw: unknown): ChurnQueueResponse {
  const obj = expectRecord(raw, 'ChurnQueueResponse');
  return {
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    total_count: expectNumber(obj.total_count, 'total_count'),
    total_expected_save_value: expectNumber(
      obj.total_expected_save_value,
      'total_expected_save_value',
    ),
    items: expectArray(obj.items, 'items', parseChurnQueueItem),
  };
}

function parseFeatureAttribution(raw: unknown): FeatureAttribution {
  const obj = expectRecord(raw, 'FeatureAttribution');
  const rawVal = obj.value;
  if (typeof rawVal !== 'string' && typeof rawVal !== 'number') {
    throw new ApiError(500, 'Invalid FeatureAttribution.value: expected string or number');
  }
  const dir = expectString(obj.direction, 'direction');
  if (dir !== 'increases_risk' && dir !== 'decreases_risk' && dir !== 'neutral') {
    throw new ApiError(500, `Invalid attribution direction "${dir}"`);
  }
  return {
    feature: expectString(obj.feature, 'feature'),
    value: rawVal,
    shap_value: expectNumber(obj.shap_value, 'shap_value'),
    direction: dir,
    is_actionable: expectBoolean(obj.is_actionable, 'is_actionable'),
  };
}

function parseChurnExplanation(raw: unknown): ChurnExplanation {
  const obj = expectRecord(raw, 'ChurnExplanation');
  return {
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    account_id: expectString(obj.account_id, 'account_id'),
    model_version: expectString(obj.model_version, 'model_version'),
    base_value: expectNumber(obj.base_value, 'base_value'),
    churn_probability: expectNumber(obj.churn_probability, 'churn_probability'),
    attributions: expectArray(obj.attributions, 'attributions', parseFeatureAttribution),
    top_positive_drivers: expectArray(
      obj.top_positive_drivers,
      'top_positive_drivers',
      parseFeatureAttribution,
    ),
    top_negative_drivers: expectArray(
      obj.top_negative_drivers,
      'top_negative_drivers',
      parseFeatureAttribution,
    ),
    cache_hit: obj.cache_hit === undefined ? false : expectBoolean(obj.cache_hit, 'cache_hit'),
  };
}

function parseChurnFeatureVector(raw: unknown): ChurnFeatureVector {
  const obj = expectRecord(raw, 'ChurnFeatureVector');
  return {
    industry: expectString(obj.industry, 'industry'),
    company_size: expectString(obj.company_size, 'company_size'),
    region: expectString(obj.region, 'region'),
    tenure_months: expectNumber(obj.tenure_months, 'tenure_months'),
    support_response_hrs: expectNumber(obj.support_response_hrs, 'support_response_hrs'),
    onboarding_completion_pct: expectNumber(
      obj.onboarding_completion_pct,
      'onboarding_completion_pct',
    ),
    seat_utilization_pct: expectNumber(obj.seat_utilization_pct, 'seat_utilization_pct'),
    discount_pct: expectNumber(obj.discount_pct, 'discount_pct'),
  };
}

function parseRecourseAction(raw: unknown): RecourseAction {
  const obj = expectRecord(raw, 'RecourseAction');
  return {
    feature: expectString(obj.feature, 'feature'),
    current_value: expectNumber(obj.current_value, 'current_value'),
    recommended_value: expectNumber(obj.recommended_value, 'recommended_value'),
    delta: expectNumber(obj.delta, 'delta'),
    normalized_effort: expectNumber(obj.normalized_effort, 'normalized_effort'),
    action_summary: expectString(obj.action_summary, 'action_summary'),
  };
}

function parseCounterfactualRecourse(raw: unknown): CounterfactualRecourse {
  const obj = expectRecord(raw, 'CounterfactualRecourse');
  return {
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    account_id: expectString(obj.account_id, 'account_id'),
    model_version: expectString(obj.model_version, 'model_version'),
    original_prob: expectNumber(obj.original_prob, 'original_prob'),
    projected_prob: expectNumber(obj.projected_prob, 'projected_prob'),
    target_prob: expectNumber(obj.target_prob, 'target_prob'),
    target_reached: expectBoolean(obj.target_reached, 'target_reached'),
    expected_save_value_gain: expectNumber(
      obj.expected_save_value_gain,
      'expected_save_value_gain',
    ),
    total_effort: expectNumber(obj.total_effort, 'total_effort'),
    recommended_actions: expectArray(
      obj.recommended_actions,
      'recommended_actions',
      parseRecourseAction,
    ),
    original_features: parseChurnFeatureVector(obj.original_features),
    counterfactual_features: parseChurnFeatureVector(obj.counterfactual_features),
    locked_features_preserved:
      obj.locked_features_preserved === undefined
        ? true
        : expectBoolean(obj.locked_features_preserved, 'locked_features_preserved'),
  };
}

function parseChurnDetailResponse(raw: unknown): ChurnDetailResponse {
  const obj = expectRecord(raw, 'ChurnDetailResponse');
  return {
    account: parseChurnQueueItem(obj.account),
    explanation:
      obj.explanation === null || obj.explanation === undefined
        ? null
        : parseChurnExplanation(obj.explanation),
    recourse:
      obj.recourse === null || obj.recourse === undefined
        ? null
        : parseCounterfactualRecourse(obj.recourse),
  };
}

function parseInterventionResponse(raw: unknown): InterventionResponse {
  const obj = expectRecord(raw, 'InterventionResponse');
  return {
    id: expectString(obj.id, 'id'),
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    account_id: expectString(obj.account_id, 'account_id'),
    assigned_to: expectNullableString(obj.assigned_to, 'assigned_to'),
    created_by: expectNullableString(obj.created_by, 'created_by'),
    playbook_name: expectString(obj.playbook_name, 'playbook_name'),
    status: expectString(obj.status, 'status'),
    expected_save_value: expectNumber(obj.expected_save_value, 'expected_save_value'),
    churn_probability: expectNumber(obj.churn_probability, 'churn_probability'),
    recommended_actions: expectJsonObject(obj.recommended_actions, 'recommended_actions'),
    outcome: expectNullableString(obj.outcome, 'outcome'),
    notes: expectNullableString(obj.notes, 'notes'),
    correlation_id: expectNullableString(obj.correlation_id, 'correlation_id'),
    completed_at: expectNullableString(obj.completed_at, 'completed_at'),
    created_at: expectString(obj.created_at, 'created_at'),
    updated_at: expectString(obj.updated_at, 'updated_at'),
  };
}

function parseGuardrailRuleResponse(raw: unknown): GuardrailRuleResponse {
  const obj = expectRecord(raw, 'GuardrailRuleResponse');
  return {
    id: expectString(obj.id, 'id'),
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    name: expectString(obj.name, 'name'),
    description: expectNullableString(obj.description, 'description'),
    channel: expectString(obj.channel, 'channel'),
    segment: expectString(obj.segment, 'segment'),
    plan_tier: expectString(obj.plan_tier, 'plan_tier'),
    min_gross_margin_pct: expectNumber(obj.min_gross_margin_pct, 'min_gross_margin_pct'),
    max_discount_pct: expectNumber(obj.max_discount_pct, 'max_discount_pct'),
    cost_floor: expectNumber(obj.cost_floor, 'cost_floor'),
    requires_approval: expectBoolean(obj.requires_approval, 'requires_approval'),
    is_active: expectBoolean(obj.is_active, 'is_active'),
    created_by: expectNullableString(obj.created_by, 'created_by'),
    created_at: expectString(obj.created_at, 'created_at'),
    updated_at: expectString(obj.updated_at, 'updated_at'),
  };
}

function parseDiscountSimulateResponse(raw: unknown): DiscountSimulateResponse {
  const obj = expectRecord(raw, 'DiscountSimulateResponse');
  return {
    current_discount_pct: expectNumber(obj.current_discount_pct, 'current_discount_pct'),
    proposed_discount_pct: expectNumber(obj.proposed_discount_pct, 'proposed_discount_pct'),
    current_net_price: expectNumber(obj.current_net_price, 'current_net_price'),
    projected_net_price: expectNumber(obj.projected_net_price, 'projected_net_price'),
    cost_floor: expectNumber(obj.cost_floor, 'cost_floor'),
    current_gross_margin_pct: expectNumber(
      obj.current_gross_margin_pct,
      'current_gross_margin_pct',
    ),
    projected_gross_margin_pct: expectNumber(
      obj.projected_gross_margin_pct,
      'projected_gross_margin_pct',
    ),
    floor_breached: expectBoolean(obj.floor_breached, 'floor_breached'),
    margin_breached: expectBoolean(obj.margin_breached, 'margin_breached'),
    discount_breached: expectBoolean(obj.discount_breached, 'discount_breached'),
    estimated_churn_delta: expectNumber(obj.estimated_churn_delta, 'estimated_churn_delta'),
    requires_approval: expectBoolean(obj.requires_approval, 'requires_approval'),
    rule_id: expectNullableString(obj.rule_id, 'rule_id'),
  };
}

function parseApprovalRequestResponse(raw: unknown): ApprovalRequestResponse {
  const obj = expectRecord(raw, 'ApprovalRequestResponse');
  return {
    id: expectString(obj.id, 'id'),
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    rule_id: expectNullableString(obj.rule_id, 'rule_id'),
    account_id: expectString(obj.account_id, 'account_id'),
    sku_id: expectNullableString(obj.sku_id, 'sku_id'),
    requested_by: expectNullableString(obj.requested_by, 'requested_by'),
    reviewed_by: expectNullableString(obj.reviewed_by, 'reviewed_by'),
    status: expectString(obj.status, 'status'),
    current_price: expectNumber(obj.current_price, 'current_price'),
    proposed_price: expectNumber(obj.proposed_price, 'proposed_price'),
    cost_floor: expectNumber(obj.cost_floor, 'cost_floor'),
    projected_margin_pct: expectNumber(obj.projected_margin_pct, 'projected_margin_pct'),
    rationale: expectString(obj.rationale, 'rationale'),
    review_note: expectNullableString(obj.review_note, 'review_note'),
    correlation_id: expectNullableString(obj.correlation_id, 'correlation_id'),
    reviewed_at: expectNullableString(obj.reviewed_at, 'reviewed_at'),
    created_at: expectString(obj.created_at, 'created_at'),
    updated_at: expectString(obj.updated_at, 'updated_at'),
  };
}

function parseAuditLogEntryResponse(raw: unknown): AuditLogEntryResponse {
  const obj = expectRecord(raw, 'AuditLogEntryResponse');
  return {
    id: expectString(obj.id, 'id'),
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    actor_id: expectNullableString(obj.actor_id, 'actor_id'),
    actor_email: expectNullableString(obj.actor_email, 'actor_email'),
    actor_role: expectNullableString(obj.actor_role, 'actor_role'),
    module: expectString(obj.module, 'module'),
    action: expectString(obj.action, 'action'),
    severity: expectString(obj.severity, 'severity'),
    entity_type: expectString(obj.entity_type, 'entity_type'),
    entity_id: expectString(obj.entity_id, 'entity_id'),
    rationale: expectNullableString(obj.rationale, 'rationale'),
    correlation_id: expectNullableString(obj.correlation_id, 'correlation_id'),
    idempotency_key: expectNullableString(obj.idempotency_key, 'idempotency_key'),
    metadata_json: expectJsonObject(obj.metadata_json, 'metadata_json'),
    created_at: expectString(obj.created_at, 'created_at'),
  };
}

function parseAuditLogListResponse(raw: unknown): AuditLogListResponse {
  const obj = expectRecord(raw, 'AuditLogListResponse');
  return {
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    total_count: expectNumber(obj.total_count, 'total_count'),
    items: expectArray(obj.items, 'items', parseAuditLogEntryResponse),
  };
}

function parseConnectorResponse(raw: unknown): ConnectorResponse {
  const obj = expectRecord(raw, 'ConnectorResponse');
  return {
    id: expectString(obj.id, 'id'),
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    name: expectString(obj.name, 'name'),
    connector_type: expectString(obj.connector_type, 'connector_type'),
    config_json: expectJsonObject(obj.config_json, 'config_json'),
    refresh_schedule: expectString(obj.refresh_schedule, 'refresh_schedule'),
    is_enabled: expectBoolean(obj.is_enabled, 'is_enabled'),
    last_sync_status: expectNullableString(obj.last_sync_status, 'last_sync_status'),
    last_synced_at: expectNullableString(obj.last_synced_at, 'last_synced_at'),
    created_by: expectNullableString(obj.created_by, 'created_by'),
    created_at: expectString(obj.created_at, 'created_at'),
    updated_at: expectString(obj.updated_at, 'updated_at'),
  };
}

function parseConnectorSyncResponse(raw: unknown): ConnectorSyncResponse {
  const obj = expectRecord(raw, 'ConnectorSyncResponse');
  return {
    connector_id: expectString(obj.connector_id, 'connector_id'),
    tenant_id: expectString(obj.tenant_id, 'tenant_id'),
    status: expectString(obj.status, 'status'),
    records_processed: expectNumber(obj.records_processed, 'records_processed'),
    synced_at: expectString(obj.synced_at, 'synced_at'),
    message: obj.message === undefined ? '' : expectString(obj.message, 'message'),
  };
}

// ---------------------------------------------------------------------------
// Core fetch helper
// ---------------------------------------------------------------------------

function buildQuery(params?: Record<string, string | number | boolean | undefined | null>): string {
  if (!params) {
    return '';
  }
  const searchParams = new URLSearchParams();
  for (const [key, val] of Object.entries(params)) {
    if (val !== undefined && val !== null && String(val).trim() !== '') {
      searchParams.set(key, String(val));
    }
  }
  const query = searchParams.toString();
  return query ? `?${query}` : '';
}

function extractErrorDetail(payload: unknown, fallbackStatusText: string): string {
  if (isRecord(payload)) {
    if (typeof payload.detail === 'string' && payload.detail.trim()) {
      return payload.detail;
    }
    if (Array.isArray(payload.detail) && payload.detail.length > 0) {
      const first = payload.detail[0];
      if (isRecord(first) && typeof first.msg === 'string') {
        return first.msg;
      }
    }
    if (typeof payload.message === 'string' && payload.message.trim()) {
      return payload.message;
    }
  }
  return fallbackStatusText || 'Request failed';
}

async function requestJson<T>(
  path: string,
  options: RequestInit & { parse: (raw: unknown) => T },
): Promise<T> {
  const { parse, headers: customHeaders, ...init } = options;
  const headers = new Headers(customHeaders);
  if (!headers.has('Accept')) {
    headers.set('Accept', 'application/json');
  }
  if (init.body !== undefined && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  if (authToken) {
    headers.set('Authorization', `Bearer ${authToken}`);
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...init,
      headers,
    });
  } catch (err: unknown) {
    const message = err instanceof Error ? err.message : 'Network request failed';
    throw new ApiError(0, message);
  }

  const text = await response.text();
  let parsedBody: unknown = null;
  if (text.length > 0) {
    try {
      parsedBody = JSON.parse(text);
    } catch {
      if (!response.ok) {
        throw new ApiError(response.status, text || response.statusText);
      }
      throw new ApiError(500, 'Server returned invalid JSON');
    }
  }

  if (!response.ok) {
    const detail = extractErrorDetail(parsedBody, response.statusText);
    throw new ApiError(response.status, detail, parsedBody);
  }

  return parse(parsedBody);
}

// ---------------------------------------------------------------------------
// Domain API methods
// ---------------------------------------------------------------------------

export const apiClient = {
  auth: {
    login(payload: LoginRequest): Promise<TokenResponse> {
      return requestJson('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify(payload),
        parse: parseTokenResponse,
      });
    },
    me(): Promise<UserProfileResponse> {
      return requestJson('/api/auth/me', {
        method: 'GET',
        parse: parseUserProfile,
      });
    },
  },

  overview: {
    get(params?: {
      start_date?: string;
      end_date?: string;
      limit?: number;
    }): Promise<OverviewResponse> {
      const qs = buildQuery(params);
      return requestJson(`/api/overview${qs}`, {
        method: 'GET',
        parse: parseOverviewResponse,
      });
    },
  },

  kpis: {
    getSeries(params: {
      metric_name: string;
      start_date?: string;
      end_date?: string;
      region?: string;
      channel?: string;
      segment?: string;
      plan_tier?: string;
      z_threshold?: number;
    }): Promise<KPISeriesResponse> {
      const qs = buildQuery(params);
      return requestJson(`/api/kpis/series${qs}`, {
        method: 'GET',
        parse: parseKPISeriesResponse,
      });
    },
    getDrilldown(params: {
      metric_name: string;
      dimension: AllowedDimension;
      target_date: string;
      baseline_start?: string;
      baseline_end?: string;
    }): Promise<KPIDrilldownResponse> {
      const qs = buildQuery(params);
      return requestJson(`/api/kpis/drilldown${qs}`, {
        method: 'GET',
        parse: parseKPIDrilldownResponse,
      });
    },
    listInvestigations(params?: {
      status?: string;
      limit?: number;
    }): Promise<InvestigationResponse[]> {
      const qs = buildQuery(params);
      return requestJson(`/api/kpis/investigations${qs}`, {
        method: 'GET',
        parse: (raw) => expectArray(raw, 'investigations', parseInvestigationResponse),
      });
    },
    createInvestigation(payload: InvestigationCreateRequest): Promise<InvestigationResponse> {
      return requestJson('/api/kpis/investigations', {
        method: 'POST',
        body: JSON.stringify(payload),
        parse: parseInvestigationResponse,
      });
    },
  },

  churn: {
    getQueue(params?: { limit?: number }): Promise<ChurnQueueResponse> {
      const qs = buildQuery(params);
      return requestJson(`/api/churn/queue${qs}`, {
        method: 'GET',
        parse: parseChurnQueueResponse,
      });
    },
    getDetail(accountId: string, params?: { target_prob?: number }): Promise<ChurnDetailResponse> {
      const qs = buildQuery(params);
      return requestJson(`/api/churn/accounts/${encodeURIComponent(accountId)}${qs}`, {
        method: 'GET',
        parse: parseChurnDetailResponse,
      });
    },
    listInterventions(params?: {
      account_id?: string;
      status?: string;
      limit?: number;
    }): Promise<InterventionResponse[]> {
      const qs = buildQuery(params);
      return requestJson(`/api/churn/interventions${qs}`, {
        method: 'GET',
        parse: (raw) => expectArray(raw, 'interventions', parseInterventionResponse),
      });
    },
    createIntervention(payload: InterventionCreateRequest): Promise<InterventionResponse> {
      return requestJson('/api/churn/interventions', {
        method: 'POST',
        body: JSON.stringify(payload),
        parse: parseInterventionResponse,
      });
    },
  },

  pricing: {
    listRules(params?: {
      channel?: string;
      active_only?: boolean;
    }): Promise<GuardrailRuleResponse[]> {
      const qs = buildQuery(params);
      return requestJson(`/api/pricing/rules${qs}`, {
        method: 'GET',
        parse: (raw) => expectArray(raw, 'rules', parseGuardrailRuleResponse),
      });
    },
    createRule(payload: GuardrailRuleCreateRequest): Promise<GuardrailRuleResponse> {
      return requestJson('/api/pricing/rules', {
        method: 'POST',
        body: JSON.stringify(payload),
        parse: parseGuardrailRuleResponse,
      });
    },
    updateRule(ruleId: string, payload: GuardrailRuleUpdateRequest): Promise<GuardrailRuleResponse> {
      return requestJson(`/api/pricing/rules/${encodeURIComponent(ruleId)}`, {
        method: 'PATCH',
        body: JSON.stringify(payload),
        parse: parseGuardrailRuleResponse,
      });
    },
    deactivateRule(ruleId: string, rationale?: string): Promise<GuardrailRuleResponse> {
      const qs = buildQuery(rationale ? { rationale } : undefined);
      return requestJson(`/api/pricing/rules/${encodeURIComponent(ruleId)}${qs}`, {
        method: 'DELETE',
        parse: parseGuardrailRuleResponse,
      });
    },
    simulateDiscount(payload: DiscountSimulateRequest): Promise<DiscountSimulateResponse> {
      return requestJson('/api/pricing/simulate', {
        method: 'POST',
        body: JSON.stringify(payload),
        parse: parseDiscountSimulateResponse,
      });
    },
    listApprovals(params?: {
      status?: string;
      limit?: number;
    }): Promise<ApprovalRequestResponse[]> {
      const qs = buildQuery(params);
      return requestJson(`/api/pricing/approvals${qs}`, {
        method: 'GET',
        parse: (raw) => expectArray(raw, 'approvals', parseApprovalRequestResponse),
      });
    },
    createOverride(payload: OverrideCreateRequest): Promise<ApprovalRequestResponse> {
      return requestJson('/api/pricing/overrides', {
        method: 'POST',
        body: JSON.stringify(payload),
        parse: parseApprovalRequestResponse,
      });
    },
    decideApproval(
      approvalId: string,
      payload: ApprovalDecisionRequest,
    ): Promise<ApprovalRequestResponse> {
      return requestJson(`/api/pricing/approvals/${encodeURIComponent(approvalId)}/decision`, {
        method: 'POST',
        body: JSON.stringify(payload),
        parse: parseApprovalRequestResponse,
      });
    },
  },

  audit: {
    list(params?: {
      module?: string;
      severity?: string;
      actor_email?: string;
      correlation_id?: string;
      start_date?: string;
      end_date?: string;
      limit?: number;
      offset?: number;
    }): Promise<AuditLogListResponse> {
      const qs = buildQuery(params);
      return requestJson(`/api/audit${qs}`, {
        method: 'GET',
        parse: parseAuditLogListResponse,
      });
    },
  },

  connectors: {
    list(): Promise<ConnectorResponse[]> {
      return requestJson('/api/connectors', {
        method: 'GET',
        parse: (raw) => expectArray(raw, 'connectors', parseConnectorResponse),
      });
    },
    create(payload: ConnectorCreateRequest): Promise<ConnectorResponse> {
      return requestJson('/api/connectors', {
        method: 'POST',
        body: JSON.stringify(payload),
        parse: parseConnectorResponse,
      });
    },
    sync(connectorId: string): Promise<ConnectorSyncResponse> {
      return requestJson(`/api/connectors/${encodeURIComponent(connectorId)}/sync`, {
        method: 'POST',
        parse: parseConnectorSyncResponse,
      });
    },
  },

  users: {
    list(): Promise<UserListResponse> {
      return requestJson('/api/users', {
        method: 'GET',
        parse: parseUserListResponse,
      });
    },
    create(payload: UserCreateRequest): Promise<UserProfileResponse> {
      return requestJson('/api/users', {
        method: 'POST',
        body: JSON.stringify(payload),
        parse: parseUserProfile,
      });
    },
    update(userId: string, payload: UserUpdateRequest): Promise<UserProfileResponse> {
      return requestJson(`/api/users/${encodeURIComponent(userId)}`, {
        method: 'PATCH',
        body: JSON.stringify(payload),
        parse: parseUserProfile,
      });
    },
  },
};
