import { lazy, Suspense } from 'react';
import { Navigate, Route, Routes } from 'react-router-dom';
import { Layout } from './components/Layout';
import { WorkspaceProvider, useWorkspace } from './context/WorkspaceContext';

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
  const sessionKey = `${user?.tenant_id ?? 'guest'}:${user?.user_id ?? 'anon'}:${token ?? 'none'}`;

  return (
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
