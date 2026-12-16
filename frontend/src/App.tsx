import { Navigate, Route, Routes } from 'react-router-dom';
import { Layout } from './components/Layout';
import { WorkspaceProvider } from './context/WorkspaceContext';
import { AuditLogPage } from './pages/AuditLogPage';
import { ChurnQueuePage } from './pages/ChurnQueuePage';
import { KpiExplorerPage } from './pages/KpiExplorerPage';
import { OverviewPage } from './pages/OverviewPage';
import { PricingGuardrailsPage } from './pages/PricingGuardrailsPage';
import { SettingsPage } from './pages/SettingsPage';

export function App() {
  return (
    <WorkspaceProvider>
      <Layout>
        <Routes>
          <Route path="/" element={<OverviewPage />} />
          <Route path="/kpis" element={<KpiExplorerPage />} />
          <Route path="/churn" element={<ChurnQueuePage />} />
          <Route path="/pricing" element={<PricingGuardrailsPage />} />
          <Route path="/audit" element={<AuditLogPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </Layout>
    </WorkspaceProvider>
  );
}

export default App;
