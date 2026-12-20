import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { Check, Play, PlusCircle, ShieldAlert, X } from 'lucide-react';
import { ApiError, apiClient } from '../api/client';
import type {
  ApprovalDecision,
  ApprovalRequestResponse,
  DiscountSimulateResponse,
  GuardrailRuleResponse,
} from '../api/types';
import { EmptyState, ErrorState, LoadingState } from '../components/DataState';
import { SeverityBadge } from '../components/SeverityBadge';
import { useWorkspace } from '../context/WorkspaceContext';

function formatCurrency(value: number): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value);
}

function formatPct(value: number): string {
  return `${value.toFixed(1)}%`;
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

export function PricingGuardrailsPage() {
  const { user, token, isAuthenticated } = useWorkspace();
  const isAdmin = user?.role === 'Admin';
  const canSimulateOrOverride =
    user?.role === 'Analyst' || user?.role === 'CSM' || user?.role === 'Admin';

  const [rules, setRules] = useState<GuardrailRuleResponse[]>([]);
  const [approvals, setApprovals] = useState<ApprovalRequestResponse[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState<number>(0);

  // Simulator form state
  const [skuId, setSkuId] = useState<string>('SKU-ENT-01');
  const [channel, setChannel] = useState<string>('direct');
  const [selectedRuleId, setSelectedRuleId] = useState<string>('');
  const [listPrice, setListPrice] = useState<string>('1000');
  const [unitCost, setUnitCost] = useState<string>('320');
  const [channelFeePct, setChannelFeePct] = useState<string>('8');
  const [fulfillmentCost, setFulfillmentCost] = useState<string>('45');
  const [discountPct, setDiscountPct] = useState<string>('25');

  const [simResult, setSimResult] = useState<DiscountSimulateResponse | null>(null);
  const [isSimulating, setIsSimulating] = useState<boolean>(false);
  const [simError, setSimError] = useState<string | null>(null);

  // Override request state
  const [overrideAccountId, setOverrideAccountId] = useState<string>('acc-1001');
  const [overrideRationale, setOverrideRationale] = useState<string>('');
  const [isSubmittingOverride, setIsSubmittingOverride] = useState<boolean>(false);
  const [overrideError, setOverrideError] = useState<string | null>(null);

  // Rule management state (Admin)
  const [showRuleForm, setShowRuleForm] = useState<boolean>(false);
  const [ruleName, setRuleName] = useState<string>('');
  const [ruleChannel, setRuleChannel] = useState<string>('direct');
  const [ruleSegment, setRuleSegment] = useState<string>('enterprise');
  const [rulePlanTier, setRulePlanTier] = useState<string>('scale');
  const [ruleMinMargin, setRuleMinMargin] = useState<string>('30');
  const [ruleMaxDiscount, setRuleMaxDiscount] = useState<string>('25');
  const [ruleCostFloor, setRuleCostFloor] = useState<string>('100');
  const [ruleDescription, setRuleDescription] = useState<string>('');
  const [ruleRequiresApproval, setRuleRequiresApproval] = useState<boolean>(true);
  const [isSavingRule, setIsSavingRule] = useState<boolean>(false);
  const [togglingRuleId, setTogglingRuleId] = useState<string | null>(null);
  const [ruleActionError, setRuleActionError] = useState<string | null>(null);

  // Approval queue decision state
  const [reviewNotes, setReviewNotes] = useState<Record<string, string>>({});
  const [decidingId, setDecidingId] = useState<string | null>(null);
  const [decisionError, setDecisionError] = useState<string | null>(null);
  const [liveAnnouncement, setLiveAnnouncement] = useState<string>('');

  const triggerReload = useCallback(() => {
    setIsLoading(true);
    setLoadError(null);
    setRefreshTick((t) => t + 1);
  }, []);

  useEffect(() => {
    if (!isAuthenticated) {
      return;
    }

    let cancelled = false;

    Promise.all([
      apiClient.pricing.listRules(isAdmin ? { active_only: false } : undefined),
      apiClient.pricing.listApprovals({ limit: 50 }),
    ])
      .then(([rulesData, approvalsData]) => {
        if (cancelled) {
          return;
        }
        setRules(rulesData);
        setApprovals(approvalsData);
        setLoadError(null);
        const activeOnly = rulesData.filter((r) => r.is_active);
        setSelectedRuleId((prev) =>
          prev && activeOnly.some((r) => r.id === prev) ? prev : (activeOnly[0]?.id ?? ''),
        );
      })
      .catch((err: unknown) => {
        if (cancelled) {
          return;
        }
        const message =
          err instanceof ApiError ? err.detail : 'Failed to load pricing rules and approvals.';
        setLoadError(message);
      })
      .finally(() => {
        if (!cancelled) {
          setIsLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [isAuthenticated, isAdmin, user?.tenant_id, token, refreshTick]);

  async function handleCreateRule(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setRuleActionError(null);
    const trimmedName = ruleName.trim();
    const minMarginNum = Number(ruleMinMargin);
    const maxDiscountNum = Number(ruleMaxDiscount);
    const costFloorNum = Number(ruleCostFloor);
    if (!trimmedName) {
      setRuleActionError('Rule name is required.');
      return;
    }
    if (!Number.isFinite(minMarginNum) || !Number.isFinite(maxDiscountNum) || !Number.isFinite(costFloorNum)) {
      setRuleActionError('Enter valid numeric thresholds for margin, discount, and cost floor.');
      return;
    }
    setIsSavingRule(true);
    try {
      const created = await apiClient.pricing.createRule({
        name: trimmedName,
        description: ruleDescription.trim() || null,
        channel: ruleChannel.trim() || 'all',
        segment: ruleSegment.trim() || 'all',
        plan_tier: rulePlanTier.trim() || 'all',
        min_gross_margin_pct: minMarginNum,
        max_discount_pct: maxDiscountNum,
        cost_floor: costFloorNum,
        requires_approval: ruleRequiresApproval,
      });
      setRuleName('');
      setRuleDescription('');
      setShowRuleForm(false);
      setLiveAnnouncement(`Created guardrail rule ${created.name}.`);
      triggerReload();
    } catch (err: unknown) {
      setRuleActionError(err instanceof ApiError ? err.detail : 'Failed to create guardrail rule.');
    } finally {
      setIsSavingRule(false);
    }
  }

  async function handleToggleRuleActive(rule: GuardrailRuleResponse) {
    setRuleActionError(null);
    setTogglingRuleId(rule.id);
    try {
      const updated = rule.is_active
        ? await apiClient.pricing.deactivateRule(rule.id)
        : await apiClient.pricing.updateRule(rule.id, { is_active: true });
      setLiveAnnouncement(
        `Rule ${updated.name} ${updated.is_active ? 'reactivated' : 'deactivated'}.`,
      );
      if (!updated.is_active) {
        setSelectedRuleId((prev) => (prev === updated.id ? '' : prev));
        setSimResult((prev) => (prev?.rule_id === updated.id ? null : prev));
      }
      triggerReload();
    } catch (err: unknown) {
      setRuleActionError(err instanceof ApiError ? err.detail : 'Failed to update guardrail rule.');
    } finally {
      setTogglingRuleId(null);
    }
  }

  async function handleSimulate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSimError(null);

    const parsedListPrice = Number(listPrice);
    const parsedUnitCost = Number(unitCost);
    const parsedChannelFee = Number(channelFeePct);
    const parsedFulfillment = Number(fulfillmentCost);
    const parsedDiscount = Number(discountPct);

    if (
      Number.isNaN(parsedListPrice) ||
      Number.isNaN(parsedUnitCost) ||
      Number.isNaN(parsedChannelFee) ||
      Number.isNaN(parsedFulfillment) ||
      Number.isNaN(parsedDiscount) ||
      parsedListPrice <= 0
    ) {
      setSimError('Enter valid numeric pricing inputs with list price greater than 0.');
      return;
    }

    setIsSimulating(true);
    try {
      const result = await apiClient.pricing.simulateDiscount({
        sku_id: skuId.trim() || null,
        channel: channel.trim() || null,
        rule_id: selectedRuleId || null,
        list_price: parsedListPrice,
        unit_cost: parsedUnitCost,
        channel_fee_pct: parsedChannelFee,
        fulfillment_cost: parsedFulfillment,
        proposed_discount_pct: parsedDiscount,
      });
      setSimResult(result);
      setLiveAnnouncement(
        `Simulation complete: projected net price ${formatCurrency(result.projected_net_price)}, gross margin ${formatPct(result.projected_gross_margin_pct)}.`,
      );
    } catch (err: unknown) {
      const message = err instanceof ApiError ? err.detail : 'Discount simulation failed.';
      setSimError(message);
    } finally {
      setIsSimulating(false);
    }
  }

  async function handleCreateOverride() {
    if (!simResult) {
      return;
    }
    setOverrideError(null);
    if (!overrideAccountId.trim()) {
      setOverrideError('Account ID is required to submit an override request.');
      return;
    }
    if (overrideRationale.trim().length < 5) {
      setOverrideError('Provide a business rationale (at least 5 characters) for the audit log.');
      return;
    }

    const simRuleActive =
      simResult.rule_id && rules.some((r) => r.id === simResult.rule_id && r.is_active)
        ? simResult.rule_id
        : null;
    setIsSubmittingOverride(true);
    try {
      const created = await apiClient.pricing.createOverride({
        account_id: overrideAccountId.trim(),
        sku_id: skuId.trim() || null,
        rule_id: simRuleActive ?? (selectedRuleId || null),
        current_price: simResult.current_net_price,
        proposed_price: simResult.projected_net_price,
        cost_floor: simResult.cost_floor,
        projected_margin_pct: simResult.projected_gross_margin_pct,
        rationale: overrideRationale.trim(),
      });
      setOverrideRationale('');
      setLiveAnnouncement(
        `Override request ${created.id} submitted for ${created.account_id} and recorded in the immutable audit log.`,
      );
      triggerReload();
    } catch (err: unknown) {
      const message = err instanceof ApiError ? err.detail : 'Failed to submit override request.';
      setOverrideError(message);
    } finally {
      setIsSubmittingOverride(false);
    }
  }

  async function handleApprovalDecision(approvalId: string, decision: ApprovalDecision) {
    setDecisionError(null);
    const note = (reviewNotes[approvalId] ?? '').trim();
    if (!note) {
      setDecisionError('A mandatory review note is required before approving or rejecting.');
      return;
    }

    setDecidingId(approvalId);
    try {
      const updated = await apiClient.pricing.decideApproval(approvalId, {
        decision,
        review_note: note,
      });
      setReviewNotes((prev) => {
        const next = { ...prev };
        delete next[approvalId];
        return next;
      });
      setLiveAnnouncement(
        `Override ${updated.id} ${decision}. Immutable audit log entry recorded by ${user?.email ?? 'Admin'}.`,
      );
      triggerReload();
    } catch (err: unknown) {
      const message = err instanceof ApiError ? err.detail : 'Failed to record approval decision.';
      setDecisionError(message);
    } finally {
      setDecidingId(null);
    }
  }

  if (!isAuthenticated) {
    return (
      <EmptyState
        title="Sign in to view Pricing Guardrails"
        description="Authenticate via Settings to inspect cost-floor rules, simulate discounts, and manage override approvals."
      />
    );
  }

  if (isLoading && rules.length === 0 && approvals.length === 0) {
    return <LoadingState message="Loading pricing guardrail rules and approval queue..." />;
  }

  if (loadError && rules.length === 0 && approvals.length === 0) {
    return <ErrorState message={loadError} onRetry={triggerReload} />;
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.5rem' }}>
      <header>
        <h1 style={{ margin: 0, fontSize: '1.375rem', fontWeight: 700 }}>
          Pricing &amp; Margin Guardrails
        </h1>
        <p style={{ margin: '0.25rem 0 0', color: 'var(--udios-text-secondary)', fontSize: '0.9rem' }}>
          Enforce cost-floor boundaries, simulate discount impact on margin and churn, and govern
          override approvals with immutable audit trails.
        </p>
      </header>

      <div
        role="status"
        className={liveAnnouncement ? undefined : 'udios-sr-only'}
        style={
          liveAnnouncement
            ? {
                padding: '0.75rem 1rem',
                borderRadius: 'var(--udios-radius-md)',
                backgroundColor: 'var(--udios-info-bg)',
                border: '1px solid var(--udios-info-border)',
                color: 'var(--udios-info-text)',
                fontSize: '0.875rem',
                fontWeight: 500,
              }
            : undefined
        }
      >
        {liveAnnouncement}
      </div>

      {loadError ? (
        <div className="udios-banner udios-banner--critical" role="alert">
          {loadError}
        </div>
      ) : null}

      {/* Cost-Floor Rules Table */}
      <section className="udios-card" aria-labelledby="cost-floor-rules-heading">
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
          <h2 id="cost-floor-rules-heading" style={{ margin: 0, fontSize: '1.05rem', fontWeight: 600 }}>
            Cost-Floor Guardrail Rules ({rules.length})
          </h2>
          {isAdmin ? (
            <button
              type="button"
              className="udios-btn udios-btn--secondary"
              onClick={() => setShowRuleForm((prev) => !prev)}
            >
              <PlusCircle size={15} aria-hidden="true" />
              <span>{showRuleForm ? 'Close Rule Form' : 'New Guardrail Rule'}</span>
            </button>
          ) : null}
        </div>

        {ruleActionError ? (
          <p role="alert" style={{ color: 'var(--udios-critical-text)', fontSize: '0.875rem', marginTop: 0 }}>
            {ruleActionError}
          </p>
        ) : null}

        {isAdmin && showRuleForm ? (
          <form
            onSubmit={(e) => void handleCreateRule(e)}
            aria-label="Create guardrail rule"
            style={{
              marginBottom: '1rem',
              padding: '1rem',
              borderRadius: 'var(--udios-radius-md)',
              backgroundColor: 'var(--udios-surface-subtle)',
              border: '1px solid var(--udios-border)',
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))',
              gap: '0.75rem',
              alignItems: 'end',
            }}
          >
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="new-rule-name" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Rule Name
              </label>
              <input
                id="new-rule-name"
                type="text"
                className="udios-input"
                value={ruleName}
                onChange={(e) => setRuleName(e.target.value)}
                placeholder="Enterprise Margin Guardrail"
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="new-rule-channel" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Channel
              </label>
              <input
                id="new-rule-channel"
                type="text"
                className="udios-input"
                value={ruleChannel}
                onChange={(e) => setRuleChannel(e.target.value)}
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="new-rule-segment" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Segment
              </label>
              <input
                id="new-rule-segment"
                type="text"
                className="udios-input"
                value={ruleSegment}
                onChange={(e) => setRuleSegment(e.target.value)}
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="new-rule-tier" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Plan Tier
              </label>
              <input
                id="new-rule-tier"
                type="text"
                className="udios-input"
                value={rulePlanTier}
                onChange={(e) => setRulePlanTier(e.target.value)}
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="new-rule-margin" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Min Margin (%)
              </label>
              <input
                id="new-rule-margin"
                type="number"
                step="0.1"
                min="0"
                max="100"
                className="udios-input"
                value={ruleMinMargin}
                onChange={(e) => setRuleMinMargin(e.target.value)}
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="new-rule-discount" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Max Discount (%)
              </label>
              <input
                id="new-rule-discount"
                type="number"
                step="0.1"
                min="0"
                max="100"
                className="udios-input"
                value={ruleMaxDiscount}
                onChange={(e) => setRuleMaxDiscount(e.target.value)}
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="new-rule-floor" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Cost Floor ($)
              </label>
              <input
                id="new-rule-floor"
                type="number"
                step="0.01"
                min="0"
                className="udios-input"
                value={ruleCostFloor}
                onChange={(e) => setRuleCostFloor(e.target.value)}
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="new-rule-desc" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Description (Optional)
              </label>
              <input
                id="new-rule-desc"
                type="text"
                className="udios-input"
                value={ruleDescription}
                onChange={(e) => setRuleDescription(e.target.value)}
                placeholder="Governance rationale"
              />
            </div>

            <label style={{ display: 'flex', alignItems: 'center', gap: '0.45rem', fontSize: '0.8125rem', fontWeight: 600 }}>
              <input
                type="checkbox"
                checked={ruleRequiresApproval}
                onChange={(e) => setRuleRequiresApproval(e.target.checked)}
              />
              <span>Requires Approval</span>
            </label>

            <div>
              <button type="submit" className="udios-btn udios-btn--primary" disabled={isSavingRule}>
                {isSavingRule ? 'Saving...' : 'Save Rule'}
              </button>
            </div>
          </form>
        ) : null}

        {rules.length === 0 ? (
          <EmptyState
            title="No guardrail rules configured"
            description="No active pricing or margin floor rules were returned for this workspace."
          />
        ) : (
          <div className="udios-table-wrap">
            <table className="udios-table">
              <thead>
                <tr>
                  <th scope="col">Rule Name</th>
                  <th scope="col">Channel</th>
                  <th scope="col">Segment</th>
                  <th scope="col">Min Gross Margin</th>
                  <th scope="col">Max Discount</th>
                  <th scope="col">Cost Floor</th>
                  <th scope="col">Approval Required</th>
                  <th scope="col">Status</th>
                  {isAdmin ? <th scope="col">Actions</th> : null}
                </tr>
              </thead>
              <tbody>
                {rules.map((rule) => (
                  <tr key={rule.id}>
                    <td>
                      <div style={{ fontWeight: 600 }}>{rule.name}</div>
                      {rule.description ? (
                        <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
                          {rule.description}
                        </div>
                      ) : null}
                    </td>
                    <td>{rule.channel}</td>
                    <td>{rule.segment}</td>
                    <td>{formatPct(rule.min_gross_margin_pct)}</td>
                    <td>{formatPct(rule.max_discount_pct)}</td>
                    <td>{formatCurrency(rule.cost_floor)}</td>
                    <td>
                      <SeverityBadge
                        severity={rule.requires_approval ? 'warning' : 'normal'}
                        label={rule.requires_approval ? 'Required' : 'Auto-Pass'}
                      />
                    </td>
                    <td>
                      <SeverityBadge
                        severity={rule.is_active ? 'normal' : 'warning'}
                        label={rule.is_active ? 'Active' : 'Inactive'}
                      />
                    </td>
                    {isAdmin ? (
                      <td>
                        <button
                          type="button"
                          className="udios-btn udios-btn--secondary"
                          disabled={togglingRuleId === rule.id}
                          onClick={() => void handleToggleRuleActive(rule)}
                          aria-label={`${rule.is_active ? 'Deactivate' : 'Reactivate'} rule ${rule.name}`}
                        >
                          {togglingRuleId === rule.id
                            ? 'Updating...'
                            : rule.is_active
                              ? 'Deactivate'
                              : 'Reactivate'}
                        </button>
                      </td>
                    ) : null}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* What-If Discount Simulator */}
      <section className="udios-card" aria-labelledby="discount-simulator-heading">
        <h2
          id="discount-simulator-heading"
          style={{ margin: '0 0 1rem', fontSize: '1.05rem', fontWeight: 600 }}
        >
          What-If Discount Simulator
        </h2>

        <form onSubmit={(e) => void handleSimulate(e)}>
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))',
              gap: '0.875rem',
            }}
          >
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="sim-sku-id" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                SKU ID
              </label>
              <input
                id="sim-sku-id"
                type="text"
                className="udios-input"
                value={skuId}
                onChange={(e) => {
                  setSkuId(e.target.value);
                  setSimResult(null);
                  setSimError(null);
                }}
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="sim-channel" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Channel
              </label>
              <select
                id="sim-channel"
                className="udios-select"
                value={channel}
                onChange={(e) => {
                  setChannel(e.target.value);
                  setSimResult(null);
                  setSimError(null);
                }}
              >
                <option value="direct">direct</option>
                <option value="partner">partner</option>
                <option value="self_serve">self_serve</option>
                <option value="enterprise">enterprise</option>
              </select>
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="sim-rule" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Guardrail Rule
              </label>
              <select
                id="sim-rule"
                className="udios-select"
                value={selectedRuleId}
                onChange={(e) => {
                  setSelectedRuleId(e.target.value);
                  setSimResult(null);
                  setSimError(null);
                }}
              >
                <option value="">Auto-match by channel</option>
                {rules
                  .filter((r) => r.is_active)
                  .map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.name}
                    </option>
                  ))}
              </select>
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="sim-list-price" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                List Price ($)
              </label>
              <input
                id="sim-list-price"
                type="number"
                step="0.01"
                min="0.01"
                className="udios-input"
                value={listPrice}
                onChange={(e) => {
                  setListPrice(e.target.value);
                  setSimResult(null);
                  setSimError(null);
                }}
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="sim-unit-cost" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Unit Cost ($)
              </label>
              <input
                id="sim-unit-cost"
                type="number"
                step="0.01"
                min="0"
                className="udios-input"
                value={unitCost}
                onChange={(e) => {
                  setUnitCost(e.target.value);
                  setSimResult(null);
                  setSimError(null);
                }}
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="sim-channel-fee" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Channel Fee (%)
              </label>
              <input
                id="sim-channel-fee"
                type="number"
                step="0.1"
                min="0"
                max="100"
                className="udios-input"
                value={channelFeePct}
                onChange={(e) => {
                  setChannelFeePct(e.target.value);
                  setSimResult(null);
                  setSimError(null);
                }}
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="sim-fulfillment" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Fulfillment Cost ($)
              </label>
              <input
                id="sim-fulfillment"
                type="number"
                step="0.01"
                min="0"
                className="udios-input"
                value={fulfillmentCost}
                onChange={(e) => {
                  setFulfillmentCost(e.target.value);
                  setSimResult(null);
                  setSimError(null);
                }}
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="sim-discount-pct" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Proposed Discount (%)
              </label>
              <input
                id="sim-discount-pct"
                type="number"
                step="0.1"
                min="0"
                max="100"
                className="udios-input"
                value={discountPct}
                onChange={(e) => {
                  setDiscountPct(e.target.value);
                  setSimResult(null);
                  setSimError(null);
                }}
                required
              />
            </div>
          </div>

          {simError ? (
            <p role="alert" style={{ color: 'var(--udios-critical-text)', fontSize: '0.875rem', marginTop: '0.75rem' }}>
              {simError}
            </p>
          ) : null}

          {!canSimulateOrOverride ? (
            <div className="udios-banner udios-banner--warning" role="note" style={{ marginTop: '0.75rem' }}>
              Role <strong>{user?.role ?? 'Viewer'}</strong> is read-only for pricing simulations
              and override requests. Analyst, CSM, or Admin role required.
            </div>
          ) : null}

          <div style={{ marginTop: '1rem' }}>
            <button
              type="submit"
              className="udios-btn udios-btn--primary"
              disabled={!canSimulateOrOverride || isSimulating}
            >
              <Play size={15} aria-hidden="true" />
              <span>{isSimulating ? 'Simulating...' : 'Run Discount Simulation'}</span>
            </button>
          </div>
        </form>

        {simResult ? (
          <div
            style={{
              marginTop: '1.25rem',
              padding: '1rem',
              borderRadius: 'var(--udios-radius-md)',
              backgroundColor: 'var(--udios-surface-subtle)',
              border: '1px solid var(--udios-border)',
              display: 'flex',
              flexDirection: 'column',
              gap: '1rem',
            }}
          >
            <div
              style={{
                display: 'flex',
                flexWrap: 'wrap',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: '0.75rem',
              }}
            >
              <div style={{ fontWeight: 600, fontSize: '0.95rem' }}>Simulation Outcome</div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem' }}>
                {simResult.floor_breached ? (
                  <SeverityBadge severity="breach" label="Cost Floor Breached" />
                ) : null}
                {simResult.margin_breached ? (
                  <SeverityBadge severity="critical" label="Margin Floor Breached" />
                ) : null}
                {simResult.discount_breached ? (
                  <SeverityBadge severity="warning" label="Max Discount Breached" />
                ) : null}
                {!simResult.floor_breached &&
                !simResult.margin_breached &&
                !simResult.discount_breached ? (
                  <SeverityBadge severity="normal" label="Within Guardrails" />
                ) : null}
              </div>
            </div>

            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
                gap: '0.75rem',
              }}
            >
              <div className="udios-card" style={{ padding: '0.75rem' }}>
                <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
                  Projected Net Price
                </div>
                <div style={{ fontSize: '1.15rem', fontWeight: 700 }}>
                  {formatCurrency(simResult.projected_net_price)}
                </div>
                <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-secondary)' }}>
                  Cost Floor: {formatCurrency(simResult.cost_floor)}
                </div>
              </div>

              <div className="udios-card" style={{ padding: '0.75rem' }}>
                <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
                  Projected Gross Margin
                </div>
                <div style={{ fontSize: '1.15rem', fontWeight: 700 }}>
                  {formatPct(simResult.projected_gross_margin_pct)}
                </div>
                <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-secondary)' }}>
                  Baseline: {formatPct(simResult.current_gross_margin_pct)}
                </div>
              </div>

              <div className="udios-card" style={{ padding: '0.75rem' }}>
                <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
                  Estimated Churn Delta
                </div>
                <div style={{ fontSize: '1.15rem', fontWeight: 700 }}>
                  {simResult.estimated_churn_delta >= 0 ? '+' : ''}
                  {(simResult.estimated_churn_delta * 100).toFixed(2)} pp
                </div>
                <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-secondary)' }}>
                  Approval Required: {simResult.requires_approval ? 'Yes' : 'No'}
                </div>
              </div>
            </div>

            {/* Submit Override Request */}
            <div
              style={{
                borderTop: '1px solid var(--udios-border)',
                paddingTop: '0.875rem',
                display: 'flex',
                flexDirection: 'column',
                gap: '0.625rem',
              }}
            >
              <div style={{ fontSize: '0.875rem', fontWeight: 600 }}>
                Submit Override Request to Approval Queue
              </div>
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'minmax(160px, 220px) 1fr',
                  gap: '0.75rem',
                }}
              >
                <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
                  <label htmlFor="override-account-id" style={{ fontSize: '0.75rem', fontWeight: 600 }}>
                    Account ID
                  </label>
                  <input
                    id="override-account-id"
                    type="text"
                    className="udios-input"
                    value={overrideAccountId}
                    onChange={(e) => setOverrideAccountId(e.target.value)}
                    placeholder="acc-1001"
                  />
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
                  <label htmlFor="override-rationale" style={{ fontSize: '0.75rem', fontWeight: 600 }}>
                    Override Rationale (recorded in audit log)
                  </label>
                  <input
                    id="override-rationale"
                    type="text"
                    className="udios-input"
                    value={overrideRationale}
                    onChange={(e) => setOverrideRationale(e.target.value)}
                    placeholder="Strategic multi-year renewal retention offer"
                  />
                </div>
              </div>

              {overrideError ? (
                <p role="alert" style={{ color: 'var(--udios-critical-text)', fontSize: '0.8125rem', margin: 0 }}>
                  {overrideError}
                </p>
              ) : null}

              <div>
                <button
                  type="button"
                  className="udios-btn udios-btn--secondary"
                  onClick={() => void handleCreateOverride()}
                  disabled={!canSimulateOrOverride || isSubmittingOverride}
                >
                  <PlusCircle size={15} aria-hidden="true" />
                  <span>{isSubmittingOverride ? 'Submitting...' : 'Submit Override Request'}</span>
                </button>
              </div>
            </div>
          </div>
        ) : null}
      </section>

      {/* Override Approval Queue */}
      <section className="udios-card" aria-labelledby="approval-queue-heading">
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: '0.75rem',
            marginBottom: '1rem',
          }}
        >
          <h2 id="approval-queue-heading" style={{ margin: 0, fontSize: '1.05rem', fontWeight: 600 }}>
            Override Approval Queue ({approvals.length})
          </h2>

          {!isAdmin ? (
            <div
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '0.4rem',
                padding: '0.35rem 0.7rem',
                borderRadius: 'var(--udios-radius-md)',
                backgroundColor: 'var(--udios-warning-bg)',
                border: '1px solid var(--udios-warning-border)',
                color: 'var(--udios-warning-text)',
                fontSize: '0.8125rem',
                fontWeight: 600,
              }}
            >
              <ShieldAlert size={15} aria-hidden="true" />
              <span>Admin role required to Approve or Reject (current: {user?.role ?? 'None'})</span>
            </div>
          ) : null}
        </div>

        {decisionError ? (
          <p role="alert" style={{ color: 'var(--udios-critical-text)', fontSize: '0.875rem', marginTop: 0 }}>
            {decisionError}
          </p>
        ) : null}

        {approvals.length === 0 ? (
          <EmptyState
            title="No override requests"
            description="Submit a simulated discount override above to populate the approval queue."
          />
        ) : (
          <div className="udios-table-wrap">
            <table className="udios-table">
              <thead>
                <tr>
                  <th scope="col">Account / SKU</th>
                  <th scope="col">Pricing</th>
                  <th scope="col">Margin</th>
                  <th scope="col">Rationale</th>
                  <th scope="col">Status</th>
                  <th scope="col">Review Note &amp; Decision (Admin Only)</th>
                </tr>
              </thead>
              <tbody>
                {approvals.map((item) => {
                  const isPending = item.status.toLowerCase() === 'pending';
                  const isBusy = decidingId === item.id;
                  return (
                    <tr key={item.id}>
                      <td>
                        <div style={{ fontWeight: 600 }}>{item.account_id}</div>
                        <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
                          {item.sku_id ?? 'All SKUs'} · {formatTimestamp(item.created_at)}
                        </div>
                      </td>
                      <td>
                        <div>
                          {formatCurrency(item.current_price)} &rarr;{' '}
                          <strong>{formatCurrency(item.proposed_price)}</strong>
                        </div>
                        <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
                          Floor: {formatCurrency(item.cost_floor)}
                        </div>
                      </td>
                      <td>{formatPct(item.projected_margin_pct)}</td>
                      <td style={{ maxWidth: '240px' }}>{item.rationale}</td>
                      <td>
                        <SeverityBadge severity={item.status} />
                      </td>
                      <td>
                        {isPending ? (
                          isAdmin ? (
                            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.4rem', minWidth: '240px' }}>
                              <label htmlFor={`review-note-${item.id}`} className="udios-sr-only">
                                Mandatory review note for {item.account_id}
                              </label>
                              <input
                                id={`review-note-${item.id}`}
                                type="text"
                                className="udios-input udios-input--compact"
                                placeholder="Mandatory review note..."
                                value={reviewNotes[item.id] ?? ''}
                                onChange={(e) =>
                                  setReviewNotes((prev) => ({ ...prev, [item.id]: e.target.value }))
                                }
                                disabled={isBusy}
                              />
                              <div style={{ display: 'flex', gap: '0.4rem' }}>
                                <button
                                  type="button"
                                  className="udios-btn udios-btn--primary"
                                  style={{ padding: '0.3rem 0.65rem', fontSize: '0.8rem' }}
                                  disabled={isBusy}
                                  onClick={() => void handleApprovalDecision(item.id, 'approved')}
                                >
                                  <Check size={14} aria-hidden="true" />
                                  <span>Approve</span>
                                </button>
                                <button
                                  type="button"
                                  className="udios-btn udios-btn--secondary"
                                  style={{ padding: '0.3rem 0.65rem', fontSize: '0.8rem' }}
                                  disabled={isBusy}
                                  onClick={() => void handleApprovalDecision(item.id, 'rejected')}
                                >
                                  <X size={14} aria-hidden="true" />
                                  <span>Reject</span>
                                </button>
                              </div>
                            </div>
                          ) : (
                            <span style={{ fontSize: '0.8rem', color: 'var(--udios-text-muted)' }}>
                              Awaiting Admin review
                            </span>
                          )
                        ) : (
                          <div style={{ fontSize: '0.8125rem' }}>
                            <div>{item.review_note ?? '—'}</div>
                            {item.reviewed_at ? (
                              <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
                                {formatTimestamp(item.reviewed_at)}
                              </div>
                            ) : null}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
