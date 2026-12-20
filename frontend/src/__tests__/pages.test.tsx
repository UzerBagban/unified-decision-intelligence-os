import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient, setApiToken } from '../api/client';
import type {
  ApprovalRequestResponse,
  AuditLogListResponse,
  ChurnDetailResponse,
  ChurnQueueResponse,
  ConnectorResponse,
  GuardrailRuleResponse,
  KPIDrilldownResponse,
  KPISeriesResponse,
  OverviewResponse,
  UserProfileResponse,
} from '../api/types';
import { App } from '../App';

const MOCK_USER: UserProfileResponse = {
  user_id: 'user-admin-1',
  tenant_id: 'tenant-demo',
  email: 'admin@udios.local',
  full_name: 'Ada Admin',
  role: 'Admin',
  is_active: true,
};

const MOCK_OVERVIEW: OverviewResponse = {
  tenant_id: 'tenant-demo',
  start_date: '2026-11-16',
  end_date: '2026-12-16',
  kpis: {
    net_revenue_retention: 112.4,
    gross_margin_pct: 74.8,
    active_critical_anomalies: 2,
    expected_save_value_at_risk: 145000,
    total_arr: 3200000,
    total_accounts: 64,
    at_risk_accounts: 7,
    floor_breach_count: 1,
  },
  incidents: [
    {
      id: 'inc-001',
      module: 'pricing',
      action: 'guardrail.breached',
      severity: 'critical',
      entity_type: 'approval_request',
      entity_id: 'apr-001',
      rationale: 'Discount exceeded 25% floor',
      actor_email: 'analyst@udios.local',
      actor_role: 'Analyst',
      correlation_id: 'corr-101',
      metadata_json: {},
      created_at: '2026-12-15T10:00:00Z',
    },
  ],
};

const MOCK_KPI_SERIES: KPISeriesResponse = {
  tenant_id: 'tenant-demo',
  metric_name: 'gross_margin_pct',
  start_date: '2026-11-16',
  end_date: '2026-12-16',
  z_threshold: 2.5,
  method: 'holt_winters',
  points: [
    {
      metric_date: '2026-12-14',
      actual: 74.1,
      baseline: 74.5,
      lower_bound: 71.0,
      upper_bound: 78.0,
      residual: -0.4,
      z_score: -0.3,
      is_anomaly: false,
      severity: 'normal',
    },
    {
      metric_date: '2026-12-15',
      actual: 64.2,
      baseline: 74.5,
      lower_bound: 71.0,
      upper_bound: 78.0,
      residual: -10.3,
      z_score: -3.4,
      is_anomaly: true,
      severity: 'critical',
    },
  ],
  anomalies: [
    {
      metric_date: '2026-12-15',
      actual: 64.2,
      baseline: 74.5,
      lower_bound: 71.0,
      upper_bound: 78.0,
      residual: -10.3,
      z_score: -3.4,
      is_anomaly: true,
      severity: 'critical',
    },
  ],
};

const MOCK_KPI_DRILLDOWN: KPIDrilldownResponse = {
  tenant_id: 'tenant-demo',
  metric_name: 'gross_margin_pct',
  dimension: 'region',
  target_date: '2026-12-15',
  baseline_start: '2026-11-16',
  baseline_end: '2026-12-14',
  contributors: [
    {
      dimension: 'region',
      dimension_value: 'EMEA',
      current_value: 59.0,
      baseline_value: 74.0,
      delta: -15.0,
      delta_pct: -20.27,
      contribution_pct: 68.5,
      cumulative_pct: 68.5,
    },
  ],
};

const MOCK_CHURN_QUEUE: ChurnQueueResponse = {
  tenant_id: 'tenant-demo',
  total_count: 1,
  total_expected_save_value: 48600,
  items: [
    {
      tenant_id: 'tenant-demo',
      account_id: 'acct-001',
      account_name: 'Northwind Logistics',
      arr: 120000,
      churn_probability: 0.68,
      saveability: 0.6,
      expected_save_value: 48600,
      region: 'EMEA',
      channel: 'Direct',
      segment: 'Enterprise',
      plan_tier: 'Scale',
      top_driver: 'support_response_hrs',
      model_version: 'v1.2.0',
    },
  ],
};

const MOCK_CHURN_DETAIL: ChurnDetailResponse = {
  account: MOCK_CHURN_QUEUE.items[0],
  explanation: {
    tenant_id: 'tenant-demo',
    account_id: 'acct-001',
    model_version: 'v1.2.0',
    base_value: 0.24,
    churn_probability: 0.68,
    attributions: [
      {
        feature: 'support_response_hrs',
        value: 36,
        shap_value: 0.22,
        direction: 'increases_risk',
        is_actionable: true,
      },
    ],
    top_positive_drivers: [
      {
        feature: 'support_response_hrs',
        value: 36,
        shap_value: 0.22,
        direction: 'increases_risk',
        is_actionable: true,
      },
    ],
    top_negative_drivers: [],
    cache_hit: true,
  },
  recourse: {
    tenant_id: 'tenant-demo',
    account_id: 'acct-001',
    model_version: 'v1.2.0',
    original_prob: 0.68,
    projected_prob: 0.28,
    target_prob: 0.3,
    target_reached: true,
    expected_save_value_gain: 28800,
    total_effort: 0.45,
    recommended_actions: [
      {
        feature: 'support_response_hrs',
        current_value: 36,
        recommended_value: 8,
        delta: -28,
        normalized_effort: 0.45,
        action_summary: 'Reduce support response SLA to <= 8 hours',
      },
    ],
    original_features: {
      industry: 'Logistics',
      company_size: '500-1000',
      region: 'EMEA',
      tenure_months: 14,
      support_response_hrs: 36,
      onboarding_completion_pct: 62,
      seat_utilization_pct: 55,
      discount_pct: 18,
    },
    counterfactual_features: {
      industry: 'Logistics',
      company_size: '500-1000',
      region: 'EMEA',
      tenure_months: 14,
      support_response_hrs: 8,
      onboarding_completion_pct: 85,
      seat_utilization_pct: 75,
      discount_pct: 18,
    },
    locked_features_preserved: true,
  },
};

const MOCK_RULES: GuardrailRuleResponse[] = [
  {
    id: 'rule-001',
    tenant_id: 'tenant-demo',
    name: 'Enterprise Margin Floor',
    description: 'Protect 65% gross margin on Scale tier',
    channel: 'Direct',
    segment: 'Enterprise',
    plan_tier: 'Scale',
    min_gross_margin_pct: 65,
    max_discount_pct: 25,
    cost_floor: 35,
    requires_approval: true,
    is_active: true,
    created_by: 'admin@udios.local',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
  },
];

const MOCK_APPROVALS: ApprovalRequestResponse[] = [
  {
    id: 'apr-001',
    tenant_id: 'tenant-demo',
    rule_id: 'rule-001',
    account_id: 'acct-001',
    sku_id: 'sku-scale',
    requested_by: 'analyst@udios.local',
    reviewed_by: null,
    status: 'pending',
    current_price: 100,
    proposed_price: 72,
    cost_floor: 35,
    projected_margin_pct: 51.4,
    rationale: 'Competitive renewal match',
    review_note: null,
    correlation_id: 'corr-101',
    reviewed_at: null,
    created_at: '2026-12-15T10:00:00Z',
    updated_at: '2026-12-15T10:00:00Z',
  },
];

const MOCK_AUDIT: AuditLogListResponse = {
  tenant_id: 'tenant-demo',
  total_count: 1,
  items: [
    {
      id: 'aud-001',
      tenant_id: 'tenant-demo',
      actor_id: 'user-admin-1',
      actor_email: 'admin@udios.local',
      actor_role: 'Admin',
      module: 'pricing',
      action: 'guardrail.breached',
      severity: 'critical',
      entity_type: 'approval_request',
      entity_id: 'apr-001',
      rationale: 'Proposed discount breaches margin floor',
      correlation_id: 'corr-101',
      idempotency_key: 'idem-001',
      metadata_json: {},
      created_at: '2026-12-15T10:00:00Z',
    },
  ],
};

const MOCK_CONNECTORS: ConnectorResponse[] = [
  {
    id: 'conn-001',
    tenant_id: 'tenant-demo',
    name: 'Snowflake Billing Export',
    connector_type: 'csv',
    config_json: {},
    refresh_schedule: '0 * * * *',
    is_enabled: true,
    last_sync_status: 'success',
    last_synced_at: '2026-12-16T00:00:00Z',
    created_by: 'admin@udios.local',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-16T00:00:00Z',
  },
];

function setupAuthenticatedWorkspace(): void {
  window.localStorage.setItem('udios_auth_token', 'test-jwt-token');
  window.localStorage.setItem('udios_auth_user', JSON.stringify(MOCK_USER));
  vi.spyOn(apiClient.auth, 'me').mockResolvedValue(MOCK_USER);
}

function mockAllPageApis(): void {
  vi.spyOn(apiClient.overview, 'get').mockResolvedValue(MOCK_OVERVIEW);
  vi.spyOn(apiClient.kpis, 'getSeries').mockResolvedValue(MOCK_KPI_SERIES);
  vi.spyOn(apiClient.kpis, 'getDrilldown').mockResolvedValue(MOCK_KPI_DRILLDOWN);
  vi.spyOn(apiClient.kpis, 'listInvestigations').mockResolvedValue([]);
  vi.spyOn(apiClient.churn, 'getQueue').mockResolvedValue(MOCK_CHURN_QUEUE);
  vi.spyOn(apiClient.churn, 'getDetail').mockResolvedValue(MOCK_CHURN_DETAIL);
  vi.spyOn(apiClient.churn, 'listInterventions').mockResolvedValue([]);
  vi.spyOn(apiClient.pricing, 'listRules').mockResolvedValue(MOCK_RULES);
  vi.spyOn(apiClient.pricing, 'listApprovals').mockResolvedValue(MOCK_APPROVALS);
  vi.spyOn(apiClient.audit, 'list').mockResolvedValue(MOCK_AUDIT);
  vi.spyOn(apiClient.connectors, 'list').mockResolvedValue(MOCK_CONNECTORS);
  vi.spyOn(apiClient.users, 'list').mockResolvedValue({
    tenant_id: 'tenant-demo',
    items: [MOCK_USER],
  });
}

describe('UDIOS 6-route SPA integration', () => {
  beforeAll(async () => {
    // Preload the Recharts-heavy lazy route so cold transforms don't flake findByRole timeouts.
    await import('../pages/KpiExplorerPage');
  }, 60_000);

  beforeEach(() => {
    setupAuthenticatedWorkspace();
    mockAllPageApis();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
    setApiToken(null);
  });

  it('renders / (OverviewPage) with accessible landmarks (nav, main, header)', async () => {
    render(
      <MemoryRouter initialEntries={['/']}>
        <App />
      </MemoryRouter>,
    );

    expect(screen.getByRole('navigation', { name: 'Primary navigation' })).toBeInTheDocument();
    expect(screen.getByRole('main')).toBeInTheDocument();
    expect(screen.getByRole('banner')).toBeInTheDocument();

    expect(await screen.findByRole('heading', { name: 'Executive Overview' })).toBeInTheDocument();
    expect(screen.getByText('112.4%')).toBeInTheDocument();
  });

  it('renders /kpis (KpiExplorerPage) and displays deep-linked ?anomaly_id=anom-001', async () => {
    render(
      <MemoryRouter initialEntries={['/kpis?anomaly_id=anom-001']}>
        <App />
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole(
        'heading',
        { name: 'KPI Anomaly & Pareto Explorer' },
        { timeout: 10_000 },
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(/Deep-linked anomaly:/i)).toBeInTheDocument();
    expect(screen.getByText('anom-001')).toBeInTheDocument();
  });

  it('renders /churn (ChurnQueuePage) and opens accessible detail drawer for ?account_id=acct-001', async () => {
    render(
      <MemoryRouter initialEntries={['/churn?account_id=acct-001']}>
        <App />
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole('heading', { name: 'Churn & Retention Save Queue' }),
    ).toBeInTheDocument();

    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toHaveAttribute('aria-labelledby', 'churn-drawer-title');
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Northwind Logistics' })).toBeInTheDocument();
    });
  });

  it('renders /pricing (PricingGuardrailsPage) with rules and approvals', async () => {
    render(
      <MemoryRouter initialEntries={['/pricing']}>
        <App />
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole('heading', { name: 'Pricing & Margin Guardrails' }),
    ).toBeInTheDocument();
    expect(screen.getAllByText('Enterprise Margin Floor').length).toBeGreaterThan(0);
    expect(screen.getByText('Competitive renewal match')).toBeInTheDocument();
  });

  it('renders /audit (AuditLogPage) with audit entries', async () => {
    render(
      <MemoryRouter initialEntries={['/audit']}>
        <App />
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole('heading', { name: 'Immutable Audit Log & Cascade Trace' }),
    ).toBeInTheDocument();
    expect(await screen.findByText('Proposed discount breaches margin floor')).toBeInTheDocument();
  });

  it('renders /settings (SettingsPage) with connectors', async () => {
    render(
      <MemoryRouter initialEntries={['/settings']}>
        <App />
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole('heading', { name: 'Workspace Settings, RBAC & Connectors' }),
    ).toBeInTheDocument();
    expect(await screen.findByText('Snowflake Billing Export')).toBeInTheDocument();
  });

  it('redirects unknown routes (*) to / (OverviewPage)', async () => {
    render(
      <MemoryRouter initialEntries={['/does-not-exist']}>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByRole('heading', { name: 'Executive Overview' })).toBeInTheDocument();
  });

  it('renders loading, empty, and error states with ErrorState retry', async () => {
    // 1. Loading state
    vi.spyOn(apiClient.overview, 'get').mockImplementation(
      () => new Promise<OverviewResponse>(() => {}),
    );

    const { unmount } = render(
      <MemoryRouter initialEntries={['/']}>
        <App />
      </MemoryRouter>,
    );

    expect(screen.getByRole('status')).toHaveTextContent('Loading executive overview...');
    unmount();

    // 2. Empty state on ChurnQueuePage
    vi.spyOn(apiClient.churn, 'getQueue').mockResolvedValue({
      tenant_id: 'tenant-demo',
      total_count: 0,
      total_expected_save_value: 0,
      items: [],
    });

    const churnRender = render(
      <MemoryRouter initialEntries={['/churn']}>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByText('No at-risk accounts in queue')).toBeInTheDocument();
    churnRender.unmount();

    // 3. Error state + Retry on OverviewPage
    const overviewSpy = vi
      .spyOn(apiClient.overview, 'get')
      .mockRejectedValueOnce(new Error('Gateway timeout'))
      .mockResolvedValueOnce(MOCK_OVERVIEW);

    render(
      <MemoryRouter initialEntries={['/']}>
        <App />
      </MemoryRouter>,
    );

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Gateway timeout');

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    expect(await screen.findByRole('heading', { name: 'Executive Overview' })).toBeInTheDocument();
    expect(overviewSpy).toHaveBeenCalledTimes(2);
  });

  it('sends user_id (not email) on CS playbook assignment and retries failed drawer detail', async () => {
    const createIntSpy = vi.spyOn(apiClient.churn, 'createIntervention').mockResolvedValue({
      id: 'int-1',
      tenant_id: 'tenant-demo',
      account_id: 'acct-001',
      assigned_to: 'user-admin-1',
      created_by: 'user-admin-1',
      playbook_name: 'Executive Sponsor Check-In',
      status: 'assigned',
      expected_save_value: 48600,
      churn_probability: 0.68,
      recommended_actions: {},
      notes: 'Outreach note',
      outcome: null,
      completed_at: null,
      correlation_id: 'corr-1',
      created_at: '2026-12-16T00:00:00Z',
      updated_at: '2026-12-16T00:00:00Z',
    });
    const detailSpy = vi
      .spyOn(apiClient.churn, 'getDetail')
      .mockRejectedValueOnce(new Error('SHAP timeout'))
      .mockResolvedValueOnce(MOCK_CHURN_DETAIL);

    render(
      <MemoryRouter initialEntries={['/churn?account_id=acct-001']}>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByRole('alert')).toHaveTextContent('SHAP timeout');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Northwind Logistics' })).toBeInTheDocument();
    });
    expect(detailSpy).toHaveBeenCalledTimes(2);

    fireEvent.click(screen.getByRole('button', { name: 'Assign CS Playbook' }));
    await waitFor(() => {
      expect(createIntSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          account_id: 'acct-001',
          assigned_to: 'user-admin-1',
        }),
      );
    });
  });

  it('sends { url } for REST connectors and uses kpis/warning + server params in AuditLogPage', async () => {
    const createConnSpy = vi.spyOn(apiClient.connectors, 'create').mockResolvedValue({
      ...MOCK_CONNECTORS[0],
      id: 'conn-rest-1',
      name: 'Billing API',
      connector_type: 'rest',
      config_json: { url: 'https://api.example.com/metrics' },
    });

    const settingsRender = render(
      <MemoryRouter initialEntries={['/settings']}>
        <App />
      </MemoryRouter>,
    );

    await screen.findByRole('heading', { name: 'Workspace Settings, RBAC & Connectors' });
    fireEvent.change(screen.getByLabelText('Connector Name'), { target: { value: 'Billing API' } });
    fireEvent.change(screen.getByLabelText('Type'), { target: { value: 'rest' } });
    fireEvent.change(screen.getByLabelText('Endpoint URL (required)'), {
      target: { value: 'https://api.example.com/metrics' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Create Connector' }));

    await waitFor(() => {
      expect(createConnSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          connector_type: 'rest',
          config_json: { url: 'https://api.example.com/metrics' },
        }),
      );
    });
    settingsRender.unmount();

    const auditSpy = vi.spyOn(apiClient.audit, 'list').mockResolvedValue(MOCK_AUDIT);
    render(
      <MemoryRouter initialEntries={['/audit']}>
        <App />
      </MemoryRouter>,
    );

    await screen.findByRole('heading', { name: 'Immutable Audit Log & Cascade Trace' });
    fireEvent.change(screen.getByLabelText('Module'), { target: { value: 'kpis' } });
    fireEvent.change(screen.getByLabelText('Severity'), { target: { value: 'warning' } });
    fireEvent.change(screen.getByLabelText('Actor Email'), {
      target: { value: 'analyst@udios.local' },
    });

    await waitFor(() => {
      expect(auditSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          module: 'kpis',
          severity: 'warning',
          actor_email: 'analyst@udios.local',
        }),
      );
    });
  });

  it('infers metric from ?anomaly_id= and submits linked accounts/SKUs in KPI Investigation', async () => {
    const seriesSpy = vi.spyOn(apiClient.kpis, 'getSeries').mockResolvedValue(MOCK_KPI_SERIES);
    const createInvSpy = vi.spyOn(apiClient.kpis, 'createInvestigation').mockResolvedValue({
      id: 'inv-1',
      tenant_id: 'tenant-demo',
      anomaly_id: 'anom-net_revenue_retention-2026-12-15',
      kpi_name: 'net_revenue_retention',
      title: 'NRR drop',
      summary: null,
      severity: 'high',
      status: 'open',
      dimension_slice: {},
      affected_account_ids: ['acct-001'],
      affected_sku_ids: ['sku-ml-02'],
      created_by: 'user-admin-1',
      assigned_to: null,
      correlation_id: 'corr-1',
      created_at: '2026-12-16T00:00:00Z',
      updated_at: '2026-12-16T00:00:00Z',
    });

    render(
      <MemoryRouter initialEntries={['/kpis?anomaly_id=anom-net_revenue_retention-2026-12-15']}>
        <App />
      </MemoryRouter>,
    );

    await screen.findByRole('heading', { name: 'KPI Anomaly & Pareto Explorer' });
    await waitFor(() => {
      expect(seriesSpy).toHaveBeenCalledWith(
        expect.objectContaining({ metric_name: 'net_revenue_retention' }),
      );
    });

    fireEvent.click(screen.getByRole('button', { name: 'Create Investigation' }));
    fireEvent.change(screen.getByLabelText('Affected Account IDs (comma-separated, optional)'), {
      target: { value: 'acct-001' },
    });
    fireEvent.change(screen.getByLabelText('Affected SKU IDs (comma-separated, optional)'), {
      target: { value: 'sku-ml-02' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Submit Investigation' }));

    await waitFor(() => {
      expect(createInvSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          kpi_name: 'net_revenue_retention',
          affected_account_ids: ['acct-001'],
          affected_sku_ids: ['sku-ml-02'],
        }),
      );
    });
  });

  it('disables Pricing simulator for Viewer and keeps Settings table visible on sync error', async () => {
    const viewerUser: UserProfileResponse = {
      ...MOCK_USER,
      user_id: 'user-viewer-1',
      email: 'viewer@udios.local',
      full_name: 'Victor Viewer',
      role: 'Viewer',
    };
    window.localStorage.setItem('udios_auth_user', JSON.stringify(viewerUser));
    vi.spyOn(apiClient.auth, 'me').mockResolvedValue(viewerUser);

    const pricingRender = render(
      <MemoryRouter initialEntries={['/pricing']}>
        <App />
      </MemoryRouter>,
    );

    await screen.findByRole('heading', { name: 'Pricing & Margin Guardrails' });
    expect(screen.getByRole('button', { name: 'Run Discount Simulation' })).toBeDisabled();
    pricingRender.unmount();

    window.localStorage.setItem('udios_auth_user', JSON.stringify(MOCK_USER));
    vi.spyOn(apiClient.auth, 'me').mockResolvedValue(MOCK_USER);
    vi.spyOn(apiClient.connectors, 'list').mockResolvedValue([
      ...MOCK_CONNECTORS,
      {
        ...MOCK_CONNECTORS[0],
        id: 'conn-paused',
        name: 'Paused Feed',
        is_enabled: false,
      },
    ]);
    vi.spyOn(apiClient.connectors, 'sync').mockRejectedValue(new Error('Upstream 502'));

    render(
      <MemoryRouter initialEntries={['/settings']}>
        <App />
      </MemoryRouter>,
    );

    await screen.findByText('Snowflake Billing Export');
    const syncButtons = screen.getAllByRole('button', { name: 'Sync Now' });
    expect(syncButtons[0]).toBeEnabled();
    expect(syncButtons[1]).toBeDisabled();

    fireEvent.click(syncButtons[0]);
    expect(await screen.findByRole('alert')).toHaveTextContent('Connector sync failed.');
    expect(screen.getByText('Snowflake Billing Export')).toBeInTheDocument();
  });

  it('keeps KpiExplorerPage inputs mounted and shows alert banner on subsequent getSeries failure', async () => {
    vi.spyOn(apiClient.kpis, 'getSeries')
      .mockResolvedValueOnce(MOCK_KPI_SERIES)
      .mockRejectedValueOnce(new Error('OLAP query timed out'));

    render(
      <MemoryRouter initialEntries={['/kpis']}>
        <App />
      </MemoryRouter>,
    );

    await screen.findByRole('heading', { name: 'KPI Anomaly & Pareto Explorer' });
    const zInput = screen.getByLabelText('Z threshold numeric value');
    fireEvent.change(zInput, { target: { value: '3.2' } });

    expect(await screen.findByRole('alert')).toHaveTextContent('OLAP query timed out');
    expect(screen.getByLabelText('Z threshold numeric value')).toHaveValue(3.2);
    // Compatible prior Pareto breakdown should remain visible while showing refetch error.
    expect(screen.getByText('EMEA')).toBeInTheDocument();
  });

  it('allows Admin to create and deactivate pricing guardrail rules on /pricing', async () => {
    const createRuleSpy = vi.spyOn(apiClient.pricing, 'createRule').mockResolvedValue({
      id: 'rule-new-1',
      tenant_id: 'tenant-demo',
      name: 'EMEA Floor Guard',
      description: null,
      channel: 'direct',
      segment: 'enterprise',
      plan_tier: 'scale',
      min_gross_margin_pct: 40,
      max_discount_pct: 15,
      cost_floor: 120,
      requires_approval: true,
      is_active: true,
      created_by: 'admin@udios.local',
      created_at: '2026-12-16T00:00:00Z',
      updated_at: '2026-12-16T00:00:00Z',
    });
    const deactivateSpy = vi.spyOn(apiClient.pricing, 'deactivateRule').mockResolvedValue({
      ...MOCK_RULES[0],
      is_active: false,
    });

    render(
      <MemoryRouter initialEntries={['/pricing']}>
        <App />
      </MemoryRouter>,
    );

    await screen.findByRole('button', { name: 'New Guardrail Rule' });
    fireEvent.click(screen.getByRole('button', { name: 'New Guardrail Rule' }));
    fireEvent.change(screen.getByLabelText('Rule Name'), {
      target: { value: 'EMEA Floor Guard' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save Rule' }));

    await waitFor(() => expect(createRuleSpy).toHaveBeenCalledTimes(1));
    expect(createRuleSpy).toHaveBeenCalledWith(
      expect.objectContaining({ name: 'EMEA Floor Guard', channel: 'direct' }),
    );

    const deactivateBtn = await screen.findByRole('button', {
      name: `Deactivate rule ${MOCK_RULES[0].name}`,
    });
    fireEvent.click(deactivateBtn);
    await waitFor(() => expect(deactivateSpy).toHaveBeenCalledWith(MOCK_RULES[0].id));
  });

  it('allows Admin to provision users and update roles in SettingsPage', async () => {
    const createUserSpy = vi.spyOn(apiClient.users, 'create').mockResolvedValue({
      user_id: 'user-new-2',
      tenant_id: 'tenant-demo',
      email: 'jordan@udios.local',
      full_name: 'Jordan Analyst',
      role: 'Analyst',
      is_active: true,
    });
    const updateUserSpy = vi.spyOn(apiClient.users, 'update').mockResolvedValue({
      ...MOCK_USER,
      role: 'CSM',
    });

    render(
      <MemoryRouter initialEntries={['/settings']}>
        <App />
      </MemoryRouter>,
    );

    await screen.findByRole('heading', { name: /User Access Management/i });
    const provisionForm = screen.getByRole('form', { name: 'Provision workspace user' });
    fireEvent.change(within(provisionForm).getByLabelText('Full Name'), {
      target: { value: 'Jordan Analyst' },
    });
    fireEvent.change(within(provisionForm).getByLabelText('Email'), {
      target: { value: 'jordan@udios.local' },
    });
    fireEvent.change(within(provisionForm).getByLabelText('Temporary Password'), {
      target: { value: 'SecurePass123!' },
    });
    fireEvent.click(within(provisionForm).getByRole('button', { name: 'Provision User' }));

    await waitFor(() => expect(createUserSpy).toHaveBeenCalledTimes(1));
    expect(createUserSpy).toHaveBeenCalledWith({
      full_name: 'Jordan Analyst',
      email: 'jordan@udios.local',
      password: 'SecurePass123!',
      role: 'Analyst',
    });

    const roleSelect = screen.getByLabelText(`Role for ${MOCK_USER.email}`);
    fireEvent.change(roleSelect, { target: { value: 'CSM' } });
    await waitFor(() =>
      expect(updateUserSpy).toHaveBeenCalledWith(MOCK_USER.user_id, { role: 'CSM' }),
    );
  });

  it('excludes inactive rules from Pricing simulator dropdown and prevents 422 selection', async () => {
    vi.spyOn(apiClient.pricing, 'listRules').mockResolvedValue([
      { ...MOCK_RULES[0], id: 'rule-inactive-1', name: 'Retired Floor Rule', is_active: false },
      MOCK_RULES[0],
    ]);

    render(
      <MemoryRouter initialEntries={['/pricing']}>
        <App />
      </MemoryRouter>,
    );

    const simSelect = (await screen.findByLabelText('Guardrail Rule')) as HTMLSelectElement;
    expect(simSelect.value).toBe(MOCK_RULES[0].id);
    expect(
      within(simSelect).queryByRole('option', { name: 'Retired Floor Rule' }),
    ).not.toBeInTheDocument();
  });

  it('keeps metric selector visible when switching KPI metric fails on /kpis', async () => {
    vi.spyOn(apiClient.kpis, 'getSeries')
      .mockResolvedValueOnce(MOCK_KPI_SERIES)
      .mockRejectedValueOnce(new Error('Revenue metric unavailable'));

    render(
      <MemoryRouter initialEntries={['/kpis']}>
        <App />
      </MemoryRouter>,
    );

    await screen.findByRole('heading', { name: 'KPI Anomaly & Pareto Explorer' });
    fireEvent.change(screen.getByLabelText('Metric'), { target: { value: 'revenue' } });

    expect(await screen.findByRole('alert')).toHaveTextContent('Revenue metric unavailable');
    expect(screen.getByLabelText('Metric')).toBeInTheDocument();
  });

  it('displays SettingsPage user update 422 error banner and toggle deactivation', async () => {
    const secondUser: UserProfileResponse = {
      user_id: 'user-analyst-9',
      tenant_id: 'tenant-demo',
      email: 'analyst9@udios.local',
      full_name: 'Sam Analyst',
      role: 'Analyst',
      is_active: true,
    };
    vi.spyOn(apiClient.users, 'list').mockResolvedValue({
      tenant_id: 'tenant-demo',
      items: [MOCK_USER, secondUser],
    });
    const updateSpy = vi
      .spyOn(apiClient.users, 'update')
      .mockRejectedValueOnce(new Error('Cannot demote or deactivate the sole active Admin'))
      .mockResolvedValueOnce({ ...secondUser, is_active: false });

    render(
      <MemoryRouter initialEntries={['/settings']}>
        <App />
      </MemoryRouter>,
    );

    const deactivateAdmin = await screen.findByRole('button', {
      name: `Deactivate user ${MOCK_USER.email}`,
    });
    fireEvent.click(deactivateAdmin);
    expect(await screen.findByRole('alert')).toHaveTextContent('Failed to update user status.');

    fireEvent.click(
      screen.getByRole('button', { name: `Deactivate user ${secondUser.email}` }),
    );
    await waitFor(() =>
      expect(updateSpy).toHaveBeenCalledWith(secondUser.user_id, { is_active: false }),
    );
  });
});
