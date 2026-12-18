import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, apiClient, setApiToken } from '../api/client';
import { EmptyState, ErrorState, LoadingState } from '../components/DataState';
import { SeverityBadge } from '../components/SeverityBadge';
import { WorkspaceProvider, useWorkspace } from '../context/WorkspaceContext';

describe('SeverityBadge', () => {
  it('always pairs an icon with a visible text label', () => {
    const { container } = render(
      <div>
        <SeverityBadge severity="critical" />
        <SeverityBadge severity="warning" />
        <SeverityBadge severity="normal" />
      </div>,
    );

    expect(screen.getByText('Critical')).toBeInTheDocument();
    expect(screen.getByText('Warning')).toBeInTheDocument();
    expect(screen.getByText('Normal')).toBeInTheDocument();
    expect(container.querySelectorAll('svg')).toHaveLength(3);
  });
});

describe('DataState components', () => {
  it('renders LoadingState with polite status role', () => {
    render(<LoadingState message="Scanning KPIs..." />);
    const status = screen.getByRole('status');
    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(screen.getByText('Scanning KPIs...')).toBeInTheDocument();
  });

  it('renders EmptyState with title and description', () => {
    render(<EmptyState title="No anomalies" description="All metrics within corridor." />);
    expect(screen.getByRole('status')).toBeInTheDocument();
    expect(screen.getByText('No anomalies')).toBeInTheDocument();
    expect(screen.getByText('All metrics within corridor.')).toBeInTheDocument();
  });

  it('renders ErrorState with alert role and invokes onRetry', () => {
    const onRetry = vi.fn();
    render(<ErrorState message="Gateway timeout" onRetry={onRetry} />);
    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.getByText('Gateway timeout')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });
});

function DeepLinkHarness() {
  const {
    selectedAccountId,
    selectedAnomalyId,
    setAccountId,
    setAnomalyId,
    navigateToAccount,
    navigateToAnomaly,
  } = useWorkspace();
  const location = useLocation();

  return (
    <div>
      <div data-testid="path">{location.pathname + location.search}</div>
      <div data-testid="account-id">{selectedAccountId ?? 'none'}</div>
      <div data-testid="anomaly-id">{selectedAnomalyId ?? 'none'}</div>
      <button type="button" onClick={() => setAccountId('acc-42')}>
        Set Account
      </button>
      <button type="button" onClick={() => setAnomalyId('anom-9')}>
        Set Anomaly
      </button>
      <button type="button" onClick={() => navigateToAccount('acc-99')}>
        Go Account
      </button>
      <button type="button" onClick={() => navigateToAnomaly('anom-77')}>
        Go Anomaly
      </button>
    </div>
  );
}

describe('WorkspaceContext deep-link helpers', () => {
  it('reads and updates account_id and anomaly_id query params', () => {
    render(
      <MemoryRouter initialEntries={['/?account_id=acc-1']}>
        <WorkspaceProvider>
          <DeepLinkHarness />
        </WorkspaceProvider>
      </MemoryRouter>,
    );

    expect(screen.getByTestId('account-id')).toHaveTextContent('acc-1');
    fireEvent.click(screen.getByRole('button', { name: 'Set Anomaly' }));
    expect(screen.getByTestId('anomaly-id')).toHaveTextContent('anom-9');

    fireEvent.click(screen.getByRole('button', { name: 'Go Account' }));
    expect(screen.getByTestId('path')).toHaveTextContent('/churn?account_id=acc-99');

    fireEvent.click(screen.getByRole('button', { name: 'Go Anomaly' }));
    expect(screen.getByTestId('path')).toHaveTextContent('/kpis?anomaly_id=anom-77');
  });
});

describe('apiClient', () => {
  afterEach(() => {
    setApiToken(null);
    vi.restoreAllMocks();
  });

  it('injects JWT bearer header and validates overview response', async () => {
    setApiToken('jwt-test-token');
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          tenant_id: 't-1',
          start_date: '2026-11-01',
          end_date: '2026-12-01',
          kpis: {
            net_revenue_retention: 108.5,
            gross_margin_pct: 74.2,
            active_critical_anomalies: 2,
            expected_save_value_at_risk: 120000,
            total_arr: 2500000,
            total_accounts: 50,
            at_risk_accounts: 6,
            floor_breach_count: 1,
          },
          incidents: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );

    const overview = await apiClient.overview.get({
      start_date: '2026-11-01',
      end_date: '2026-12-01',
    });

    expect(overview.tenant_id).toBe('t-1');
    expect(overview.kpis.net_revenue_retention).toBe(108.5);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const [, init] = fetchSpy.mock.calls[0];
    const headers = new Headers(init?.headers);
    expect(headers.get('Authorization')).toBe('Bearer jwt-test-token');
  });

  it('throws ApiError on HTTP error status', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ detail: 'Forbidden role' }), {
        status: 403,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    await expect(apiClient.pricing.listRules()).rejects.toEqual(
      expect.objectContaining({
        name: 'ApiError',
        status: 403,
        detail: 'Forbidden role',
      }),
    );
    await waitFor(() => {
      expect(ApiError).toBeDefined();
    });
  });
});
