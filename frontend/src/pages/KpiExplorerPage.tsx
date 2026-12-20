import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  AlertTriangle,
  CheckCircle2,
  Plus,
  RefreshCw,
  Search,
  SlidersHorizontal,
  X,
} from 'lucide-react';
import {
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { apiClient } from '../api/client';
import type {
  AllowedDimension,
  AnomalyPoint,
  InvestigationResponse,
  InvestigationSeverity,
  KPIDrilldownResponse,
  KPISeriesResponse,
} from '../api/types';
import { EmptyState, ErrorState, LoadingState } from '../components/DataState';
import { SeverityBadge } from '../components/SeverityBadge';
import { useDialogFocusTrap } from '../components/useDialogFocusTrap';
import { useWorkspace } from '../context/WorkspaceContext';

type KpiMetric = 'gross_margin_pct' | 'net_revenue_retention' | 'daily_revenue';

const METRIC_OPTIONS: Array<{ value: KpiMetric; label: string; unit: 'pct' | 'currency' }> = [
  { value: 'gross_margin_pct', label: 'Gross Margin %', unit: 'pct' },
  { value: 'net_revenue_retention', label: 'Net Revenue Retention %', unit: 'pct' },
  { value: 'daily_revenue', label: 'Daily Revenue ($)', unit: 'currency' },
];

const DIMENSION_OPTIONS: Array<{ value: AllowedDimension; label: string }> = [
  { value: 'region', label: 'Region' },
  { value: 'channel', label: 'Channel' },
  { value: 'segment', label: 'Segment' },
  { value: 'plan_tier', label: 'Plan Tier' },
];

const SEVERITY_OPTIONS: InvestigationSeverity[] = [
  'critical',
  'high',
  'medium',
  'warning',
  'low',
  'info',
];

function formatMetricValue(value: number, metric: KpiMetric): string {
  if (metric === 'daily_revenue') {
    return new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency: 'USD',
      maximumFractionDigits: 0,
    }).format(value);
  }
  return `${value.toFixed(2)}%`;
}

interface CustomDotProps {
  cx?: number;
  cy?: number;
  payload?: AnomalyPoint;
  index?: number;
}

function AnomalyMarkerDot({ cx, cy, payload, index }: CustomDotProps) {
  if (cx === undefined || cy === undefined || !payload || !payload.is_anomaly) {
    return null;
  }
  const fill = payload.severity === 'critical' ? '#b91c1c' : '#d97706';
  return (
    <circle
      key={`anomaly-dot-${payload.metric_date}-${index ?? 0}`}
      cx={cx}
      cy={cy}
      r={6}
      fill={fill}
      stroke="#ffffff"
      strokeWidth={2}
    />
  );
}

function inferMetricFromAnomalyId(
  anomalyId: string | null,
  explicitMetric: string | null,
): KpiMetric | null {
  const candidates: string[] = [];
  if (explicitMetric) {
    candidates.push(explicitMetric);
  }
  if (anomalyId) {
    candidates.push(anomalyId);
  }
  for (const text of candidates) {
    for (const opt of METRIC_OPTIONS) {
      if (text.includes(opt.value)) {
        return opt.value;
      }
    }
  }
  return null;
}

export function KpiExplorerPage() {
  const {
    user,
    token,
    isAuthenticated,
    isAuthLoading,
    dateRange,
    selectedAnomalyId,
    setAnomalyId,
  } = useWorkspace();
  const [searchParams] = useSearchParams();
  const explicitMetricParam = searchParams.get('metric');

  const inferredMetric = inferMetricFromAnomalyId(selectedAnomalyId, explicitMetricParam);
  const [manualMetricChoice, setManualMetricChoice] = useState<{
    anomalyId: string | null;
    metric: KpiMetric;
  } | null>(null);
  const metric: KpiMetric =
    manualMetricChoice && manualMetricChoice.anomalyId === selectedAnomalyId
      ? manualMetricChoice.metric
      : (inferredMetric ?? 'gross_margin_pct');
  const [zThreshold, setZThreshold] = useState<number>(2.5);
  const [zDraft, setZDraft] = useState<string>('2.5');
  const [dimension, setDimension] = useState<AllowedDimension>('region');
  const [targetDateChoice, setTargetDateChoice] = useState<{
    anomalyId: string | null;
    date: string | null;
  } | null>(null);
  const selectedTargetDate =
    targetDateChoice && targetDateChoice.anomalyId === selectedAnomalyId
      ? targetDateChoice.date
      : null;

  const [seriesData, setSeriesData] = useState<KPISeriesResponse | null>(null);
  const [isSeriesLoading, setIsSeriesLoading] = useState<boolean>(false);
  const [seriesError, setSeriesError] = useState<string | null>(null);
  const [scanAnnouncement, setScanAnnouncement] = useState<string>('');

  const [drilldownData, setDrilldownData] = useState<KPIDrilldownResponse | null>(null);
  const [isDrilldownLoading, setIsDrilldownLoading] = useState<boolean>(false);
  const [drilldownError, setDrilldownError] = useState<string | null>(null);
  const [investigations, setInvestigations] = useState<InvestigationResponse[]>([]);

  const [refreshTick, setRefreshTick] = useState<number>(0);

  // Investigation Modal state
  const [isModalOpen, setIsModalOpen] = useState<boolean>(false);
  const modalRef = useRef<HTMLDivElement | null>(null);
  useDialogFocusTrap(isModalOpen, modalRef);
  const [invTitle, setInvTitle] = useState<string>('');
  const [invSummary, setInvSummary] = useState<string>('');
  const [invSeverity, setInvSeverity] = useState<InvestigationSeverity>('high');
  const [invAccountIds, setInvAccountIds] = useState<string>('');
  const [invSkuIds, setInvSkuIds] = useState<string>('');
  const [invRationale, setInvRationale] = useState<string>('');
  const [isSubmittingInv, setIsSubmittingInv] = useState<boolean>(false);
  const [invFeedback, setInvFeedback] = useState<{
    type: 'success' | 'error';
    message: string;
  } | null>(null);

  const canCreateInvestigation =
    user?.role === 'Analyst' || user?.role === 'CSM' || user?.role === 'Admin';

  const handleRefresh = useCallback(() => {
    setRefreshTick((t) => t + 1);
  }, []);

  // Fetch KPI time series
  useEffect(() => {
    if (!isAuthenticated) {
      return;
    }

    let cancelled = false;
    const loadSeries = async () => {
      await Promise.resolve();
      if (cancelled) {
        return;
      }
      setIsSeriesLoading(true);
      setSeriesError(null);
      try {
        const [res, invList] = await Promise.all([
          apiClient.kpis.getSeries({
            metric_name: metric,
            start_date: dateRange.startDate,
            end_date: dateRange.endDate,
            z_threshold: zThreshold,
          }),
          apiClient.kpis
            .listInvestigations({ limit: 20 })
            .catch(() => [] as InvestigationResponse[]),
        ]);
        if (!cancelled) {
          setSeriesData(res);
          setInvestigations(invList);
          setScanAnnouncement(
            `KPI scan complete for ${metric}: ${res.anomalies.length} anomalies detected.`,
          );
        }
      } catch (err: unknown) {
        if (!cancelled) {
          setSeriesError(err instanceof Error ? err.message : 'Failed to load KPI series.');
        }
      } finally {
        if (!cancelled) {
          setIsSeriesLoading(false);
        }
      }
    };

    void loadSeries();

    return () => {
      cancelled = true;
    };
  }, [
    isAuthenticated,
    user?.tenant_id,
    token,
    metric,
    dateRange.startDate,
    dateRange.endDate,
    zThreshold,
    refreshTick,
  ]);

  const activeSeries = useMemo(
    () => (seriesData && seriesData.metric_name === metric ? seriesData : null),
    [seriesData, metric],
  );

  // Determine effective target date for Pareto drilldown
  const effectiveTargetDate = useMemo(() => {
    if (selectedTargetDate) {
      return selectedTargetDate;
    }
    if (activeSeries) {
      if (selectedAnomalyId) {
        const matched = activeSeries.points.find(
          (p) =>
            selectedAnomalyId.includes(p.metric_date) || p.metric_date === selectedAnomalyId,
        );
        if (matched) {
          return matched.metric_date;
        }
      }
      if (activeSeries.anomalies.length > 0) {
        return activeSeries.anomalies[activeSeries.anomalies.length - 1].metric_date;
      }
      if (activeSeries.points.length > 0) {
        return activeSeries.points[activeSeries.points.length - 1].metric_date;
      }
    }
    return dateRange.endDate;
  }, [selectedTargetDate, activeSeries, selectedAnomalyId, dateRange.endDate]);

  // Fetch dimensional Pareto drilldown
  useEffect(() => {
    if (
      !isAuthenticated ||
      !activeSeries ||
      !effectiveTargetDate
    ) {
      return;
    }

    let cancelled = false;
    const loadDrilldown = async () => {
      await Promise.resolve();
      if (cancelled) {
        return;
      }
      setIsDrilldownLoading(true);
      setDrilldownError(null);
      try {
        const res = await apiClient.kpis.getDrilldown({
          metric_name: metric,
          dimension,
          target_date: effectiveTargetDate,
        });
        if (!cancelled) {
          setDrilldownData(res);
        }
      } catch (err: unknown) {
        if (!cancelled) {
          setDrilldownError(
            err instanceof Error ? err.message : 'Failed to load dimensional Pareto drilldown.',
          );
        }
      } finally {
        if (!cancelled) {
          setIsDrilldownLoading(false);
        }
      }
    };

    void loadDrilldown();

    return () => {
      cancelled = true;
    };
  }, [isAuthenticated, user?.tenant_id, token, activeSeries, metric, dimension, effectiveTargetDate, refreshTick]);

  // Escape key handler for modal
  useEffect(() => {
    if (!isModalOpen) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setIsModalOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isModalOpen]);

  const isManualMetricOverride =
    manualMetricChoice !== null &&
    manualMetricChoice.anomalyId === selectedAnomalyId &&
    inferredMetric !== metric;
  const activeAnomalyId =
    selectedAnomalyId && !selectedTargetDate && !isManualMetricOverride
      ? selectedAnomalyId
      : `${metric}:${effectiveTargetDate}`;

  const openInvestigationModal = () => {
    setInvTitle(`Investigate ${metric} anomaly on ${effectiveTargetDate}`);
    setInvSummary(
      `Triggered from KPI Explorer (${dimension} Pareto drilldown for ${effectiveTargetDate}, |Z| >= ${zThreshold.toFixed(1)}).`,
    );
    setInvSeverity('high');
    setInvAccountIds('');
    setInvSkuIds('');
    setInvRationale(`Anomaly ID ${activeAnomalyId}`);
    setInvFeedback(null);
    setIsModalOpen(true);
  };

  const handleCreateInvestigation = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!canCreateInvestigation || isSubmittingInv) {
      return;
    }

    const anomalyIdToSubmit = activeAnomalyId;
    const parsedAccountIds = invAccountIds
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
    const parsedSkuIds = invSkuIds
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);

    setIsSubmittingInv(true);
    setInvFeedback(null);

    try {
      const created = await apiClient.kpis.createInvestigation({
        anomaly_id: anomalyIdToSubmit,
        kpi_name: metric,
        title: invTitle.trim(),
        summary: invSummary.trim() || null,
        severity: invSeverity,
        dimension_slice: {
          dimension,
          target_date: effectiveTargetDate,
          z_threshold: zThreshold,
        },
        affected_account_ids: parsedAccountIds,
        affected_sku_ids: parsedSkuIds,
        rationale: invRationale.trim() || null,
      });
      setInvestigations((prev) => [created, ...prev]);
      setInvFeedback({
        type: 'success',
        message: `Investigation "${created.title}" created (ID: ${created.id}).`,
      });
    } catch (err: unknown) {
      setInvFeedback({
        type: 'error',
        message: err instanceof Error ? err.message : 'Failed to create investigation.',
      });
    } finally {
      setIsSubmittingInv(false);
    }
  };

  if (isAuthLoading || (isAuthenticated && isSeriesLoading && !seriesData)) {
    return <LoadingState message="Loading KPI anomaly explorer..." />;
  }

  if (!isAuthenticated) {
    return (
      <EmptyState
        title="Sign in to explore KPI anomalies"
        description="Authenticate via the header to run Holt-Winters baseline scans and dimensional Pareto drill-downs."
      />
    );
  }

  if (seriesError && !seriesData) {
    return <ErrorState title="KPI series unavailable" message={seriesError} onRetry={handleRefresh} />;
  }

  const activeDrilldown =
    drilldownData && drilldownData.metric_name === metric ? drilldownData : null;
  const anomalies = activeSeries?.anomalies ?? [];
  const points = activeSeries?.points ?? [];
  const contributors = activeDrilldown?.contributors ?? [];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.5rem' }}>
      <div role="status" className="udios-sr-only">
        {scanAnnouncement}
      </div>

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
          <h1 style={{ margin: 0, fontSize: '1.5rem', fontWeight: 700 }}>
            KPI Anomaly &amp; Pareto Explorer
          </h1>
          <p style={{ margin: '0.25rem 0 0', fontSize: '0.875rem', color: 'var(--udios-text-muted)' }}>
            Holt-Winters seasonal baseline, Z-corridor bounds, and dimensional root-cause attribution
          </p>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', flexWrap: 'wrap' }}>
          <button
            type="button"
            className="udios-btn udios-btn--secondary"
            onClick={handleRefresh}
            disabled={isSeriesLoading}
          >
            <RefreshCw size={15} aria-hidden="true" />
            <span>{isSeriesLoading ? 'Scanning...' : 'Rescan'}</span>
          </button>

          <button
            type="button"
            className="udios-btn udios-btn--primary"
            onClick={openInvestigationModal}
            disabled={!canCreateInvestigation}
            title={
              canCreateInvestigation
                ? 'Create an investigation for the active anomaly'
                : 'Analyst, CSM, or Admin role required'
            }
          >
            <Plus size={16} aria-hidden="true" />
            <span>Create Investigation</span>
          </button>
        </div>
      </div>

      {seriesError ? (
        <div
          role="alert"
          className="udios-banner udios-banner--critical"
          style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.75rem' }}
        >
          <span>{seriesError}</span>
          <button type="button" className="udios-btn udios-btn--secondary" onClick={handleRefresh}>
            Retry
          </button>
        </div>
      ) : null}

      {!canCreateInvestigation ? (
        <div className="udios-banner udios-banner--warning" role="note">
          Read-only role ({user?.role ?? 'Viewer'}): switch to Analyst, CSM, or Admin to create KPI
          investigations.
        </div>
      ) : null}

      {selectedAnomalyId ? (
        <div
          className="udios-card"
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '0.75rem',
            backgroundColor: 'var(--udios-info-bg)',
            borderColor: 'var(--udios-info-border)',
          }}
          role="status"
          aria-live="polite"
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
            <Search size={16} aria-hidden="true" style={{ color: 'var(--udios-info-text)' }} />
            <span style={{ fontSize: '0.875rem', fontWeight: 600, color: 'var(--udios-info-text)' }}>
              Deep-linked anomaly: <code>{selectedAnomalyId}</code>
            </span>
          </div>
          <button
            type="button"
            className="udios-btn udios-btn--secondary"
            onClick={() => setAnomalyId(null)}
          >
            <X size={14} aria-hidden="true" />
            <span>Clear filter</span>
          </button>
        </div>
      ) : null}

      {/* Controls Bar */}
      <section className="udios-card" aria-label="KPI Explorer filters">
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))',
            gap: '1rem',
            alignItems: 'end',
          }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.35rem' }}>
            <label htmlFor="kpi-metric-select" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
              Metric
            </label>
            <select
              id="kpi-metric-select"
              className="udios-select"
              value={metric}
              onChange={(e) => {
                setManualMetricChoice({
                  anomalyId: selectedAnomalyId,
                  metric: e.target.value as KpiMetric,
                });
                setTargetDateChoice({ anomalyId: selectedAnomalyId, date: null });
              }}
            >
              {METRIC_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.35rem' }}>
            <label htmlFor="kpi-z-slider" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
              |Z| Threshold: <strong>{zThreshold.toFixed(1)}</strong>
            </label>
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
              <SlidersHorizontal size={15} aria-hidden="true" style={{ color: 'var(--udios-text-muted)' }} />
              <input
                id="kpi-z-slider"
                type="range"
                min={1.0}
                max={4.5}
                step={0.1}
                value={zThreshold}
                onChange={(e) => {
                  const val = Number(e.target.value);
                  setZThreshold(val);
                  setZDraft(String(val));
                }}
                style={{ flex: 1 }}
              />
              <input
                type="number"
                aria-label="Z threshold numeric value"
                className="udios-input udios-input--compact"
                min={1.0}
                max={4.5}
                step={0.1}
                value={zDraft}
                onChange={(e) => {
                  const raw = e.target.value;
                  setZDraft(raw);
                  if (raw.trim() === '') {
                    return;
                  }
                  const next = Number(raw);
                  if (!Number.isNaN(next) && next >= 1 && next <= 4.5) {
                    setZThreshold(next);
                  }
                }}
                onBlur={() => {
                  const parsed = Number(zDraft);
                  const clamped =
                    zDraft.trim() === '' || Number.isNaN(parsed)
                      ? zThreshold
                      : Math.min(4.5, Math.max(1.0, parsed));
                  setZThreshold(clamped);
                  setZDraft(String(clamped));
                }}
                style={{ width: '4.25rem' }}
              />
            </div>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.35rem' }}>
            <label htmlFor="kpi-dimension-select" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
              Pareto Dimension
            </label>
            <select
              id="kpi-dimension-select"
              className="udios-select"
              value={dimension}
              onChange={(e) => setDimension(e.target.value as AllowedDimension)}
            >
              {DIMENSION_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.35rem' }}>
            <label htmlFor="kpi-target-date" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
              Drilldown Target Date
            </label>
            <input
              id="kpi-target-date"
              type="date"
              className="udios-input"
              value={effectiveTargetDate}
              onChange={(e) =>
                setTargetDateChoice({ anomalyId: selectedAnomalyId, date: e.target.value || null })
              }
            />
          </div>
        </div>
      </section>

      {/* Time-Series Chart */}
      <section className="udios-card" aria-labelledby="kpi-chart-heading">
        <div
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '0.75rem',
            marginBottom: '1rem',
          }}
        >
          <div>
            <h2 id="kpi-chart-heading" style={{ margin: 0, fontSize: '1.125rem', fontWeight: 700 }}>
              Observed vs. Baseline &amp; Z-Corridor
            </h2>
            <p style={{ margin: '0.2rem 0 0', fontSize: '0.8125rem', color: 'var(--udios-text-muted)' }}>
              Method: {activeSeries?.method ?? 'holt_winters'} · {anomalies.length}{' '}
              {anomalies.length === 1 ? 'anomaly' : 'anomalies'} detected at |Z| ≥ {zThreshold.toFixed(1)}
            </p>
          </div>
          {anomalies.length > 0 ? (
            <SeverityBadge
              severity={anomalies.some((a) => a.severity === 'critical') ? 'critical' : 'warning'}
              label={`${anomalies.length} ${anomalies.length === 1 ? 'Anomaly' : 'Anomalies'}`}
            />
          ) : (
            <SeverityBadge severity="normal" label="Within Corridor" />
          )}
        </div>

        {isSeriesLoading && !activeSeries ? (
          <LoadingState message="Loading KPI series..." />
        ) : points.length === 0 ? (
          <EmptyState
            title="No time-series points"
            description="No observations were found for this metric and date range."
          />
        ) : (
          <div style={{ width: '100%', height: 340 }}>
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={points} margin={{ top: 10, right: 20, left: 10, bottom: 10 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                <XAxis dataKey="metric_date" tick={{ fontSize: 12 }} minTickGap={28} />
                <YAxis tick={{ fontSize: 12 }} domain={['auto', 'auto']} width={52} />
                <Tooltip />
                <Legend />
                <Line
                  type="monotone"
                  dataKey="upper_bound"
                  name="Upper Z-Bound"
                  stroke="#94a3b8"
                  strokeDasharray="4 4"
                  dot={false}
                  strokeWidth={1.5}
                />
                <Line
                  type="monotone"
                  dataKey="lower_bound"
                  name="Lower Z-Bound"
                  stroke="#94a3b8"
                  strokeDasharray="4 4"
                  dot={false}
                  strokeWidth={1.5}
                />
                <Line
                  type="monotone"
                  dataKey="baseline"
                  name="Holt-Winters Baseline"
                  stroke="#0284c7"
                  dot={false}
                  strokeWidth={2}
                />
                <Line
                  type="monotone"
                  dataKey="actual"
                  name="Observed"
                  stroke="#1d4ed8"
                  strokeWidth={2.5}
                  dot={AnomalyMarkerDot}
                  activeDot={{ r: 6 }}
                />
              </ComposedChart>
            </ResponsiveContainer>
          </div>
        )}

        {anomalies.length > 0 ? (
          <div style={{ marginTop: '1rem', display: 'flex', flexWrap: 'wrap', gap: '0.5rem', alignItems: 'center' }}>
            <span style={{ fontSize: '0.8125rem', fontWeight: 600, color: 'var(--udios-text-secondary)' }}>
              Detected anomaly dates:
            </span>
            {anomalies.map((anom) => (
              <button
                key={anom.metric_date}
                type="button"
                className={
                  effectiveTargetDate === anom.metric_date
                    ? 'udios-btn udios-btn--primary'
                    : 'udios-btn udios-btn--secondary'
                }
                style={{ padding: '0.25rem 0.6rem', fontSize: '0.75rem' }}
                onClick={() =>
                  setTargetDateChoice({ anomalyId: selectedAnomalyId, date: anom.metric_date })
                }
              >
                <AlertTriangle size={13} aria-hidden="true" />
                <span>
                  {anom.metric_date} (Z={anom.z_score.toFixed(2)})
                </span>
              </button>
            ))}
          </div>
        ) : null}
      </section>

      {/* Dimensional Pareto Contributor Table */}
      <section className="udios-card" aria-labelledby="pareto-heading">
        <div
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '0.75rem',
            marginBottom: '1rem',
          }}
        >
          <div>
            <h2 id="pareto-heading" style={{ margin: 0, fontSize: '1.125rem', fontWeight: 700 }}>
              Dimensional Pareto Contributors ({dimension})
            </h2>
            <p style={{ margin: '0.2rem 0 0', fontSize: '0.8125rem', color: 'var(--udios-text-muted)' }}>
              Target date: {effectiveTargetDate}
              {drilldownData
                ? ` · Baseline window: ${drilldownData.baseline_start} to ${drilldownData.baseline_end}`
                : ''}
            </p>
          </div>
        </div>

        {isDrilldownLoading ? (
          <LoadingState message="Computing dimensional Pareto breakdown..." />
        ) : drilldownError ? (
          <ErrorState message={drilldownError} onRetry={handleRefresh} />
        ) : contributors.length === 0 ? (
          <EmptyState
            title="No Pareto contributors"
            description="No dimensional breakdown is available for the selected target date."
          />
        ) : (
          <div className="udios-table-wrap">
            <table className="udios-table">
              <thead>
                <tr>
                  <th scope="col">{dimension}</th>
                  <th scope="col">Current Value</th>
                  <th scope="col">Baseline Value</th>
                  <th scope="col">Delta</th>
                  <th scope="col">Contribution %</th>
                  <th scope="col">Cumulative %</th>
                </tr>
              </thead>
              <tbody>
                {contributors.map((row) => (
                  <tr key={row.dimension_value}>
                    <td style={{ fontWeight: 600 }}>{row.dimension_value}</td>
                    <td>{formatMetricValue(row.current_value, metric)}</td>
                    <td>{formatMetricValue(row.baseline_value, metric)}</td>
                    <td
                      style={{
                        color:
                          row.delta < 0 ? 'var(--udios-critical-text)' : 'var(--udios-success-text)',
                        fontWeight: 600,
                      }}
                    >
                      {row.delta >= 0 ? '+' : ''}
                      {formatMetricValue(row.delta, metric)}
                    </td>
                    <td>{row.contribution_pct.toFixed(1)}%</td>
                    <td>{row.cumulative_pct.toFixed(1)}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Active KPI Investigations */}
      {investigations.length > 0 ? (
        <section className="udios-card" aria-labelledby="kpi-investigations-heading">
          <h2 id="kpi-investigations-heading" style={{ margin: '0 0 0.75rem', fontSize: '1.125rem', fontWeight: 700 }}>
            KPI Investigations ({investigations.length})
          </h2>
          <div className="udios-table-wrap">
            <table className="udios-table">
              <thead>
                <tr>
                  <th scope="col">Title</th>
                  <th scope="col">KPI</th>
                  <th scope="col">Severity</th>
                  <th scope="col">Status</th>
                  <th scope="col">Linked Entities</th>
                </tr>
              </thead>
              <tbody>
                {investigations.map((inv) => (
                  <tr key={inv.id}>
                    <td style={{ fontWeight: 600 }}>{inv.title}</td>
                    <td><code>{inv.kpi_name}</code></td>
                    <td><SeverityBadge severity={inv.severity} /></td>
                    <td>{inv.status}</td>
                    <td>
                      {inv.affected_account_ids.length} acct · {inv.affected_sku_ids.length} SKU
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}

      {/* Create Investigation Modal */}
      {isModalOpen ? (
        <div
          className="udios-drawer-backdrop"
          style={{ justifyContent: 'center', alignItems: 'center', padding: '1rem' }}
          onClick={(e) => {
            if (e.target === e.currentTarget) {
              setIsModalOpen(false);
            }
          }}
        >
          <div
            ref={modalRef}
            tabIndex={-1}
            role="dialog"
            aria-modal="true"
            aria-labelledby="create-inv-title"
            className="udios-card"
            style={{ width: 'min(540px, 100%)', maxHeight: '90vh', overflowY: 'auto' }}
          >
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                marginBottom: '1rem',
              }}
            >
              <h2 id="create-inv-title" style={{ margin: 0, fontSize: '1.125rem', fontWeight: 700 }}>
                Create KPI Investigation
              </h2>
              <button
                type="button"
                className="udios-btn udios-btn--ghost udios-btn--icon"
                onClick={() => setIsModalOpen(false)}
                aria-label="Close investigation modal"
              >
                <X size={18} aria-hidden="true" />
              </button>
            </div>

            <form
              onSubmit={(e) => void handleCreateInvestigation(e)}
              style={{ display: 'flex', flexDirection: 'column', gap: '0.875rem' }}
            >
              <div style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
                <label htmlFor="inv-title-input" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                  Investigation Title
                </label>
                <input
                  id="inv-title-input"
                  type="text"
                  required
                  className="udios-input"
                  value={invTitle}
                  onChange={(e) => setInvTitle(e.target.value)}
                />
              </div>

              <div style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
                <label htmlFor="inv-severity-select" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                  Severity
                </label>
                <select
                  id="inv-severity-select"
                  className="udios-select"
                  value={invSeverity}
                  onChange={(e) => setInvSeverity(e.target.value as InvestigationSeverity)}
                >
                  {SEVERITY_OPTIONS.map((sev) => (
                    <option key={sev} value={sev}>
                      {sev.toUpperCase()}
                    </option>
                  ))}
                </select>
              </div>

              <div style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
                <label htmlFor="inv-summary-input" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                  Summary
                </label>
                <textarea
                  id="inv-summary-input"
                  rows={3}
                  className="udios-textarea"
                  value={invSummary}
                  onChange={(e) => setInvSummary(e.target.value)}
                />
              </div>

              <div style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
                <label htmlFor="inv-accounts-input" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                  Affected Account IDs (comma-separated, optional)
                </label>
                <input
                  id="inv-accounts-input"
                  type="text"
                  className="udios-input"
                  placeholder="acct-001, acct-002"
                  value={invAccountIds}
                  onChange={(e) => setInvAccountIds(e.target.value)}
                />
              </div>

              <div style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
                <label htmlFor="inv-skus-input" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                  Affected SKU IDs (comma-separated, optional)
                </label>
                <input
                  id="inv-skus-input"
                  type="text"
                  className="udios-input"
                  placeholder="sku-ml-02, sku-olap-03"
                  value={invSkuIds}
                  onChange={(e) => setInvSkuIds(e.target.value)}
                />
              </div>

              <div style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
                <label htmlFor="inv-rationale-input" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                  Audit Rationale
                </label>
                <input
                  id="inv-rationale-input"
                  type="text"
                  className="udios-input"
                  value={invRationale}
                  onChange={(e) => setInvRationale(e.target.value)}
                />
              </div>

              <div aria-live="polite" style={{ minHeight: '1.5rem' }}>
                {invFeedback ? (
                  <div
                    className={`udios-badge ${
                      invFeedback.type === 'success'
                        ? 'udios-badge--success'
                        : 'udios-badge--critical'
                    }`}
                    style={{ width: '100%', justifyContent: 'flex-start', padding: '0.5rem 0.75rem' }}
                  >
                    {invFeedback.type === 'success' ? (
                      <CheckCircle2 size={15} aria-hidden="true" />
                    ) : (
                      <AlertTriangle size={15} aria-hidden="true" />
                    )}
                    <span>{invFeedback.message}</span>
                  </div>
                ) : null}
              </div>

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '0.625rem' }}>
                <button
                  type="button"
                  className="udios-btn udios-btn--secondary"
                  onClick={() => setIsModalOpen(false)}
                >
                  Close
                </button>
                <button
                  type="submit"
                  className="udios-btn udios-btn--primary"
                  disabled={isSubmittingInv || !invTitle.trim()}
                >
                  {isSubmittingInv ? 'Creating...' : 'Submit Investigation'}
                </button>
              </div>
            </form>
          </div>
        </div>
      ) : null}
    </div>
  );
}
