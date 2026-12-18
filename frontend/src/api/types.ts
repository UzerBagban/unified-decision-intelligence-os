/**
 * Strictly typed API contracts mirroring `backend/app/schemas/api.py`
 * and domain engine models (`kpi_anomaly.py`, `churn_decision.py`, `security.py`).
 */

export type Role = 'Viewer' | 'Analyst' | 'CSM' | 'Admin';

export type JsonObject = Record<string, unknown>;

// ---------------------------------------------------------------------------
// Auth
// ---------------------------------------------------------------------------

export interface LoginRequest {
  email: string;
  password: string;
  tenant_id?: string | null;
}

export interface UserCreateRequest {
  email: string;
  full_name: string;
  password: string;
  role: Role;
}

export interface UserUpdateRequest {
  full_name?: string | null;
  role?: Role | null;
  is_active?: boolean | null;
}

export interface UserProfileResponse {
  user_id: string;
  tenant_id: string;
  email: string;
  full_name: string;
  role: Role;
  is_active: boolean;
}

export interface UserListResponse {
  tenant_id: string;
  items: UserProfileResponse[];
}

export interface TokenResponse {
  access_token: string;
  token_type: 'bearer';
  expires_in: number;
  user: UserProfileResponse;
}

// ---------------------------------------------------------------------------
// Executive Overview
// ---------------------------------------------------------------------------

export interface OverviewKPIStrip {
  net_revenue_retention: number;
  gross_margin_pct: number;
  active_critical_anomalies: number;
  expected_save_value_at_risk: number;
  total_arr: number;
  total_accounts: number;
  at_risk_accounts: number;
  floor_breach_count: number;
}

export interface IncidentFeedItem {
  id: string;
  module: string;
  action: string;
  severity: string;
  entity_type: string;
  entity_id: string;
  rationale: string | null;
  actor_email: string | null;
  actor_role: string | null;
  correlation_id: string | null;
  metadata_json: JsonObject;
  created_at: string;
}

export interface OverviewResponse {
  tenant_id: string;
  start_date: string;
  end_date: string;
  kpis: OverviewKPIStrip;
  incidents: IncidentFeedItem[];
}

// ---------------------------------------------------------------------------
// KPI Anomaly & Dimensional Pareto Drill-down
// ---------------------------------------------------------------------------

export type SeverityLevel = 'normal' | 'warning' | 'critical';
export type DetectionMethod = 'holt_winters' | 'rolling_fallback';
export type AllowedDimension = 'region' | 'channel' | 'segment' | 'plan_tier';
export type InvestigationSeverity =
  | 'info'
  | 'warning'
  | 'low'
  | 'medium'
  | 'high'
  | 'critical';

export interface AnomalyPoint {
  metric_date: string;
  actual: number;
  baseline: number;
  lower_bound: number;
  upper_bound: number;
  residual: number;
  z_score: number;
  is_anomaly: boolean;
  severity: SeverityLevel;
}

export interface ParetoContributor {
  dimension: string;
  dimension_value: string;
  current_value: number;
  baseline_value: number;
  delta: number;
  delta_pct: number;
  contribution_pct: number;
  cumulative_pct: number;
}

export interface KPISeriesResponse {
  tenant_id: string;
  metric_name: string;
  start_date: string;
  end_date: string;
  z_threshold: number;
  method: DetectionMethod;
  points: AnomalyPoint[];
  anomalies: AnomalyPoint[];
}

export interface KPIDrilldownResponse {
  tenant_id: string;
  metric_name: string;
  dimension: string;
  target_date: string;
  baseline_start: string;
  baseline_end: string;
  contributors: ParetoContributor[];
}

export interface InvestigationCreateRequest {
  anomaly_id: string;
  kpi_name: string;
  title: string;
  summary?: string | null;
  severity?: InvestigationSeverity;
  dimension_slice?: JsonObject;
  affected_account_ids?: string[];
  affected_sku_ids?: string[];
  assigned_to?: string | null;
  rationale?: string | null;
  correlation_id?: string | null;
}

export interface InvestigationResponse {
  id: string;
  tenant_id: string;
  anomaly_id: string;
  kpi_name: string;
  title: string;
  summary: string | null;
  severity: string;
  status: string;
  dimension_slice: JsonObject;
  affected_account_ids: string[];
  affected_sku_ids: string[];
  created_by: string | null;
  assigned_to: string | null;
  correlation_id: string | null;
  created_at: string;
  updated_at: string;
}

// ---------------------------------------------------------------------------
// Churn & Retention Save Queue
// ---------------------------------------------------------------------------

export interface ChurnFeatureVector {
  industry: string;
  company_size: string;
  region: string;
  tenure_months: number;
  support_response_hrs: number;
  onboarding_completion_pct: number;
  seat_utilization_pct: number;
  discount_pct: number;
}

export type AttributionDirection = 'increases_risk' | 'decreases_risk' | 'neutral';

export interface FeatureAttribution {
  feature: string;
  value: string | number;
  shap_value: number;
  direction: AttributionDirection;
  is_actionable: boolean;
}

export interface ChurnExplanation {
  tenant_id: string;
  account_id: string;
  model_version: string;
  base_value: number;
  churn_probability: number;
  attributions: FeatureAttribution[];
  top_positive_drivers: FeatureAttribution[];
  top_negative_drivers: FeatureAttribution[];
  cache_hit: boolean;
}

export interface RecourseAction {
  feature: string;
  current_value: number;
  recommended_value: number;
  delta: number;
  normalized_effort: number;
  action_summary: string;
}

export interface CounterfactualRecourse {
  tenant_id: string;
  account_id: string;
  model_version: string;
  original_prob: number;
  projected_prob: number;
  target_prob: number;
  target_reached: boolean;
  expected_save_value_gain: number;
  total_effort: number;
  recommended_actions: RecourseAction[];
  original_features: ChurnFeatureVector;
  counterfactual_features: ChurnFeatureVector;
  locked_features_preserved: boolean;
}

export interface ChurnQueueItem {
  tenant_id: string;
  account_id: string;
  account_name: string;
  arr: number;
  churn_probability: number;
  saveability: number;
  expected_save_value: number;
  region: string | null;
  channel: string | null;
  segment: string | null;
  plan_tier: string | null;
  top_driver: string | null;
  model_version: string | null;
}

export interface ChurnQueueResponse {
  tenant_id: string;
  total_count: number;
  total_expected_save_value: number;
  items: ChurnQueueItem[];
}

export interface ChurnDetailResponse {
  account: ChurnQueueItem;
  explanation: ChurnExplanation | null;
  recourse: CounterfactualRecourse | null;
}

export interface InterventionCreateRequest {
  account_id: string;
  playbook_name: string;
  assigned_to?: string | null;
  expected_save_value?: number;
  churn_probability?: number;
  recommended_actions?: JsonObject;
  notes?: string | null;
  rationale?: string | null;
  correlation_id?: string | null;
}

export interface InterventionResponse {
  id: string;
  tenant_id: string;
  account_id: string;
  assigned_to: string | null;
  created_by: string | null;
  playbook_name: string;
  status: string;
  expected_save_value: number;
  churn_probability: number;
  recommended_actions: JsonObject;
  outcome: string | null;
  notes: string | null;
  correlation_id: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

// ---------------------------------------------------------------------------
// Pricing & Margin Guardrails
// ---------------------------------------------------------------------------

export interface GuardrailRuleCreateRequest {
  name: string;
  description?: string | null;
  channel?: string;
  segment?: string;
  plan_tier?: string;
  min_gross_margin_pct: number;
  max_discount_pct: number;
  cost_floor: number;
  requires_approval?: boolean;
  is_active?: boolean;
  rationale?: string | null;
}

export interface GuardrailRuleUpdateRequest {
  name?: string | null;
  description?: string | null;
  channel?: string | null;
  segment?: string | null;
  plan_tier?: string | null;
  min_gross_margin_pct?: number | null;
  max_discount_pct?: number | null;
  cost_floor?: number | null;
  requires_approval?: boolean | null;
  is_active?: boolean | null;
  rationale?: string | null;
}

export interface GuardrailRuleResponse {
  id: string;
  tenant_id: string;
  name: string;
  description: string | null;
  channel: string;
  segment: string;
  plan_tier: string;
  min_gross_margin_pct: number;
  max_discount_pct: number;
  cost_floor: number;
  requires_approval: boolean;
  is_active: boolean;
  created_by: string | null;
  created_at: string;
  updated_at: string;
}

export interface DiscountSimulateRequest {
  sku_id?: string | null;
  channel?: string | null;
  rule_id?: string | null;
  list_price: number;
  unit_cost: number;
  channel_fee_pct: number;
  fulfillment_cost?: number;
  current_discount_pct?: number;
  proposed_discount_pct: number;
  baseline_churn_probability?: number | null;
}

export interface DiscountSimulateResponse {
  current_discount_pct: number;
  proposed_discount_pct: number;
  current_net_price: number;
  projected_net_price: number;
  cost_floor: number;
  current_gross_margin_pct: number;
  projected_gross_margin_pct: number;
  floor_breached: boolean;
  margin_breached: boolean;
  discount_breached: boolean;
  estimated_churn_delta: number;
  requires_approval: boolean;
  rule_id: string | null;
}

export interface OverrideCreateRequest {
  account_id: string;
  sku_id?: string | null;
  rule_id?: string | null;
  current_price: number;
  proposed_price: number;
  cost_floor: number;
  projected_margin_pct: number;
  rationale: string;
  correlation_id?: string | null;
}

export type ApprovalDecision = 'approved' | 'rejected';

export interface ApprovalDecisionRequest {
  decision: ApprovalDecision;
  review_note: string;
  correlation_id?: string | null;
}

export interface ApprovalRequestResponse {
  id: string;
  tenant_id: string;
  rule_id: string | null;
  account_id: string;
  sku_id: string | null;
  requested_by: string | null;
  reviewed_by: string | null;
  status: string;
  current_price: number;
  proposed_price: number;
  cost_floor: number;
  projected_margin_pct: number;
  rationale: string;
  review_note: string | null;
  correlation_id: string | null;
  reviewed_at: string | null;
  created_at: string;
  updated_at: string;
}

// ---------------------------------------------------------------------------
// Audit Log
// ---------------------------------------------------------------------------

export interface AuditLogEntryResponse {
  id: string;
  tenant_id: string;
  actor_id: string | null;
  actor_email: string | null;
  actor_role: string | null;
  module: string;
  action: string;
  severity: string;
  entity_type: string;
  entity_id: string;
  rationale: string | null;
  correlation_id: string | null;
  idempotency_key: string | null;
  metadata_json: JsonObject;
  created_at: string;
}

export interface AuditLogListResponse {
  tenant_id: string;
  total_count: number;
  items: AuditLogEntryResponse[];
}

// ---------------------------------------------------------------------------
// Connectors & Settings
// ---------------------------------------------------------------------------

export type ConnectorType = 'csv' | 'postgres' | 'rest';

export interface ConnectorCreateRequest {
  name: string;
  connector_type: ConnectorType;
  config_json?: JsonObject;
  refresh_schedule?: string;
  is_enabled?: boolean;
}

export interface ConnectorResponse {
  id: string;
  tenant_id: string;
  name: string;
  connector_type: string;
  config_json: JsonObject;
  refresh_schedule: string;
  is_enabled: boolean;
  last_sync_status: string | null;
  last_synced_at: string | null;
  created_by: string | null;
  created_at: string;
  updated_at: string;
}

export interface ConnectorSyncResponse {
  connector_id: string;
  tenant_id: string;
  status: string;
  records_processed: number;
  synced_at: string;
  message: string;
}
