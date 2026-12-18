import { useCallback, useEffect, useMemo, useState } from 'react';
import { Filter, Link2, RotateCcw } from 'lucide-react';
import { ApiError, apiClient } from '../api/client';
import type { AuditLogEntryResponse } from '../api/types';
import { EmptyState, ErrorState, LoadingState } from '../components/DataState';
import { SeverityBadge } from '../components/SeverityBadge';
import { useWorkspace } from '../context/WorkspaceContext';

type ModuleFilter = 'all' | 'pricing' | 'kpis' | 'churn' | 'connectors' | 'rbac';
type SeverityFilter = 'all' | 'info' | 'warning' | 'critical' | 'high' | 'medium' | 'low';

const MODULE_OPTIONS: ModuleFilter[] = ['all', 'pricing', 'kpis', 'churn', 'connectors', 'rbac'];
const SEVERITY_OPTIONS: SeverityFilter[] = [
  'all',
  'info',
  'warning',
  'critical',
  'high',
  'medium',
  'low',
];

function formatTimestamp(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return date.toLocaleString('en-US', {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

export function AuditLogPage() {
  const { user, token, isAuthenticated, dateRange } = useWorkspace();

  const [moduleFilter, setModuleFilter] = useState<ModuleFilter>('all');
  const [severityFilter, setSeverityFilter] = useState<SeverityFilter>('all');
  const [actorEmailFilter, setActorEmailFilter] = useState<string>('');
  const [correlationFilter, setCorrelationFilter] = useState<string>('');
  const [debouncedActorEmail, setDebouncedActorEmail] = useState<string>('');
  const [debouncedCorrelation, setDebouncedCorrelation] = useState<string>('');
  const [applyDateRange, setApplyDateRange] = useState<boolean>(true);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedActorEmail(actorEmailFilter);
      setDebouncedCorrelation(correlationFilter);
    }, 150);
    return () => window.clearTimeout(timer);
  }, [actorEmailFilter, correlationFilter]);

  const [entries, setEntries] = useState<AuditLogEntryResponse[]>([]);
  const [totalCount, setTotalCount] = useState<number>(0);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState<number>(0);

  const triggerReload = useCallback(() => {
    setIsLoading(true);
    setError(null);
    setRefreshTick((t) => t + 1);
  }, []);

  useEffect(() => {
    if (!isAuthenticated) {
      return;
    }

    let cancelled = false;

    const loadAudit = async () => {
      await Promise.resolve();
      if (cancelled) {
        return;
      }
      setIsLoading(true);
      try {
        const response = await apiClient.audit.list({
          module: moduleFilter === 'all' ? undefined : moduleFilter,
          severity: severityFilter === 'all' ? undefined : severityFilter,
          actor_email: debouncedActorEmail.trim() || undefined,
          correlation_id: debouncedCorrelation.trim() || undefined,
          start_date: applyDateRange ? dateRange.startDate : undefined,
          end_date: applyDateRange ? dateRange.endDate : undefined,
          limit: 200,
        });
        if (!cancelled) {
          setEntries(response.items);
          setTotalCount(response.total_count);
          setError(null);
        }
      } catch (err: unknown) {
        if (!cancelled) {
          const message = err instanceof ApiError ? err.detail : 'Failed to load audit log.';
          setError(message);
        }
      } finally {
        if (!cancelled) {
          setIsLoading(false);
        }
      }
    };

    void loadAudit();

    return () => {
      cancelled = true;
    };
  }, [
    isAuthenticated,
    user?.tenant_id,
    token,
    moduleFilter,
    severityFilter,
    debouncedActorEmail,
    debouncedCorrelation,
    applyDateRange,
    dateRange.startDate,
    dateRange.endDate,
    refreshTick,
  ]);

  const filteredEntries = useMemo(() => {
    const emailNeedle = actorEmailFilter.trim().toLowerCase();
    const corrNeedle = correlationFilter.trim().toLowerCase();

    return entries.filter((entry) => {
      if (emailNeedle) {
        const actor = (entry.actor_email ?? '').toLowerCase();
        if (!actor.includes(emailNeedle)) {
          return false;
        }
      }

      if (corrNeedle) {
        const corr = (entry.correlation_id ?? '').toLowerCase();
        if (!corr.includes(corrNeedle)) {
          return false;
        }
      }

      if (applyDateRange && entry.created_at.length >= 10) {
        const day = entry.created_at.slice(0, 10);
        if (day < dateRange.startDate || day > dateRange.endDate) {
          return false;
        }
      }

      return true;
    });
  }, [entries, actorEmailFilter, correlationFilter, applyDateRange, dateRange]);

  function handleResetFilters() {
    setModuleFilter('all');
    setSeverityFilter('all');
    setActorEmailFilter('');
    setCorrelationFilter('');
    setApplyDateRange(true);
  }

  if (!isAuthenticated) {
    return (
      <EmptyState
        title="Sign in to inspect the Audit Log"
        description="Authenticate via Settings to view immutable cross-module decision records and cascade traces."
      />
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.5rem' }}>
      <header>
        <h1 style={{ margin: 0, fontSize: '1.375rem', fontWeight: 700 }}>
          Immutable Audit Log &amp; Cascade Trace
        </h1>
        <p style={{ margin: '0.25rem 0 0', color: 'var(--udios-text-secondary)', fontSize: '0.9rem' }}>
          Append-only governance timeline across pricing, KPIs, churn, and connectors. Click any{' '}
          <code>correlation_id</code> chip to trace cross-module cascades (e.g.,{' '}
          <code>guardrail.breached</code> &rarr; <code>anomaly.detected</code> &rarr;{' '}
          <code>churn.risk_spiked</code>).
        </p>
      </header>

      {/* Filter Bar */}
      <section className="udios-card" aria-labelledby="audit-filters-heading">
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            marginBottom: '0.875rem',
            flexWrap: 'wrap',
            gap: '0.5rem',
          }}
        >
          <h2
            id="audit-filters-heading"
            style={{
              margin: 0,
              fontSize: '0.95rem',
              fontWeight: 600,
              display: 'inline-flex',
              alignItems: 'center',
              gap: '0.4rem',
            }}
          >
            <Filter size={16} aria-hidden="true" />
            <span>Timeline Filters</span>
          </h2>

          <button
            type="button"
            className="udios-btn udios-btn--ghost"
            style={{ padding: '0.3rem 0.6rem', fontSize: '0.8125rem' }}
            onClick={handleResetFilters}
          >
            <RotateCcw size={14} aria-hidden="true" />
            <span>Reset Filters</span>
          </button>
        </div>

        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
            gap: '0.875rem',
          }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
            <label htmlFor="audit-module-filter" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
              Module
            </label>
            <select
              id="audit-module-filter"
              className="udios-select"
              value={moduleFilter}
              onChange={(e) => setModuleFilter(e.target.value as ModuleFilter)}
            >
              {MODULE_OPTIONS.map((mod) => (
                <option key={mod} value={mod}>
                  {mod === 'all' ? 'All modules' : mod}
                </option>
              ))}
            </select>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
            <label htmlFor="audit-severity-filter" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
              Severity
            </label>
            <select
              id="audit-severity-filter"
              className="udios-select"
              value={severityFilter}
              onChange={(e) => setSeverityFilter(e.target.value as SeverityFilter)}
            >
              {SEVERITY_OPTIONS.map((sev) => (
                <option key={sev} value={sev}>
                  {sev === 'all' ? 'All severities' : sev}
                </option>
              ))}
            </select>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
            <label htmlFor="audit-actor-filter" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
              Actor Email
            </label>
            <input
              id="audit-actor-filter"
              type="text"
              className="udios-input"
              placeholder="e.g. admin@udios.local"
              value={actorEmailFilter}
              onChange={(e) => setActorEmailFilter(e.target.value)}
            />
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
            <label htmlFor="audit-correlation-filter" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
              Correlation ID
            </label>
            <input
              id="audit-correlation-filter"
              type="text"
              className="udios-input"
              placeholder="Filter cascade correlation_id..."
              value={correlationFilter}
              onChange={(e) => setCorrelationFilter(e.target.value)}
            />
          </div>
        </div>

        <div
          style={{
            marginTop: '0.875rem',
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '0.75rem',
            fontSize: '0.8125rem',
          }}
        >
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: '0.45rem', cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={applyDateRange}
              onChange={(e) => setApplyDateRange(e.target.checked)}
            />
            <span>
              Restrict to workspace date range ({dateRange.startDate} to {dateRange.endDate})
            </span>
          </label>

          <div aria-live="polite" style={{ color: 'var(--udios-text-secondary)', fontWeight: 500 }}>
            Showing {filteredEntries.length} of {totalCount} audit entries
            {correlationFilter.trim() ? ` matching correlation "${correlationFilter.trim()}"` : ''}
          </div>
        </div>
      </section>

      {/* Timeline Table */}
      <section className="udios-card" aria-labelledby="audit-timeline-heading">
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            marginBottom: '1rem',
            flexWrap: 'wrap',
            gap: '0.5rem',
          }}
        >
          <h2 id="audit-timeline-heading" style={{ margin: 0, fontSize: '1.05rem', fontWeight: 600 }}>
            Append-Only Event Timeline
          </h2>

          {correlationFilter.trim() ? (
            <button
              type="button"
              className="udios-btn udios-btn--secondary"
              style={{ padding: '0.3rem 0.65rem', fontSize: '0.8125rem' }}
              onClick={() => setCorrelationFilter('')}
            >
              <Link2 size={14} aria-hidden="true" />
              <span>Clear correlation filter: {correlationFilter.trim()}</span>
            </button>
          ) : null}
        </div>

        {isLoading ? (
          <LoadingState message="Loading immutable audit log..." />
        ) : error ? (
          <ErrorState message={error} onRetry={triggerReload} />
        ) : filteredEntries.length === 0 ? (
          <EmptyState
            title="No matching audit events"
            description="Adjust module, severity, actor, correlation ID, or workspace date range filters."
            action={
              <button type="button" className="udios-btn udios-btn--secondary" onClick={handleResetFilters}>
                Reset all filters
              </button>
            }
          />
        ) : (
          <div className="udios-table-wrap">
            <table className="udios-table">
              <thead>
                <tr>
                  <th scope="col">Timestamp</th>
                  <th scope="col">Severity</th>
                  <th scope="col">Module</th>
                  <th scope="col">Action</th>
                  <th scope="col">Actor / Role</th>
                  <th scope="col">Entity</th>
                  <th scope="col">Rationale</th>
                  <th scope="col">Correlation ID</th>
                </tr>
              </thead>
              <tbody>
                {filteredEntries.map((entry) => (
                  <tr key={entry.id}>
                    <td style={{ whiteSpace: 'nowrap', fontSize: '0.8125rem' }}>
                      {formatTimestamp(entry.created_at)}
                    </td>
                    <td>
                      <SeverityBadge severity={entry.severity} />
                    </td>
                    <td>
                      <code>{entry.module}</code>
                    </td>
                    <td style={{ fontWeight: 600 }}>{entry.action}</td>
                    <td>
                      <div>{entry.actor_email ?? 'system'}</div>
                      <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
                        {entry.actor_role ?? 'Automated'}
                      </div>
                    </td>
                    <td>
                      <span style={{ fontSize: '0.8125rem' }}>
                        {entry.entity_type}:<code>{entry.entity_id}</code>
                      </span>
                    </td>
                    <td style={{ maxWidth: '280px' }}>{entry.rationale ?? '—'}</td>
                    <td>
                      {entry.correlation_id ? (
                        <button
                          type="button"
                          className="udios-btn udios-btn--secondary"
                          style={{
                            padding: '0.2rem 0.5rem',
                            fontSize: '0.75rem',
                            borderRadius: '9999px',
                          }}
                          onClick={() => setCorrelationFilter(entry.correlation_id ?? '')}
                          aria-label={`Filter by correlation ID ${entry.correlation_id}`}
                        >
                          <Link2 size={12} aria-hidden="true" />
                          <span>{entry.correlation_id}</span>
                        </button>
                      ) : (
                        <span style={{ color: 'var(--udios-text-muted)', fontSize: '0.8125rem' }}>—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
