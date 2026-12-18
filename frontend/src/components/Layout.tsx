import type { ChangeEvent, ReactNode } from 'react';
import { NavLink } from 'react-router-dom';
import {
  Bell,
  Calendar,
  LayoutDashboard,
  LogOut,
  Settings,
  ShieldCheck,
  TrendingUp,
  UserCheck,
  Users,
  type LucideIcon,
} from 'lucide-react';
import type { Role } from '../api/types';
import { useWorkspace } from '../context/WorkspaceContext';

interface NavItem {
  to: string;
  label: string;
  end: boolean;
  Icon: LucideIcon;
}

const NAV_ITEMS: readonly NavItem[] = [
  { to: '/', label: 'Executive Overview', end: true, Icon: LayoutDashboard },
  { to: '/kpis', label: 'KPI Explorer', end: false, Icon: TrendingUp },
  { to: '/churn', label: 'Churn Queue', end: false, Icon: Users },
  { to: '/pricing', label: 'Pricing Guardrails', end: false, Icon: ShieldCheck },
  { to: '/audit', label: 'Alerts & Audit', end: false, Icon: Bell },
  { to: '/settings', label: 'Settings', end: false, Icon: Settings },
];

const DEMO_ROLES: readonly Role[] = ['Viewer', 'Analyst', 'CSM', 'Admin'];

export interface LayoutProps {
  children: ReactNode;
}

export function Layout({ children }: LayoutProps) {
  const {
    user,
    isAuthenticated,
    isAuthLoading,
    isDemoAuthEnabled,
    authError,
    dateRange,
    setDateRange,
    logout,
    switchDemoRole,
  } = useWorkspace();

  const handleStartDateChange = (event: ChangeEvent<HTMLInputElement>) => {
    const nextStart = event.target.value;
    if (!nextStart) return;
    setDateRange({
      startDate: nextStart,
      endDate: nextStart > dateRange.endDate ? nextStart : dateRange.endDate,
    });
  };

  const handleEndDateChange = (event: ChangeEvent<HTMLInputElement>) => {
    const nextEnd = event.target.value;
    if (!nextEnd) return;
    setDateRange({
      startDate: nextEnd < dateRange.startDate ? nextEnd : dateRange.startDate,
      endDate: nextEnd,
    });
  };

  const handleRoleChange = (event: ChangeEvent<HTMLSelectElement>) => {
    const nextRole = DEMO_ROLES.find((role) => role === event.target.value);
    if (nextRole) {
      void switchDemoRole(nextRole).catch(() => {
        // Error state is surfaced via WorkspaceContext `authError`
      });
    }
  };

  return (
    <div className="udios-shell">
      <a href="#main-content" className="udios-skip-link">
        Skip to main content
      </a>

      <aside className="udios-sidebar">
        <div className="udios-brand">
          <div className="udios-brand__mark" aria-hidden="true">
            UD
          </div>
          <div>
            <div className="udios-brand__name">UDIOS</div>
            <div className="udios-brand__subtitle">Decision Intelligence OS</div>
          </div>
        </div>

        <nav aria-label="Primary navigation" className="udios-nav">
          <ul className="udios-nav__list">
            {NAV_ITEMS.map(({ to, label, end, Icon }) => (
              <li key={to} className="udios-nav__item">
                <NavLink
                  to={to}
                  end={end}
                  className={({ isActive }) =>
                    `udios-nav__link ${isActive ? 'udios-nav__link--active' : ''}`.trim()
                  }
                >
                  <Icon size={18} aria-hidden="true" className="udios-nav__icon" />
                  <span>{label}</span>
                </NavLink>
              </li>
            ))}
          </ul>
        </nav>
      </aside>

      <div className="udios-content-column">
        <header className="udios-topbar">
          <div className="udios-topbar__title">Unified Decision Intelligence OS</div>

          <div className="udios-topbar__controls">
            <fieldset className="udios-date-range">
              <legend className="udios-sr-only">Global date range</legend>
              <Calendar size={16} aria-hidden="true" className="udios-date-range__icon" />
              <label htmlFor="global-start-date" className="udios-date-range__label">
                From
              </label>
              <input
                id="global-start-date"
                type="date"
                className="udios-input udios-input--compact"
                value={dateRange.startDate}
                max={dateRange.endDate}
                onChange={handleStartDateChange}
              />
              <label htmlFor="global-end-date" className="udios-date-range__label">
                To
              </label>
              <input
                id="global-end-date"
                type="date"
                className="udios-input udios-input--compact"
                value={dateRange.endDate}
                min={dateRange.startDate}
                onChange={handleEndDateChange}
              />
            </fieldset>

            <div className="udios-user-controls">
              {isDemoAuthEnabled ? (
                <div className="udios-role-switcher">
                  <label htmlFor="demo-role-select" className="udios-sr-only">
                    Switch demo role
                  </label>
                  <select
                    id="demo-role-select"
                    className="udios-select udios-select--compact"
                    value={user?.role ?? ''}
                    onChange={handleRoleChange}
                    disabled={isAuthLoading}
                    aria-label="Active workspace role"
                  >
                    {!user ? (
                      <option value="" disabled>
                        Select demo role...
                      </option>
                    ) : null}
                    {DEMO_ROLES.map((role) => (
                      <option key={role} value={role}>
                        Role: {role}
                      </option>
                    ))}
                  </select>
                </div>
              ) : null}

              {isAuthenticated && user ? (
                <div className="udios-user-badge" aria-live="polite">
                  <UserCheck size={15} aria-hidden="true" />
                  <span className="udios-user-badge__name">{user.full_name}</span>
                  <span className="udios-user-badge__role">{user.role}</span>
                  <button
                    type="button"
                    className="udios-btn udios-btn--ghost udios-btn--icon"
                    onClick={logout}
                    aria-label="Sign out"
                    title="Sign out"
                  >
                    <LogOut size={15} aria-hidden="true" />
                  </button>
                </div>
              ) : (
                <div className="udios-user-badge udios-user-badge--guest" aria-live="polite">
                  <UserCheck size={15} aria-hidden="true" />
                  <span>Guest session</span>
                </div>
              )}
            </div>
          </div>
        </header>

        {authError ? (
          <div className="udios-banner udios-banner--warning" role="alert">
            <span>Session notice: {authError}</span>
          </div>
        ) : null}

        <main id="main-content" className="udios-main" tabIndex={-1}>
          {children}
        </main>
      </div>
    </div>
  );
}
