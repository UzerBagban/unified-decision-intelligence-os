import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Lock,
  Play,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type { ChurnDetailResponse, ChurnQueueResponse, InterventionResponse } from '../api/types';
import { EmptyState, ErrorState, LoadingState } from '../components/DataState';
import { SeverityBadge } from '../components/SeverityBadge';
import { useDialogFocusTrap } from '../components/useDialogFocusTrap';
import { useWorkspace } from '../context/WorkspaceContext';

const PLAYBOOK_OPTIONS = [
  'Executive Sponsor Check-In',
  'Onboarding Acceleration Sprint',
  'Priority Support SLA Escalation',
  'Seat Adoption & Enablement Workshop',
  'Targeted Renewal Concession',
];

function formatCurrency(value: number): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: 0,
  }).format(value);
}

function formatPct(value: number): string {
  return `${(value * 100).toFixed(1)}%`;
}

function getChurnSeverity(prob: number): { severity: string; label: string } {
  if (prob >= 0.7) {
    return { severity: 'critical', label: 'Critical Risk' };
  }
  if (prob >= 0.4) {
    return { severity: 'warning', label: 'Elevated Risk' };
  }
  return { severity: 'normal', label: 'Low Risk' };
}

export function ChurnQueuePage() {
  const {
    user,
    token,
    isAuthenticated,
    isAuthLoading,
    selectedAccountId,
    setAccountId,
  } = useWorkspace();

  const [queueData, setQueueData] = useState<ChurnQueueResponse | null>(null);
  const [isQueueLoading, setIsQueueLoading] = useState<boolean>(false);
  const [queueError, setQueueError] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState<number>(0);
  const [queueAnnouncement, setQueueAnnouncement] = useState<string>('');

  const [detailData, setDetailData] = useState<ChurnDetailResponse | null>(null);
  const [interventions, setInterventions] = useState<InterventionResponse[]>([]);
  const [isDetailLoading, setIsDetailLoading] = useState<boolean>(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [detailRetryTick, setDetailRetryTick] = useState<number>(0);

  const drawerRef = useRef<HTMLDivElement | null>(null);
  useDialogFocusTrap(Boolean(selectedAccountId), drawerRef);

  const [playbookName, setPlaybookName] = useState<string>(PLAYBOOK_OPTIONS[0]);
  const [playbookNotes, setPlaybookNotes] = useState<string>('');
  const [isAssigning, setIsAssigning] = useState<boolean>(false);
  const [assignFeedback, setAssignFeedback] = useState<{
    type: 'success' | 'error';
    message: string;
  } | null>(null);

  const canAssignPlaybook = user?.role === 'CSM' || user?.role === 'Admin';

  const handleRefresh = useCallback(() => {
    setRefreshTick((t) => t + 1);
  }, []);

  // Fetch churn queue
  useEffect(() => {
    if (!isAuthenticated) {
      return;
    }

    let cancelled = false;
    const loadQueue = async () => {
      await Promise.resolve();
      if (cancelled) {
        return;
      }
      setIsQueueLoading(true);
      setQueueError(null);
      try {
        const res = await apiClient.churn.getQueue({ limit: 50 });
        if (!cancelled) {
          setQueueData(res);
          setQueueAnnouncement(`Churn save queue loaded with ${res.total_count} accounts.`);
        }
      } catch (err: unknown) {
        if (!cancelled) {
          setQueueError(err instanceof Error ? err.message : 'Failed to load churn save queue.');
        }
      } finally {
        if (!cancelled) {
          setIsQueueLoading(false);
        }
      }
    };

    void loadQueue();

    return () => {
      cancelled = true;
    };
  }, [isAuthenticated, user?.tenant_id, token, refreshTick]);

  // Fetch selected account detail when ?account_id=... is set
  useEffect(() => {
    if (!isAuthenticated || !selectedAccountId) {
      return;
    }

    let cancelled = false;
    const loadDetail = async () => {
      await Promise.resolve();
      if (cancelled) {
        return;
      }
      setDetailData(null);
      setInterventions([]);
      setIsDetailLoading(true);
      setDetailError(null);
      setAssignFeedback(null);
      try {
        const [res, accountInterventions] = await Promise.all([
          apiClient.churn.getDetail(selectedAccountId),
          apiClient.churn
            .listInterventions({ account_id: selectedAccountId, limit: 20 })
            .catch(() => [] as InterventionResponse[]),
        ]);
        if (!cancelled) {
          setDetailData(res);
          setInterventions(accountInterventions);
        }
      } catch (err: unknown) {
        if (!cancelled) {
          setDetailError(
            err instanceof Error ? err.message : 'Failed to load account churn explanation.',
          );
        }
      } finally {
        if (!cancelled) {
          setIsDetailLoading(false);
        }
      }
    };

    void loadDetail();

    return () => {
      cancelled = true;
    };
  }, [isAuthenticated, user?.tenant_id, token, selectedAccountId, detailRetryTick]);

  // Escape key closes drawer
  useEffect(() => {
    if (!selectedAccountId) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setAccountId(null);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [selectedAccountId, setAccountId]);

  const handleAssignPlaybook = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!canAssignPlaybook || !detailData || isAssigning) {
      return;
    }

    setIsAssigning(true);
    setAssignFeedback(null);

    try {
      const created = await apiClient.churn.createIntervention({
        account_id: detailData.account.account_id,
        playbook_name: playbookName,
        assigned_to: user?.user_id ?? null,
        expected_save_value: detailData.account.expected_save_value,
        churn_probability: detailData.account.churn_probability,
        recommended_actions: {
          actions: detailData.recourse?.recommended_actions ?? [],
        },
        notes: playbookNotes.trim() || null,
        rationale: `Assigned ${playbookName} from Churn Save Queue`,
      });
      setInterventions((prev) => [created, ...prev]);
      setAssignFeedback({
        type: 'success',
        message: `Playbook "${created.playbook_name}" assigned (Status: ${created.status}).`,
      });
      setPlaybookNotes('');
    } catch (err: unknown) {
      setAssignFeedback({
        type: 'error',
        message: err instanceof Error ? err.message : 'Failed to assign CS playbook.',
      });
    } finally {
      setIsAssigning(false);
    }
  };

  if (isAuthLoading || (isAuthenticated && isQueueLoading && !queueData)) {
    return <LoadingState message="Loading churn & retention save queue..." />;
  }

  if (!isAuthenticated) {
    return (
      <EmptyState
        title="Sign in to view Churn Save Queue"
        description="Authenticate via the header to inspect ESV-ranked accounts, TreeSHAP drivers, and counterfactual recourse."
      />
    );
  }

  if (queueError && !queueData) {
    return <ErrorState title="Churn queue unavailable" message={queueError} onRetry={handleRefresh} />;
  }

  const items = queueData?.items ?? [];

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
          <h1 style={{ margin: 0, fontSize: '1.5rem', fontWeight: 700 }}>
            Churn &amp; Retention Save Queue
          </h1>
          <p style={{ margin: '0.25rem 0 0', fontSize: '0.875rem', color: 'var(--udios-text-muted)' }}>
            Ranked by Expected Save Value (ARR × Churn Probability × Saveability)
          </p>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem' }}>
          {queueData ? (
            <span
              className="udios-badge udios-badge--info"
              style={{ padding: '0.35rem 0.75rem', fontSize: '0.8125rem' }}
            >
              Total ESV: {formatCurrency(queueData.total_expected_save_value)} ({queueData.total_count} accounts)
            </span>
          ) : null}

          <button
            type="button"
            className="udios-btn udios-btn--secondary"
            onClick={handleRefresh}
            disabled={isQueueLoading}
          >
            <RefreshCw size={15} aria-hidden="true" />
            <span>{isQueueLoading ? 'Refreshing...' : 'Refresh'}</span>
          </button>
        </div>
      </div>

      <div role="status" className="udios-sr-only">
        {queueAnnouncement}
      </div>

      {queueError ? (
        <div
          role="alert"
          className="udios-banner udios-banner--critical"
          style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.75rem' }}
        >
          <span>{queueError}</span>
          <button type="button" className="udios-btn udios-btn--secondary" onClick={handleRefresh}>
            Retry
          </button>
        </div>
      ) : null}

      {items.length === 0 ? (
        <EmptyState
          title="No at-risk accounts in queue"
          description="No accounts currently meet the churn save queue criteria."
        />
      ) : (
        <div className="udios-table-wrap">
          <table className="udios-table" aria-label="ESV-ranked churn save queue">
            <thead>
              <tr>
                <th scope="col">Account</th>
                <th scope="col">ARR</th>
                <th scope="col">Churn Prob</th>
                <th scope="col">Saveability</th>
                <th scope="col">Expected Save Value</th>
                <th scope="col">Top Driver</th>
                <th scope="col">Risk Tier</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => {
                const badge = getChurnSeverity(item.churn_probability);
                const isSelected = selectedAccountId === item.account_id;
                return (
                  <tr
                    key={item.account_id}
                    onClick={() => setAccountId(item.account_id)}
                    style={{
                      cursor: 'pointer',
                      backgroundColor: isSelected ? 'var(--udios-info-bg)' : undefined,
                    }}
                  >
                    <td>
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          setAccountId(item.account_id);
                        }}
                        style={{
                          background: 'none',
                          border: 'none',
                          padding: 0,
                          font: 'inherit',
                          fontWeight: 700,
                          color: 'var(--udios-primary)',
                          cursor: 'pointer',
                          textAlign: 'left',
                        }}
                      >
                        {item.account_name}
                      </button>
                      <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
                        {item.segment ?? 'Enterprise'} · {item.region ?? 'Global'}
                      </div>
                    </td>
                    <td>{formatCurrency(item.arr)}</td>
                    <td style={{ fontWeight: 600 }}>{formatPct(item.churn_probability)}</td>
                    <td>{formatPct(item.saveability)}</td>
                    <td style={{ fontWeight: 700 }}>{formatCurrency(item.expected_save_value)}</td>
                    <td>{item.top_driver ?? '—'}</td>
                    <td>
                      <SeverityBadge severity={badge.severity} label={badge.label} />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {/* Accessible Account Detail Drawer */}
      {selectedAccountId ? (
        <div
          className="udios-drawer-backdrop"
          onClick={(e) => {
            if (e.target === e.currentTarget) {
              setAccountId(null);
            }
          }}
        >
          <div
            ref={drawerRef}
            tabIndex={-1}
            role="dialog"
            aria-modal="true"
            aria-labelledby="churn-drawer-title"
            className="udios-drawer"
          >
            <div
              style={{
                display: 'flex',
                alignItems: 'flex-start',
                justifyContent: 'space-between',
                gap: '0.75rem',
                borderBottom: '1px solid var(--udios-border-subtle)',
                paddingBottom: '0.875rem',
              }}
            >
              <div>
                <h2 id="churn-drawer-title" style={{ margin: 0, fontSize: '1.25rem', fontWeight: 700 }}>
                  {detailData?.account.account_name ?? `Account ${selectedAccountId}`}
                </h2>
                <p style={{ margin: '0.2rem 0 0', fontSize: '0.8125rem', color: 'var(--udios-text-muted)' }}>
                  ID: {selectedAccountId}
                  {detailData?.account.plan_tier ? ` · ${detailData.account.plan_tier}` : ''}
                  {detailData?.account.region ? ` · ${detailData.account.region}` : ''}
                </p>
              </div>
              <button
                type="button"
                className="udios-btn udios-btn--ghost udios-btn--icon"
                onClick={() => setAccountId(null)}
                aria-label="Close account detail drawer"
              >
                <X size={20} aria-hidden="true" />
              </button>
            </div>

            {isDetailLoading ? (
              <LoadingState message="Computing TreeSHAP attributions & counterfactual recourse..." />
            ) : detailError ? (
              <ErrorState
                title="Unable to load account details"
                message={detailError}
                onRetry={() => setDetailRetryTick((t) => t + 1)}
              />
            ) : detailData ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
                {/* Account Summary Strip */}
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(3, 1fr)',
                    gap: '0.625rem',
                  }}
                >
                  <div className="udios-card" style={{ padding: '0.75rem' }}>
                    <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>ARR</div>
                    <div style={{ fontWeight: 700, fontSize: '1rem' }}>
                      {formatCurrency(detailData.account.arr)}
                    </div>
                  </div>
                  <div className="udios-card" style={{ padding: '0.75rem' }}>
                    <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>Churn Prob</div>
                    <div style={{ fontWeight: 700, fontSize: '1rem' }}>
                      {formatPct(detailData.account.churn_probability)}
                    </div>
                  </div>
                  <div className="udios-card" style={{ padding: '0.75rem' }}>
                    <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>ESV</div>
                    <div style={{ fontWeight: 700, fontSize: '1rem', color: 'var(--udios-primary)' }}>
                      {formatCurrency(detailData.account.expected_save_value)}
                    </div>
                  </div>
                </div>

                {/* TreeSHAP Feature Attributions */}
                <section aria-labelledby="shap-heading" className="udios-card">
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.45rem', marginBottom: '0.75rem' }}>
                    <ShieldAlert size={16} aria-hidden="true" style={{ color: 'var(--udios-primary)' }} />
                    <h3 id="shap-heading" style={{ margin: 0, fontSize: '1rem', fontWeight: 700 }}>
                      TreeSHAP Feature Attributions
                    </h3>
                  </div>

                  {detailData.explanation && detailData.explanation.attributions.length > 0 ? (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.6rem' }}>
                      {detailData.explanation.attributions.map((attr) => {
                        const maxAbs = Math.max(
                          ...detailData.explanation!.attributions.map((a) => Math.abs(a.shap_value)),
                          0.01,
                        );
                        const barWidthPct = Math.min(100, (Math.abs(attr.shap_value) / maxAbs) * 100);
                        const barColor =
                          attr.direction === 'increases_risk'
                            ? '#dc2626'
                            : attr.direction === 'decreases_risk'
                              ? 'var(--udios-success-text)'
                              : '#475569';

                        return (
                          <div key={attr.feature} style={{ display: 'flex', flexDirection: 'column', gap: '0.2rem' }}>
                            <div
                              style={{
                                display: 'flex',
                                justifyContent: 'space-between',
                                alignItems: 'center',
                                fontSize: '0.8125rem',
                              }}
                            >
                              <span style={{ fontWeight: 600 }}>
                                {attr.feature}: <span style={{ fontWeight: 400 }}>{String(attr.value)}</span>
                                {!attr.is_actionable ? (
                                  <span
                                    title="Locked firmographic attribute"
                                    style={{
                                      marginLeft: '0.4rem',
                                      fontSize: '0.7rem',
                                      color: 'var(--udios-text-muted)',
                                    }}
                                  >
                                    (Locked)
                                  </span>
                                ) : null}
                              </span>
                              <span style={{ fontWeight: 700, color: barColor }}>
                                {attr.shap_value >= 0 ? '+' : ''}
                                {attr.shap_value.toFixed(3)}
                              </span>
                            </div>
                            <div
                              style={{
                                height: '6px',
                                width: '100%',
                                backgroundColor: 'var(--udios-surface-subtle)',
                                borderRadius: '9999px',
                                overflow: 'hidden',
                              }}
                            >
                              <div
                                style={{
                                  height: '100%',
                                  width: `${barWidthPct}%`,
                                  backgroundColor: barColor,
                                  borderRadius: '9999px',
                                }}
                              />
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  ) : (
                    <p style={{ margin: 0, fontSize: '0.875rem', color: 'var(--udios-text-muted)' }}>
                      No TreeSHAP attributions available for this account.
                    </p>
                  )}
                </section>

                {/* Counterfactual Recourse Cards */}
                <section aria-labelledby="recourse-heading" className="udios-card">
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: '0.5rem',
                      marginBottom: '0.75rem',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: '0.45rem' }}>
                      <Sparkles size={16} aria-hidden="true" style={{ color: 'var(--udios-primary)' }} />
                      <h3 id="recourse-heading" style={{ margin: 0, fontSize: '1rem', fontWeight: 700 }}>
                        Counterfactual Recourse
                      </h3>
                    </div>
                    {detailData.recourse ? (
                      <SeverityBadge
                        severity={detailData.recourse.target_reached ? 'success' : 'warning'}
                        label={
                          detailData.recourse.target_reached ? 'Target Reachable' : 'Partial Reduction'
                        }
                      />
                    ) : null}
                  </div>

                  {detailData.recourse ? (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.875rem' }}>
                      {/* Predicted Churn Reduction */}
                      <div
                        style={{
                          padding: '0.75rem',
                          borderRadius: 'var(--udios-radius-md)',
                          backgroundColor: 'var(--udios-success-bg)',
                          border: '1px solid var(--udios-success-border)',
                          display: 'flex',
                          flexWrap: 'wrap',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: '0.5rem',
                        }}
                      >
                        <div style={{ fontSize: '0.875rem', fontWeight: 600, color: 'var(--udios-success-text)' }}>
                          Predicted Churn: {formatPct(detailData.recourse.original_prob)}{' '}
                          <ArrowRight size={14} style={{ verticalAlign: 'middle' }} aria-hidden="true" />{' '}
                          {formatPct(detailData.recourse.projected_prob)}
                        </div>
                        <div style={{ fontSize: '0.8125rem', fontWeight: 700, color: 'var(--udios-success-text)' }}>
                          +{formatCurrency(detailData.recourse.expected_save_value_gain)} ESV gain
                        </div>
                      </div>

                      {/* Locked Firmographics */}
                      <div
                        style={{
                          padding: '0.75rem',
                          borderRadius: 'var(--udios-radius-md)',
                          backgroundColor: 'var(--udios-surface-subtle)',
                          border: '1px solid var(--udios-border)',
                        }}
                      >
                        <div
                          style={{
                            display: 'flex',
                            alignItems: 'center',
                            gap: '0.35rem',
                            fontSize: '0.75rem',
                            fontWeight: 700,
                            textTransform: 'uppercase',
                            color: 'var(--udios-text-secondary)',
                            marginBottom: '0.4rem',
                          }}
                        >
                          <Lock size={13} aria-hidden="true" />
                          <span>Locked Firmographic Attributes (Immutable)</span>
                        </div>
                        <div
                          style={{
                            display: 'grid',
                            gridTemplateColumns: 'repeat(2, 1fr)',
                            gap: '0.35rem',
                            fontSize: '0.8125rem',
                          }}
                        >
                          <span>Industry: <strong>{detailData.recourse.original_features.industry}</strong></span>
                          <span>Size: <strong>{detailData.recourse.original_features.company_size}</strong></span>
                          <span>Region: <strong>{detailData.recourse.original_features.region}</strong></span>
                          <span>
                            Tenure: <strong>{detailData.recourse.original_features.tenure_months} mo</strong>
                          </span>
                        </div>
                      </div>

                      {/* Actionable Levers */}
                      {detailData.recourse.recommended_actions.length > 0 ? (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
                          <div style={{ fontSize: '0.8125rem', fontWeight: 700 }}>
                            Actionable CS Levers
                          </div>
                          {detailData.recourse.recommended_actions.map((act) => (
                            <div
                              key={act.feature}
                              style={{
                                padding: '0.65rem 0.75rem',
                                borderRadius: 'var(--udios-radius-md)',
                                border: '1px solid var(--udios-border-subtle)',
                                backgroundColor: 'var(--udios-surface)',
                              }}
                            >
                              <div
                                style={{
                                  display: 'flex',
                                  justifyContent: 'space-between',
                                  fontSize: '0.8125rem',
                                  fontWeight: 700,
                                }}
                              >
                                <span>{act.feature}</span>
                                <span style={{ color: 'var(--udios-primary)' }}>
                                  {act.current_value.toFixed(1)} → {act.recommended_value.toFixed(1)}
                                </span>
                              </div>
                              <p style={{ margin: '0.25rem 0 0', fontSize: '0.8125rem', color: 'var(--udios-text-secondary)' }}>
                                {act.action_summary}
                              </p>
                            </div>
                          ))}
                        </div>
                      ) : (
                        <p style={{ margin: 0, fontSize: '0.875rem', color: 'var(--udios-text-muted)' }}>
                          No actionable lever adjustments needed.
                        </p>
                      )}
                    </div>
                  ) : (
                    <p style={{ margin: 0, fontSize: '0.875rem', color: 'var(--udios-text-muted)' }}>
                      Counterfactual recourse is unavailable for this account.
                    </p>
                  )}
                </section>

                {/* One-click CS Playbook Assignment Form */}
                <section aria-labelledby="playbook-heading" className="udios-card">
                  <h3 id="playbook-heading" style={{ margin: '0 0 0.75rem', fontSize: '1rem', fontWeight: 700 }}>
                    Assign CS Retention Playbook
                  </h3>

                  {!canAssignPlaybook ? (
                    <div className="udios-banner udios-banner--warning" style={{ marginBottom: '0.75rem', borderRadius: 'var(--udios-radius-sm)' }}>
                      Role <strong>{user?.role ?? 'Viewer'}</strong> is read-only for CS interventions.
                      Switch to <strong>CSM</strong> or <strong>Admin</strong> to assign a playbook.
                    </div>
                  ) : null}

                  <form
                    onSubmit={(e) => void handleAssignPlaybook(e)}
                    style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}
                  >
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
                      <label htmlFor="playbook-select" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                        Playbook
                      </label>
                      <select
                        id="playbook-select"
                        className="udios-select"
                        value={playbookName}
                        onChange={(e) => setPlaybookName(e.target.value)}
                        disabled={!canAssignPlaybook || isAssigning}
                      >
                        {PLAYBOOK_OPTIONS.map((pb) => (
                          <option key={pb} value={pb}>
                            {pb}
                          </option>
                        ))}
                      </select>
                    </div>

                    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
                      <label htmlFor="playbook-notes" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                        Notes (optional)
                      </label>
                      <textarea
                        id="playbook-notes"
                        rows={2}
                        className="udios-textarea"
                        placeholder="Add context for the CSM owner..."
                        value={playbookNotes}
                        onChange={(e) => setPlaybookNotes(e.target.value)}
                        disabled={!canAssignPlaybook || isAssigning}
                      />
                    </div>

                    <div aria-live="polite" style={{ minHeight: '1.25rem' }}>
                      {assignFeedback ? (
                        <div
                          className={`udios-badge ${
                            assignFeedback.type === 'success'
                              ? 'udios-badge--success'
                              : 'udios-badge--critical'
                          }`}
                          style={{ width: '100%', justifyContent: 'flex-start', padding: '0.5rem 0.75rem' }}
                        >
                          {assignFeedback.type === 'success' ? (
                            <CheckCircle2 size={15} aria-hidden="true" />
                          ) : (
                            <AlertTriangle size={15} aria-hidden="true" />
                          )}
                          <span>{assignFeedback.message}</span>
                        </div>
                      ) : null}
                    </div>

                    <button
                      type="submit"
                      className="udios-btn udios-btn--primary"
                      disabled={!canAssignPlaybook || isAssigning}
                    >
                      <Play size={15} aria-hidden="true" />
                      <span>{isAssigning ? 'Assigning Playbook...' : 'Assign CS Playbook'}</span>
                    </button>
                  </form>
                </section>

                {/* Intervention History & Outcome Tracking */}
                <section aria-labelledby="interventions-history-heading" className="udios-card">
                  <h3
                    id="interventions-history-heading"
                    style={{ margin: '0 0 0.75rem', fontSize: '1rem', fontWeight: 700 }}
                  >
                    Playbook History &amp; Outcomes ({interventions.length})
                  </h3>
                  {interventions.length === 0 ? (
                    <p style={{ margin: 0, fontSize: '0.875rem', color: 'var(--udios-text-muted)' }}>
                      No CS playbooks have been assigned to this account yet.
                    </p>
                  ) : (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
                      {interventions.map((item) => (
                        <div
                          key={item.id}
                          style={{
                            padding: '0.65rem 0.75rem',
                            borderRadius: 'var(--udios-radius-md)',
                            border: '1px solid var(--udios-border-subtle)',
                            backgroundColor: 'var(--udios-surface-subtle)',
                          }}
                        >
                          <div
                            style={{
                              display: 'flex',
                              justifyContent: 'space-between',
                              alignItems: 'center',
                              gap: '0.5rem',
                            }}
                          >
                            <strong style={{ fontSize: '0.875rem' }}>{item.playbook_name}</strong>
                            <SeverityBadge severity={item.status} label={item.status} />
                          </div>
                          {item.outcome || item.notes ? (
                            <p
                              style={{
                                margin: '0.3rem 0 0',
                                fontSize: '0.8125rem',
                                color: 'var(--udios-text-secondary)',
                              }}
                            >
                              {item.outcome ?? item.notes}
                            </p>
                          ) : null}
                        </div>
                      ))}
                    </div>
                  )}
                </section>
              </div>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}
