import { useCallback, useEffect, useState, type FormEvent } from 'react';
import {
  CheckCircle2,
  Database,
  LogIn,
  LogOut,
  Plus,
  RefreshCw,
  Shield,
  Sliders,
} from 'lucide-react';
import { ApiError, apiClient } from '../api/client';
import type {
  ConnectorResponse,
  ConnectorType,
  Role,
  UserProfileResponse,
} from '../api/types';
import { EmptyState, ErrorState, LoadingState } from '../components/DataState';
import { SeverityBadge } from '../components/SeverityBadge';
import { useWorkspace } from '../context/WorkspaceContext';

const ROLES: Role[] = ['Viewer', 'Analyst', 'CSM', 'Admin'];

interface RbacCapability {
  capability: string;
  Viewer: string;
  Analyst: string;
  CSM: string;
  Admin: string;
}

const RBAC_MATRIX: RbacCapability[] = [
  {
    capability: 'Overview & KPI Anomaly Explorer',
    Viewer: 'Read-only',
    Analyst: 'Read + Open Investigations',
    CSM: 'Read + Open Investigations',
    Admin: 'Full access',
  },
  {
    capability: 'Churn Risk Queue & Playbooks',
    Viewer: 'Read-only',
    Analyst: 'Read + SHAP/Recourse',
    CSM: 'Assign CS Playbooks',
    Admin: 'Full access',
  },
  {
    capability: 'Pricing Guardrails & Overrides',
    Viewer: 'Read-only',
    Analyst: 'Simulate + Request Override',
    CSM: 'Simulate + Request Override',
    Admin: 'Approve / Reject Overrides',
  },
  {
    capability: 'Immutable Audit Log',
    Viewer: 'Read-only',
    Analyst: 'Read + Cascade Trace',
    CSM: 'Read + Cascade Trace',
    Admin: 'Full audit access',
  },
  {
    capability: 'Data Connectors & Sync',
    Viewer: 'Read-only',
    Analyst: 'Trigger Sync Now',
    CSM: 'Read-only',
    Admin: 'Create Connectors + Sync',
  },
];

function formatTimestamp(iso: string | null): string {
  if (!iso) {
    return 'Never';
  }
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

export function SettingsPage() {
  const {
    user,
    token,
    isAuthenticated,
    isAuthLoading,
    isDemoAuthEnabled,
    authError,
    sessionNotice,
    dateRange,
    login,
    logout,
    switchDemoRole,
  } = useWorkspace();

  const isAdmin = user?.role === 'Admin';
  const canSync = user?.role === 'Admin' || user?.role === 'Analyst';

  // Login form state
  const [email, setEmail] = useState<string>('admin@udios.local');
  const [password, setPassword] = useState<string>('');
  const [loginError, setLoginError] = useState<string | null>(null);

  // Connectors state
  const [connectors, setConnectors] = useState<ConnectorResponse[]>([]);
  const [connectorsLoading, setConnectorsLoading] = useState<boolean>(true);
  const [connectorsError, setConnectorsError] = useState<string | null>(null);
  const [connectorsRefreshTick, setConnectorsRefreshTick] = useState<number>(0);
  const [syncingId, setSyncingId] = useState<string | null>(null);
  const [syncError, setSyncError] = useState<string | null>(null);

  // Create connector form state
  const [newName, setNewName] = useState<string>('');
  const [newType, setNewType] = useState<ConnectorType>('csv');
  const [newSchedule, setNewSchedule] = useState<string>('0 * * * *');
  const [newEndpoint, setNewEndpoint] = useState<string>('');
  const [isCreatingConnector, setIsCreatingConnector] = useState<boolean>(false);
  const [createError, setCreateError] = useState<string | null>(null);

  // RBAC User Management state (Admin)
  const [usersList, setUsersList] = useState<UserProfileResponse[]>([]);
  const [usersLoading, setUsersLoading] = useState<boolean>(isAuthenticated && isAdmin);
  const [usersError, setUsersError] = useState<string | null>(null);
  const [usersRefreshTick, setUsersRefreshTick] = useState<number>(0);
  const [updatingUserId, setUpdatingUserId] = useState<string | null>(null);
  const [userActionError, setUserActionError] = useState<string | null>(null);
  const [newUserName, setNewUserName] = useState<string>('');
  const [newUserEmail, setNewUserEmail] = useState<string>('');
  const [newUserPassword, setNewUserPassword] = useState<string>('');
  const [newUserRole, setNewUserRole] = useState<Role>('Analyst');
  const [isCreatingUser, setIsCreatingUser] = useState<boolean>(false);

  const [liveStatus, setLiveStatus] = useState<string>('');

  const triggerUsersReload = useCallback(() => {
    setUsersLoading(true);
    setUsersError(null);
    setUsersRefreshTick((t) => t + 1);
  }, []);

  const triggerConnectorsReload = useCallback(() => {
    setConnectorsLoading(true);
    setConnectorsError(null);
    setConnectorsRefreshTick((t) => t + 1);
  }, []);

  useEffect(() => {
    if (!isAuthenticated) {
      return;
    }

    let cancelled = false;

    apiClient.connectors
      .list()
      .then((list) => {
        if (cancelled) {
          return;
        }
        setConnectors(list);
        setConnectorsError(null);
      })
      .catch((err: unknown) => {
        if (cancelled) {
          return;
        }
        const message = err instanceof ApiError ? err.detail : 'Failed to load data connectors.';
        setConnectorsError(message);
      })
      .finally(() => {
        if (!cancelled) {
          setConnectorsLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [isAuthenticated, user?.tenant_id, token, connectorsRefreshTick]);

  useEffect(() => {
    if (!isAuthenticated || !isAdmin) {
      return;
    }

    let cancelled = false;

    apiClient.users
      .list()
      .then((res) => {
        if (cancelled) {
          return;
        }
        setUsersList(res.items);
        setUsersError(null);
      })
      .catch((err: unknown) => {
        if (cancelled) {
          return;
        }
        setUsersError(err instanceof ApiError ? err.detail : 'Failed to load workspace users.');
      })
      .finally(() => {
        if (!cancelled) {
          setUsersLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [isAuthenticated, isAdmin, user?.tenant_id, token, usersRefreshTick]);

  async function handleCreateUser(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setUserActionError(null);
    const trimmedName = newUserName.trim();
    const trimmedEmail = newUserEmail.trim();
    if (!trimmedName || !trimmedEmail || newUserPassword.length < 8) {
      setUserActionError('Provide a name, email, and password of at least 8 characters.');
      return;
    }
    setIsCreatingUser(true);
    try {
      const created = await apiClient.users.create({
        full_name: trimmedName,
        email: trimmedEmail,
        password: newUserPassword,
        role: newUserRole,
      });
      setNewUserName('');
      setNewUserEmail('');
      setNewUserPassword('');
      setLiveStatus(`Provisioned user ${created.email} (${created.role}).`);
      triggerUsersReload();
    } catch (err: unknown) {
      setUserActionError(err instanceof ApiError ? err.detail : 'Failed to provision user.');
    } finally {
      setIsCreatingUser(false);
    }
  }

  async function handleUpdateUserRole(targetUser: UserProfileResponse, nextRole: Role) {
    if (targetUser.role === nextRole) {
      return;
    }
    setUserActionError(null);
    setUpdatingUserId(targetUser.user_id);
    try {
      const updated = await apiClient.users.update(targetUser.user_id, { role: nextRole });
      setLiveStatus(`Updated role for ${updated.email} to ${updated.role}.`);
      triggerUsersReload();
    } catch (err: unknown) {
      setUserActionError(err instanceof ApiError ? err.detail : 'Failed to update user role.');
    } finally {
      setUpdatingUserId(null);
    }
  }

  async function handleToggleUserActive(targetUser: UserProfileResponse) {
    setUserActionError(null);
    setUpdatingUserId(targetUser.user_id);
    try {
      const updated = await apiClient.users.update(targetUser.user_id, {
        is_active: !targetUser.is_active,
      });
      setLiveStatus(
        `User ${updated.email} ${updated.is_active ? 'activated' : 'deactivated'}.`,
      );
      triggerUsersReload();
    } catch (err: unknown) {
      setUserActionError(err instanceof ApiError ? err.detail : 'Failed to update user status.');
    } finally {
      setUpdatingUserId(null);
    }
  }

  async function handleLoginSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLoginError(null);
    if (!email.trim() || !password) {
      setLoginError('Email and password are required.');
      return;
    }
    try {
      const profile = await login({ email: email.trim(), password });
      setPassword('');
      setLiveStatus(`Signed in as ${profile.full_name} (${profile.role}).`);
    } catch (err: unknown) {
      const message = err instanceof ApiError ? err.detail : 'Invalid credentials.';
      setLoginError(message);
    }
  }

  async function handleSwitchRole(role: Role) {
    setLoginError(null);
    try {
      await switchDemoRole(role);
      setLiveStatus(`Switched active demo persona to ${role}.`);
    } catch (err: unknown) {
      const message = err instanceof ApiError ? err.detail : `Failed to switch to ${role}.`;
      setLoginError(message);
    }
  }

  async function handleCreateConnector(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setCreateError(null);
    if (!newName.trim()) {
      setCreateError('Connector name is required.');
      return;
    }
    if (newType === 'rest' && !newEndpoint.trim()) {
      setCreateError('Endpoint URL is required for REST connectors.');
      return;
    }

    setIsCreatingConnector(true);
    try {
      const trimmedEndpoint = newEndpoint.trim();
      const configJson =
        newType === 'rest'
          ? { url: trimmedEndpoint }
          : trimmedEndpoint
            ? { source_uri: trimmedEndpoint }
            : {};
      const created = await apiClient.connectors.create({
        name: newName.trim(),
        connector_type: newType,
        refresh_schedule: newSchedule.trim() || '0 * * * *',
        config_json: configJson,
        is_enabled: true,
      });
      setNewName('');
      setNewEndpoint('');
      setLiveStatus(`Connector "${created.name}" (${created.connector_type}) created.`);
      triggerConnectorsReload();
    } catch (err: unknown) {
      const message = err instanceof ApiError ? err.detail : 'Failed to create connector.';
      setCreateError(message);
    } finally {
      setIsCreatingConnector(false);
    }
  }

  async function handleSyncConnector(connector: ConnectorResponse) {
    if (!connector.is_enabled) {
      return;
    }
    setSyncingId(connector.id);
    setSyncError(null);
    try {
      const result = await apiClient.connectors.sync(connector.id);
      setLiveStatus(
        `Sync ${result.status} for "${connector.name}": ${result.records_processed} records processed. ${result.message}`.trim(),
      );
      triggerConnectorsReload();
    } catch (err: unknown) {
      const message = err instanceof ApiError ? err.detail : 'Connector sync failed.';
      setSyncError(message);
    } finally {
      setSyncingId(null);
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.5rem' }}>
      <header>
        <h1 style={{ margin: 0, fontSize: '1.375rem', fontWeight: 700 }}>
          Workspace Settings, RBAC &amp; Connectors
        </h1>
        <p style={{ margin: '0.25rem 0 0', color: 'var(--udios-text-secondary)', fontSize: '0.9rem' }}>
          Manage authentication, switch demo RBAC personas, configure ingestion connectors, and
          inspect global detection thresholds.
        </p>
      </header>

      {(liveStatus || sessionNotice) ? (
        <div
          role="status"
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: '0.5rem',
            padding: '0.75rem 1rem',
            borderRadius: 'var(--udios-radius-md)',
            backgroundColor: 'var(--udios-success-bg)',
            border: '1px solid var(--udios-success-border)',
            color: 'var(--udios-success-text)',
            fontSize: '0.875rem',
            fontWeight: 500,
          }}
        >
          <CheckCircle2 size={16} aria-hidden="true" />
          <span>{liveStatus || sessionNotice}</span>
        </div>
      ) : null}

      {/* Demo Persona & Auth Panel */}
      <section className="udios-card" aria-labelledby="auth-persona-heading">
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
          <h2
            id="auth-persona-heading"
            style={{
              margin: 0,
              fontSize: '1.05rem',
              fontWeight: 600,
              display: 'inline-flex',
              alignItems: 'center',
              gap: '0.45rem',
            }}
          >
            <Shield size={18} aria-hidden="true" />
            <span>Demo Persona &amp; Authentication</span>
          </h2>

          {isAuthenticated && user ? (
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', flexWrap: 'wrap' }}>
              <span style={{ fontSize: '0.875rem' }}>
                Signed in as <strong>{user.full_name}</strong> ({user.email})
              </span>
              <SeverityBadge severity="info" label={`Role: ${user.role}`} />
              <button type="button" className="udios-btn udios-btn--secondary" onClick={logout}>
                <LogOut size={15} aria-hidden="true" />
                <span>Sign Out</span>
              </button>
            </div>
          ) : (
            <SeverityBadge severity="warning" label="Not Signed In" />
          )}
        </div>

        {/* One-click Demo Persona Switcher (dev/demo mode only) */}
        {isDemoAuthEnabled ? (
          <div
            style={{
              padding: '0.875rem',
              borderRadius: 'var(--udios-radius-md)',
              backgroundColor: 'var(--udios-surface-subtle)',
              border: '1px solid var(--udios-border-subtle)',
              marginBottom: '1.25rem',
            }}
          >
            <div style={{ fontSize: '0.8125rem', fontWeight: 600, marginBottom: '0.5rem' }}>
              One-Click Demo Persona Switcher
            </div>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem' }}>
              {ROLES.map((role) => {
                const isCurrent = user?.role === role;
                return (
                  <button
                    key={role}
                    type="button"
                    className={`udios-btn ${isCurrent ? 'udios-btn--primary' : 'udios-btn--secondary'}`}
                    disabled={isAuthLoading}
                    onClick={() => void handleSwitchRole(role)}
                    aria-pressed={isCurrent}
                  >
                    <span>{role}</span>
                  </button>
                );
              })}
            </div>
          </div>
        ) : null}

        {/* Standard Email / Password Login Form */}
        <form
          onSubmit={(e) => void handleLoginSubmit(e)}
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
            gap: '0.875rem',
            alignItems: 'end',
            marginBottom: '1.25rem',
          }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
            <label htmlFor="login-email" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
              Email
            </label>
            <input
              id="login-email"
              type="email"
              className="udios-input"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              autoComplete="username"
              required
            />
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
            <label htmlFor="login-password" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
              Password
            </label>
            <input
              id="login-password"
              type="password"
              className="udios-input"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              required
            />
          </div>

          <div>
            <button type="submit" className="udios-btn udios-btn--primary" disabled={isAuthLoading}>
              <LogIn size={15} aria-hidden="true" />
              <span>{isAuthLoading ? 'Signing in...' : 'Sign In with Credentials'}</span>
            </button>
          </div>
        </form>

        {loginError || authError ? (
          <p role="alert" style={{ color: 'var(--udios-critical-text)', fontSize: '0.875rem', marginTop: 0 }}>
            {loginError ?? authError}
          </p>
        ) : null}

        {/* RBAC Permissions Matrix */}
        <h3 style={{ margin: '0 0 0.625rem', fontSize: '0.95rem', fontWeight: 600 }}>
          Role-Based Access Control (RBAC) Matrix
        </h3>
        <div className="udios-table-wrap">
          <table className="udios-table">
            <thead>
              <tr>
                <th scope="col">Module / Capability</th>
                {ROLES.map((role) => (
                  <th
                    key={role}
                    scope="col"
                    style={
                      user?.role === role
                        ? {
                            backgroundColor: 'var(--udios-info-bg)',
                            color: 'var(--udios-info-text)',
                          }
                        : undefined
                    }
                  >
                    {role} {user?.role === role ? '(Active)' : ''}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {RBAC_MATRIX.map((row) => (
                <tr key={row.capability}>
                  <td style={{ fontWeight: 600 }}>{row.capability}</td>
                  <td>{row.Viewer}</td>
                  <td>{row.Analyst}</td>
                  <td>{row.CSM}</td>
                  <td>{row.Admin}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* Data Connectors Panel */}
      <section className="udios-card" aria-labelledby="connectors-heading">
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
          <h2
            id="connectors-heading"
            style={{
              margin: 0,
              fontSize: '1.05rem',
              fontWeight: 600,
              display: 'inline-flex',
              alignItems: 'center',
              gap: '0.45rem',
            }}
          >
            <Database size={18} aria-hidden="true" />
            <span>Data Connectors &amp; Ingestion Sync</span>
          </h2>

          {!isAdmin ? (
            <span style={{ fontSize: '0.8125rem', color: 'var(--udios-text-muted)' }}>
              Add Connector: Admin only · Sync Now: Admin or Analyst
            </span>
          ) : null}
        </div>

        {!isAuthenticated ? (
          <EmptyState
            title="Sign in to manage connectors"
            description="Select a demo persona above to view configured data connectors and trigger syncs."
          />
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
            {syncError ? (
              <div className="udios-banner udios-banner--critical" role="alert">
                {syncError}
              </div>
            ) : null}
            {connectorsLoading ? (
              <LoadingState message="Loading configured data connectors..." />
            ) : connectorsError ? (
              <ErrorState message={connectorsError} onRetry={triggerConnectorsReload} />
            ) : connectors.length === 0 ? (
              <EmptyState
                title="No data connectors configured"
                description="Create a CSV, PostgreSQL, or REST connector below to ingest telemetry."
              />
            ) : (
              <div className="udios-table-wrap">
                <table className="udios-table">
                  <thead>
                    <tr>
                      <th scope="col">Name</th>
                      <th scope="col">Type</th>
                      <th scope="col">Schedule</th>
                      <th scope="col">State</th>
                      <th scope="col">Last Sync</th>
                      <th scope="col">Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {connectors.map((connector) => (
                      <tr key={connector.id}>
                        <td style={{ fontWeight: 600 }}>{connector.name}</td>
                        <td>
                          <code>{connector.connector_type}</code>
                        </td>
                        <td>
                          <code>{connector.refresh_schedule}</code>
                        </td>
                        <td>
                          <SeverityBadge
                            severity={connector.is_enabled ? 'active' : 'warning'}
                            label={connector.is_enabled ? 'Enabled' : 'Paused'}
                          />
                        </td>
                        <td>
                          <div style={{ display: 'flex', alignItems: 'center', gap: '0.45rem' }}>
                            {connector.last_sync_status ? (
                              <SeverityBadge severity={connector.last_sync_status} />
                            ) : null}
                            <span style={{ fontSize: '0.8125rem', color: 'var(--udios-text-secondary)' }}>
                              {formatTimestamp(connector.last_synced_at)}
                            </span>
                          </div>
                        </td>
                        <td>
                          <button
                            type="button"
                            className="udios-btn udios-btn--secondary"
                            style={{ padding: '0.3rem 0.65rem', fontSize: '0.8125rem' }}
                            disabled={!canSync || !connector.is_enabled || syncingId === connector.id}
                            onClick={() => void handleSyncConnector(connector)}
                            title={
                              !connector.is_enabled
                                ? 'Connector is paused'
                                : canSync
                                  ? 'Trigger connector sync'
                                  : 'Admin or Analyst role required to sync'
                            }
                          >
                            <RefreshCw size={14} aria-hidden="true" />
                            <span>{syncingId === connector.id ? 'Syncing...' : 'Sync Now'}</span>
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {/* Add Connector Form (Admin only) */}
            <div
              style={{
                padding: '1rem',
                borderRadius: 'var(--udios-radius-md)',
                backgroundColor: 'var(--udios-surface-subtle)',
                border: '1px solid var(--udios-border-subtle)',
              }}
            >
              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  marginBottom: '0.75rem',
                  flexWrap: 'wrap',
                  gap: '0.5rem',
                }}
              >
                <h3 style={{ margin: 0, fontSize: '0.95rem', fontWeight: 600 }}>
                  Add Data Connector
                </h3>
                {!isAdmin ? (
                  <SeverityBadge severity="warning" label="Admin Role Required" />
                ) : null}
              </div>

              <form onSubmit={(e) => void handleCreateConnector(e)}>
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
                    gap: '0.75rem',
                  }}
                >
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
                    <label htmlFor="conn-name" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                      Connector Name
                    </label>
                    <input
                      id="conn-name"
                      type="text"
                      className="udios-input"
                      placeholder="e.g. Stripe Billing Feed"
                      value={newName}
                      onChange={(e) => setNewName(e.target.value)}
                      disabled={!isAdmin || isCreatingConnector}
                      required
                    />
                  </div>

                  <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
                    <label htmlFor="conn-type" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                      Type
                    </label>
                    <select
                      id="conn-type"
                      className="udios-select"
                      value={newType}
                      onChange={(e) => setNewType(e.target.value as ConnectorType)}
                      disabled={!isAdmin || isCreatingConnector}
                    >
                      <option value="csv">csv</option>
                      <option value="postgres">postgres</option>
                      <option value="rest">rest</option>
                    </select>
                  </div>

                  <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
                    <label htmlFor="conn-schedule" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                      Refresh Cron
                    </label>
                    <input
                      id="conn-schedule"
                      type="text"
                      className="udios-input"
                      value={newSchedule}
                      onChange={(e) => setNewSchedule(e.target.value)}
                      disabled={!isAdmin || isCreatingConnector}
                    />
                  </div>

                  <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
                    <label htmlFor="conn-endpoint" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                      {newType === 'rest' ? 'Endpoint URL (required)' : 'Source URI / Table (optional)'}
                    </label>
                    <input
                      id="conn-endpoint"
                      type="text"
                      className="udios-input"
                      placeholder={
                        newType === 'rest'
                          ? 'https://api.example.com/metrics'
                          : 'schema.table or s3://bucket/data.csv'
                      }
                      value={newEndpoint}
                      onChange={(e) => setNewEndpoint(e.target.value)}
                      disabled={!isAdmin || isCreatingConnector}
                      required={newType === 'rest'}
                    />
                  </div>
                </div>

                {createError ? (
                  <p role="alert" style={{ color: 'var(--udios-critical-text)', fontSize: '0.8125rem', marginTop: '0.625rem' }}>
                    {createError}
                  </p>
                ) : null}

                <div style={{ marginTop: '0.875rem' }}>
                  <button
                    type="submit"
                    className="udios-btn udios-btn--primary"
                    disabled={!isAdmin || isCreatingConnector}
                  >
                    <Plus size={15} aria-hidden="true" />
                    <span>{isCreatingConnector ? 'Creating...' : 'Create Connector'}</span>
                  </button>
                </div>
              </form>
            </div>
          </div>
        )}
      </section>

      {/* Admin RBAC User Access Management */}
      {isAuthenticated && isAdmin ? (
        <section className="udios-card" aria-labelledby="user-management-heading">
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
            <h2
              id="user-management-heading"
              style={{
                margin: 0,
                fontSize: '1.05rem',
                fontWeight: 600,
                display: 'flex',
                alignItems: 'center',
                gap: '0.5rem',
              }}
            >
              <Shield size={18} aria-hidden="true" />
              <span>User Access Management ({usersList.length})</span>
            </h2>
            <button
              type="button"
              className="udios-btn udios-btn--secondary"
              onClick={triggerUsersReload}
            >
              <RefreshCw size={15} aria-hidden="true" />
              <span>Refresh Users</span>
            </button>
          </div>

          <form
            onSubmit={(e) => void handleCreateUser(e)}
            aria-label="Provision workspace user"
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(175px, 1fr))',
              gap: '0.75rem',
              alignItems: 'end',
              marginBottom: '1rem',
              padding: '1rem',
              borderRadius: 'var(--udios-radius-md)',
              backgroundColor: 'var(--udios-surface-subtle)',
              border: '1px solid var(--udios-border)',
            }}
          >
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="new-user-name" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Full Name
              </label>
              <input
                id="new-user-name"
                type="text"
                className="udios-input"
                value={newUserName}
                onChange={(e) => setNewUserName(e.target.value)}
                placeholder="Jordan Analyst"
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="new-user-email" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Email
              </label>
              <input
                id="new-user-email"
                type="email"
                className="udios-input"
                value={newUserEmail}
                onChange={(e) => setNewUserEmail(e.target.value)}
                placeholder="jordan@udios.local"
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="new-user-password" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Temporary Password
              </label>
              <input
                id="new-user-password"
                type="password"
                minLength={8}
                className="udios-input"
                value={newUserPassword}
                onChange={(e) => setNewUserPassword(e.target.value)}
                placeholder="Min 8 characters"
                required
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              <label htmlFor="new-user-role" style={{ fontSize: '0.8125rem', fontWeight: 600 }}>
                Role
              </label>
              <select
                id="new-user-role"
                className="udios-select"
                value={newUserRole}
                onChange={(e) => setNewUserRole(e.target.value as Role)}
              >
                {ROLES.map((role) => (
                  <option key={role} value={role}>
                    {role}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <button type="submit" className="udios-btn udios-btn--primary" disabled={isCreatingUser}>
                <Plus size={15} aria-hidden="true" />
                <span>{isCreatingUser ? 'Provisioning...' : 'Provision User'}</span>
              </button>
            </div>
          </form>

          {userActionError ? (
            <p role="alert" style={{ color: 'var(--udios-critical-text)', fontSize: '0.875rem', marginTop: 0 }}>
              {userActionError}
            </p>
          ) : null}

          {usersLoading && usersList.length === 0 ? (
            <LoadingState message="Loading workspace users..." />
          ) : usersError ? (
            <ErrorState title="User directory unavailable" message={usersError} onRetry={triggerUsersReload} />
          ) : usersList.length === 0 ? (
            <EmptyState
              title="No users found"
              description="No RBAC user accounts are currently registered in this tenant."
            />
          ) : (
            <div className="udios-table-wrap">
              <table className="udios-table">
                <thead>
                  <tr>
                    <th scope="col">Full Name</th>
                    <th scope="col">Email</th>
                    <th scope="col">Role</th>
                    <th scope="col">Status</th>
                    <th scope="col">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {usersList.map((member) => (
                    <tr key={member.user_id}>
                      <td style={{ fontWeight: 600 }}>{member.full_name}</td>
                      <td>{member.email}</td>
                      <td>
                        <select
                          className="udios-select"
                          aria-label={`Role for ${member.email}`}
                          value={member.role}
                          disabled={updatingUserId === member.user_id}
                          onChange={(e) => void handleUpdateUserRole(member, e.target.value as Role)}
                        >
                          {ROLES.map((role) => (
                            <option key={role} value={role}>
                              {role}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td>
                        <SeverityBadge
                          severity={member.is_active ? 'normal' : 'warning'}
                          label={member.is_active ? 'Active' : 'Inactive'}
                        />
                      </td>
                      <td>
                        <button
                          type="button"
                          className="udios-btn udios-btn--secondary"
                          disabled={updatingUserId === member.user_id}
                          onClick={() => void handleToggleUserActive(member)}
                          aria-label={`${member.is_active ? 'Deactivate' : 'Activate'} user ${member.email}`}
                        >
                          {updatingUserId === member.user_id
                            ? 'Saving...'
                            : member.is_active
                              ? 'Deactivate'
                              : 'Activate'}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      ) : null}

      {/* Global Detection Thresholds & Workspace Info */}
      <section className="udios-card" aria-labelledby="thresholds-heading">
        <h2
          id="thresholds-heading"
          style={{
            margin: '0 0 1rem',
            fontSize: '1.05rem',
            fontWeight: 600,
            display: 'inline-flex',
            alignItems: 'center',
            gap: '0.45rem',
          }}
        >
          <Sliders size={18} aria-hidden="true" />
          <span>Global Detection Thresholds &amp; Workspace Info</span>
        </h2>

        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))',
            gap: '0.875rem',
          }}
        >
          <div className="udios-card" style={{ padding: '0.875rem' }}>
            <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
              Active Workspace / Tenant
            </div>
            <div style={{ fontSize: '1rem', fontWeight: 700, marginTop: '0.2rem' }}>
              {user?.tenant_id ?? 'Not authenticated'}
            </div>
            <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-secondary)', marginTop: '0.2rem' }}>
              Window: {dateRange.startDate} &rarr; {dateRange.endDate}
            </div>
          </div>

          <div className="udios-card" style={{ padding: '0.875rem' }}>
            <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
              Holt-Winters Anomaly Threshold
            </div>
            <div style={{ fontSize: '1rem', fontWeight: 700, marginTop: '0.2rem' }}>
              |z| &ge; 2.50 (Warning) · &ge; 3.50 (Critical)
            </div>
            <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-secondary)', marginTop: '0.2rem' }}>
              Seasonal period: 7 days with rolling fallback
            </div>
          </div>

          <div className="udios-card" style={{ padding: '0.875rem' }}>
            <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
              Churn Recourse Target Probability
            </div>
            <div style={{ fontSize: '1rem', fontWeight: 700, marginTop: '0.2rem' }}>
              &le; 35.0% Risk Target
            </div>
            <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-secondary)', marginTop: '0.2rem' }}>
              Firmographic features locked during recourse search
            </div>
          </div>

          <div className="udios-card" style={{ padding: '0.875rem' }}>
            <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-muted)' }}>
              Audit &amp; Idempotency Governance
            </div>
            <div style={{ fontSize: '1rem', fontWeight: 700, marginTop: '0.2rem' }}>
              Append-Only Ledger Enabled
            </div>
            <div style={{ fontSize: '0.75rem', color: 'var(--udios-text-secondary)', marginTop: '0.2rem' }}>
              All overrides, syncs &amp; playbooks logged with correlation IDs
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
