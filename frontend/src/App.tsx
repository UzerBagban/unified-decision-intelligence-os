import { Component, lazy, Suspense, type ReactNode } from 'react';
import { Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { Layout } from './components/Layout';
import { WorkspaceProvider, useWorkspace } from './context/WorkspaceContext';

interface RouteErrorBoundaryState {
  hasError: boolean;
}

interface RouteErrorBoundaryProps {
  resetKey: string;
  children: ReactNode;
}

class RouteErrorBoundary extends Component<RouteErrorBoundaryProps, RouteErrorBoundaryState> {
  state: RouteErrorBoundaryState = { hasError: false };

  static getDerivedStateFromError(): RouteErrorBoundaryState {
    return { hasError: true };
  }

  componentDidUpdate(prevProps: RouteErrorBoundaryProps): void {
    if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ hasError: false });
    }
  }

  render(): ReactNode {
    if (this.state.hasError) {
      return (
        <div role="alert" style={{ padding: '2rem', textAlign: 'center' }}>
          <h2>Unable to load this page</h2>
          <p>A new version may have been deployed. Please reload the page and try again.</p>
          <button
            type="button"
            className="udios-btn udios-btn--primary"
            onClick={() => window.location.reload()}
          >
            Reload page
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

const AuditLogPage = lazy(() =>
  import('./pages/AuditLogPage').then(({ AuditLogPage }) => ({ default: AuditLogPage })),
);
const ChurnQueuePage = lazy(() =>
  import('./pages/ChurnQueuePage').then(({ ChurnQueuePage }) => ({ default: ChurnQueuePage })),
);
const KpiExplorerPage = lazy(() =>
  import('./pages/KpiExplorerPage').then(({ KpiExplorerPage }) => ({ default: KpiExplorerPage })),
);
const OverviewPage = lazy(() =>
  import('./pages/OverviewPage').then(({ OverviewPage }) => ({ default: OverviewPage })),
);
const PricingGuardrailsPage = lazy(() =>
  import('./pages/PricingGuardrailsPage').then(({ PricingGuardrailsPage }) => ({ default: PricingGuardrailsPage })),
);
const SettingsPage = lazy(() =>
  import('./pages/SettingsPage').then(({ SettingsPage }) => ({ default: SettingsPage })),
);

function WorkspaceRoutes() {
  const { user, token } = useWorkspace();
  const location = useLocation();
  const sessionKey = `${user?.tenant_id ?? 'guest'}:${user?.user_id ?? 'anon'}:${token ?? 'none'}`;
  const boundaryResetKey = `${sessionKey}:${location.pathname}`;

  return (
    <RouteErrorBoundary resetKey={boundaryResetKey}>
      <Suspense fallback={<p role="status">Loading page…</p>}>
        <Routes key={sessionKey}>
          <Route path="/" element={<OverviewPage />} />
          <Route path="/kpis" element={<KpiExplorerPage />} />
          <Route path="/churn" element={<ChurnQueuePage />} />
          <Route path="/pricing" element={<PricingGuardrailsPage />} />
          <Route path="/audit" element={<AuditLogPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </Suspense>
    </RouteErrorBoundary>
  );
}

export function App() {
  return (
    <WorkspaceProvider>
      <Layout>
        <WorkspaceRoutes />
      </Layout>
    </WorkspaceProvider>
  );
}

export default App;
