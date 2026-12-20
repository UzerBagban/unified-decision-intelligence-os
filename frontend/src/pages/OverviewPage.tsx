import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Activity,
  AlertOctagon,
  ArrowUpRight,
  DollarSign,
  Percent,
  RefreshCw,
  TrendingUp,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type { IncidentFeedItem, OverviewResponse } from '../api/types';
import { EmptyState, ErrorState, LoadingState } from '../components/DataState';
import { SeverityBadge } from '../components/SeverityBadge';
import { useWorkspace } from '../context/WorkspaceContext';

function formatCurrency(value: number): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: 0,
  }).format(value);
}

function formatTimestamp(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return date.toLocaleString('en-US', {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

function resolveIncidentLink(item: IncidentFeedItem): { to: string; targetLabel: string } {
  const mod = item.module.toLowerCase();
  const entityType = item.entity_type.toLowerCase();
  const meta = item.metadata_json;

  if (
    mod === 'kpi' ||
    mod === 'kpis' ||
    mod === 'kpi_anomaly' ||
    entityType === 'anomaly' ||
    entityType === 'kpi_anomaly' ||
    entityType === 'investigation'
  ) {
    const anomalyId =
      typeof meta.anomaly_id === 'string' && meta.anomaly_id.trim()
        ? meta.anomaly_id.trim()
        : item.entity_id;
    const metricHint =
      typeof meta.metric_name === 'string' && meta.metric_name.trim()
        ? meta.metric_name.trim()
        : typeof meta.kpi_name === 'string' && meta.kpi_name.trim()
          ? meta.kpi_name.trim()
          : '';
    const metricSuffix = metricHint ? `&metric=${encodeURIComponent(metricHint)}` : '';
    return {
      to: `/kpis?anomaly_id=${encodeURIComponent(anomalyId)}${metricSuffix}`,
      targetLabel: 'Inspect in KPI Explorer',
    };
  }

  if (
    mod === 'churn' ||
    mod === 'churn_decision' ||
    entityType === 'account' ||
    entityType === 'churn_account' ||
    entityType === 'intervention'
  ) {
    const accountId =
      typeof meta.account_id === 'string' && meta.account_id.trim()
        ? meta.account_id.trim()
        : item.entity_id;
    return {
      to: `/churn?account_id=${encodeURIComponent(accountId)}`,
      targetLabel: 'Inspect in Churn Queue',
    };
  }

  if (
    mod === 'pricing' ||
    mod === 'pricing_guardrail' ||
    entityType === 'approval_request' ||
    entityType === 'guardrail_rule' ||
    entityType === 'pricing_override'
  ) {
    return {
      to: '/pricing',
      targetLabel: 'Open Pricing Guardrails',
    };
  }

  return {
    to: '/audit',
    targetLabel: 'View in Audit Log',
  };
}

export function OverviewPage() {
  const { user, token, isAuthenticated, isAuthLoading, dateRange } = useWorkspace();
  const [data, setData] = useState<OverviewResponse | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState<number>(0);

  const handleRefresh = useCallback(() => {
    setRefreshTick((t) => t + 1);
  }, []);

  useEffect(() => {
    if (!isAuthenticated) {
      return;
    }

    let cancelled = false;
    const load = async () => {
      await Promise.resolve();
      if (cancelled) {
        return;
      }
      setIsLoading(true);
      setError(null);
      try {
        const res = await apiClient.overview.get({
          start_date: dateRange.startDate,
          end_date: dateRange.endDate,
          limit: 25,
        });
        if (!cancelled) {
          setData(res);
        }
      } catch (err: unknown) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Failed to load executive overview.');
        }
      } finally {
        if (!cancelled) {
          setIsLoading(false);
        }
      }
    };

    void load();

    return () => {
      cancelled = true;
    };
  }, [isAuthenticated, user?.tenant_id, token, dateRange.startDate, dateRange.endDate, refreshTick]);

  if (isAuthLoading || (isAuthenticated && isLoading && !data)) {
    return <LoadingState message="Loading executive overview..." />;
  }

  if (!isAuthenticated) {
    return (
      <EmptyState
        title="Sign in to view Executive Overview"
        description="Use the role switcher or sign in from the header to load workspace KPIs and cross-module incidents."
      />
    );
  }

  if (error && !data) {
    return <ErrorState title="Overview unavailable" message={error} onRetry={handleRefresh} />;
  }

  if (!data) {
    return (
      <EmptyState
        title="No overview data"
        description="No metrics were returned for the selected date range."
        action={
          <button type="button" className="udios-btn udios-btn--secondary" onClick={handleRefresh}>
            <RefreshCw size={15} aria-hidden="true" />
            <span>Reload</span>
          </button>
        }
      />
    );
  }

  const { kpis, incidents } = data;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.5rem' }}>
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '1rem',
        }}
      >
        <div>
          <h1 style={{ margin: 0, fontSize: '1.5rem', fontWeight: 700 }}>Executive Overview</h1>
          <p style={{ margin: '0.25rem 0 0', fontSize: '0.875rem', color: 'var(--udios-text-muted)' }}>
            Workspace snapshot from {data.start_date} to {data.end_date}
          </p>
        </div>

        <button
          type="button"
          className="udios-btn udios-btn--secondary"
          onClick={handleRefresh}
          disabled={isLoading}
        >
          <RefreshCw size={15} aria-hidden="true" />
          <span>{isLoading ? 'Refreshing...' : 'Refresh'}</span>
        </button>
      </div>

      {error ? (
        <div className="udios-banner udios-banner--warning" role="alert">
          Refresh failed: {error}
        </div>
      ) : null}

      <section aria-label="Key performance indicators">
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))',
            gap: '1rem',
          }}
        >
          <article className="udios-card">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
              <span style={{ fontSize: '0.8125rem', fontWeight: 600, color: 'var(--udios-text-muted)' }}>
                Net Revenue Retention
              </span>
              <TrendingUp size={18} aria-hidden="true" style={{ color: 'var(--udios-primary)' }} />
            </div>
            <div className="udios-kpi-value" style={{ marginTop: '0.5rem', fontSize: '1.75rem', fontWeight: 700 }}>
              {kpis.net_revenue_retention.toFixed(1)}%
            </div>
            <div style={{ marginTop: '0.25rem', fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
              {kpis.total_accounts} accounts · {formatCurrency(kpis.total_arr)} total ARR
            </div>
          </article>

          <article className="udios-card">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
              <span style={{ fontSize: '0.8125rem', fontWeight: 600, color: 'var(--udios-text-muted)' }}>
                Gross Margin %
              </span>
              <Percent size={18} aria-hidden="true" style={{ color: 'var(--udios-success-text)' }} />
            </div>
            <div style={{ marginTop: '0.5rem', fontSize: '1.75rem', fontWeight: 700 }}>
              {kpis.gross_margin_pct.toFixed(1)}%
            </div>
            <div style={{ marginTop: '0.25rem', fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
              {kpis.floor_breach_count} pricing floor {kpis.floor_breach_count === 1 ? 'breach' : 'breaches'}
            </div>
          </article>

          <article className="udios-card">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
              <span style={{ fontSize: '0.8125rem', fontWeight: 600, color: 'var(--udios-text-muted)' }}>
                Active Critical Anomalies
              </span>
              <AlertOctagon
                size={18}
                aria-hidden="true"
                style={{
                  color:
                    kpis.active_critical_anomalies > 0
                      ? 'var(--udios-critical-text)'
                      : 'var(--udios-text-muted)',
                }}
              />
            </div>
            <div style={{ marginTop: '0.5rem', fontSize: '1.75rem', fontWeight: 700 }}>
              {kpis.active_critical_anomalies}
            </div>
            <div style={{ marginTop: '0.25rem', fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
              <Link to="/kpis" style={{ color: 'var(--udios-primary)', fontWeight: 600 }}>
                Open KPI Explorer
              </Link>
            </div>
          </article>

          <article className="udios-card">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
              <span style={{ fontSize: '0.8125rem', fontWeight: 600, color: 'var(--udios-text-muted)' }}>
                Expected Save Value at Risk
              </span>
              <DollarSign size={18} aria-hidden="true" style={{ color: 'var(--udios-warning-text)' }} />
            </div>
            <div className="udios-kpi-value" style={{ marginTop: '0.5rem', fontSize: '1.75rem', fontWeight: 700 }}>
              {formatCurrency(kpis.expected_save_value_at_risk)}
            </div>
            <div style={{ marginTop: '0.25rem', fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
              {kpis.at_risk_accounts} at-risk {kpis.at_risk_accounts === 1 ? 'account' : 'accounts'} ·{' '}
              <Link to="/churn" style={{ color: 'var(--udios-primary)', fontWeight: 600 }}>
                View queue
              </Link>
            </div>
          </article>
        </div>
      </section>

      <section aria-labelledby="incident-feed-heading" className="udios-card">
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            marginBottom: '1rem',
            gap: '0.75rem',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
            <Activity size={18} aria-hidden="true" style={{ color: 'var(--udios-primary)' }} />
            <h2 id="incident-feed-heading" style={{ margin: 0, fontSize: '1.125rem', fontWeight: 700 }}>
              Cross-Module Incident Feed
            </h2>
          </div>
          <span style={{ fontSize: '0.8125rem', color: 'var(--udios-text-muted)', whiteSpace: 'nowrap' }}>
            {incidents.length} {incidents.length === 1 ? 'event' : 'events'}
          </span>
        </div>

        {incidents.length === 0 ? (
          <EmptyState
            title="No incidents in this window"
            description="All KPIs, churn risk scores, and pricing guardrails are within expected bounds."
          />
        ) : (
          <ul
            style={{
              listStyle: 'none',
              margin: 0,
              padding: 0,
              display: 'flex',
              flexDirection: 'column',
              gap: '0.625rem',
            }}
          >
            {incidents.map((item) => {
              const { to, targetLabel } = resolveIncidentLink(item);
              return (
                <li key={item.id}>
                  <Link
                    to={to}
                    aria-label={`${item.severity} ${item.module} ${item.action}: ${targetLabel}`}
                    style={{
                      display: 'flex',
                      flexWrap: 'wrap',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: '0.75rem',
                      padding: '0.875rem 1rem',
                      borderRadius: 'var(--udios-radius-md)',
                      border: '1px solid var(--udios-border-subtle)',
                      backgroundColor: 'var(--udios-surface)',
                      textDecoration: 'none',
                      color: 'inherit',
                      transition: 'background-color 0.15s ease, border-color 0.15s ease',
                    }}
                  >
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem', minWidth: 0, flex: 1 }}>
                      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '0.5rem' }}>
                        <SeverityBadge severity={item.severity} />
                        <span
                          style={{
                            fontSize: '0.75rem',
                            fontWeight: 600,
                            textTransform: 'uppercase',
                            letterSpacing: '0.04em',
                            color: 'var(--udios-text-secondary)',
                            backgroundColor: 'var(--udios-surface-subtle)',
                            padding: '0.15rem 0.45rem',
                            borderRadius: 'var(--udios-radius-sm)',
                          }}
                        >
                          {item.module}
                        </span>
                        <span style={{ fontWeight: 600, fontSize: '0.9375rem' }}>{item.action}</span>
                        <span style={{ fontSize: '0.8125rem', color: 'var(--udios-text-muted)' }}>
                          ({item.entity_type}: {item.entity_id})
                        </span>
                      </div>
                      {item.rationale ? (
                        <p style={{ margin: 0, fontSize: '0.875rem', color: 'var(--udios-text-secondary)' }}>
                          {item.rationale}
                        </p>
                      ) : null}
                      <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
                        {formatTimestamp(item.created_at)}
                        {item.actor_email ? ` · ${item.actor_email}` : ''}
                        {item.actor_role ? ` (${item.actor_role})` : ''}
                      </div>
                    </div>

                    <span
                      style={{
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: '0.3rem',
                        fontSize: '0.8125rem',
                        fontWeight: 600,
                        color: 'var(--udios-primary)',
                        whiteSpace: 'nowrap',
                      }}
                    >
                      <span>{targetLabel}</span>
                      <ArrowUpRight size={15} aria-hidden="true" />
                    </span>
                  </Link>
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </div>
  );
}
